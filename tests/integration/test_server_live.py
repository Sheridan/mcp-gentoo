"""Integration tests for the live server (mcp-server-base tasks 1.2, 3.1, 3.2,
3.3, 4.1, 4.2, 4.3, 5.2, 6.5).

Design decision 9 of the change: the rejection paths are the security
boundary, so they are exercised end to end against a running server rather
than mocked — the behaviour under test is the SDK's middleware ordering.

The suite covers, against a real ``python -m mcp_gentoo`` process:

- the unauthenticated gate (401 before any MCP processing);
- transport security (421 foreign ``Host``, 403 foreign ``Origin``) for
  specific-address binds, and the filter-off posture for wildcard and
  interface binds;
- the bind selection — loopback sockets, the wildcard binds (``all``,
  ``0.0.0.0``, ``::``), an interface-name bind, and a non-loopback bind,
  all observed on the listening socket itself;
- startup refusal without a usable configuration;
- the bare health route;
- the stderr-only rule and the no-credential-in-the-log rule.

Note on task 4.3 ("rejected before any tool handler runs, no package
operation attempted"): this change ships no tools, so the observable
contract is that a credential-less request never produces a JSON-RPC
envelope — the auth middleware answers in front of the MCP application,
where every tool handler lives. When tools land (``add-package-info``),
the same pattern extends: a rejected request must never reach a handler.
"""

from __future__ import annotations

import asyncio
import os
import socket
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from conftest import (
    TEST_TOKEN,
    LiveServer,
    listening_addresses,
    raw_http_request,
    wait_until_listening,
)
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from mcp_gentoo.bind_plan import enumerate_interface_addresses

MCP_JSONRPC_BODY = (
    b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":'
    b'{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"it","version":"0"}}}'
)


# --- task 4.3 + spec: the unauthenticated gate ------------------------------


