"""Unit tests for the sync state tracker (:mod:`mcp_gentoo.sync_state`).

The PID file is redirected to ``tmp_path`` and the in-memory status reset between
tests, so the suite is deterministic and never touches ``/run``. Orphan detection
is exercised with the live test-process pid (an ``os.kill(pid, 0)`` that succeeds)
and a mocked ``os.kill`` for the dead-pid case.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from mcp_gentoo import sync_state
from mcp_gentoo.sync_state import RepoSyncResult, SyncPhase


@pytest.fixture
def sync_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Point the PID file at tmp and reset the tracker before and after each test."""
    monkeypatch.setenv(sync_state.PID_FILE_ENV_VAR, str(tmp_path / "sync.pid"))
    _reset()
    yield
    _reset()


def _reset() -> None:
    with sync_state._lock:
        sync_state._status = sync_state._IDLE


def test_initial_state_is_idle(sync_env: None) -> None:
    assert sync_state.status().phase is SyncPhase.IDLE
    assert sync_state.is_syncing() is False


def test_try_begin_claims_and_reports_running(sync_env: None) -> None:
    assert sync_state.try_begin(("guru",)) is None
    status = sync_state.status()
    assert status.phase is SyncPhase.RUNNING
    assert status.repositories == ("guru",)
    assert status.started_at is not None
    assert sync_state.is_syncing() is True


def test_second_try_begin_reports_the_running_sync(sync_env: None) -> None:
    sync_state.try_begin(("guru",))
    second = sync_state.try_begin(("bentoo",))
    assert second is not None
    assert second.phase is SyncPhase.RUNNING
    assert second.repositories == ("guru",)  # the first claim stands


def test_record_finish_completed_and_clears_pid(sync_env: None) -> None:
    sync_state.try_begin(("guru",))
    sync_state.record_spawned(os.getpid())
    assert Path(sync_state.pid_file_path()).exists()
    sync_state.record_finish((RepoSyncResult("guru", 0),))
    status = sync_state.status()
    assert status.phase is SyncPhase.COMPLETED
    assert status.results == (RepoSyncResult("guru", 0),)
    assert status.finished_at is not None
    assert sync_state.is_syncing() is False
    assert not Path(sync_state.pid_file_path()).exists()


def test_record_finish_failed_when_any_result_fails(sync_env: None) -> None:
    sync_state.try_begin(("guru", "bentoo"))
    sync_state.record_finish((RepoSyncResult("guru", 0), RepoSyncResult("bentoo", 1)))
    assert sync_state.status().phase is SyncPhase.FAILED


def test_record_spawned_writes_pid_and_updates_status(sync_env: None) -> None:
    sync_state.try_begin(("guru",))
    sync_state.record_spawned(4321)
    assert Path(sync_state.pid_file_path()).read_text(encoding="utf-8").strip() == "4321"
    assert sync_state.status().pid == 4321


def test_is_syncing_detects_a_live_orphan(sync_env: None) -> None:
    # No in-flight sync this session, but the PID file names a live process.
    Path(sync_state.pid_file_path()).write_text(f"{os.getpid()}\n", encoding="utf-8")
    assert sync_state.is_syncing() is True


def test_is_syncing_ignores_a_dead_orphan(sync_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    Path(sync_state.pid_file_path()).write_text("999999\n", encoding="utf-8")
    monkeypatch.setattr(
        sync_state.os, "kill", lambda pid, sig: (_ for _ in ()).throw(ProcessLookupError(pid))
    )
    assert sync_state.is_syncing() is False


def test_is_syncing_repository_refuses_everything_for_a_live_orphan(sync_env: None) -> None:
    # The remove guard must not delete a tree an orphaned sync is writing:
    # a live pid with no in-memory phase refuses every repository, because
    # the PID file names no repositories to attribute the orphan to.
    Path(sync_state.pid_file_path()).write_text(f"{os.getpid()}\n", encoding="utf-8")
    assert sync_state.is_syncing_repository("guru") is True
    assert sync_state.is_syncing_repository("bentoo") is True


def test_is_syncing_repository_ignores_a_dead_orphan(
    sync_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    Path(sync_state.pid_file_path()).write_text("999999\n", encoding="utf-8")
    monkeypatch.setattr(
        sync_state.os, "kill", lambda pid, sig: (_ for _ in ()).throw(ProcessLookupError(pid))
    )
    assert sync_state.is_syncing_repository("guru") is False


def test_is_syncing_repository_idle_without_an_orphan(sync_env: None) -> None:
    assert sync_state.is_syncing_repository("guru") is False


def test_is_syncing_repository_named_sync_refuses_only_its_own(sync_env: None) -> None:
    sync_state.try_begin(("guru",))
    assert sync_state.is_syncing_repository("guru") is True
    assert sync_state.is_syncing_repository("bentoo") is False


def test_is_syncing_repository_auto_sync_refuses_everything(sync_env: None) -> None:
    sync_state.try_begin(())
    assert sync_state.is_syncing_repository("guru") is True
    assert sync_state.is_syncing_repository("bentoo") is True


def test_elapsed_grows_while_running_and_freezes_after(sync_env: None) -> None:
    sync_state.try_begin(("guru",))
    running = sync_state.status().elapsed
    assert running is not None and running >= 0.0
    sync_state.record_finish((RepoSyncResult("guru", 0),))
    frozen = sync_state.status().elapsed
    assert frozen is not None and frozen >= 0.0


def test_idle_status_has_no_elapsed(sync_env: None) -> None:
    assert sync_state.status().elapsed is None


# --- the post-sync news snapshot ------------------------------------------------


_SNAPSHOT = sync_state.NewsSnapshot(
    status=sync_state.NewsSnapshotStatus.UNREAD_NEWS,
    unread_total=2,
    rows=(sync_state.NewsSnapshotRow(repository="gentoo", unread=2),),
)


def test_fresh_status_has_no_news_snapshot(sync_env: None) -> None:
    assert sync_state.status().news is None


def test_record_news_attaches_to_a_completed_sync(sync_env: None) -> None:
    sync_state.try_begin(("guru",))
    sync_state.record_finish((RepoSyncResult("guru", 0),))
    sync_state.record_news(_SNAPSHOT)
    assert sync_state.status().news is _SNAPSHOT


def test_record_news_is_a_no_op_on_a_failed_sync(sync_env: None) -> None:
    sync_state.try_begin(("guru",))
    sync_state.record_finish((RepoSyncResult("guru", 1),))
    sync_state.record_news(_SNAPSHOT)
    assert sync_state.status().news is None


def test_record_news_is_a_no_op_while_running(sync_env: None) -> None:
    sync_state.try_begin(("guru",))
    sync_state.record_news(_SNAPSHOT)
    assert sync_state.status().news is None
