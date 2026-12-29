"""Unit tests for the shutdown interrupt orchestration
(:mod:`mcp_gentoo.shutdown_interrupt`, ``interrupt-runs-on-shutdown`` task 1.4).

The contracts pinned here, per the ``server-lifecycle`` spec:

1. On interrupt — the tracked run's journal record is finalized with the
   interrupted payload, the pointer entries are written, and the run's
   process group is killed, all before the function returns.
2. An unwritable journal still kills and returns — the audit is best
   effort, the host-state decision is not held hostage to it.
3. No run tracked is a no-op: nothing is killed, nothing is written.
4. The kill runs off the event loop (the thread offload), and one INFO
   record names what was interrupted and killed (ADR 0018 taxonomy).

The kill seam is replaced (no real process is signalled); the journal runs
through the ``journal_session`` fixture so the deferred records are real.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import read_journal_entries

from mcp_gentoo import (
    install_runner,
    install_state,
    interrupted_runs,
    session_journal,
    shutdown_interrupt,
    sync_state,
)
from mcp_gentoo.install_state import RunKind, RunOutcome
from mcp_gentoo.sync_state import SyncPhase


@pytest.fixture
def interrupt_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Redirect both PID files at tmp and reset both trackers around each test."""
    monkeypatch.setenv(install_state.PID_FILE_ENV_VAR, str(tmp_path / "install.pid"))
    monkeypatch.setenv(sync_state.PID_FILE_ENV_VAR, str(tmp_path / "sync.pid"))
    install_state.reset()
    _reset_sync()
    killed: list[int] = []
    monkeypatch.setattr(install_runner, "kill_group", lambda pid: killed.append(pid))
    yield killed
    install_state.reset()
    _reset_sync()


def _reset_sync() -> None:
    with sync_state._lock:
        sync_state._status = sync_state._IDLE


def _start_slot_run(session: str, *, pretend: bool = False, spawn: bool = True) -> str:
    """Claim the slot, journal the deferred start record, record the spawn."""
    assert install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), pretend) is None
    record_id = session_journal.record_call(
        session,
        "install_packages",
        {"targets": ["app-misc/hello"]},
        {"status": "started"},
        finished=False,
    )
    install_state.attach_journal(session, record_id)
    if spawn:
        install_state.record_spawned(4242)
    return record_id


def _start_sync(session: str, *, spawn: bool = True) -> str:
    """Claim the sync, journal the deferred start record, record the spawn."""
    assert sync_state.try_begin(("gentoo",)) is None
    record_id = session_journal.record_call(
        session,
        "sync_repository",
        {"repositories": ["gentoo"]},
        {"status": "started"},
        finished=False,
    )
    sync_state.attach_journal(session, record_id)
    if spawn:
        sync_state.record_spawned(4343)
    return record_id


# --- the full interrupt ------------------------------------------------------------------


@pytest.mark.usefixtures("journal_session")
def test_interrupt_finalizes_pointer_and_kill_before_returning(
    interrupt_env: list[int],
) -> None:
    """Record finalized, pointer written, group killed — all before the return."""
    session = session_journal.current_session()
    assert session is not None
    slot_record = _start_slot_run(session)
    sync_record = _start_sync(session)

    asyncio.run(shutdown_interrupt.interrupt_active_runs())

    # Both trackers moved to the interrupted terminal state.
    run = install_state.status()
    assert run is not None
    assert run.outcome is RunOutcome.INTERRUPTED
    assert sync_state.status().phase is SyncPhase.INTERRUPTED

    # Both journal records finalized with the interrupted payload.
    entries = read_journal_entries()
    slot_result = entries[slot_record]["result"]
    assert entries[slot_record]["finished"] is True
    assert slot_result["status"] == "interrupted"
    assert slot_result["kind"] == "install"
    assert slot_result["targets"] == ["app-misc/hello"]
    assert slot_result["reason"] == interrupted_runs.INTERRUPTED_REASON
    assert slot_result["recovery"] == interrupted_runs.PACKAGE_RECOVERY
    sync_result = entries[sync_record]["result"]
    assert entries[sync_record]["finished"] is True
    assert sync_result["status"] == "interrupted"
    assert sync_result["kind"] == "sync"
    assert sync_result["targets"] == ["gentoo"]
    assert sync_result["recovery"] == interrupted_runs.SYNC_RECOVERY

    # Both pointer entries written, naming the finalized records.
    slot_pointer = interrupted_runs.read_slot()
    assert slot_pointer is not None
    assert slot_pointer.kind == "install"
    assert slot_pointer.targets == ("app-misc/hello",)
    assert slot_pointer.session == session
    assert slot_pointer.record_id == slot_record
    sync_pointer = interrupted_runs.read_sync()
    assert sync_pointer is not None
    assert sync_pointer.kind == "sync"
    assert sync_pointer.targets == ("gentoo",)
    assert sync_pointer.record_id == sync_record

    # Both process groups killed — before the function returned.
    assert interrupt_env == [4242, 4343]


