"""Unit tests for the interrupted-run shape (:mod:`mcp_gentoo.interrupted_runs`)
and the ``INTERRUPTED`` terminal transitions in the two state trackers
(``interrupt-runs-on-shutdown`` tasks 1.1, 1.2).

The contracts pinned here:

1. The payload builder's shape is stable and carries the reason and the
   recovery line — one builder for the package runs and the sync.
2. A tracked run accepts the interrupted transition, and a later outcome
   report cannot rewrite it (the first terminal transition wins, on both
   the slot and the sync side).
3. The pointer store's write/read/clear lifecycle: a cleared pointer reports
   nothing, the file lives under the data directory and never under the
   journal's ``history`` tree.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from mcp_gentoo import install_state, interrupted_runs, session_journal, sync_state
from mcp_gentoo.install_state import RunKind, RunOutcome
from mcp_gentoo.sync_state import RepoSyncResult, SyncPhase


@pytest.fixture
def slot_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Redirect both PID files at tmp and reset both trackers around each test."""
    monkeypatch.setenv(install_state.PID_FILE_ENV_VAR, str(tmp_path / "install.pid"))
    monkeypatch.setenv(sync_state.PID_FILE_ENV_VAR, str(tmp_path / "sync.pid"))
    install_state.reset()
    _reset_sync()
    yield
    install_state.reset()
    _reset_sync()


