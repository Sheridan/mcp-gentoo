"""Integration tests for the package information tool (add-package-info tasks
2.1–2.5 and 3.1).

Everything here runs against the real server subprocess and the real
Portage tree: the tool's contract is what the tree and the installed
database say, and a mock would only reproduce assumptions. The test
process reads the tree itself — through Portage directly, since the
integration suite is where real-Portage coverage lives — so assertions
compare the tool's answer against the tree rather than pinning absolute
masking or version values (design decision: the risk section).

Task 2.4's "lists the tool and calls it successfully with a valid
credential": every call below carries the configured bearer credential;
the gate itself is tested in ``test_server_live.py``.

``portage`` is imported lazily inside the fixtures and tests: a machine
without it must still be able to collect and run the base server suite
in this directory.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from conftest import LiveServer
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client


@pytest.fixture(scope="session")
def tree() -> tuple[Any, Any, Any]:
    """The test process's own Portage handles: ``(settings, portdb, vardb)``.

    The server answers from the same tree in its own process; these
    handles are how the tests check that answer against the tree without
    trusting the tool's word for it.
    """
    from portage import config as portage_config
    from portage.dbapi.porttree import portdbapi
    from portage.dbapi.vartree import vardbapi

    settings = portage_config(config_root="/", env=dict(os.environ))
    return settings, portdbapi(settings), vardbapi(settings)


def call_tool(server: LiveServer, arguments: dict[str, Any]) -> dict[str, Any]:
    """Call ``inspect_package`` on the live server; parse the JSON payload."""

    async def run() -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {server.token}"}
        async with httpx2.AsyncClient(headers=headers) as http:
            async with streamable_http_client(server.mcp_url, http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool("inspect_package", arguments)
        assert not result.is_error
        return json.loads(result.content[0].text)

    return asyncio.run(run())


def _atom_with_most_versions(package_list: tuple[str, ...], portdb: Any) -> str:
    """The curated atom carrying the most versions — the multi-version case."""
    return max(package_list, key=lambda atom: len(portdb.cp_list(atom)))


def _atom_with_one_version(package_list: tuple[str, ...], portdb: Any) -> tuple[str, str]:
    """A curated atom carrying exactly one version, and that version."""
    for atom in package_list:
        cpvs = portdb.cp_list(atom)
        if len(cpvs) == 1:
            return atom, cpvs[0].rsplit("-", 1)[1]
    raise AssertionError(f"no single-version package in {package_list}")


# --- task 2.4: the tool is on the server -------------------------------------


def test_the_tool_is_listed_with_its_schema(start_server: Callable[..., LiveServer]) -> None:
    """A client discovers the tool, its schema, and calls it — the calls
    below are the "calls it successfully with a valid credential" half.

    The dependency tools (add-package-dependencies task 2.2), the USE-flag
    tools (add-use-flags task 2.2), the package search tool
    (add-package-search task 2.3), the package-set tools
    (add-package-sets task 3.2), the environment tool
    (add-portage-environment task 2.2), and the repository tools
    (add-repositories task 7.6) ride on the same server; the list is
    pinned so a tool that silently disappears — or appears — is caught
    here.
    """
    server = start_server()

    async def run() -> Any:  # the SDK's list of MCPTool
        headers = {"Authorization": f"Bearer {server.token}"}
        async with httpx2.AsyncClient(headers=headers) as http:
            async with streamable_http_client(server.mcp_url, http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return (await session.list_tools()).tools

    tools = asyncio.run(run())
    by_name = {tool.name: tool for tool in tools}
    assert set(by_name) == {
        "inspect_package",
        "get_build_dependencies",
        "get_target_build_dependencies",
        "get_runtime_dependencies",
        "get_post_dependencies",
        "get_install_phase_dependencies",
        "get_use_flag_info",
        "find_packages_using_use_flag",
        "list_use_flags",
        "list_use_expand_flags",
        "search_packages",
        "list_sets",
        "get_set",
        "create_set",
        "delete_set",
        "add_to_set",
        "remove_from_set",
        "get_portage_environment",
        "list_repositories",
        "list_available_repositories",
        "get_repository_info",
        "add_repository",
        "add_repository_from_url",
        "remove_repository",
        "sync_repository",
        "sync_status",
    }
    schema: dict[str, Any] = by_name["inspect_package"].input_schema
    assert schema["properties"]["package"]["type"] == "string"
    assert "version" in schema["properties"]
    assert schema.get("required") == ["package"]


# --- task 2.1: both naming forms ----------------------------------------------


def test_every_version_is_reported_when_no_version_is_named(
    start_server: Callable[..., LiveServer],
    package_list: tuple[str, ...],
    tree: tuple[Any, Any, Any],
) -> None:
    """Spec: package named without a version — every version in the tree."""
    server = start_server()
    _, portdb, _ = tree
    atom = _atom_with_most_versions(package_list, portdb)
    expected = list(portdb.cp_list(atom))

    payload = call_tool(server, {"package": atom})

    assert payload["status"] == "found"
    assert payload["package"] == atom
    assert payload["version"] is None
    assert {entry["cpv"] for entry in payload["versions"]} == set(expected)
    assert len(payload["versions"]) == len(expected)


def test_a_named_version_reports_only_that_version(
    start_server: Callable[..., LiveServer],
    package_list: tuple[str, ...],
    tree: tuple[Any, Any, Any],
) -> None:
    """Spec: package named with a version — that version only."""
    server = start_server()
    _, portdb, _ = tree
    atom, version = _atom_with_one_version(package_list, portdb)

    payload = call_tool(server, {"package": atom, "version": version})

    assert payload["status"] == "found"
    assert payload["package"] == atom
    assert payload["version"] == version
    assert [entry["cpv"] for entry in payload["versions"]] == [f"{atom}-{version}"]


# --- task 2.2: the seven fields ------------------------------------------------


def test_all_seven_fields_are_reported_for_every_version(
    start_server: Callable[..., LiveServer],
    package_list: tuple[str, ...],
    tree: tuple[Any, Any, Any],
) -> None:
    """Every field present and non-null; description, USE split, installed
    and masked each agree with what the tree and the host configuration
    say when the test process reads them directly."""
    server = start_server()
    settings, portdb, vardb = tree
    from portage import getmaskingstatus

    atom = _atom_with_most_versions(package_list, portdb)
    payload = call_tool(server, {"package": atom})
    assert payload["status"] == "found"

    effective_use = set(settings["USE"].split())
    by_cpv = {entry["cpv"]: entry for entry in payload["versions"]}
    for cpv in portdb.cp_list(atom):
        entry = by_cpv[cpv]

        # Every field present and non-null (task 2.2).
        assert entry["cpv"] == cpv
        assert isinstance(entry["description"], str)
        assert isinstance(entry["architectures"], list)
        for field in ("available_use_flags", "enabled_use_flags", "disabled_use_flags"):
            assert isinstance(entry[field], list)
        assert isinstance(entry["installed"], bool)
        assert isinstance(entry["masked"], bool)

        # The description matches the tree, per version.
        description, keywords, iuse = portdb.aux_get(cpv, ("DESCRIPTION", "KEYWORDS", "IUSE"))
        assert entry["description"] == description

        # Architectures are reported as the tree records them.
        assert entry["architectures"] == keywords.split()

        # The USE split: available mirrors IUSE (without the + marker);
        # enabled/disabled mirror the host's effective USE.
        available = tuple(flag[1:] if flag.startswith("+") else flag for flag in iuse.split())
        assert tuple(entry["available_use_flags"]) == available
        assert tuple(entry["enabled_use_flags"]) == tuple(
            flag for flag in available if flag in effective_use
        )
        assert tuple(entry["disabled_use_flags"]) == tuple(
            flag for flag in available if flag not in effective_use
        )

        # Installed and masked agree with the host's own databases —
        # masking included, which reflects the server's own configuration.
        assert entry["installed"] == bool(vardb.cpv_exists(cpv))
        assert entry["masked"] == bool(getmaskingstatus(cpv, settings=settings, portdb=portdb))


# --- task 2.3: not-found is its own outcome ------------------------------------


def test_unknown_package_is_reported_not_found(start_server: Callable[..., LiveServer]) -> None:
    """Not-found, never an empty result that reads as "no versions"."""
    server = start_server()

    payload = call_tool(server, {"package": "cat/no-such-package-xyzzy"})

    assert payload["status"] == "package_not_found"
    assert payload["package"] == "cat/no-such-package-xyzzy"
    assert payload["versions"] == []


def test_unknown_version_is_reported_not_found(
    start_server: Callable[..., LiveServer],
    package_list: tuple[str, ...],
    tree: tuple[Any, Any, Any],
) -> None:
    """A named version the tree does not carry is reported, not substituted."""
    server = start_server()
    _, portdb, _ = tree
    atom = _atom_with_most_versions(package_list, portdb)

    payload = call_tool(server, {"package": atom, "version": "99999999"})

    assert payload["status"] == "version_not_found"
    assert payload["package"] == atom
    assert payload["version"] == "99999999"
    assert payload["versions"] == []


# --- task 2.5: read only --------------------------------------------------------


def test_inspection_changes_nothing_and_holds_no_lock(
    start_server: Callable[..., LiveServer],
    package_list: tuple[str, ...],
) -> None:
    """Spec: no package state changes and no lock is held after the call.

    The whole installed database is snapshotted before and after calls
    for every curated package, and the vdb write-path lock target — the
    config memory file — takes an exclusive non-blocking acquisition
    afterwards. On a host where an unrelated merge runs concurrently the
    lock check could fail for that reason alone; the integration host is
    the controlled test machine.
    """
    server = start_server()
    from portage import const

    def vdb_snapshot() -> set[str]:
        root = Path("/") / const.VDB_PATH
        return {str(path.relative_to(root)) for path in root.glob("*/*/*") if path.is_dir()}

    before = vdb_snapshot()
    for atom in package_list:
        payload = call_tool(server, {"package": atom})
        assert payload["status"] == "found"
    after = vdb_snapshot()
    assert after == before, "the tool changed the installed database"

    confmem = Path("/") / const.CONFIG_MEMORY_FILE
    with confmem.open("r") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises if held
        fcntl.flock(handle, fcntl.LOCK_UN)


# --- task 3.1: the curated list is real ----------------------------------------


def test_every_curated_package_exists_in_the_tree(
    package_list: tuple[str, ...],
    tree: tuple[Any, Any, Any],
) -> None:
    """The committed list must resolve against the real tree, or the
    curation has drifted."""
    _, portdb, _ = tree
    missing = [atom for atom in package_list if not portdb.cp_list(atom)]
    assert missing == [], f"curated packages absent from the tree: {missing}"
