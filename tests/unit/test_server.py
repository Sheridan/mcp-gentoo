"""Unit tests for ``mcp_gentoo.server`` (mcp-server-base tasks 2.3, 3.1, 3.2).

The wiring contract: the SDK raises ``ValueError`` when a token verifier or
auth settings is supplied without the other, so a server that constructs at
all is a server with the gate wired in. These tests pin that constraint, the
transport-security settings derived from the configuration (ADR 0037), the
uvicorn logging configuration that keeps every byte on stderr, and the
logging-before-construction rule that keeps the project's level and format
ahead of the SDK's own ``basicConfig``.

The live behaviour (401/421/403 answers, the listening socket) is verified in
``tests/integration/test_server_live.py`` — design decision 9: the gate is
only trusted against a real server.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import socket
import sys
from collections.abc import Iterator
from typing import Any

import pytest
import uvicorn
from conftest import unit_server_config
from mcp.server import MCPServer

from mcp_gentoo import (
    config_updates,
    file_search,
    file_tools,
    host_info,
    logging_setup,
    news,
    package_build_diagnostics,
    package_depclean,
    package_dependencies,
    package_documentation,
    package_env,
    package_files,
    package_history,
    package_info,
    package_install,
    package_keywords,
    package_licenses,
    package_masks,
    package_search,
    package_sets,
    package_source_extraction,
    package_uninstall,
    package_use_flags,
    portage_environment,
    profiles,
    repositories,
    session_history,
    toolchains,
    url_fetch,
    use_flags,
)
from mcp_gentoo.auth import StaticTokenVerifier, build_auth_settings
from mcp_gentoo.bind_plan import BindPlan, parse_bind_host
from mcp_gentoo.server import (
    MCP_PATH,
    SERVER_NAME,
    BindError,
    _uvicorn_log_config,
    _uvicorn_log_level,
    bind_socket_specs,
    build_server,
    build_transport_security,
    create_bind_sockets,
)

CONFIG = unit_server_config()


@pytest.fixture(autouse=True)
def isolated_root_logger() -> Iterator[None]:
    """Snapshot and restore the root logger, with a stderr handler installed.

    ``MCPServer.__init__`` calls ``logging.basicConfig``; with handlers
    already present it is a no-op, and the single stderr handler keeps any
    record the SDK emits on stderr even inside the test session.
    """
    root = logging.getLogger()
    saved_handlers = list(root.handlers)
    saved_level = root.level
    logging_setup.setup_logging("info")
    yield
    root.handlers[:] = saved_handlers
    root.setLevel(saved_level)


def make_auth() -> object:
    return build_auth_settings(
        issuer_url="http://127.0.0.1:1337", resource_server_url="http://127.0.0.1:1337/mcp"
    )


# --- task 2.3: verifier and auth settings travel together -------------------


def test_sdk_rejects_verifier_without_auth_settings() -> None:
    """The constraint the wiring exists to satisfy: one half raises."""
    verifier = StaticTokenVerifier(expected_token="t", resource="http://127.0.0.1:1337/mcp")
    with pytest.raises(ValueError, match="without auth settings"):
        MCPServer(name=SERVER_NAME, token_verifier=verifier)


def test_sdk_rejects_auth_settings_without_verifier() -> None:
    with pytest.raises(ValueError, match="when auth is enabled"):
        MCPServer(name=SERVER_NAME, auth=make_auth())


def test_build_server_supplies_both_and_succeeds() -> None:
    """Supplying both is the only construction that survives — and it does."""
    server = build_server(CONFIG)
    assert server.name == SERVER_NAME
    assert server.settings.auth is not None
    assert server.settings.auth.required_scopes is None
    assert server.settings.auth.validate_token_resource is True
    assert server.settings.auth.resource_server_url is not None
    assert (
        str(server.settings.auth.resource_server_url)
        == f"http://{CONFIG.host}:{CONFIG.port}{MCP_PATH}"
    )


def test_build_server_verifier_matches_configured_token() -> None:
    """The wired verifier accepts exactly the configured credential.

    Reaches into the constructed server for the attached verifier: the
    wiring — right credential, right resource — is the contract under test.
    """
    server = build_server(CONFIG)
    verifier = server._token_verifier
    assert isinstance(verifier, StaticTokenVerifier)
    assert asyncio.run(verifier.verify_token(CONFIG.token)) is not None
    assert asyncio.run(verifier.verify_token("wrong")) is None


def test_build_server_formats_ipv6_authorities() -> None:
    """``::1`` is a valid bind address; the auth URLs must bracket it."""
    server = build_server(unit_server_config(host="::1"))
    assert server.settings.auth.resource_server_url is not None
    assert str(server.settings.auth.resource_server_url) == "http://[::1]:1337/mcp"


# --- add-package-info task 2.4: the tool rides on the base server -------------


def test_build_server_registers_every_tool() -> None:
    """Registration touches no Portage state and no filesystem state: a
    server that exists is a server that serves the tools
    (add-package-info task 2.4, add-package-dependencies task 2.2,
    add-use-flags task 2.2, add-package-search task 2.3,
    add-package-files-tool task 4.2, add-package-sets task 3.2,
    add-package-keywords task 3.1, add-package-masking task 3.1,
    add-use-flag-write-tools task 4.2, add-package-license task 3.1,
    add-portage-environment task 2.2, add-profile-management task 5.1,
    add-repositories task 7.6,
    add-filesystem-tools task 7.1, add-host-information task 7.1,
    add-news-tools task 3.2, add-toolchain-management task 4.2,
    add-url-fetch task 5.2, add-source-extraction task 4.2,
    add-package-documentation tasks 3.2/4.3,
    add-package-installation tasks 6.1,
    add-package-removal tasks 4.3,
    add-package-depclean task 3.4,
    add-session-history task 3.3,
    add-config-file-updates task 3.1,
    add-package-history task 2.1)."""
    server = build_server(CONFIG)
    tools = asyncio.run(server.list_tools())
    assert [tool.name for tool in tools] == [
        package_info.TOOL_NAME,
        *package_dependencies.TOOL_NAMES,
        *use_flags.TOOL_NAMES,
        package_search.TOOL_NAME,
        package_files.TOOL_NAME,
        *package_sets.TOOL_NAMES,
        *package_keywords.TOOL_NAMES,
        *package_masks.TOOL_NAMES,
        *package_use_flags.TOOL_NAMES,
        *package_licenses.TOOL_NAMES,
        *package_env.TOOL_NAMES,
        portage_environment.TOOL_NAME,
        *profiles.TOOL_NAMES,
        *repositories.TOOL_NAMES,
        *file_tools.TOOL_NAMES,
        *file_search.TOOL_NAMES,
        *host_info.TOOL_NAMES,
        *news.TOOL_NAMES,
        *toolchains.TOOL_NAMES,
        url_fetch.TOOL_NAME,
        package_source_extraction.TOOL_NAME,
        *package_documentation.TOOL_NAMES,
        *package_install.TOOL_NAMES,
        *package_uninstall.TOOL_NAMES,
        *package_depclean.TOOL_NAMES,
        *package_build_diagnostics.TOOL_NAMES,
        *config_updates.TOOL_NAMES,
        *session_history.TOOL_NAMES,
        *package_history.TOOL_NAMES,
    ]


def test_fetch_url_carries_the_read_only_annotation() -> None:
    """``fetch_url`` writes nothing — not even to disk: its cache is
    memory-only (add-url-fetch task 5.2, spec: the tool never writes)."""
    server = build_server(CONFIG)
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    annotations = tools[url_fetch.TOOL_NAME].annotations
    assert annotations is not None
    assert annotations.read_only_hint is True


def test_installation_tools_carry_their_annotations() -> None:
    """The install tools' annotations state the run model: the start mutates
    without destroying, the status is strictly read-only, and the cancel is
    the destructive one (add-package-installation task 6.1, ADR 0024)."""
    server = build_server(CONFIG)
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    start = tools["install_packages"].annotations
    assert start is not None
    assert start.read_only_hint is False
    assert start.destructive_hint is False
    status = tools["install_status"].annotations
    assert status is not None
    assert status.read_only_hint is True
    cancel = tools["cancel_install"].annotations
    assert cancel is not None
    assert cancel.read_only_hint is False
    assert cancel.destructive_hint is True
    for name in ("package_install_work_files", "package_ebuild"):
        annotations = tools[name].annotations
        assert annotations is not None
        assert annotations.read_only_hint is True


def test_removal_tools_carry_their_annotations() -> None:
    """The removal tools' annotations state the contract: the uninstall is
    the destructive one, the check and the status are reads — the check's
    journal write is the recording duty, not an environment mutation
    (add-package-removal task 4.3, ADR 0025)."""
    server = build_server(CONFIG)
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    uninstall = tools["uninstall_packages"].annotations
    assert uninstall is not None
    assert uninstall.read_only_hint is False
    assert uninstall.destructive_hint is True
    for name in ("uninstall_packages_check", "uninstall_status"):
        annotations = tools[name].annotations
        assert annotations is not None
        assert annotations.read_only_hint is True


def test_documentation_tools_carry_the_read_only_annotations() -> None:
    """Both documentation tools are reads: the map fetches nothing and
    writes nothing; the reader decompresses in memory (add-package-documentation
    task 4.3, spec: the reader never writes)."""
    server = build_server(CONFIG)
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    for name in package_documentation.TOOL_NAMES:
        annotations = tools[name].annotations
        assert annotations is not None
        assert annotations.read_only_hint is True, name


def test_source_extraction_carries_its_annotations() -> None:
    """``extract_package_source`` is the documentation set's first disk
    writer: not read-only, but never destructive — re-running reports the
    existing extraction — and its download step reaches out to mirrors
    (add-source-extraction task 4.2, design decision 7)."""
    server = build_server(CONFIG)
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    annotations = tools[package_source_extraction.TOOL_NAME].annotations
    assert annotations is not None
    assert annotations.read_only_hint is False
    assert annotations.destructive_hint is False
    assert annotations.idempotent_hint is True
    assert annotations.open_world_hint is True


def test_filesystem_tools_carry_their_mcp_annotations() -> None:
    """The read/write split is visible to clients (add-filesystem-tools
    task 7.1): read tools carry ``read_only_hint``, mutation tools
    ``destructive_hint``, and the search tools are reads."""
    server = build_server(CONFIG)
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    read_tools = {"stat_path", "list_directory", "read_file", "list_mounts"}
    for name in file_tools.TOOL_NAMES:
        annotations = tools[name].annotations
        assert annotations is not None
        if name in read_tools:
            assert annotations.read_only_hint is True, name
        else:
            assert annotations.destructive_hint is True, name
    # Both search tools are reads: a search changes nothing.
    for name in file_search.TOOL_NAMES:
        annotations = tools[name].annotations
        assert annotations is not None
        assert annotations.read_only_hint is True, name


def test_the_search_tool_schema_has_optional_pattern_and_scope_and_hides_context() -> None:
    """``pattern`` is optional now (omitted lists the scope) and ``scope``
    selects tree/installed/orphans; ``offset``/``limit`` carry their defaults;
    the injected ``Context`` never surfaces in the schema (add-package-search
    task 2.3, extend-package-search-to-installed task 3.2, SDK 2.3.0 context
    injection). Every parameter has a default, so nothing is required."""
    server = build_server(CONFIG)
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}

    search = tools["search_packages"]
    assert sorted(search.input_schema["properties"]) == [
        "limit",
        "offset",
        "pattern",
        "scope",
    ]
    assert search.input_schema.get("required", []) == []


def test_the_use_flag_tool_schemas_hide_the_injected_context() -> None:
    """The scanning handlers carry a ``Context`` parameter the SDK injects
    at call time; it must never surface in the client-facing schema
    (add-use-flags task 2.2, SDK 2.3.0 context injection)."""
    server = build_server(CONFIG)
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}

    info = tools["get_use_flag_info"]
    assert sorted(info.input_schema["properties"]) == ["flag"]
    assert info.input_schema.get("required", []) == ["flag"]

    finder = tools["find_packages_using_use_flag"]
    assert sorted(finder.input_schema["properties"]) == ["flag", "limit", "offset", "package"]
    assert finder.input_schema.get("required", []) == ["flag"]

    listing = tools["list_use_flags"]
    assert sorted(listing.input_schema["properties"]) == ["limit", "offset", "pattern"]

    expands = tools["list_use_expand_flags"]
    assert sorted(expands.input_schema["properties"]) == ["pattern"]


def test_the_package_set_tool_schemas_match_their_parameters() -> None:
    """``list_sets`` takes nothing; ``get_set`` takes a required ``name`` plus
    optional ``offset``/``limit``; create/delete take a required ``name``;
    add/remove take a ``name`` and an array of ``atoms`` — the project's first
    list parameter (add-package-sets tasks 3.2, 5.2)."""
    server = build_server(CONFIG)
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}

    assert sorted(tools["list_sets"].input_schema["properties"]) == []

    membership = tools["get_set"]
    assert sorted(membership.input_schema["properties"]) == ["limit", "name", "offset"]
    assert membership.input_schema.get("required") == ["name"]
    # The sentinel ``limit: int | None = None`` keeps the schema honest
    # (ADR 0033): nullable-optional with no numeric default — the served
    # default is server-configured, and every response echoes the
    # effective limit.
    limit_schema = membership.input_schema["properties"]["limit"]
    assert limit_schema["default"] is None
    assert {"type": "integer"} in limit_schema["anyOf"]

    creator = tools["create_set"]
    assert sorted(creator.input_schema["properties"]) == ["name"]
    assert creator.input_schema.get("required") == ["name"]

    adder = tools["add_to_set"]
    assert sorted(adder.input_schema["properties"]) == ["atoms", "name"]
    assert sorted(adder.input_schema.get("required", [])) == ["atoms", "name"]
    assert adder.input_schema["properties"]["atoms"]["type"] == "array"
    assert adder.input_schema["properties"]["atoms"]["items"]["type"] == "string"


def test_the_environment_tool_schema_takes_no_parameters() -> None:
    """``get_portage_environment`` takes nothing — the whole report is one
    call, no filters (add-portage-environment task 2.2); the schema exposes
    no parameters and hides no injected context."""
    server = build_server(CONFIG)
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}

    environment = tools["get_portage_environment"]
    assert sorted(environment.input_schema["properties"]) == []
    assert environment.input_schema.get("required", []) == []


def test_the_tool_schema_requires_a_package_and_offers_a_version() -> None:
    server = build_server(CONFIG)
    tool = asyncio.run(server.list_tools())[0]
    schema: dict[str, Any] = tool.input_schema
    assert schema["properties"]["package"]["type"] == "string"
    assert "version" in schema["properties"]
    assert schema.get("required") == ["package"]


# --- transport security is derived from the configuration (ADR 0037) -------


def test_transport_security_loopback_config_keeps_the_loopback_allowlist() -> None:
    """The default posture is unchanged: a loopback bind yields exactly the
    SDK's loopback defaults (design decision 3: derived, not configurable)."""
    settings = build_transport_security(unit_server_config(host="127.0.0.1"))
    assert settings.enable_dns_rebinding_protection is True
    assert set(settings.allowed_hosts) == {"127.0.0.1:*", "localhost:*", "[::1]:*"}
    assert set(settings.allowed_origins) == {
        "http://127.0.0.1:*",
        "http://localhost:*",
        "http://[::1]:*",
    }