@pytest.mark.usefixtures("journal_session")
def test_the_kill_runs_off_the_event_loop(
    interrupt_env: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The kill's waits are real sleeps: they run on an offloaded thread."""
    session = session_journal.current_session()
    assert session is not None
    _start_slot_run(session)
    threads: list[int] = []

    def record_thread(pid: int) -> None:
        threads.append(threading.get_ident())
        interrupt_env.append(pid)

    monkeypatch.setattr(install_runner, "kill_group", record_thread)
    asyncio.run(shutdown_interrupt.interrupt_active_runs())
    assert threads and threads[0] != threading.main_thread().ident


# --- the degradation paths ---------------------------------------------------------------


@pytest.mark.usefixtures("journal_session")
def test_an_unwritable_journal_still_kills_and_returns(
    interrupt_env: list[int], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The journal write failing logs a warning; the kill proceeds either way."""
    session = session_journal.current_session()
    assert session is not None
    _start_slot_run(session)

    def boom(*args: Any, **kwargs: Any) -> bool:
        raise OSError("read-only filesystem")

    monkeypatch.setattr(session_journal, "finalize_record", boom)
    with caplog.at_level(logging.WARNING, logger="mcp_gentoo.shutdown_interrupt"):
        asyncio.run(shutdown_interrupt.interrupt_active_runs())
    assert interrupt_env == [4242]  # the kill was not held
    assert any("could not finalize" in record.getMessage() for record in caplog.records)
    # The pointer is still written: the report degrades to pointer-only fields.
    assert interrupted_runs.read_slot() is not None


@pytest.mark.usefixtures("journal_session")
def test_no_run_tracked_is_a_no_op(interrupt_env: list[int]) -> None:
    """Nothing tracked: no kill, no pointer, no state change."""
    asyncio.run(shutdown_interrupt.interrupt_active_runs())
    assert interrupt_env == []
    assert interrupted_runs.read_slot() is None
    assert interrupted_runs.read_sync() is None
    assert install_state.status() is None
    assert sync_state.status().phase is SyncPhase.IDLE


@pytest.mark.usefixtures("journal_session")
def test_a_finished_run_is_not_interrupted(interrupt_env: list[int]) -> None:
    """A run that concluded before the signal keeps its outcome."""
    session = session_journal.current_session()
    assert session is not None
    _start_slot_run(session)
    install_state.record_outcome(RunOutcome.COMPLETED)
    asyncio.run(shutdown_interrupt.interrupt_active_runs())
    run = install_state.status()
    assert run is not None
    assert run.outcome is RunOutcome.COMPLETED
    assert interrupt_env == []


# --- the shaped edges ---------------------------------------------------------------------


@pytest.mark.usefixtures("journal_session")
def test_a_pretend_run_is_killed_but_stays_invisible(interrupt_env: list[int]) -> None:
    """A pretend run carries no journal record and no pointer entry."""
    session = session_journal.current_session()
    assert session is not None
    _start_slot_run(session, pretend=True)
    asyncio.run(shutdown_interrupt.interrupt_active_runs())
    run = install_state.status()
    assert run is not None
    assert run.outcome is RunOutcome.INTERRUPTED
    assert interrupt_env == [4242]  # the kill still happens
    assert interrupted_runs.read_slot() is None


@pytest.mark.usefixtures("journal_session")
def test_a_run_in_the_spawn_window_is_recorded_without_a_kill(
    interrupt_env: list[int],
) -> None:
    """No pid recorded yet: the transition lands, there is nothing to kill."""
    session = session_journal.current_session()
    assert session is not None
    _start_slot_run(session, spawn=False)
    asyncio.run(shutdown_interrupt.interrupt_active_runs())
    run = install_state.status()
    assert run is not None
    assert run.outcome is RunOutcome.INTERRUPTED
    assert interrupt_env == []
    assert interrupted_runs.read_slot() is not None  # the report still rides


@pytest.mark.usefixtures("journal_session")
def test_the_pid_files_clear_with_the_confirmed_deaths(
    interrupt_env: list[int], tmp_path: Path
) -> None:
    """The stale pid files go with the kill — the daemon threads may not run again."""
    session = session_journal.current_session()
    assert session is not None
    _start_slot_run(session)
    _start_sync(session)
    install_pid = Path(install_state.pid_file_path())
    sync_pid = Path(sync_state.pid_file_path())
    assert install_pid.exists() and sync_pid.exists()
    asyncio.run(shutdown_interrupt.interrupt_active_runs())
    assert not install_pid.exists()
    assert not sync_pid.exists()


@pytest.mark.usefixtures("journal_session")
def test_one_info_record_names_what_was_interrupted_and_killed(
    interrupt_env: list[int], caplog: pytest.LogCaptureFixture
) -> None:
    """ADR 0018's operational trace: one INFO record, naming runs and pids."""
    session = session_journal.current_session()
    assert session is not None
    _start_slot_run(session)
    _start_sync(session)
    with caplog.at_level(logging.INFO, logger="mcp_gentoo.shutdown_interrupt"):
        asyncio.run(shutdown_interrupt.interrupt_active_runs())
    records = [r for r in caplog.records if r.name == "mcp_gentoo.shutdown_interrupt"]
    assert len(records) == 1
    assert records[0].levelno == logging.INFO
    message = records[0].getMessage()
    assert "app-misc/hello" in message
    assert "pid 4242" in message
    assert "gentoo" in message
    assert "pid 4343" in message
