"""Unit tests for the injectable command spawner and the section mapping
of external commands (add-host-information task 1.2).

The spawner is the ADR 0012 seam: a module-level ``_spawn`` the unit suite
replaces, fixed argv, no shell, one timeout. The tests pin the outcome
vocabulary the spec fixes — success, absent binary, non-zero exit, timeout,
unparseable output — and that absence is never confused with failure.
"""

from __future__ import annotations

import subprocess

import pytest

from mcp_gentoo import host_info
from mcp_gentoo.host_info import HostInfoStatus


class FakeProcess:
    """Stands in for ``subprocess.Popen``; records kills and replays canned
    streams."""

    def __init__(
        self,
        stdout: bytes = b"",
        stderr: bytes = b"",
        returncode: int = 0,
        timeout: bool = False,
    ) -> None:
        self._stdout = stdout
        self._stderr = stderr
        self.returncode = returncode
        self._timeout = timeout
        self.killed = False

    def communicate(self, timeout: float | None = None) -> tuple[bytes, bytes]:
        if self._timeout and timeout is not None:
            raise subprocess.TimeoutExpired(cmd=["smartctl"], timeout=timeout)
        return self._stdout, self._stderr

    def kill(self) -> None:
        self.killed = True


def install_spawn(
    monkeypatch: pytest.MonkeyPatch,
    process: FakeProcess | None = None,
    exc: Exception | None = None,
) -> list[list[str]]:
    """Point ``host_info._spawn`` at a fake; returns the command recorder."""
    recorded: list[list[str]] = []

    def fake_spawn(command: list[str]) -> FakeProcess:
        recorded.append(command)
        if exc is not None:
            raise exc
        assert process is not None
        return process

    monkeypatch.setattr(host_info, "_spawn", fake_spawn)
    return recorded


def test_run_command_returns_decoded_streams_and_the_exit_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_spawn(monkeypatch, FakeProcess(stdout=b"out", stderr=b"err", returncode=0))
    outcome = host_info.run_command(["lspci", "-v"])
    assert outcome.status == host_info.OK
    assert outcome.returncode == 0
    assert outcome.stdout == "out"
    assert outcome.stderr == "err"


def test_a_nonzero_exit_is_passed_to_the_caller_uninterpreted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``smartctl`` exit 2 carries a valid JSON verdict on stdout — the
    transport layer must not swallow it into a failure."""
    install_spawn(monkeypatch, FakeProcess(stdout=b"{}", returncode=2))
    outcome = host_info.run_command(["smartctl", "-j", "-H", "/dev/sda"])
    assert outcome.status == host_info.OK
    assert outcome.returncode == 2


def test_a_missing_binary_is_absent_not_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    install_spawn(monkeypatch, exc=FileNotFoundError(2, "No such file or directory"))
    outcome = host_info.run_command(["lspci", "-v"])
    assert outcome.status == HostInfoStatus.COMMAND_ABSENT
    assert "lspci is not installed" in str(outcome.reason)


def test_an_unspawnable_binary_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    install_spawn(monkeypatch, exc=PermissionError(13, "Permission denied"))
    outcome = host_info.run_command(["dmidecode"])
    assert outcome.status == HostInfoStatus.COMMAND_FAILED
    assert "Permission denied" in str(outcome.reason)


def test_a_hung_command_is_killed_and_reported_as_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = FakeProcess(timeout=True)
    install_spawn(monkeypatch, process)
    outcome = host_info.run_command(["smartctl", "-j", "-H", "/dev/sda"])
    assert outcome.status == HostInfoStatus.COMMAND_TIMEOUT
    assert process.killed
    assert "did not finish" in str(outcome.reason)


def test_the_spawn_receives_a_fixed_argv_list(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded = install_spawn(monkeypatch, FakeProcess())
    host_info.run_command(["lspci", "-v"])
    assert recorded == [["lspci", "-v"]]


def test_command_section_shapes_success(monkeypatch: pytest.MonkeyPatch) -> None:
    install_spawn(monkeypatch, FakeProcess(stdout=b"00:00.0 Host bridge: X\n"))
    section = host_info.command_section(["lspci", "-v"], lambda text: [{"line": text.strip()}])
    assert section == {
        "status": "ok",
        "source": "lspci -v",
        "value": [{"line": "00:00.0 Host bridge: X"}],
    }


def test_command_section_reports_a_nonzero_exit_with_stderr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_spawn(monkeypatch, FakeProcess(stderr=b"broken\n", returncode=1))
    section = host_info.command_section(["dmidecode"], lambda text: text)
    assert section["status"] == "command_failed"
    assert "exited with code 1" in str(section["reason"])
    assert section["stderr"] == "broken\n"
    assert section["command"] == "dmidecode"


def test_command_section_reports_unparseable_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_spawn(monkeypatch, FakeProcess(stdout=b"garbage\n"))

    def parse(text: str) -> str:
        raise ValueError("no devices found")

    section = host_info.command_section(["lsusb", "-v"], parse)
    assert section["status"] == "unparseable"
    assert "no devices found" in str(section["reason"])


def test_command_section_absent_carries_the_providing_package(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_spawn(monkeypatch, exc=FileNotFoundError(2, "No such file"))
    section = host_info.command_section(["lspci", "-v"], lambda text: text)
    assert section["status"] == "command_absent"
    assert section["suggested_package"] == "sys-apps/pciutils"
    assert section["command"] == "lspci"


def test_command_section_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    install_spawn(monkeypatch, FakeProcess(timeout=True))
    section = host_info.command_section(["lspci", "-v"], lambda text: text)
    assert section["status"] == "command_timeout"
    assert section["command"] == "lspci"


def test_command_timeout_is_the_configured_adr_0012_budget() -> None:
    # The budget lives in the configuration file now (ADR 0033): the unit
    # fixture bridges the shipped example's value — the ADR 0012 budget —
    # and the resolver reads the bridge global the startup bridge installed.
    assert host_info.resolve_command_timeout() == 10