def test_transport_security_non_loopback_config_adds_the_configured_host() -> None:
    """A non-loopback bind adds the configured address to both allowlists —
    the loopback entries stay for the SSH-tunnel access pattern, and an
    unrelated Host still gets 421."""
    settings = build_transport_security(unit_server_config(host="10.0.0.16"))
    assert settings.enable_dns_rebinding_protection is True
    assert set(settings.allowed_hosts) == {
        "127.0.0.1:*",
        "localhost:*",
        "[::1]:*",
        "10.0.0.16:*",
    }
    assert set(settings.allowed_origins) == {
        "http://127.0.0.1:*",
        "http://localhost:*",
        "http://[::1]:*",
        "http://10.0.0.16:*",
    }


def test_transport_security_ipv6_config_brackets_the_literal() -> None:
    """An IPv6 bind address appears bracketed in both allowlists — the form
    a ``Host``/``Origin`` header carries."""
    settings = build_transport_security(unit_server_config(host="::1"))
    assert set(settings.allowed_hosts) == {"127.0.0.1:*", "localhost:*", "[::1]:*"}
    assert set(settings.allowed_origins) == {
        "http://127.0.0.1:*",
        "http://localhost:*",
        "http://[::1]:*",
    }


@pytest.mark.parametrize("host", ["all", "0.0.0.0", "::", "lo"])
def test_transport_security_non_specific_binds_run_without_the_filter(host: str) -> None:
    """The widened vocabulary's non-specific binds (ADR 0038): no literal
    names the allowlist, so DNS-rebinding protection is off and the
    bearer-token gate stands alone (design decision 4)."""
    settings = build_transport_security(unit_server_config(host=host))
    assert settings.enable_dns_rebinding_protection is False


