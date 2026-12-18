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

    def __init__(self, pid: int, returncode: int, stdout: bytes = b"", stderr: bytes = b"") -> None:
        self.pid = pid
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.communicate_calls = 0

    def communicate(self) -> tuple[bytes, bytes]:
        self.communicate_calls += 1
        return (self.stdout, self.stderr)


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


# --- the failure tail (standardize-status-tools 1.1) ------------------------------


def test_run_sync_failure_carries_the_stderr_tail(
    sync_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A non-zero exit with stderr bytes: the capped tail rides the failed status,
    # the pipe being the sync's only diagnostic record (design decision 2).
    stderr = b"!!! emerge --sync failed for repository 'guru': mirror unreachable\n"
    monkeypatch.setattr(
        repo_sync, "_spawn", lambda command: FakeProcess(os.getpid(), 1, stderr=stderr)
    )
    repo_sync._run_sync(("guru",))
    status = sync_state.status()
    assert status.phase is SyncPhase.FAILED
    assert status.failure_tail is not None
    assert "mirror unreachable" in status.failure_tail


def test_run_sync_failure_falls_back_to_the_stdout_tail(
    sync_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # emerge --sync writes some failures — Portage's top-level messages, e.g. an
    # unresolvable repository — to stdout; with stderr empty the tail falls back
    # to stdout so the reason still carries the diagnostic (QEMU harness finding).
    stdout = b" * The specified repo(s) were not found: bogus-repo\n   ...returning\n"
    monkeypatch.setattr(
        repo_sync, "_spawn", lambda command: FakeProcess(os.getpid(), 1, stdout=stdout)
    )
    repo_sync._run_sync(("bogus-repo",))
    status = sync_state.status()
    assert status.phase is SyncPhase.FAILED
    assert status.failure_tail is not None
    assert "were not found" in status.failure_tail


def test_run_sync_failure_prefers_stderr_over_stdout(
    sync_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # When both streams carry output the VCS error on stderr wins — it is the
    # actionable diagnostic; the stdout progress is noise.
    monkeypatch.setattr(
        repo_sync,
        "_spawn",
        lambda command: FakeProcess(
            os.getpid(), 1, stdout=b"* Syncing repository...\n", stderr=b"fatal: fetch failed\n"
        ),
    )
    repo_sync._run_sync(("guru",))
    assert sync_state.status().failure_tail == "fatal: fetch failed"


def test_run_sync_failure_tail_is_capped_and_announced(
    sync_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The retained tail respects the cap — the output portion never grows past
    # it — and announces the drop with the truncation marker, so content is
    # never dropped silently (query-conventions tail policy).
    big_stderr = b"x" * (repo_sync._FAILURE_TAIL_CAP * 4)
    monkeypatch.setattr(
        repo_sync, "_spawn", lambda command: FakeProcess(os.getpid(), 1, stderr=big_stderr)
    )
    repo_sync._run_sync(("guru",))
    tail = sync_state.status().failure_tail
    assert tail is not None
    assert tail.startswith(repo_sync._TRUNCATION_MARKER), tail
    assert tail.endswith("x" * repo_sync._FAILURE_TAIL_CAP), tail


def test_run_sync_failure_tail_under_the_cap_carries_no_marker(
    sync_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Output within the cap is carried whole, with no truncation marker.
    monkeypatch.setattr(
        repo_sync,
        "_spawn",
        lambda command: FakeProcess(os.getpid(), 1, stderr=b"fatal: a short error\n"),
    )
    repo_sync._run_sync(("guru",))
    assert sync_state.status().failure_tail == "fatal: a short error"


def test_run_sync_spawn_failure_carries_the_exception_text(
    sync_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The returncode-127 path has no subprocess output; the OSError text is the
    # failure tail (design: the spawn-failure path uses the exception text).
    def boom(command: list[str]) -> FakeProcess:
        raise OSError("[Errno 2] No such file or directory: 'emerge'")

    monkeypatch.setattr(repo_sync, "_spawn", boom)
    repo_sync._run_sync(("guru",))
    status = sync_state.status()
    assert status.phase is SyncPhase.FAILED
    assert status.results == (RepoSyncResult("guru", 127),)
    assert status.failure_tail == "[Errno 2] No such file or directory: 'emerge'"


def test_run_sync_success_carries_no_failure_tail(
    sync_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A completed sync leaves the failure tail empty — it is a failure field.
    monkeypatch.setattr(repo_sync, "_spawn", lambda command: FakeProcess(os.getpid(), 0))
    repo_sync._run_sync(("guru",))
    assert sync_state.status().phase is SyncPhase.COMPLETED
    assert sync_state.status().failure_tail is None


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
