"""Integration tests for the Portage environment tool (add-portage-environment
task 3.1).

Everything here runs against the real server subprocess and the real
Portage configuration: the tool's contract is what the host's config files
say, and a mock would only reproduce assumptions. The test process reads
the settings layers itself — through Portage directly, since the
integration suite is where real-Portage coverage lives — so the scope
assertions derive from the host rather than pinning absolute values:
config drift breaks the derivation loudly instead of silently rotting the
assertion.

Settings are read through ``keys()`` membership and ``.get()`` only —
never indexed for a possibly-absent key (trap 17 in
``docs/portage-api-traps.md``).

``portage`` is imported lazily inside the fixtures and tests: a machine
without it must still be able to collect and run the base server suite in
this directory.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from conftest import LiveServer
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

#: The source labels the report may carry — the vocabulary the spec names.
KNOWN_SOURCES = {"make.conf", "make.globals", "profile", "/etc/env.d", "computed by portage"}

#: The five reportable file layers, for the independent oracle below.
FILE_LAYERS = ("env.d", "features", "globals", "defaults", "conf")


@pytest.fixture(scope="session")
def settings() -> Any:
    """The test process's own Portage settings — the independent oracle.

    The server answers from the same configuration in its own process;
    these handles are how the tests check the report against the host
    rather than trusting the tool's word for it.
    """
    from portage import config as portage_config

    return portage_config(config_root="/", env=dict(os.environ))


def _file_layer_names(settings: Any) -> set[str]:
    """The variable names the five reportable file layers mention."""
    configdict = settings.configdict
    return {name for layer in FILE_LAYERS for name in configdict.get(layer, {})}


def call_tool(server: LiveServer, arguments: dict[str, Any]) -> dict[str, Any]:
    """Call ``get_portage_environment`` on the live server; parse the JSON.

    The client timeout is the httpx default on purpose: the call is one
    settings construction — fast, no tree scan (the search suite's 600 s
    is for tree walks, not for config reads).
    """

    async def run() -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {server.token}"}
        async with httpx2.AsyncClient(headers=headers) as http:
            async with streamable_http_client(server.mcp_url, http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool("get_portage_environment", arguments)
        assert not result.is_error
        return json.loads(result.content[0].text)

    return asyncio.run(run())


# --- the report's shape ----------------------------------------------------------------


def test_the_report_is_complete_and_well_formed(start_server: Callable[..., LiveServer]) -> None:
    """One call carries the whole host configuration: non-empty, sorted,
    unique, every value a string, every entry sourced from a known label
    (spec: whole-host report; query-conventions: deterministic sorting)."""
    server = start_server()
    payload = call_tool(server, {})

    variables = payload["variables"]
    assert variables, "the host configuration is never empty"
    names = [entry["name"] for entry in variables]
    assert names == sorted(names)
    assert len(names) == len(set(names))
    for entry in variables:
        assert isinstance(entry["value"], str)
        assert entry["sources"], f"{entry['name']} carries no source"
        assert set(entry["sources"]) <= KNOWN_SOURCES


# --- the scope rule, against the host --------------------------------------------------


def test_the_repositories_blob_stays_out(
    settings: Any, start_server: Callable[..., LiveServer]
) -> None:
    """PORTAGE_REPOSITORIES is in the merged settings — Portage always
    computes it — and never in the report (the denylist)."""
    assert "PORTAGE_REPOSITORIES" in settings.keys()

    server = start_server()
    payload = call_tool(server, {})
    assert "PORTAGE_REPOSITORIES" not in {entry["name"] for entry in payload["variables"]}


def test_portage_configroot_carries_its_derived_source(
    settings: Any, start_server: Callable[..., LiveServer]
) -> None:
    """PORTAGE_CONFIGROOT is reported; when no file layer mentions it —
    the target host's case — its source is exactly the computed one, and
    when a file does mention it, the env-layer echo adds no computed
    source (the echo rule, end to end)."""
    server = start_server()
    payload = call_tool(server, {})
    by_name = {entry["name"]: entry for entry in payload["variables"]}
    assert "PORTAGE_CONFIGROOT" in by_name

    if "PORTAGE_CONFIGROOT" not in _file_layer_names(settings):
        assert by_name["PORTAGE_CONFIGROOT"]["sources"] == ["computed by portage"]
    else:
        assert "computed by portage" not in by_name["PORTAGE_CONFIGROOT"]["sources"]


def test_copied_environment_keys_stay_out(
    settings: Any, start_server: Callable[..., LiveServer]
) -> None:
    """Every key the process environment carries that no file layer
    defines — the noise the rule cuts — is absent from the report. The
    server subprocess inherits this process's environment, so the oracle
    and the report see the same noise."""
    server = start_server()
    payload = call_tool(server, {})
    reported = {entry["name"] for entry in payload["variables"]}

    noise = {key for key in os.environ if key not in _file_layer_names(settings)}
    assert noise, "the test process always carries env keys no file defines"
    assert not noise & reported


# --- freshness -------------------------------------------------------------------------


def test_two_consecutive_calls_agree(start_server: Callable[..., LiveServer]) -> None:
    """No caching between calls, and no instability within one: the same
    configuration reads the same both times (spec: fresh per call)."""
    server = start_server()
    first = call_tool(server, {})
    second = call_tool(server, {})
    assert first == second