def test_request_without_credential_is_rejected_before_mcp_processing(
    start_server: Callable[..., LiveServer],
) -> None:
    """A credential-less request gets 401 and no JSON-RPC envelope.

    If the verifier were removed from the configuration, this request would
    be processed by the MCP application and answered with a JSON-RPC result
    — the test would fail, which is exactly the required falsifiability.
    (Removing the verifier alone — but not the auth settings — additionally
    breaks server construction, so every test in this file fails.)
    """
    server = start_server()
    response = httpx2.post(
        server.mcp_url, content=MCP_JSONRPC_BODY, headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 401
    assert response.headers.get("www-authenticate", "").startswith("Bearer ")
    # No MCP processing: the body is not a JSON-RPC response.
    assert b'"jsonrpc"' not in response.content
    assert b'"result"' not in response.content


@pytest.mark.parametrize(
    "auth_header",
    [
        pytest.param(f"Bearer {TEST_TOKEN[:-1]}x", id="wrong-token"),
        pytest.param("Basic dW5pdDp0ZXN0", id="wrong-scheme"),
        pytest.param("Bearer", id="no-space-after-scheme"),
    ],
)
def test_unrecognised_credentials_are_rejected(
    start_server: Callable[..., LiveServer], auth_header: str
) -> None:
    # A bare ``Bearer `` (empty token) cannot be sent over HTTP at all — h11
    # strips the trailing whitespace, making it identical to the no-space
    # case; the verifier's empty-token path is unit-tested directly.
    server = start_server()
    response = httpx2.post(
        server.mcp_url,
        content=MCP_JSONRPC_BODY,
        headers={"Content-Type": "application/json", "Authorization": auth_header},
    )
    assert response.status_code == 401
    assert b'"jsonrpc"' not in response.content


def test_authenticated_request_is_processed(start_server: Callable[..., LiveServer]) -> None:
    """The gate opens for the configured credential: a real initialize succeeds."""
    server = start_server()

    async def initialize() -> Any:  # the SDK's InitializeResult
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {server.token}"}) as http:
            async with streamable_http_client(server.mcp_url, http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    return await session.initialize()

    result = asyncio.run(initialize())
    assert result.server_info.name == "mcp-gentoo"


# --- task 3.2: DNS-rebinding protection -------------------------------------


def test_foreign_host_header_is_refused_with_421(start_server: Callable[..., LiveServer]) -> None:
    """A request whose Host names a foreign hostname never reaches MCP processing."""
    server = start_server()
    status, _ = raw_http_request(
        server.port,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {server.token}"},
        body=MCP_JSONRPC_BODY,
        host_header="evil.example.com",
    )
    assert status == 421


def test_foreign_origin_header_is_refused_with_403(start_server: Callable[..., LiveServer]) -> None:
    server = start_server()
    status, _ = raw_http_request(
        server.port,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {server.token}",
            "Origin": "http://evil.example.com",
        },
        body=MCP_JSONRPC_BODY,
    )
    assert status == 403


def test_unauthenticated_request_with_foreign_host_is_rejected_by_auth_first(
    start_server: Callable[..., LiveServer],
) -> None:
    """Auth runs before transport security: a credential-less request with a
    foreign ``Host`` gets 401, not 421. Both reject; the ordering is pinned
    so the spec's 421 scenario (which requires a valid credential) is not
    misread as violated."""
    server = start_server()
    status, _ = raw_http_request(
        server.port,
        headers={"Content-Type": "application/json"},
        body=MCP_JSONRPC_BODY,
        host_header="evil.example.com",
    )
    assert status == 401


def test_local_host_and_origin_are_accepted(start_server: Callable[..., LiveServer]) -> None:
    """Local Host plus matching local Origin: the request proceeds to normal processing."""
    server = start_server()
    origin = f"http://127.0.0.1:{server.port}"

    async def initialize() -> Any:  # the SDK's InitializeResult
        headers = {"Authorization": f"Bearer {server.token}", "Origin": origin}
        async with httpx2.AsyncClient(headers=headers) as http:
            async with streamable_http_client(server.mcp_url, http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    return await session.initialize()

    result = asyncio.run(initialize())
    assert result.server_info.name == "mcp-gentoo"


# --- task 3.1: the bind address ---------------------------------------------


def test_listening_socket_is_loopback_only(start_server: Callable[..., LiveServer]) -> None:
    """The bound socket addresses loopback, never a wildcard (task 3.1)."""
    server = start_server(host="127.0.0.1")
    wait_until_listening(server.port)
    addresses = listening_addresses(server.port)
    assert addresses, "the server should be listening"
    assert "127.0.0.1" in addresses
    assert "0.0.0.0" not in addresses


def test_ipv6_loopback_socket(start_server: Callable[..., LiveServer]) -> None:
    server = start_server(host="::1")
    wait_until_listening(server.port)
    addresses = listening_addresses(server.port)
    assert addresses, "the server should be listening"
    assert "::1" in addresses
    assert "::" not in addresses


def test_ipv4_wildcard_bind_serves(start_server: Callable[..., LiveServer]) -> None:
    """``0.0.0.0``: every IPv4 address, and no IPv6 (the spec's scenario —
    ADR 0038 replaced the old wildcard refusal)."""
    server = start_server(host="0.0.0.0", connect_host="127.0.0.1")
    wait_until_listening(server.port)
    addresses = listening_addresses(server.port)
    assert "0.0.0.0" in addresses
    assert not [address for address in addresses if ":" in address]
    assert httpx2.get(server.health_url).status_code == 200


def test_ipv6_wildcard_bind_listens_on_ipv6_only(start_server: Callable[..., LiveServer]) -> None:
    """``::``: every IPv6 address, and no IPv4 — the ``IPV6_V6ONLY`` pin
    makes the spec's "listens on no IPv4 address" true (design decision 2;
    Linux defaults ``bindv6only`` to 0, so the flag is load-bearing)."""
    server = start_server(host="::", connect_host="::1")
    wait_until_listening(server.port)
    addresses = listening_addresses(server.port)
    assert "::" in addresses
    assert not [address for address in addresses if ":" not in address]
    assert httpx2.get(server.health_url).status_code == 200


def test_all_bind_reaches_loopback_and_the_network_address(
    start_server: Callable[..., LiveServer],
) -> None:
    """``all``: both wildcard families; reachable through ``127.0.0.1``
    and through the machine's non-loopback address (the SLIRP address in
    the VM)."""
    address = discover_non_loopback_ipv4()
    if address is None:
        pytest.skip("the machine has no non-loopback IPv4 address")
    server = start_server(host="all", connect_host="127.0.0.1")
    wait_until_listening(server.port)
    addresses = listening_addresses(server.port)
    assert "0.0.0.0" in addresses
    assert "::" in addresses
    assert httpx2.get(server.health_url).status_code == 200
    network_health = f"http://{address}:{server.port}/health"
    assert httpx2.get(network_health).status_code == 200


def test_wildcard_bind_does_not_filter_host_or_origin(
    start_server: Callable[..., LiveServer],
) -> None:
    """The filter-off posture (design decision 4): a foreign ``Host`` with
    a valid credential processes — no ``421``/``403`` — and a credential-less
    request still gets ``401``: the token gate stands alone."""
    server = start_server(host="0.0.0.0", connect_host="127.0.0.1")
    status, body = raw_http_request(
        server.port,
        headers={
            "Content-Type": "application/json",
            # What every real MCP client sends; the SDK's protocol-level
            # Accept check answers 406 without it — a check that lives
            # behind transport security, in the app handler, and is not
            # part of the Host/Origin posture under test.
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {server.token}",
        },
        body=MCP_JSONRPC_BODY,
        host_header="evil.example.com",
    )
    assert status == 200
    assert b'"jsonrpc"' in body
    status, _ = raw_http_request(
        server.port,
        headers={"Content-Type": "application/json"},
        body=MCP_JSONRPC_BODY,
        host_header="evil.example.com",
    )
    assert status == 401


def discover_test_interface() -> str | None:
    """A non-loopback interface name of the running machine, or ``None``.

    Discovered at runtime through ``/sys/class/net`` — the VM's SLIRP NIC
    name is not stable between ``enp0s2`` and ``eth0``, so no name is ever
    hardcoded (the design's verified constraint).
    """
    for name in sorted(os.listdir("/sys/class/net")):
        if name != "lo":
            return name
    return None


def test_interface_bind_serves_the_interfaces_addresses(
    start_server: Callable[..., LiveServer],
) -> None:
    """An interface name binds the interface's bindable addresses — the
    link-local one never — and the token gate stands alone: a foreign
    ``Host`` with a valid credential processes, no credential gets ``401``."""
    interface = discover_test_interface()
    if interface is None:
        pytest.skip("the machine has no non-loopback interface")
    bindable = enumerate_interface_addresses(interface)
    dial = next((address for address in bindable if ":" not in address), None)
    if dial is None:
        pytest.skip(f"interface {interface} carries no bindable IPv4 address")
    server = start_server(host=interface, connect_host=dial)
    wait_until_listening(server.port)
    addresses = listening_addresses(server.port)
    # The interface's address is bound; no wildcard is; the link-local
    # address the NIC carries alongside it never is.
    assert dial in addresses
    assert "0.0.0.0" not in addresses
    assert "::" not in addresses
    assert not [address for address in addresses if address.startswith("fe80")]
    # The filter-off posture: a foreign Host with the valid credential
    # processes; without one the gate answers 401. The Accept header is
    # what every real MCP client sends (see the wildcard test's note).
    status, body = raw_http_request(
        server.port,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {server.token}",
        },
        body=MCP_JSONRPC_BODY,
        host_header="evil.example.com",
        connect_host=dial,
    )
    assert status == 200
    assert b'"jsonrpc"' in body
    status, _ = raw_http_request(
        server.port,
        headers={"Content-Type": "application/json"},
        body=MCP_JSONRPC_BODY,
        host_header="evil.example.com",
        connect_host=dial,
    )
    assert status == 401


def test_startup_refuses_an_unknown_interface(start_server: Callable[..., LiveServer]) -> None:
    """An interface the machine does not have fails startup naming the key —
    the server listens on no address."""
    server = start_server(host="nosuchif0", wait_ready=False)
    exit_code = server.process.wait(timeout=20)
    assert exit_code == 1
    stderr = server.stderr_text()
    assert "nosuchif0" in stderr
    assert "[server].host" in stderr
    assert not listening_addresses(server.port)


def discover_non_loopback_ipv4() -> str | None:
    """A non-loopback IPv4 address of the running machine, or ``None``.

    The UDP-connect probe asks the kernel which local address it would use
    to reach an off-machine destination: no packet is sent (192.0.2.1 is
    TEST-NET-1) and no external tool runs. A machine with no route off
    loopback — a bare container — reports ``None`` and the bind test skips.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
            address = probe.getsockname()[0]
        except OSError:
            return None
    return None if address.startswith("127.") else address


def test_non_loopback_bind_serves_requests_addressed_to_it(
    start_server: Callable[..., LiveServer],
) -> None:
    """The administrator-chosen bind (ADR 0037): the service listens on the
    configured non-loopback address, serves requests whose ``Host``
    addresses it, and keeps refusing unrelated ones."""
    address = discover_non_loopback_ipv4()
    if address is None:
        pytest.skip("the machine has no non-loopback IPv4 address")
    server = start_server(host=address)
    wait_until_listening(server.port)

    # (a) the listening socket addresses the configured address, not a wildcard.
    addresses = listening_addresses(server.port)
    assert address in addresses
    assert "0.0.0.0" not in addresses

    # (b) a request addressed to the configured address with the valid
    # credential — ``Host: <addr>:<port>``, as any client to that URL sends
    # it — reaches normal processing: a real initialize succeeds instead of
    # being refused with 421/403.
    async def initialize() -> Any:  # the SDK's InitializeResult
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {server.token}"}) as http:
            async with streamable_http_client(server.mcp_url, http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    return await session.initialize()

    result = asyncio.run(initialize())
    assert result.server_info.name == "mcp-gentoo"

    # (c) an unrelated Host is still refused before MCP processing.
    status, _ = raw_http_request(
        server.port,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {server.token}"},
        body=MCP_JSONRPC_BODY,
        host_header="evil.example.com",
        connect_host=address,
    )
    assert status == 421


# --- tasks 1.2, 5.2: startup refuses a missing or empty configuration -------


def test_startup_fails_when_the_configuration_file_is_missing(
    start_server: Callable[..., LiveServer],
) -> None:
    server = start_server(write_config=False, wait_ready=False)
    exit_code = server.process.wait(timeout=20)
    assert exit_code == 1
    assert "not found" in server.stderr_text()
    assert str(server.config_path) in server.stderr_text()


@pytest.mark.parametrize("token", ["", "   "], ids=["empty", "whitespace"])
def test_startup_refuses_an_empty_credential(
    start_server: Callable[..., LiveServer], token: str
) -> None:
    """No default credential is substituted; no socket is opened (tasks 1.2, 5.2)."""
    server = start_server(token=token, wait_ready=False)
    exit_code = server.process.wait(timeout=20)
    assert exit_code == 1
    assert "token is empty" in server.stderr_text()
    # The configured port never opened: the process is gone and nothing listens.
    assert server.process.poll() is not None
    with pytest.raises(OSError):
        socket.create_connection((server.host, server.port), timeout=2).close()
    assert not listening_addresses(server.port)


# --- task 4.2: the bare health route ----------------------------------------


def test_health_answers_without_a_credential(start_server: Callable[..., LiveServer]) -> None:
    server = start_server()
    response = httpx2.get(server.health_url)
    assert response.status_code == 200


def test_health_body_discloses_nothing(start_server: Callable[..., LiveServer]) -> None:
    """Design decision 8: the body stays a bare success marker — no version,
    no paths, no package data. Pinned exactly so any enrichment is a
    conscious decision."""
    server = start_server()
    response = httpx2.get(server.health_url)
    assert response.text == "ok"


# --- tasks 4.1, 3.3: stderr-only output, no deprecation warning -------------


def test_nothing_is_written_to_stdout(start_server: Callable[..., LiveServer]) -> None:
    """Startup and request handling produce no stdout byte (task 4.1).

    Exercises the paths that could leak: startup logging, an unauthenticated
    request (access log + rejection log), and an authenticated initialize.
    """
    server: LiveServer = start_server()
    httpx2.get(server.health_url)
    httpx2.post(
        server.mcp_url, content=MCP_JSONRPC_BODY, headers={"Content-Type": "application/json"}
    )

    async def initialize() -> None:
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {server.token}"}) as http:
            async with streamable_http_client(server.mcp_url, http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()

    asyncio.run(initialize())
    server.stop()

    assert server.stdout_text() == "", f"stdout was not empty:\n{server.stdout_text()}"
    # Sanity: logging itself works — stderr carried the startup and request lines.
    assert server.stderr_text()


def test_startup_emits_no_deprecation_warning(start_server: Callable[..., LiveServer]) -> None:
    """``validate_token_resource`` is set explicitly, so the SDK's
    MCPDeprecationWarning never fires (task 3.3)."""
    server = start_server()
    httpx2.get(server.health_url)
    stderr = server.stderr_text()
    assert "MCPDeprecationWarning" not in stderr
    assert "validate_token_resource" not in stderr


# --- task 6.5: rejections are logged without the credential -----------------


def test_rejections_are_logged_without_the_credential(
    start_server: Callable[..., LiveServer],
) -> None:
    """Both rejection causes produce a log entry; the credential appears nowhere."""
    server = start_server()
    httpx2.post(
        server.mcp_url, content=MCP_JSONRPC_BODY, headers={"Content-Type": "application/json"}
    )
    httpx2.post(
        server.mcp_url,
        content=MCP_JSONRPC_BODY,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {TEST_TOKEN[:-1]}x"},
    )
    server.stop()

    stderr = server.stderr_text()
    assert stderr.count("Rejected unauthenticated request") == 2
    assert "missing bearer credential" in stderr
    assert "bearer credential not recognised" in stderr
    assert server.token not in stderr