# --- the bind plan maps to sockets (wildcard-bind-addresses 3.2) ----------------


def test_socket_specs_single_bind_is_uvicorns_job() -> None:
    """A single bind yields no manual sockets: uvicorn binds the host
    string itself — the unchanged path."""
    assert bind_socket_specs(parse_bind_host("127.0.0.1")) == ()
    assert bind_socket_specs(parse_bind_host("localhost")) == ()


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("0.0.0.0", ((socket.AF_INET, "0.0.0.0", False),)),
        ("::", ((socket.AF_INET6, "::", True),)),
        (
            "all",
            (
                (socket.AF_INET, "0.0.0.0", False),
                (socket.AF_INET6, "::", True),
            ),
        ),
    ],
)
def test_socket_specs_wildcard_kinds(
    host: str, expected: tuple[tuple[int, str, bool], ...]
) -> None:
    """The plan-to-socket mapping is pure: families, flags, socket count —
    no live socket involved."""
    specs = bind_socket_specs(parse_bind_host(host))
    assert [(spec.family, spec.address, spec.v6only) for spec in specs] == list(expected)


def test_socket_specs_v6_wildcard_pins_v6only() -> None:
    """The ``::`` socket carries IPV6_V6ONLY: Linux defaults bindv6only to
    0, and without the flag ``::`` would silently merge into ``all`` —
    the spec's "listens on no IPv4 address" would be false."""
    (spec,) = bind_socket_specs(parse_bind_host("::"))
    assert spec.v6only is True


