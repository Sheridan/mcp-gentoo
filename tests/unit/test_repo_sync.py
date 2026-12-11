"""Unit tests for the async sync runner (:mod:`mcp_gentoo.repo_sync`).

``_spawn`` is replaced with a fake process, so no test needs ``emerge`` or a
network; the PID file is redirected to ``tmp_path`` and the tracker reset between
tests. The background-thread path is driven with events so the assertions are
deterministic rather than timing-dependent. Real ``emerge`` behaviour lives in
``tests/integration``.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from mcp_gentoo import repo_sync, sync_state
from mcp_gentoo.sync_state import RepoSyncResult, SyncPhase


class FakeProcess:
    """Stands in for ``subprocess.Popen``: a pid, a return code, drained streams."""

    def __init__(self, pid: int, returncode: int) -> None:
        self.pid = pid
        self.returncode = returncode
        self.communicate_calls = 0

    def communicate(self) -> tuple[bytes, bytes]:
        self.communicate_calls += 1
        return (b"", b"")


@pytest.fixture
def sync_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    monkeypatch.setenv(sync_state.PID_FILE_ENV_VAR, str(tmp_path / "sync.pid"))
    _reset()
    yield
    _reset()


def _reset() -> None:
    with sync_state._lock:
        sync_state._status = sync_state._IDLE


def _wait_for_not_running(timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if sync_state.status().phase is not SyncPhase.RUNNING:
            return True
        time.sleep(0.005)
    return sync_state.status().phase is not SyncPhase.RUNNING


def test_run_sync_completed_records_per_repo_results(
    sync_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(repo_sync, "_spawn", lambda command: FakeProcess(os.getpid(), 0))
    repo_sync._run_sync(("guru",))
    status = sync_state.status()
    assert status.phase is SyncPhase.COMPLETED
    assert status.results == (RepoSyncResult("guru", 0),)
    assert not Path(sync_state.pid_file_path()).exists()  # cleared on finish


def test_run_sync_failed_exit_marks_failed(sync_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(repo_sync, "_spawn", lambda command: FakeProcess(os.getpid(), 1))
    repo_sync._run_sync(("guru", "bentoo"))
    status = sync_state.status()
    assert status.phase is SyncPhase.FAILED
    assert status.results == (RepoSyncResult("guru", 1), RepoSyncResult("bentoo", 1))


def test_run_sync_auto_sync_uses_one_blank_result(
    sync_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(repo_sync, "_spawn", lambda command: FakeProcess(os.getpid(), 0))
    repo_sync._run_sync(())
    assert sync_state.status().results == (RepoSyncResult("", 0),)


def test_run_sync_spawn_error_is_recorded_not_raised(
    sync_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(command: list[str]) -> FakeProcess:
        raise OSError("emerge not found")

    monkeypatch.setattr(repo_sync, "_spawn", boom)
    repo_sync._run_sync(("guru",))
    status = sync_state.status()
    assert status.phase is SyncPhase.FAILED
    assert status.results == (RepoSyncResult("guru", 127),)


def test_run_sync_builds_emerge_sync_command(
    sync_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[str]] = []

    def fake_spawn(command: list[str]) -> FakeProcess:
        seen.append(command)
        return FakeProcess(os.getpid(), 0)

    monkeypatch.setattr(repo_sync, "_spawn", fake_spawn)
    repo_sync._run_sync(("guru",))
    assert seen == [["emerge", "--sync", "guru"]]


def test_start_sync_returns_none_when_started(
    sync_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    spawned = threading.Event()

    def blocking_spawn(command: list[str]) -> FakeProcess:
        spawned.set()
        release.wait(timeout=2.0)
        return FakeProcess(os.getpid(), 0)

    monkeypatch.setattr(repo_sync, "_spawn", blocking_spawn)
    assert repo_sync.start_sync(("guru",)) is None
    assert spawned.wait(timeout=2.0)
    assert sync_state.status().phase is SyncPhase.RUNNING
    release.set()
    assert _wait_for_not_running()
    assert sync_state.status().phase is SyncPhase.COMPLETED


def test_start_sync_reports_already_running_and_does_not_spawn(
    sync_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    sync_state.try_begin(("guru",))  # claim the sync out-of-band

    def forbidden(command: list[str]) -> FakeProcess:
        raise AssertionError("must not spawn while a sync is running")

    monkeypatch.setattr(repo_sync, "_spawn", forbidden)
    result = repo_sync.start_sync(("bentoo",))
    assert result is not None
    assert result.phase is SyncPhase.RUNNING
    assert result.repositories == ("guru",)  # the first claim stands
