"""The async sync runner: starts ``emerge --sync`` in the background.

This is the half of synchronization that touches the system (design decisions 7
and 8 of ``add-repositories``). :func:`start_sync` claims the sync through
:func:`mcp_gentoo.sync_state.try_begin` and, when it wins the claim, runs
``emerge --sync`` on a background thread so the ``sync_repository`` call
returns immediately and ``sync_status`` can be polled — the pull-style
visibility an LLM client needs, and the freedom to do other work mid-sync.

The runner owns the subprocess: it spawns ``emerge`` with :func:`_spawn` (a thin
``subprocess.Popen`` wrapper the unit suite replaces, so no test needs emerge or
a network), records the child's pid through :func:`~mcp_gentoo.sync_state.record_spawned`
— which is what lets a restarted daemon detect an orphaned sync — and records the
outcome through :func:`~mcp_gentoo.sync_state.record_finish`.

Per-repository results are derived from the aggregate exit code: ``emerge --sync``
exits non-zero if any targeted repository failed, but does not report which, so
each targeted repository carries that code. Parsing emerge's output for exact
per-repository attribution is deferred (an open question in the design); the
observable contract — a completed/failed phase and a result per repository — is
already met. Nothing here imports Portage; sync is an ``emerge`` subprocess per
ADR 0003.
"""

from __future__ import annotations

import logging
import subprocess
import threading

from mcp_gentoo import sync_state
from mcp_gentoo.sync_state import RepoSyncResult, SyncStatus

logger = logging.getLogger(__name__)

EMERGE = "emerge"
"""The emerge command the sync runs; resolved on the daemon's PATH."""

_THREAD_NAME = "mcp-gentoo-sync"
"""The background thread's name, for logs and diagnostics."""


def _spawn(command: list[str]) -> subprocess.Popen[bytes]:
    """Spawn *command*, capturing its streams; the unit suite replaces this.

    A :class:`subprocess.Popen` so the child's pid is available the moment it is
    created — :func:`sync_state.record_spawned` writes it to the PID file before
    the sync can finish, which is the orphan-detection seam.
    """
    return subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def _derive_results(repositories: tuple[str, ...], returncode: int) -> tuple[RepoSyncResult, ...]:
    """Map an aggregate exit code onto per-repository results — pure.

    Each targeted repository carries the exit code; an unnamed auto-sync yields a
    single result with an empty repository name. ``emerge --sync`` does not report
    which repository failed, so a non-zero code marks every targeted repository —
    conservative, and the exact attribution is deferred.
    """
    targets = repositories if repositories else ("",)
    return tuple(RepoSyncResult(repository=repo, returncode=returncode) for repo in targets)


def _run_sync(repositories: tuple[str, ...]) -> None:
    """The background body: spawn ``emerge --sync``, record pid, record outcome.

    Runs on the thread :func:`start_sync` spawns. A spawn failure (emerge missing
    or unrunnable) is recorded as a failed sync rather than raised into the void,
    so ``sync_status`` reports the outcome either way.
    """
    command = [EMERGE, "--sync", *repositories]
    try:
        process = _spawn(command)
    except OSError as exc:
        logger.error("could not start %s: %s", " ".join(command), exc)
        sync_state.record_finish(_derive_results(repositories, 127))
        return
    sync_state.record_spawned(process.pid)
    process.communicate()  # drain the streams; per-repo output parsing is deferred
    logger.debug(
        "%s for %s exited %s",
        " ".join(command),
        ", ".join(repositories) if repositories else "auto-sync repositories",
        process.returncode,
    )
    sync_state.record_finish(_derive_results(repositories, process.returncode or 0))


def start_sync(repositories: tuple[str, ...] = ()) -> SyncStatus | None:
    """Start an asynchronous synchronization; return immediately.

    With no repository named, ``emerge --sync`` synchronizes the auto-sync
    repositories; with names, it synchronizes those regardless of their auto-sync
    flag. The sync runs on a background thread and is never aborted.

    Args:
        repositories: The repository names to sync, empty for the auto-sync set.

    Returns:
        ``None`` when the sync started, or the current :class:`SyncStatus` when a
        sync is already in flight — this daemon's or an orphaned subprocess's —
        in which case nothing was started. The caller maps ``None`` to a started
        status and a :class:`SyncStatus` to an already-running one.
    """
    already = sync_state.try_begin(repositories)
    if already is not None:
        logger.debug("sync already in flight; not starting another")
        return already
    thread = threading.Thread(
        target=_run_sync,
        args=(repositories,),
        name=_THREAD_NAME,
        daemon=True,
    )
    thread.start()
    logger.debug("started async sync of %s", ", ".join(repositories) or "auto-sync repositories")
    return None
