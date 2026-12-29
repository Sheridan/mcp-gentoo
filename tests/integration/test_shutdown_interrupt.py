"""Integration tests for the shutdown interrupt (interrupt-runs-on-shutdown task 5.1).

The lifecycle runs against the real host inside the QEMU VM: a real run
started through the suite's run pattern, the server SIGTERM'd mid-run, and
the three observable promises of ADR 0039 checked — the service exits
promptly (well under the stop timeout), the run's process group is dead
before the process exits, and the journal record reads ``finished`` true
with the ``interrupted`` result. The restart then reports the interruption
through ``install_status`` until a new run supersedes it.

The run is a real merge of a curated test package — a compiled one, so the
window between the spawn and any conclusion is wide and the signal lands
mid-run with margin. **Network-dependent by design**, like the install
lifecycle tests: a genuine merge can fail transiently on a mirror or a
binhost blip, so ``make qemu_test`` can occasionally go red with no code
cause. A failure here is worth re-running before suspecting the code.

Every test polls its run to a terminal state before returning — the suite's
convention — so the teardown never orphans the run's emerge process.
"""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from conftest import LiveServer, call_payload, wait_until_healthy

from mcp_gentoo import install_state

# The curated test package this file operates on (tests/packages_for_tests):
# a compiled package, so the run is still building when the signal lands.
INTERRUPT_ATOM = "app-editors/mg"

EXIT_TIMEOUT_S = 30.0
"""The cap on the service's exit after the signal: the kill grace plus the
confirmation bounds it at a few seconds — 30 s is already far under
systemd's 90 s stop timeout, and a stop that needs it has a problem."""

DEAD_TIMEOUT_S = 10.0
"""The cap on waiting for the run's process to leave the process table."""

SPAWN_TIMEOUT_S = 60.0
"""The cap on waiting for the run's emerge process to spawn."""

PLAN_TIMEOUT_S = 300.0
"""The cap on the superseding pretend run: resolution of a small set."""

POLL_S = 5.0


def test_operated_atom_is_curated(package_list: tuple[str, ...]) -> None:
    """The atom this file installs is a curated entry — the list is the
    sanctioned source, and curation drift fails loudly here instead of
    silently operating on an unvetted package (docs/test-packages.md)."""
    assert INTERRUPT_ATOM in package_list, package_list


def _wait_for_spawn(pid_path: Path, timeout_s: float = SPAWN_TIMEOUT_S) -> int:
    """Block until the run's emerge process has spawned; return its pid.

    The PID file the runner writes at spawn is the signal: terminating the
    service inside the spawn window would race the test for a known pid.
    """
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if pid_path.exists():
            return int(pid_path.read_text(encoding="utf-8").strip())
        time.sleep(0.1)
    raise AssertionError(f"the run did not spawn within {timeout_s}s")


def _wait_until_dead(pid: int, timeout_s: float = DEAD_TIMEOUT_S) -> None:
    """Block until *pid* leaves the process table (killed, then reaped)."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    pytest.fail(f"the run's process {pid} is still alive {timeout_s}s after the stop")


def _restart(server: LiveServer) -> LiveServer:
    """Start a fresh server on the same configuration and data directory.

    The interruption's discoverability is a cross-restart contract: the
    journal, the pointer file, and the adopted session all live under the
    data directory, so the restart reuses it verbatim. The caller stops the
    returned server; the factory's teardown skips the original (dead) one.
    """
    stem = server.config_path.with_suffix("")
    stdout_path = stem.with_name(stem.name + ".restarted.stdout.log")
    stderr_path = stem.with_name(stem.name + ".restarted.stderr.log")
    stdout_fh = stdout_path.open("wb")
    stderr_fh = stderr_path.open("wb")
    try:
        process = subprocess.Popen(
            [sys.executable, "-m", "mcp_gentoo", "--config", str(server.config_path)],
            stdout=stdout_fh,
            stderr=stderr_fh,
            env={**os.environ, "MCP_GENTOO_DATA_DIR": str(server.data_dir), "TZ": "UTC"},
        )
    finally:
        stdout_fh.close()
        stderr_fh.close()
    restarted = dataclasses.replace(
        server, process=process, stdout_path=stdout_path, stderr_path=stderr_path
    )
    wait_until_healthy(restarted)
    return restarted


def _poll_terminal(server: LiveServer, deadline_s: float) -> dict[str, Any]:
    """Poll ``install_status`` until the run reaches a terminal state."""
    deadline = time.monotonic() + deadline_s
    status = call_payload(server, "install_status", {})
    while status["status"] == "running":
        assert time.monotonic() < deadline, "the run did not reach a terminal state within the cap"
        time.sleep(POLL_S)
        status = call_payload(server, "install_status", {})
    return status


def test_shutdown_interrupts_a_running_run_and_reports_it_after_restart(
    start_server: Any,
) -> None:
    """The whole story of ADR 0039, end to end: a controlled stop during a
    run interrupts it — fast exit, dead process group, finalized journal
    record — and the restarted service reports the interruption until a new
    run supersedes it."""
    server = start_server()
    started = call_payload(
        server, "install_packages", {"targets": [INTERRUPT_ATOM], "noreplace": False}
    )
    assert started["status"] == "started", started

    # The run is in flight: the PID file names its emerge process.
    pid_path = Path(install_state.pid_file_path())
    run_pid = _wait_for_spawn(pid_path)

    # The stop lands mid-run: SIGTERM the service.
    server.process.terminate()
    try:
        server.process.wait(timeout=EXIT_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        server.process.kill()
        server.process.wait(timeout=10.0)
        pytest.fail(
            "the service did not exit promptly after the interrupt — "
            f"stderr:\n{server.stderr_text()}"
        )

    # The run's process group is dead — the kill completed before the exit.
    _wait_until_dead(run_pid)

    # The journal record reads finished true with the interrupted result:
    # the shutdown hook finalized it, first-finalize-wins.
    calls_file = server.journal_root / str(server.session_id) / "tools_called.json"
    entries: dict[str, Any] = json.loads(calls_file.read_text(encoding="utf-8"))
    start_records = [entry for entry in entries.values() if entry["tool"] == "install_packages"]
    assert len(start_records) == 1, start_records
    record = start_records[0]
    assert record["finished"] is True, record
    result = record["result"]
    assert result["status"] == "interrupted", result
    assert result["kind"] == "install", result
    assert result["targets"] == [INTERRUPT_ATOM], result
    assert result["reason"], result
    assert "restart" in result["recovery"], result

    # The restart reports the interruption — the pointer rode the restart.
    restarted = _restart(server)
    try:
        status = call_payload(restarted, "install_status", {})
        assert status["status"] == "interrupted", status
        assert status["kind"] == "install", status
        assert status["targets"] == [INTERRUPT_ATOM], status
        assert status["recovery"], status

        # A new run supersedes the report: the slot claim clears the pointer.
        superseding = call_payload(
            restarted, "install_packages", {"targets": [INTERRUPT_ATOM], "pretend": True}
        )
        assert superseding["status"] == "started", superseding
        after = call_payload(restarted, "install_status", {})
        assert after["status"] == "running", after

        # The file's convention: poll the superseding run to its terminal
        # state before returning, so the teardown never orphans it.
        _poll_terminal(restarted, PLAN_TIMEOUT_S)
    finally:
        restarted.stop()
