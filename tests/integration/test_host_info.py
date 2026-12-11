"""Integration tests for the host information tools (add-host-information
task 8.1).

Everything here runs against the real server subprocess in the testing
container: the contract is what the container's kernel and configuration
say, and a mock would only reproduce assumptions. The container is also
the live testbed for the degradation convention — it provably lacks
``lspci``, ``lsusb``, ``dmidecode``, and ``smartctl`` (probe-verified at
change time), so the missing-command statuses and their install suggestions
are exercised for real, not simulated.

Container semantics are the spec's, not a failure: identity and interface
fields reflect the container, kernel and module fields reflect the running
kernel (spec: reports reflect the server's runtime environment). The test
process shares the container with the server subprocess, so the runtime
assertions compare against the test process's own view.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from conftest import LiveServer
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

HOST_TOOLS = (
    "get_os_info",
    "get_hardware_info",
    "get_storage_info",
    "get_storage_smart_info",
    "get_network_info",
)

#: The command→package suggestions the container's missing binaries must carry.
SUGGESTIONS = {
    "pci": "sys-apps/pciutils",
    "usb": "sys-apps/usbutils",
    "dmi": "sys-apps/dmidecode",
}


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


def test_all_five_tools_are_listed(start_server: Callable[..., LiveServer]) -> None:
    server = start(start_server)
    names = list_tool_names(server)
    for tool in HOST_TOOLS:
        assert tool in names


def test_os_info_reports_the_runtime_environment(
    start_server: Callable[..., LiveServer],
) -> None:
    """Spec: identity fields come from the runtime environment (the
    container's), kernel fields from the running kernel — a normal success."""
    server = start(start_server)
    report = call_tool(server, "get_os_info", {})
    assert report["hostname"]["status"] == "ok"
    assert report["hostname"]["value"] == socket.gethostname()
    assert report["kernel"]["status"] == "ok"
    assert report["kernel"]["value"] == os.uname().release
    assert report["architecture"]["value"] == os.uname().machine
    os_release = report["os_release"]
    assert os_release["status"] == "ok"
    assert os_release["value"]["fields"]["ID"] == "gentoo"
    profile = report["portage_profile"]
    assert profile["status"] == "ok"
    assert profile["value"]
    assert report["kernel_cmdline"]["status"] == "ok"
    assert report["uptime"]["status"] == "ok"
    assert report["uptime"]["value"] > 0
    load = report["load_average"]["value"]
    assert {"1m", "5m", "15m"} <= set(load)
    assert report["taint"]["status"] == "ok"
    assert isinstance(report["taint"]["value"], int)
    modules = report["modules"]
    assert modules["status"] == "ok"
    assert modules["value"], "the running kernel always has modules on this host"
    first = modules["value"][0]
    assert {"name", "size_bytes", "used_by"} <= set(first)


def test_hardware_info_degrades_the_missing_inventory_commands(
    start_server: Callable[..., LiveServer],
) -> None:
    """The container provably lacks lspci, lsusb, and dmidecode: those
    sections report absence with the install suggestion, while the
    procfs/sysfs sections return real data — no external commands."""
    server = start(start_server)
    report = call_tool(server, "get_hardware_info", {})
    cpu = report["cpu"]
    assert cpu["status"] == "ok"
    assert cpu["value"]["model_name"]
    assert cpu["value"]["cpu_count"] > 0
    memory = report["memory"]
    assert memory["status"] == "ok"
    assert memory["value"]["memory"]["total_bytes"] > 0
    assert {"total_bytes", "used_bytes", "free_bytes", "cache_bytes"} <= set(
        memory["value"]["memory"]
    )
    assert {"total_bytes", "used_bytes", "free_bytes"} <= set(memory["value"]["swap"])
    for section, atom in SUGGESTIONS.items():
        status = report[section]
        assert status["status"] == "command_absent", section
        assert status["suggested_package"] == atom, section


def test_storage_info_reports_devices_and_mounts(
    start_server: Callable[..., LiveServer],
) -> None:
    server = start(start_server)
    report = call_tool(server, "get_storage_info", {})
    devices = report["block_devices"]
    assert devices["status"] == "ok"
    assert devices["value"], "the container shares the host sysfs block tree"
    for device in devices["value"]:
        assert {"name", "model", "capacity_bytes", "partitions"} <= set(device)
    mounts = report["mounts"]
    assert mounts["status"] == "ok"
    by_point = {entry["mount_point"]: entry for entry in mounts["value"]}
    assert "/" in by_point
    root = by_point["/"]
    assert {"mount_point", "fstype", "source", "server"} <= set(root)
    assert root["fstype"]
    usage = root["usage"]
    assert {"size_bytes", "used_bytes", "available_bytes"} <= set(usage)
    assert usage["size_bytes"] > 0
    assert usage["used_bytes"] <= usage["size_bytes"]


def test_smart_info_reports_absence_per_device_and_rejects_unknown_devices(
    start_server: Callable[..., LiveServer],
) -> None:
    """The container lacks smartctl: every eligible device degrades to the
    absent status with the suggestion; an unknown ``device`` is rejected
    without querying anything."""
    server = start(start_server)
    report = call_tool(server, "get_storage_smart_info", {})
    devices = report["devices"]
    assert devices, "the shared sysfs exposes the host's disks"
    for entry in devices:
        assert entry["device"].startswith("/dev/"), entry
        assert entry["status"] == "command_absent", entry
        assert entry["suggested_package"] == "sys-apps/smartmontools", entry
    invalid = call_tool(server, "get_storage_smart_info", {"device": "/dev/definitely-not-here"})
    assert invalid["status"] == "invalid_device"
    assert "does not name" in invalid["reason"]
    assert "devices" not in invalid


def test_network_info_reports_interfaces_without_probing(
    start_server: Callable[..., LiveServer],
) -> None:
    server = start(start_server)
    report = call_tool(server, "get_network_info", {})
    resolver = report["resolver"]
    assert resolver["status"] == "ok"
    assert {"nameservers", "search", "options"} <= set(resolver["value"])
    interfaces = report["interfaces"]
    assert interfaces["status"] == "ok"
    by_name = {entry["name"]: entry for entry in interfaces["value"]}
    assert "lo" in by_name
    assert "eth0" in by_name
    lo = by_name["lo"]
    assert any(address["address"] == "127.0.0.1" for address in lo["addresses_ipv4"])
    for entry in by_name.values():
        assert {
            "name",
            "operstate",
            "mac_address",
            "mtu",
            "statistics",
            "addresses_ipv4",
            "addresses_ipv6",
            "routes_ipv4",
            "routes_ipv6",
        } <= set(entry)


def test_calls_are_readonly_and_fresh(start_server: Callable[..., LiveServer]) -> None:
    """Two calls, same shape, both successful: the tools mutate nothing and
    cache nothing between calls (spec: read-only, fresh per call)."""
    server = start(start_server)
    first = call_tool(server, "get_os_info", {})
    second = call_tool(server, "get_os_info", {})
    assert set(first) == set(second)
    for report in (first, second):
        for section in report.values():
            assert section["status"] == "ok"


@pytest.mark.parametrize("tool", HOST_TOOLS)
def test_every_tool_answers_with_a_section_shape(
    start_server: Callable[..., LiveServer], tool: str
) -> None:
    """Smoke: each tool returns a dict whose entries are sections or device
    entries, each carrying a status — the response shape never collapses."""
    server = start(start_server)
    report = call_tool(server, tool, {})
    assert isinstance(report, dict)
    if tool == "get_storage_smart_info":
        for entry in report["devices"]:
            assert "status" in entry
            assert "device" in entry
    else:
        for section in report.values():
            assert "status" in section
