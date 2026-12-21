"""Fixtures and helpers for the integration suite.

Design decision 9 of the ``mcp-server-base`` change: the security boundary
is exercised end to end against a **real server** over HTTP, not mocked —
the behaviour under test is the SDK's middleware ordering, which a mock
would reproduce only as an assumption.

Every test here launches ``python -m mcp_gentoo`` as a subprocess with a
generated configuration in a temporary directory, on an ephemeral port, and
talks to it over the network. stdout and stderr are captured to files so
the stderr-only rule and the log-content rules can be checked after the
fact.

The journal isolation (add-session-history task 1.3): every subprocess
gets ``MCP_GENTOO_DATA_DIR`` pointed at a per-start directory under
``tmp_path``, so no test run writes under ``/var/lib/mcp-gentoo``. The
factory opens a session by default — the session gate admits every gated
mutation the tests perform — and the teardown closes it best-effort; a
test that must run without a session passes ``session=False``.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2
import pytest
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from package_list import DEFAULT_LIST_PATH, load_package_list

#: The credential every generated configuration carries unless a test says otherwise.
TEST_TOKEN = "integration-test-token"

_START_TIMEOUT_S = 20.0
_STOP_TIMEOUT_S = 10.0


@dataclass
class LiveServer:
    """A running (or failed) mcp-gentoo server process under test."""

    process: subprocess.Popen[bytes]
    host: str
    port: int
    token: str
    config_path: Path
    stdout_path: Path
    stderr_path: Path
    data_dir: Path
    connect_host: str | None = None
    """The address clients dial when it differs from the configured *host*:
    a wildcard or interface bind is reached through a concrete address
    (``127.0.0.1``, ``::1``, or the interface's own address)."""
    session_id: str | None = None
    """The session the factory opened, or ``None`` when started without one."""

    @property
    def dial_host(self) -> str:
        """The address to connect to: *connect_host* when given, else *host*."""
        return self.connect_host if self.connect_host is not None else self.host

    @property
    def base_url(self) -> str:
        host = f"[{self.dial_host}]" if ":" in self.dial_host else self.dial_host
        return f"http://{host}:{self.port}"

    @property
    def mcp_url(self) -> str:
        return f"{self.base_url}/mcp"

    @property
    def health_url(self) -> str:
        return f"{self.base_url}/health"

    @property
    def journal_root(self) -> Path:
        """The session journal directory under this server's data directory."""
        return self.data_dir / "history"

    def stdout_text(self) -> str:
        return self.stdout_path.read_text(encoding="utf-8", errors="replace")

    def stderr_text(self) -> str:
        return self.stderr_path.read_text(encoding="utf-8", errors="replace")

    def stop(self) -> None:
        """Terminate the server and reap it. Safe to call on an already-dead process.

        The factory's session is closed best-effort first: the journal is
        durable state, and a clean close writes the summary rather than
        leaving the session open in the discarded data directory.
        """
        if self.process.poll() is None:
            if self.session_id is not None:
                try:
                    call_tool(self, "close_session", {})
                except Exception:  # the server is going away either way
                    pass
            self.process.terminate()
            try:
                self.process.wait(timeout=_STOP_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=_STOP_TIMEOUT_S)


def free_port() -> int:
    """Return a port nothing is listening on, for the caller to grab next.

    The bind-then-close probe leaves a small race window; a lost race
    surfaces as a startup failure whose stderr is attached to the test
    error, never as a silent wrong answer.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def decode_proc_address(hex_address: str, family: int) -> str:
    """Decode one ``/proc/net/tcp{,6}`` local-address field into a text address."""
    if family is socket.AF_INET:
        return socket.inet_ntop(socket.AF_INET, bytes.fromhex(hex_address)[::-1])
    # IPv6: four 32-bit words, each stored in host byte order.
    raw = bytes.fromhex(hex_address)
    return socket.inet_ntop(
        socket.AF_INET6, b"".join(raw[i : i + 4][::-1] for i in range(0, 16, 4))
    )


def listening_addresses(port: int) -> list[str]:
    """Local addresses of every LISTEN socket bound to *port* (Linux only).

    Reads ``/proc/net/tcp`` and ``/proc/net/tcp6`` directly: no external
    tool, no assumption about which interface the test machine has. An
    empty result means nothing listens on *port*.
    """
    addresses: list[str] = []
    for path, family in (
        (Path("/proc/net/tcp"), socket.AF_INET),
        (Path("/proc/net/tcp6"), socket.AF_INET6),
    ):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines[1:]:
            fields = line.split()
            if len(fields) < 4 or fields[3] != "0A":  # 0A is TCP_LISTEN
                continue
            hex_address, _, hex_port = fields[1].partition(":")
            if int(hex_port, 16) == port:
                addresses.append(decode_proc_address(hex_address, family))
    return addresses


def wait_until_listening(port: int, timeout_s: float = _START_TIMEOUT_S) -> None:
    """Block until something listens on *port*, or raise with the reason it did not."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if listening_addresses(port):
            return
        time.sleep(0.05)
    raise TimeoutError(f"nothing started listening on port {port} within {timeout_s}s")


def wait_until_healthy(server: LiveServer, timeout_s: float = _START_TIMEOUT_S) -> None:
    """Block until the server answers its health route, or fail with its stderr.

    A server that exits early (bad configuration, bind failure) fails here
    with the log attached rather than hanging the test.
    """
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        exit_code = server.process.poll()
        if exit_code is not None:
            raise RuntimeError(
                f"server exited early with code {exit_code}; stderr:\n{server.stderr_text()}"
            )
        try:
            with httpx2.Client(timeout=1.0) as client:
                if client.get(server.health_url).status_code == 200:
                    return
        except httpx2.HTTPError:
            pass  # not up yet
        time.sleep(0.05)
    raise TimeoutError(
        f"server did not become healthy within {timeout_s}s; stderr:\n{server.stderr_text()}"
    )


def raw_http_request(
    port: int,
    *,
    method: str = "POST",
    path: str = "/mcp",
    headers: dict[str, str] | None = None,
    body: bytes = b"{}",
    host_header: str | None = None,
    connect_host: str = "127.0.0.1",
    timeout_s: float = 5.0,
) -> tuple[int, bytes]:
    """Send a raw HTTP/1.1 request over a socket; return ``(status, body)``.

    Used where the request must carry a ``Host`` or ``Origin`` header an
    HTTP client library would never produce: the transport-security tests
    need headers that are foreign to the server by construction.
    ``connect_host`` is the address to dial — the loopback default, or the
    configured bind address when the server does not listen on loopback.
    Reads until the server closes the connection (the request asks it to)
    or the timeout expires.
    """
    host = host_header if host_header is not None else f"127.0.0.1:{port}"
    lines = [f"{method} {path} HTTP/1.1", f"Host: {host}"]
    lines += [f"{name}: {value}" for name, value in (headers or {}).items()]
    lines += [f"Content-Length: {len(body)}", "Connection: close"]
    request = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body

    chunks: list[bytes] = []
    with socket.create_connection((connect_host, port), timeout=timeout_s) as sock:
        sock.sendall(request)
        while True:
            try:
                data = sock.recv(65536)
            except TimeoutError:
                break
            if not data:
                break
            chunks.append(data)
    raw = b"".join(chunks)
    head, _, response_body = raw.partition(b"\r\n\r\n")
    status_line = head.split(b"\r\n", 1)[0].decode("latin-1")
    return int(status_line.split()[1]), response_body


def call_tool(server: LiveServer, tool: str, arguments: dict[str, Any]) -> Any:
    """One authenticated tool call through a real MCP session; the raw result."""

    async def run() -> Any:
        async with httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {server.token}"}, timeout=120
        ) as http:
            async with streamable_http_client(server.mcp_url, http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return await session.call_tool(tool, arguments)

    return asyncio.run(run())


def call_payload(server: LiveServer, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """One tool call whose JSON payload is parsed; a failed call fails the test."""
    result = call_tool(server, tool, arguments)
    assert not result.is_error, result.content
    payload: dict[str, Any] = json.loads(result.content[0].text)
    return payload


def generated_config_text(
    *,
    host: str = "127.0.0.1",
    port: int = 1337,
    token: str = TEST_TOKEN,
    protected_patterns: Sequence[str] = (),
) -> str:
    """A complete valid configuration body with test-sane values.

    The strict loader requires every section and key (ADR 0033), so the
    factory's default body is a complete configuration mirroring the
    shipped example. A failure-mode test still fails for its intended
    reason because it carries a defective value for the key under test —
    never because the body is a partial configuration. ``MCP_GENTOO_DATA_DIR``
    (set per start by the factory) overrides ``[paths].data``, so no run
    writes under ``/var/lib``; the remaining values are the shipped ones,
    which the tests exercise as production exercises them.

    ``protected_patterns`` are TOML literal strings (``'...'``), the
    documented way to write regexes without doubling backslashes.
    """
    patterns = ", ".join(f"'{pattern}'" for pattern in protected_patterns)
    return f"""\
[server]
host = "{host}"
port = {port}
token = "{token}"

[repositories]
location = "/var/db/repos"

[protected_paths]
patterns = [{patterns}]
descendant_report_limit = 20

[read_limits]
range_scan_max_bytes = "64M"
full_read_max_bytes = "8M"
line_max_bytes = 4096
mountinfo_max_bytes = "4M"
diff_max_lines = 2000
head_tail_lines = 20
read_timeout_seconds = 5

[query]
default_limit = 64

[search]
max_stored_matches = 10000
max_stored_errors = 100
max_match_lines_per_file = 50
max_tracked_jobs = 256

[fetch]
max_bytes = "4M"
timeout_seconds = 15
max_redirects = 10
cache_ttl_seconds = 300
cache_max_bytes = "32M"

[extraction]
root = "/tmp/mcp-gentoo"
max_total_bytes = "512M"
max_files = 20000
download_timeout_seconds = 300

[logging]
level = "info"

[paths]
data = "/var/lib/mcp-gentoo"

[news]
language = "en"

[sessions]
liveness_window_seconds = 86400

[timeouts]
host_info_command = 10
toolchain_activation = 60
profile_switch = 60
systemctl = 10
doc_convert = 30
netlink = 5
vcs_probe = 20
catalog = 15
"""


@pytest.fixture
def start_server(tmp_path: Path) -> Iterator[Callable[..., LiveServer]]:
    """Factory fixture: start a server subprocess; every one is stopped afterwards.

    Keyword args:
        token: Credential for the generated configuration.
        host: Bind selection the loader accepts — ``localhost``, a specific
            IP, ``all``, ``0.0.0.0``, ``::``, or an interface name; a value
            the loader refuses fails startup, which is itself a testable
            outcome (pass ``wait_ready=False``).
        connect_host: The address clients dial when the configured *host*
            is not itself dialable (a wildcard or interface bind): the
            test's URLs go through it.
        port: Bind port; a free ephemeral port by default.
        wait_ready: Block until the health route answers (``False`` for
            configurations that must fail startup).
        config_text: Use this configuration body verbatim instead of
            generating one from *token*/*host*/*port*. The strict loader
            requires every section and key (ADR 0033), so a verbatim body
            must be complete — :func:`generated_config_text` builds one
            with overrides rather than starting from a partial body.
        write_config: Set ``False`` to point the server at a file that does
            not exist (the missing-file failure mode).
        session: Open a journal session on the running server (the default)
            so the gated mutation tools run; ``False`` for the tests that
            must exercise the no-session refusal. The data directory is
            always per-start and env-isolated (``MCP_GENTOO_DATA_DIR``), so
            no run writes under ``/var/lib/mcp-gentoo``.
    """
    started: list[LiveServer] = []

    def start(
        *,
        token: str = TEST_TOKEN,
        host: str = "127.0.0.1",
        connect_host: str | None = None,
        port: int | None = None,
        wait_ready: bool = True,
        config_text: str | None = None,
        write_config: bool = True,
        session: bool = True,
    ) -> LiveServer:
        port = port if port is not None else free_port()
        config_path = tmp_path / f"config-{port}-{len(started)}.toml"
        data_dir = tmp_path / f"data-{port}-{len(started)}"
        if write_config:
            body = (
                config_text
                if config_text is not None
                else generated_config_text(host=host, port=port, token=token)
            )
            config_path.write_text(body, encoding="utf-8")
        stdout_path = config_path.with_suffix(".stdout.log")
        stderr_path = config_path.with_suffix(".stderr.log")

        stdout_fh = stdout_path.open("wb")
        stderr_fh = stderr_path.open("wb")
        try:
            process = subprocess.Popen(
                [sys.executable, "-m", "mcp_gentoo", "--config", str(config_path)],
                stdout=stdout_fh,
                stderr=stderr_fh,
                # TZ is pinned to UTC so the server's host-local timestamp
                # rendering is deterministic across the VM's locale
                # (local-time-convention); unit tests cover non-UTC host-local.
                env={**os.environ, "MCP_GENTOO_DATA_DIR": str(data_dir), "TZ": "UTC"},
            )
        finally:
            # The child holds its own descriptors; the test process does not
            # need to keep them open.
            stdout_fh.close()
            stderr_fh.close()

        server = LiveServer(
            process=process,
            host=host,
            port=port,
            token=token,
            config_path=config_path,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            data_dir=data_dir,
            connect_host=connect_host,
        )
        started.append(server)
        if wait_ready:
            wait_until_healthy(server)
            if session:
                payload = call_payload(server, "start_session", {})
                assert payload["status"] == "ok", payload
                server.session_id = str(payload["session"])
        return server

    yield start
    for server in started:
        server.stop()


@pytest.fixture(scope="session")
def package_list() -> tuple[str, ...]:
    """The curated test package list (``tests/packages_for_tests``).

    Integration tests pick their targets from here rather than hardcoding
    atoms, so a miscurated entry is a list-editing conversation, not a
    test-body archaeology dig. Parsing and the subset guard are unit-
    tested in ``tests/unit/test_package_list.py``.
    """
    return load_package_list(DEFAULT_LIST_PATH)