def test_socket_specs_interface_one_socket_per_address() -> None:
    """An interface bind yields one socket per enumerated address, the
    family and the V6ONLY flag following the address."""
    plan = parse_bind_host("lo")
    specs = bind_socket_specs(plan)
    assert len(specs) == len(plan.addresses)
    for spec, address in zip(specs, plan.addresses, strict=True):
        assert spec.address == address
        if ":" in address:
            assert spec.family == socket.AF_INET6
            assert spec.v6only is True
        else:
            assert spec.family == socket.AF_INET
            assert spec.v6only is False


def test_create_bind_sockets_failure_names_the_value() -> None:
    """A socket-creation failure aborts loudly with BindError — no silent
    family fallback. 192.0.2.1 (TEST-NET-1) is not a local address, so the
    bind fails with a clear, portable reason."""
    plan = BindPlan(kind="interface", host="test-if", addresses=("192.0.2.1",))
    with pytest.raises(BindError, match=r"192\.0\.2\.1"):
        create_bind_sockets(plan, 1337)


# --- logging discipline around construction ---------------------------------


def test_construction_adds_no_stdout_handler() -> None:
    """``build_server`` must leave the root logger with stderr handlers only.

    The SDK's constructor calls ``logging.basicConfig``; because the caller
    configured logging first (the entry point does; this test's fixture
    does), the call is a no-op and the project's configuration stands. The
    invariant is pinned either way: no stdout handler may exist after
    construction (ADR 0002).
    """
    build_server(CONFIG)
    stdout_handlers = [
        h for h in logging.getLogger().handlers if getattr(h, "stream", None) is sys.stdout
    ]
    assert stdout_handlers == []


