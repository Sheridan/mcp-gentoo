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
"""

from __future__ import annotations

import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx2
import pytest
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

    @property
    def base_url(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host}:{self.port}"

    @property
    def mcp_url(self) -> str:
        return f"{self.base_url}/mcp"

    @property
    def health_url(self) -> str:
        return f"{self.base_url}/health"

    def stdout_text(self) -> str:
        return self.stdout_path.read_text(encoding="utf-8", errors="replace")

    def stderr_text(self) -> str:
        return self.stderr_path.read_text(encoding="utf-8", errors="replace")

    def stop(self) -> None:
        """Terminate the server and reap it. Safe to call on an already-dead process."""
        if self.process.poll() is None:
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
    timeout_s: float = 5.0,
) -> tuple[int, bytes]:
    """Send a raw HTTP/1.1 request over a socket; return ``(status, body)``.

    Used where the request must carry a ``Host`` or ``Origin`` header an
    HTTP client library would never produce: the transport-security tests
    need headers that are foreign to the server by construction. Reads
    until the server closes the connection (the request asks it to) or the
    timeout expires.
    """
    host = host_header if host_header is not None else f"127.0.0.1:{port}"
    lines = [f"{method} {path} HTTP/1.1", f"Host: {host}"]
    lines += [f"{name}: {value}" for name, value in (headers or {}).items()]
    lines += [f"Content-Length: {len(body)}", "Connection: close"]
    request = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body

    chunks: list[bytes] = []
    with socket.create_connection(("127.0.0.1", port), timeout=timeout_s) as sock:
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


@pytest.fixture
def start_server(tmp_path: Path) -> Iterator[Callable[..., LiveServer]]:
    """Factory fixture: start a server subprocess; every one is stopped afterwards.

    Keyword args:
        token: Credential for the generated configuration.
        host: Bind address; must be loopback or startup fails (that failure
            is itself a testable outcome — pass ``wait_ready=False``).
        port: Bind port; a free ephemeral port by default.
        wait_ready: Block until the health route answers (``False`` for
            configurations that must fail startup).
        config_text: Use this configuration body verbatim instead of
            generating one from *token*/*host*/*port*.
        write_config: Set ``False`` to point the server at a file that does
            not exist (the missing-file failure mode).
    """
    started: list[LiveServer] = []

    def start(
        *,
        token: str = TEST_TOKEN,
        host: str = "127.0.0.1",
        port: int | None = None,
        wait_ready: bool = True,
        config_text: str | None = None,
        write_config: bool = True,
    ) -> LiveServer:
        port = port if port is not None else free_port()
        config_path = tmp_path / f"config-{port}-{len(started)}.toml"
        if write_config:
            body = (
                config_text
                if config_text is not None
                else f'[server]\nhost = "{host}"\nport = {port}\ntoken = "{token}"\n'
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
        )
        started.append(server)
        if wait_ready:
            wait_until_healthy(server)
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
