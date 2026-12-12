"""Unit tests for the async sync runner (:mod:`mcp_gentoo.repo_sync`).

``_spawn`` is replaced with a fake process, so no test needs ``emerge`` or a
network; ``_count_news`` is replaced with a stub so no test reads the host's
news through Portage — the wrapper's own mapping is covered against a
replaced ``portage_news.count_news``. The PID file is redirected to
``tmp_path`` and the tracker reset between tests. The background-thread path
is driven with events so the assertions are deterministic rather than
timing-dependent. Real ``emerge`` behaviour lives in ``tests/integration``.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from mcp_gentoo import portage_news, repo_sync, sync_state
from mcp_gentoo.portage_news import NewsCountEntry, NewsCountsResult, NewsCountStatus
from mcp_gentoo.sync_state import (
    NewsSnapshot,
    NewsSnapshotRow,
    NewsSnapshotStatus,
    RepoSyncResult,
    SyncPhase,
)

_NO_NEWS = NewsSnapshot(status=NewsSnapshotStatus.NO_UNREAD_NEWS)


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
    # The real counter reads the host tree through Portage; unit tests never
    # touch it. Tests that care about the snapshot replace this stub on top.
    monkeypatch.setattr(repo_sync, "_count_news", lambda: _NO_NEWS)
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


# --- the post-success news snapshot (wiring) -------------------------------------


def test_run_sync_success_records_the_news_snapshot(
    sync_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(repo_sync, "_spawn", lambda command: FakeProcess(os.getpid(), 0))
    snapshot = NewsSnapshot(
        status=NewsSnapshotStatus.UNREAD_NEWS,
        unread_total=2,
        rows=(NewsSnapshotRow(repository="gentoo", unread=2),),
    )
    monkeypatch.setattr(repo_sync, "_count_news", lambda: snapshot)
    repo_sync._run_sync(("guru",))
    status = sync_state.status()
    assert status.phase is SyncPhase.COMPLETED
    assert status.news is snapshot


def test_run_sync_quiet_success_records_no_unread_news(
    sync_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The fixture stub reports the quiet success; the snapshot still rides along.
    monkeypatch.setattr(repo_sync, "_spawn", lambda command: FakeProcess(os.getpid(), 0))
    repo_sync._run_sync(("guru",))
    status = sync_state.status()
    assert status.phase is SyncPhase.COMPLETED
    assert status.news is not None
    assert status.news.status is NewsSnapshotStatus.NO_UNREAD_NEWS


def test_run_sync_failure_records_no_news_snapshot(
    sync_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(repo_sync, "_spawn", lambda command: FakeProcess(os.getpid(), 1))
    repo_sync._run_sync(("guru",))
    assert sync_state.status().phase is SyncPhase.FAILED
    assert sync_state.status().news is None


def test_run_sync_spawn_error_records_no_news_snapshot(
    sync_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(command: list[str]) -> FakeProcess:
        raise OSError("emerge not found")

    monkeypatch.setattr(repo_sync, "_spawn", boom)
    repo_sync._run_sync(("guru",))
    assert sync_state.status().phase is SyncPhase.FAILED
    assert sync_state.status().news is None


# --- the _count_news wrapper mapping (facade replaced; no Portage) ---------------


def test_count_news_maps_unread_counts_and_omits_quiet_repos(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_count(repository: str | None) -> NewsCountsResult:
        assert repository is None  # the whole host, not one repository
        return NewsCountsResult(
            status=NewsCountStatus.OK,
            counts=(
                NewsCountEntry(repository="gentoo", unread=3, read=1),
                NewsCountEntry(repository="guru", unread=0, read=5),
            ),
            total_unread=3,
            total_read=6,
        )

    monkeypatch.setattr(portage_news, "count_news", fake_count)
    snapshot = repo_sync._count_news()
    assert snapshot.status is NewsSnapshotStatus.UNREAD_NEWS
    assert snapshot.unread_total == 3
    assert snapshot.rows == (NewsSnapshotRow(repository="gentoo", unread=3),)


def test_count_news_maps_zero_unread_to_no_unread_news(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        portage_news,
        "count_news",
        lambda repository: NewsCountsResult(
            status=NewsCountStatus.OK,
            counts=(NewsCountEntry(repository="gentoo", unread=0, read=4),),
            total_unread=0,
            total_read=4,
        ),
    )
    snapshot = repo_sync._count_news()
    assert snapshot.status is NewsSnapshotStatus.NO_UNREAD_NEWS
    assert snapshot.unread_total == 0
    assert snapshot.rows == ()


def test_count_news_maps_a_facade_failure_to_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        portage_news,
        "count_news",
        lambda repository: NewsCountsResult(
            status=NewsCountStatus.REPOSITORY_NOT_FOUND, reason="no such repository"
        ),
    )
    snapshot = repo_sync._count_news()
    assert snapshot.status is NewsSnapshotStatus.UNAVAILABLE
    assert snapshot.reason == "no such repository"


def test_count_news_maps_an_exception_to_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(repository: str | None) -> NewsCountsResult:
        raise RuntimeError("portage exploded")

    monkeypatch.setattr(portage_news, "count_news", boom)
    snapshot = repo_sync._count_news()
    assert snapshot.status is NewsSnapshotStatus.UNAVAILABLE
    assert snapshot.reason is not None
    assert "portage exploded" in snapshot.reason