# --- uvicorn logging: stderr-only and level mapping --------------------------


def test_uvicorn_log_config_moves_access_logs_to_stderr() -> None:
    """uvicorn's default sends access logs to stdout; ours must not (ADR 0002)."""
    log_config = _uvicorn_log_config()
    assert log_config["handlers"]["access"]["stream"] == "ext://sys.stderr"
    # Everything else is uvicorn's default, untouched — its default handler
    # already writes to stderr.
    assert log_config["handlers"]["default"]["stream"] == "ext://sys.stderr"


def test_uvicorn_log_config_does_not_mutate_the_uvicorn_default() -> None:
    """The deepcopy isolation: uvicorn's module-level constant stays pristine."""
    before = copy.deepcopy(uvicorn.config.LOGGING_CONFIG)
    _uvicorn_log_config()
    assert uvicorn.config.LOGGING_CONFIG == before


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        ("fatal", "critical"),
        ("error", "error"),
        ("warning", "warning"),
        ("info", "info"),
        ("debug", "debug"),
    ],
)
def test_uvicorn_log_level_maps_configured_names(configured: str, expected: str) -> None:
    """Each of the five configured names maps onto the level uvicorn accepts.

    The config loader has already validated *configured*, so only the five
    canonical names reach here; uvicorn spells the top level ``critical``.
    """
    assert _uvicorn_log_level(configured) == expected
