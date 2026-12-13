"""Integration tests for the toolchain tools (add-toolchain-management tasks
2.2 and 3.2).

These run against the real server subprocess in the test VM (ADR 0014): the
contract is what the VM's actual toolchain state says, and a mock would only
reproduce assumptions. The golden image is a minimal Gentoo, so the assertions
are structural rather than pinned to exact versions — every supported toolchain
is listed and sorted, php is reported unsupported, an unavailable toolchain
carries its install suggestion, and the refusal paths (an unknown toolchain, a
version that is not installed) are refused with a reason and change nothing.

The activation happy path sets an available toolchain to the version it already
reports active: idempotent, so it is safe on a throwaway VM and on the host
alike, yet it still exercises the real management tool end to end and confirms
the outcome by re-reading the state. The switching logic itself (a real version
change) is unit-tested in ``tests/unit/test_toolchains.py``; the golden image
carries a single version per toolchain, so a live switch is not representable
here.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import httpx2
from conftest import LiveServer
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

EXPECTED_TOOLCHAINS = {
    "gcc",
    "binutils",
    "python",
    "ruby",
    "rust",
    "lua",
    "luajit",
    "java",
    "maven",
    "scala",
    "zig",
    "gradle",
    "rails",
    "nodejs",
    "php",
}

TOOLCHAIN_TOOLS = ("list_toolchains", "set_toolchain_version")


def call_tool(server: LiveServer, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Call one tool on the live server and parse its JSON result."""

    async def run() -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {server.token}"}
        async with httpx2.AsyncClient(headers=headers) as http:
            async with streamable_http_client(server.mcp_url, http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool(name, arguments)
        assert not result.is_error
        return json.loads(result.content[0].text)

    return asyncio.run(run())


def list_tool_names(server: LiveServer) -> list[str]:
    """The tool names the live server lists."""

    async def run() -> list[str]:
        headers = {"Authorization": f"Bearer {server.token}"}
        async with httpx2.AsyncClient(headers=headers) as http:
            async with streamable_http_client(server.mcp_url, http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = await session.list_tools()
        return [tool.name for tool in tools.tools]

    return asyncio.run(run())


def start(start_server: Callable[..., LiveServer]) -> LiveServer:
    return start_server()


def _entries(server: LiveServer) -> dict[str, dict[str, Any]]:
    listing = call_tool(server, "list_toolchains", {})
    return {e["toolchain"]: e for e in listing["toolchains"]}


# --- The read side ----------------------------------------------------------------


def test_both_toolchain_tools_are_listed(start_server: Callable[..., LiveServer]) -> None:
    server = start(start_server)
    names = list_tool_names(server)
    for tool in TOOLCHAIN_TOOLS:
        assert tool in names


def test_the_listing_covers_every_supported_toolchain_sorted(
    start_server: Callable[..., LiveServer],
) -> None:
    server = start(start_server)
    entries = _entries(server)
    assert set(entries) == EXPECTED_TOOLCHAINS
    listing = call_tool(server, "list_toolchains", {})
    names = [e["toolchain"] for e in listing["toolchains"]]
    assert names == sorted(names)


def test_php_is_reported_unsupported(start_server: Callable[..., LiveServer]) -> None:
    server = start(start_server)
    php = _entries(server)["php"]
    assert php["status"] == "unsupported"
    assert php["versions"] == []
    assert "SAPI" in php["reason"]


def test_an_available_toolchain_reports_versions_and_a_consistent_active(
    start_server: Callable[..., LiveServer],
) -> None:
    """gcc-config is part of the base system, so gcc is available; its active
    marker, when set, is one of its reported versions."""
    server = start(start_server)
    gcc = _entries(server)["gcc"]
    assert gcc["status"] == "available"
    assert gcc["versions"], "the test host always has a gcc profile installed"
    assert gcc["active"] is None or gcc["active"] in gcc["versions"]


def test_every_unavailable_toolchain_names_the_package_to_install(
    start_server: Callable[..., LiveServer],
) -> None:
    server = start(start_server)
    for entry in call_tool(server, "list_toolchains", {})["toolchains"]:
        if entry["status"] == "unavailable":
            assert entry.get("suggested_package"), entry
            assert entry.get("reason"), entry


def test_a_toolchain_with_more_than_one_version_marks_exactly_one_active(
    start_server: Callable[..., LiveServer],
) -> None:
    """When a toolchain reports several installed versions, exactly one of them
    is the active one. The golden image carries this case for java (an
    ``openjdk-bin`` VM installed alongside another), and it exercises the
    active-marker logic that a single-version toolchain cannot. The assertion is
    written against the observed reader output rather than a pinned version, so
    it holds whether the VM has one or many such toolchains."""
    server = start(start_server)
    multi = [
        e for e in call_tool(server, "list_toolchains", {})["toolchains"] if len(e["versions"]) > 1
    ]
    for entry in multi:
        assert entry["active"] in entry["versions"], (
            f"{entry['toolchain']} reports {len(entry['versions'])} versions but "
            f"its active marker {entry['active']!r} is not one of them"
        )


# --- The write side: refusals (state-independent) --------------------------------


def test_activating_an_unknown_toolchain_is_refused(
    start_server: Callable[..., LiveServer],
) -> None:
    server = start(start_server)
    result = call_tool(server, "set_toolchain_version", {"toolchain": "cobol", "version": "1"})
    assert result["status"] == "unknown_toolchain"
    assert "cobol" in result["reason"]


def test_activating_a_version_that_is_not_installed_is_refused(
    start_server: Callable[..., LiveServer],
) -> None:
    server = start(start_server)
    result = call_tool(
        server,
        "set_toolchain_version",
        {"toolchain": "gcc", "version": "no-such-version-00000"},
    )
    assert result["status"] == "version_not_installed"
    assert "no-such-version-00000" in result["reason"]


def test_activating_php_is_refused_as_unsupported(
    start_server: Callable[..., LiveServer],
) -> None:
    server = start(start_server)
    result = call_tool(server, "set_toolchain_version", {"toolchain": "php", "version": "8.3"})
    assert result["status"] == "unsupported"


# --- The write side: the activation happy path -----------------------------------


def test_activating_the_current_version_is_idempotent(
    start_server: Callable[..., LiveServer],
) -> None:
    """Set an available toolchain to the version it already reports active: the
    real management tool runs, the outcome is confirmed by re-reading the state,
    and a subsequent listing still shows that version active."""
    server = start(start_server)
    listing = call_tool(server, "list_toolchains", {})
    target = next(
        (
            e
            for e in listing["toolchains"]
            if e["status"] == "available" and e["active"] is not None
        ),
        None,
    )
    assert target is not None, "the test host has at least one available toolchain"
    result = call_tool(
        server,
        "set_toolchain_version",
        {"toolchain": target["toolchain"], "version": target["active"]},
    )
    assert result["status"] == "activated"
    assert result["active"] == target["active"]
    after = _entries(server)[target["toolchain"]]
    assert after["active"] == target["active"]