@pytest.fixture
def pointer_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Point the data directory (and with it the pointer file) at a fresh tmp."""
    monkeypatch.setenv(session_journal.DATA_DIR_ENV_VAR, str(tmp_path / "data"))
    session_journal.configure(str(tmp_path / "data"))
    yield


def _reset_sync() -> None:
    with sync_state._lock:
        sync_state._status = sync_state._IDLE


# --- task 1.1: the payload builder -----------------------------------------------------


def test_payload_shape_is_stable_and_carries_the_recovery_line() -> None:
    payload = interrupted_runs.interrupted_payload(
        kind="install",
        targets=("app-misc/hello", "app-crypt/gnupg"),
        started_at=1767000000.0,
        interrupted_at=1767000300.0,
        recovery=interrupted_runs.PACKAGE_RECOVERY,
    )
    assert set(payload) == {
        "status",
        "kind",
        "targets",
        "started_at",
        "interrupted_at",
        "reason",
        "recovery",
    }
    assert payload["status"] == "interrupted"
    assert payload["kind"] == "install"
    assert payload["targets"] == ["app-misc/hello", "app-crypt/gnupg"]
    assert payload["reason"] == "the service was stopped; the run's process group was terminated"
    assert payload["recovery"] == "restart the run — already-merged packages are skipped"
    # The times render as host-local ISO-8601 with offset (the convention).
    assert payload["started_at"] is not None and "T" in payload["started_at"]
    assert payload["interrupted_at"] is not None and "T" in payload["interrupted_at"]


def test_sync_payload_carries_the_sync_recovery_line() -> None:
    payload = interrupted_runs.interrupted_payload(
        kind=interrupted_runs.SYNC_KIND,
        targets=("gentoo",),
        started_at=1767000000.0,
        interrupted_at=1767000120.0,
        recovery=interrupted_runs.SYNC_RECOVERY,
    )
    assert payload["kind"] == "sync"
    assert payload["targets"] == ["gentoo"]
    assert payload["recovery"] == "restart the synchronization"


# --- task 1.1: the slot side accepts the interrupted transition -------------------------


def test_tracked_run_accepts_the_interrupted_transition(slot_env: None) -> None:
    assert install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False) is None
    run = install_state.record_interrupted()
    assert run is not None
    assert run.outcome is RunOutcome.INTERRUPTED
    assert run.finished_at is not None
    tracked = install_state.status()
    assert tracked is not None
    assert tracked.outcome is RunOutcome.INTERRUPTED
    assert tracked.running is False


def test_a_later_outcome_cannot_rewrite_the_interruption(slot_env: None) -> None:
    install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False)
    install_state.record_interrupted()
    again = install_state.record_outcome(RunOutcome.COMPLETED, merged=("app-misc/hello",))
    assert again is not None
    assert again.outcome is RunOutcome.INTERRUPTED
    assert again.merged == ()  # the completion's fields never land


def test_interrupt_without_a_tracked_run_is_none(slot_env: None) -> None:
    assert install_state.record_interrupted() is None


def test_interrupt_leaves_a_concluded_run_unchanged(slot_env: None) -> None:
    install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False)
    install_state.record_outcome(RunOutcome.COMPLETED)
    run = install_state.record_interrupted()
    assert run is not None
    assert run.outcome is RunOutcome.COMPLETED


# --- task 1.1: the sync side accepts the interrupted transition -------------------------


def test_running_sync_accepts_the_interrupted_transition(slot_env: None) -> None:
    assert sync_state.try_begin(("gentoo",)) is None
    status = sync_state.record_interrupted()
    assert status is not None
    assert status.phase is SyncPhase.INTERRUPTED
    assert status.finished_at is not None
    assert sync_state.status().phase is SyncPhase.INTERRUPTED
    assert sync_state.is_syncing() is False


def test_a_later_record_finish_cannot_rewrite_the_interruption(slot_env: None) -> None:
    sync_state.try_begin(("gentoo",))
    sync_state.record_spawned(4242)
    sync_state.record_interrupted()
    sync_state.record_finish((RepoSyncResult("gentoo", 0),))
    status = sync_state.status()
    assert status.phase is SyncPhase.INTERRUPTED
    assert status.results == ()  # the runner's late report never lands
    assert not Path(sync_state.pid_file_path()).exists()  # the pid file still clears


def test_sync_interrupt_without_a_running_sync_is_none(slot_env: None) -> None:
    assert sync_state.record_interrupted() is None


# --- task 1.2: the pointer store lifecycle ----------------------------------------------


def test_pointer_write_read_lifecycle(pointer_env: None, slot_env: None) -> None:
    assert interrupted_runs.read_slot() is None
    assert interrupted_runs.read_sync() is None
    entry = interrupted_runs.PointerEntry(
        kind="install",
        targets=("app-misc/hello",),
        session="2026.12.29/10.00.00.000",
        record_id="1767000000000000",
        interrupted_at=time.time(),
    )
    interrupted_runs.save({interrupted_runs.SLOT_KEY: entry})
    read = interrupted_runs.read_slot()
    assert read == entry
    assert interrupted_runs.read_sync() is None


def test_the_two_entries_are_independent(pointer_env: None) -> None:
    slot = interrupted_runs.PointerEntry(
        kind="depclean", targets=(), session=None, record_id=None, interrupted_at=1.0
    )
    sync = interrupted_runs.PointerEntry(
        kind="sync", targets=("gentoo",), session=None, record_id=None, interrupted_at=2.0
    )
    interrupted_runs.save({interrupted_runs.SLOT_KEY: slot})
    interrupted_runs.save({interrupted_runs.SYNC_KEY: sync})
    assert interrupted_runs.read_slot() == slot
    assert interrupted_runs.read_sync() == sync
    # A later interrupt of one kind does not clobber the other's entry.
    interrupted_runs.save(
        {
            interrupted_runs.SLOT_KEY: interrupted_runs.PointerEntry(
                kind="install", targets=("x",), session=None, record_id=None, interrupted_at=3.0
            )
        }
    )
    assert interrupted_runs.read_sync() == sync


def test_a_cleared_pointer_reports_nothing(pointer_env: None) -> None:
    entry = interrupted_runs.PointerEntry(
        kind="install",
        targets=("app-misc/hello",),
        session=None,
        record_id=None,
        interrupted_at=1.0,
    )
    interrupted_runs.save({interrupted_runs.SLOT_KEY: entry})
    interrupted_runs.clear(interrupted_runs.SLOT_KEY)
    assert interrupted_runs.read_slot() is None
    # Clearing an absent entry is not an error.
    interrupted_runs.clear(interrupted_runs.SLOT_KEY)
    assert interrupted_runs.read_slot() is None


def test_the_file_lives_under_the_data_dir_not_the_history_tree(
    pointer_env: None,
) -> None:
    entry = interrupted_runs.PointerEntry(
        kind="sync", targets=("gentoo",), session=None, record_id=None, interrupted_at=1.0
    )
    interrupted_runs.save({interrupted_runs.SYNC_KEY: entry})
    path = interrupted_runs.pointer_path()
    data = session_journal.resolve_data_dir()
    assert path.parent == data
    assert path.name == "interrupted-runs.json"
    assert path.exists()
    # Never inside the journal's history tree.
    assert session_journal.journal_root() not in path.parents
    assert path.stat().st_mode & 0o077 == 0  # root-only, like the journal's files


def test_a_malformed_pointer_reads_as_nothing(pointer_env: None) -> None:
    path = interrupted_runs.pointer_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    assert interrupted_runs.read_slot() is None
    assert interrupted_runs.read_sync() is None


# --- task 1.2: the claim supersedes the pointer -----------------------------------------


def test_claiming_the_slot_clears_the_pointer(slot_env: None, pointer_env: None) -> None:
    interrupted_runs.save(
        {
            interrupted_runs.SLOT_KEY: interrupted_runs.PointerEntry(
                kind="install",
                targets=("app-misc/hello",),
                session=None,
                record_id=None,
                interrupted_at=1.0,
            ),
            interrupted_runs.SYNC_KEY: interrupted_runs.PointerEntry(
                kind="sync",
                targets=("gentoo",),
                session=None,
                record_id=None,
                interrupted_at=1.0,
            ),
        }
    )
    assert install_state.try_begin(RunKind.INSTALL, ("app-crypt/gnupg",), False) is None
    assert interrupted_runs.read_slot() is None
    # The sync entry is independent and survives the slot claim.
    assert interrupted_runs.read_sync() is not None


def test_starting_a_sync_clears_the_pointer(slot_env: None, pointer_env: None) -> None:
    interrupted_runs.save(
        {
            interrupted_runs.SYNC_KEY: interrupted_runs.PointerEntry(
                kind="sync",
                targets=("gentoo",),
                session=None,
                record_id=None,
                interrupted_at=1.0,
            ),
            interrupted_runs.SLOT_KEY: interrupted_runs.PointerEntry(
                kind="install",
                targets=("app-misc/hello",),
                session=None,
                record_id=None,
                interrupted_at=1.0,
            ),
        }
    )
    assert sync_state.try_begin(("guru",)) is None
    assert interrupted_runs.read_sync() is None
    # The slot entry is independent and survives the sync start.
    assert interrupted_runs.read_slot() is not None
