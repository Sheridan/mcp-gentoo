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
already met. Nothing here imports Portage for the sync itself: synchronization
is an ``emerge`` subprocess per ADR 0003. The one post-success crossing is the
unread-news snapshot, taken through the shared
:func:`news_snapshot.unread_snapshot` counter — the never-raise wrapper over
the sanctioned :mod:`mcp_gentoo.portage_news` facade — behind the replaceable
:func:`_count_news` seam, the same pattern as :func:`_spawn`, so the unit suite
runs without Portage, emerge, or a network.
"""

from __future__ import annotations

import logging
import subprocess
import threading

from mcp_gentoo import news_snapshot, sync_state
from mcp_gentoo.sync_state import (
    NewsSnapshot,
    RepoSyncResult,
    SyncStatus,
)

logger = logging.getLogger(__name__)

EMERGE = "emerge"
"""The emerge command the sync runs; resolved on the daemon's PATH."""

_THREAD_NAME = "mcp-gentoo-sync"
"""The background thread's name, for logs and diagnostics."""

_FAILURE_TAIL_CAP = 500
"""The character cap on the failure tail the sync's failed reason carries.

The sync's subprocess pipe is its only diagnostic record (design decision 2
of ``standardize-status-tools``), so a capped tail rides in the ``reason``;
``communicate()`` already buffers the full output, so capping what is *kept*
does not change peak memory. The cap matches :data:`install_runner._TAIL_CAP`.
"""

_TRUNCATION_MARKER = "[… earlier output truncated]"
"""Prepended to the failure tail when the output exceeded :data:`_FAILURE_TAIL_CAP`.

The failed reason must never drop content silently — a tail carried into a
reason respects the truncation conventions for tool output (query-conventions,
``standardize-status-tools``) — so a capped tail announces that earlier output
was cut instead of hiding it.
"""


def _spawn(command: list[str]) -> subprocess.Popen[bytes]:
    """Spawn *command*, capturing its streams; the unit suite replaces this.

    A :class:`subprocess.Popen` so the child's pid is available the moment it is
    created — :func:`sync_state.record_spawned` writes it to the PID file before
    the sync can finish, which is the orphan-detection seam.

    ``start_new_session=True`` makes the child its own process-group leader —
    the install runner's pattern (:func:`mcp_gentoo.install_runner._spawn`) —
    which is what lets the shutdown interrupt kill the sync's whole tree
    (``emerge --sync`` plus its git/rsync fetches) with ``killpg`` and not
    signal the daemon itself, which shares the child's group otherwise
    (``interrupt-runs-on-shutdown``, ADR 0039). The child stays in the
    daemon's cgroup either way, so systemd's ``control-group`` stop semantics
    are unchanged.
    """
    return subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )


def _count_news() -> NewsSnapshot:
    """Build the post-success unread-news snapshot; the unit suite replaces this.

    The seam delegates to :func:`news_snapshot.unread_snapshot` — the shared
    never-raise counter over the sanctioned
    :func:`mcp_gentoo.portage_news.count_news` facade, across every
    configured repository (design decision 4 of ``update-sync-news-status``;
    design decision 12's pattern). A failed count never takes the sync thread
    down: the sync's own outcome is already recorded.
    """
    return news_snapshot.unread_snapshot(context="after sync")


def _derive_results(repositories: tuple[str, ...], returncode: int) -> tuple[RepoSyncResult, ...]:
    """Map an aggregate exit code onto per-repository results — pure.

    Each targeted repository carries the exit code; an unnamed auto-sync yields a
    single result with an empty repository name. ``emerge --sync`` does not report
    which repository failed, so a non-zero code marks every targeted repository —
    conservative, and the exact attribution is deferred.
    """
    targets = repositories if repositories else ("",)
    return tuple(RepoSyncResult(repository=repo, returncode=returncode) for repo in targets)


def _failure_tail(stdout: bytes | None, stderr: bytes | None) -> str | None:
    """Decode the bounded failure *tail* of a failed sync — pure.

    The sync's pipe is its only diagnostic record, so this capped tail is the
    failure's reason (design decision 2 of ``standardize-status-tools``).

    ``emerge --sync`` writes its diagnostics to different streams depending on
    the failure — confirmed on the QEMU harness: the VCS tool's own errors (a
    git or rsync fetch that cannot complete) land on **stderr**, while
    Portage's top-level messages (an unresolvable repository) go to
    **stdout**. The tail therefore prefers stderr and falls back to stdout, so
    the reason carries the diagnostic whichever stream it arrived on.
    ``communicate()`` already buffered the full output, so capping what is
    kept does not change peak memory. When the output exceeded the cap the
    tail is prefixed with :data:`_TRUNCATION_MARKER`, so the drop is announced
    rather than silent. Neither stream carrying output yields ``None`` — the
    reason then falls back to the exit code alone.
    """
    for stream in (stderr, stdout):
        if not stream:
            continue
        text = stream.decode("utf-8", errors="replace").strip()
        if text:
            tail = text[-_FAILURE_TAIL_CAP:]
            return f"{_TRUNCATION_MARKER} {tail}" if len(text) > _FAILURE_TAIL_CAP else tail
    return None


def _run_sync(repositories: tuple[str, ...]) -> None:
    """The background body: spawn ``emerge --sync``, record pid, record outcome.

    Runs on the thread :func:`start_sync` spawns. A spawn failure (emerge missing
    or unrunnable) is recorded as a failed sync rather than raised into the void,
    so ``sync_status`` reports the outcome either way — its ``OSError`` text
    riding as the failure tail. A sync that runs but exits non-zero keeps a
    capped tail of its output — preferring stderr, falling back to stdout, since
    ``emerge --sync`` writes its diagnostics to different streams depending on
    the failure — the pipe being the sync's only diagnostic record (design
    decision 2). After a successful outcome the unread-news snapshot is counted
    and recorded; a failed sync counts nothing — news never rides a failure
    (design decision 1).
    """
    command = [EMERGE, "--sync", *repositories]
    try:
        process = _spawn(command)
    except OSError as exc:
        logger.error("could not start %s: %s", " ".join(command), exc)
        sync_state.record_finish(_derive_results(repositories, 127), failure_tail=str(exc))
        return
    sync_state.record_spawned(process.pid)
    stdout, stderr = process.communicate()  # keep the failure tail; per-repo parsing deferred
    logger.debug(
        "%s for %s exited %s",
        " ".join(command),
        ", ".join(repositories) if repositories else "auto-sync repositories",
        process.returncode,
    )
    results = _derive_results(repositories, process.returncode or 0)
    failed = not all(result.ok for result in results)
    failure_tail = _failure_tail(stdout, stderr) if failed else None
    sync_state.record_finish(results, failure_tail=failure_tail)
    if all(result.ok for result in results):
        sync_state.record_news(_count_news())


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
