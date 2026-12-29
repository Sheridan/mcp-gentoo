"""The shutdown interrupt: interrupt the tracked active runs at stop (ADR 0039).

The orchestration half of ``interrupt-runs-on-shutdown``. When the shutdown
signal lands while the service tracks an active run — a package run in the
single slot or a repository synchronization in flight — the stop interrupts
it cleanly instead of orphaning it:

1. read the slot and the sync state;
2. move each tracked run to its ``interrupted`` terminal state and finalize
   its journal record with the interrupted payload — best effort: a write
   failure logs a warning and never holds the kill (the host-state decision
   is made, the audit is best effort);
3. write the pointer entries (``interrupted_runs``) so the interruption is
   discoverable after the restart;
4. run the bounded, waitable kill (:func:`mcp_gentoo.install_runner.kill_group`)
   for each recorded pid — off the event loop, awaited to completion, so the
   run's whole process group is dead before the process exits;
5. log one INFO record naming what was interrupted and killed (ADR 0018's
   operational trace).

:func:`interrupt_active_runs` is the callback ``serve()`` wires into
:class:`~mcp_gentoo.shutdown_drain.DrainServer`: it runs at the top of the
shutdown sequence — the journal finalization lands before any later SIGKILL
(the 90 s cap, a double-SIGINT force quit) can eat it, while the kill wait
never blocks the loop, because uvicorn's connection wait (in-flight tool
calls) runs after and needs it.

Pretend runs are killed but carry no journal record and no pointer entry —
they change no host state and re-plan in seconds, so their interruption is
invisible after the restart by design (design decision, risks). A daemon
that dies without running this hook keeps the crash path: PID-file orphan
detection plus the unfinished journal record.
"""

from __future__ import annotations

import asyncio
import logging
import time

from mcp_gentoo import (
    install_runner,
    install_state,
    interrupted_runs,
    session_journal,
    sync_state,
)
from mcp_gentoo.install_state import RunOutcome

logger = logging.getLogger(__name__)


def _finalize(reference: tuple[str, str] | None, payload: dict[str, object], what: str) -> None:
    """Finalize a deferred journal record with *payload*; warn, never raise.

    Best effort by contract: the journal write failing at stop time logs a
    warning and the shutdown proceeds — the run's process group is killed
    either way, and the status report degrades to the pointer-only fields
    (design decision 4). The journal's own ``finished`` flag is the dedup
    guard: a runner that finalized the record moments earlier (the run
    concluded in the race window) makes this a no-op — first finalization
    wins.
    """
    if reference is None:
        return
    session, record_id = reference
    try:
        session_journal.finalize_record(session, record_id, payload)
    except session_journal.SessionNotFound:
        logger.warning("journal session %s is gone; the %s record stays unfinished", session, what)
    except (OSError, TypeError, ValueError) as exc:
        logger.warning("could not finalize the %s journal record: %s", what, exc)


def _describe(targets: tuple[str, ...], pid: int | None) -> str:
    """One interrupted run's name for the INFO record."""
    scope = ", ".join(targets) if targets else "no targets"
    if pid is None:
        return f"{scope} (no pid recorded — the spawn window; nothing to kill)"
    return f"{scope} (pid {pid}, process group killed)"


async def interrupt_active_runs() -> None:
    """Interrupt every tracked active run, then exit — the shutdown's run story.

    No-op when nothing is tracked: the stop follows the idle rule (ADR 0029)
    without interrupt work. Otherwise the sequence above runs to completion
    before this returns, so the caller — ``DrainServer.shutdown()`` — can
    delegate to uvicorn's shutdown knowing the run's process groups are dead.
    """
    run = install_state.status()
    sync = sync_state.status()
    slot_running = run is not None and run.running
    sync_running = sync.phase is sync_state.SyncPhase.RUNNING
    if not slot_running and not sync_running:
        return

    interrupted_at = time.time()
    entries: dict[str, interrupted_runs.PointerEntry] = {}
    stories: list[str] = []
    slot_pid: int | None = None
    slot_interrupted = False
    sync_pid: int | None = None
    sync_interrupted = False

    if slot_running and run is not None:
        interrupted = install_state.record_interrupted()
        # The transition is confirmed by the outcome: a run that concluded
        # in the window between the snapshot and the transition keeps its
        # own terminal story (the first terminal transition wins), and the
        # interrupt claims nothing for it — no pointer, no kill, no entry.
        if interrupted is not None and interrupted.outcome is RunOutcome.INTERRUPTED:
            slot_interrupted = True
            slot_pid = interrupted.pid
            payload = interrupted_runs.interrupted_payload(
                kind=str(interrupted.kind),
                targets=interrupted.targets,
                started_at=interrupted.started_at,
                interrupted_at=interrupted_at,
                recovery=interrupted_runs.PACKAGE_RECOVERY,
            )
            _finalize(interrupted.journal, payload, "interrupted run's")
            if not interrupted.pretend:
                # A pretend run changes no host state and carries no journal
                # record: it is killed but stays invisible after the restart.
                session, record_id = interrupted.journal if interrupted.journal else (None, None)
                entries[interrupted_runs.SLOT_KEY] = interrupted_runs.PointerEntry(
                    kind=str(interrupted.kind),
                    targets=interrupted.targets,
                    session=session,
                    record_id=record_id,
                    interrupted_at=interrupted_at,
                )
            stories.append(_describe(interrupted.targets, interrupted.pid))

    if sync_running:
        interrupted_sync = sync_state.record_interrupted()
        if interrupted_sync is not None:
            sync_interrupted = True
            sync_pid = interrupted_sync.pid
            payload = interrupted_runs.interrupted_payload(
                kind=interrupted_runs.SYNC_KIND,
                targets=interrupted_sync.repositories,
                started_at=interrupted_sync.started_at,
                interrupted_at=interrupted_at,
                recovery=interrupted_runs.SYNC_RECOVERY,
            )
            _finalize(interrupted_sync.journal, payload, "interrupted sync's")
            session, record_id = (
                interrupted_sync.journal if interrupted_sync.journal else (None, None)
            )
            entries[interrupted_runs.SYNC_KEY] = interrupted_runs.PointerEntry(
                kind=interrupted_runs.SYNC_KIND,
                targets=interrupted_sync.repositories,
                session=session,
                record_id=record_id,
                interrupted_at=interrupted_at,
            )
            stories.append(_describe(interrupted_sync.repositories, interrupted_sync.pid))

    if entries:
        interrupted_runs.save(entries)

    # The bounded kill, off the event loop and awaited to completion: the
    # waits are real sleeps, and uvicorn's connection wait needs the loop
    # after this returns. Sequential — each is bounded, and the order keeps
    # the story deterministic. The PID files clear with the confirmed
    # deaths: the runner threads that would clear them are daemon threads
    # the exiting interpreter may never schedule again, and a stale pid
    # risks a false orphan on a later reuse.
    for pid in (slot_pid, sync_pid):
        if pid is not None:
            await asyncio.to_thread(install_runner.kill_group, pid)
    if slot_interrupted:
        install_state.clear_pid_file()
    if sync_interrupted:
        sync_state.clear_pid_file()

    if stories:
        logger.info("shutdown interrupt: interrupted %s", "; ".join(stories))
