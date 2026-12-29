"""Sync state: the in-memory tracker, the PID file, and the guard predicate.

This is the state half of repository synchronization (design decision 7 of
``add-repositories``). ``emerge --sync`` takes no lock of its own, so the daemon
serializes syncs itself, and a sync outlives the call that started it: the
tracker here records whether one is running, which repositories, when it began,
and how it ended, so ``sync_status`` can be polled and the tree-reading tools
can refuse with ``sync_in_progress`` while one runs.

Two layers cover two failure modes:

- an **in-memory** :class:`SyncStatus` behind a lock is the source of truth for
  the running daemon — it serializes concurrent ``sync_repository`` calls and
  feeds ``sync_status``;
- a **PID file** holding the sync subprocess's pid, checked with
  ``os.kill(pid, 0)``, survives a daemon restart: an ``emerge`` orphaned by a
  crash is still a live process, so a restarted daemon detects it rather than
  starting a second sync onto the same tree.

The PID file location comes from :data:`PID_FILE_ENV_VAR` (the integration
suite's isolation seam) or :data:`DEFAULT_PID_FILE`. Nothing here imports
Portage or spawns anything — the runner (:mod:`mcp_gentoo.repo_sync`) owns the
subprocess and drives these transitions.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, replace
from enum import StrEnum

from mcp_gentoo import interrupted_runs

logger = logging.getLogger(__name__)

PID_FILE_ENV_VAR = "MCP_GENTOO_SYNC_PID_FILE"
"""The PID-file override the integration suite sets to isolate the host."""

DEFAULT_PID_FILE = "/run/mcp-gentoo/sync.pid"
"""The PID file in effect when :data:`PID_FILE_ENV_VAR` is unset."""

SYNC_IN_PROGRESS = "sync_in_progress"
"""The status a tree-reading tool returns while a sync runs (query-conventions)."""

SYNC_IN_PROGRESS_REASON = (
    "a repository synchronization is in progress, so the package tree is being "
    "modified; this tool reads the tree and would report an inconsistent view — "
    "try again after the sync completes"
)
"""The LLM-phrased reason carried with the :data:`SYNC_IN_PROGRESS` refusal."""


class SyncPhase(StrEnum):
    """The lifecycle phase of the tracked synchronization.

    ``idle`` is no sync ever started this session; ``running`` is an in-flight
    sync; ``completed`` and ``failed`` are the outcomes of the most recent one,
    with :attr:`SyncStatus.results` explaining which. ``interrupted`` is the
    shutdown's own outcome (``interrupt-runs-on-shutdown``, ADR 0039): a
    controlled stop terminated the sync's process group — terminal like the
    others, and the runner's late :func:`record_finish` never rewrites it.
    """

    IDLE = "idle"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"


@dataclass(frozen=True, slots=True)
class RepoSyncResult:
    """One repository's outcome within a synchronization.

    Attributes:
        repository: The repository name (or ``""`` for an unnamed auto-sync).
        returncode: The sync's exit code for this repository; ``0`` is success.
    """

    repository: str
    returncode: int

    @property
    def ok(self) -> bool:
        """Whether this repository's sync succeeded."""
        return self.returncode == 0


class NewsSnapshotStatus(StrEnum):
    """What the post-sync unread-news snapshot reports.

    ``unread_news`` carries the counts — at least one configured repository
    holds an unread item; ``no_unread_news`` is the quiet success (nothing
    unread anywhere); ``unavailable`` means the count could not be taken and
    the reason explains (tool output hides nothing).
    """

    UNREAD_NEWS = "unread_news"
    NO_UNREAD_NEWS = "no_unread_news"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class NewsSnapshotRow:
    """One repository's unread count inside a :class:`NewsSnapshot`.

    Attributes:
        repository: The repository name.
        unread: Its unread news items at sync completion.
    """

    repository: str
    unread: int


@dataclass(frozen=True, slots=True)
class NewsSnapshot:
    """The unread-news state taken once, at sync completion.

    Plain data the runner builds from the news facade and hands to
    :func:`record_news` — this module stays Portage-free. The snapshot is
    frozen: later polls report what arrived with the sync, not what the
    operator has since read through eselect.

    Attributes:
        status: The outcome of the count.
        unread_total: The sum of the unread counts, ``0`` when nothing is
            unread.
        rows: One :class:`NewsSnapshotRow` per repository with unread items,
            empty otherwise.
        reason: The explanation for an ``unavailable`` snapshot; ``None``
            otherwise.
    """

    status: NewsSnapshotStatus
    unread_total: int = 0
    rows: tuple[NewsSnapshotRow, ...] = ()
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class SyncStatus:
    """A snapshot of the tracked synchronization, for ``sync_status``.

    Attributes:
        phase: The lifecycle phase.
        repositories: The repository names being (or most recently) synced;
            empty for an unnamed auto-sync.
        started_at: Epoch seconds the sync began, or ``None`` before any.
        finished_at: Epoch seconds it ended, or ``None`` while running.
        results: One :class:`RepoSyncResult` per repository, empty while running.
        pid: The sync subprocess's pid once spawned, else ``None``.
        news: The post-sync unread-news snapshot once recorded, ``None``
            until :func:`record_news` attaches it (or for a sync that never
            succeeded).
        journal: The ``(session, record_id)`` of the deferred session-journal
            record of the ``sync_repository`` call that started this sync, or
            ``None`` when the call ran without a session or its record could
            not be written. :func:`attach_journal` sets it; ``sync_status``
            finalizes the record from it when it first observes a finished
            synchronization (design decision 7 of ``add-session-history``).
        failure_tail: The bounded tail of the failed sync's subprocess output,
            set by :func:`record_finish` and ``None`` otherwise — the sync's
            pipe is its only diagnostic record, so the tail is the failure's
            reason (design decision 2 of ``standardize-status-tools``). A
            spawn failure carries the ``OSError`` text instead.
    """

    phase: SyncPhase
    repositories: tuple[str, ...]
    started_at: float | None
    finished_at: float | None
    results: tuple[RepoSyncResult, ...]
    pid: int | None
    news: NewsSnapshot | None = None
    journal: tuple[str, str] | None = None
    failure_tail: str | None = None

    @property
    def elapsed(self) -> float | None:
        """Seconds the sync has run — so far if running, total if finished."""
        if self.started_at is None:
            return None
        end = self.finished_at if self.finished_at is not None else time.time()
        return max(0.0, end - self.started_at)


_IDLE = SyncStatus(
    phase=SyncPhase.IDLE,
    repositories=(),
    started_at=None,
    finished_at=None,
    results=(),
    pid=None,
)

_lock = threading.Lock()
_status: SyncStatus = _IDLE


def pid_file_path() -> str:
    """The PID file's path: the env override, else the default."""
    return os.environ.get(PID_FILE_ENV_VAR, DEFAULT_PID_FILE)


def _pid_file_alive() -> bool:
    """Whether the PID file names a live process. The caller holds :data:`_lock`.

    A missing or unreadable file means no sync to detect. A pid that answers
    ``os.kill(pid, 0)`` is alive; ``PermissionError`` means it exists but is not
    ours to signal — still alive; ``ProcessLookupError`` means it is gone (a
    stale file from a finished orphan).
    """
    path = pid_file_path()
    try:
        with open(path, encoding="utf-8") as handle:
            pid = int(handle.read().strip())
    except (OSError, ValueError):
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _write_pid_file(pid: int) -> None:
    """Record *pid* in the PID file, creating its directory; log on failure."""
    path = pid_file_path()
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(f"{pid}\n")
    except OSError as exc:
        logger.warning("could not write sync pid file %s: %s", path, exc)


def _clear_pid_file() -> None:
    """Remove the PID file; a missing one is not an error."""
    try:
        os.unlink(pid_file_path())
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning("could not remove sync pid file %s: %s", pid_file_path(), exc)


def is_syncing() -> bool:
    """Whether a synchronization is in flight — the tree-reading tools' guard.

    True while this daemon tracks a running sync, or when the PID file names a
    live subprocess (an orphan from a previous daemon instance). This is the
    single predicate the cross-cutting guard checks (design decision 9); it is
    cheap when idle (an in-memory phase check, else a PID-file stat).
    """
    with _lock:
        if _status.phase is SyncPhase.RUNNING:
            return True
        return _pid_file_alive()


def is_syncing_repository(name: str) -> bool:
    """Whether the synchronization in flight is writing *name*'s tree.

    The remove guard reads this: deleting a repository whose tree a sync is
    mutating races the write. A named sync tracks its repositories, so only
    those refuse; an auto-sync tracks no specific repository, so any may be
    mid-write and every refusal is conservative (design decision 7). An
    orphaned subprocess of a previous daemon instance names no repositories
    either — the PID file carries a pid only — so a live orphan pid refuses
    every repository the same conservative way.
    """
    with _lock:
        if _status.phase is not SyncPhase.RUNNING:
            return _pid_file_alive()
        return not _status.repositories or name in _status.repositories


def guard_response() -> dict[str, str] | None:
    """The ``sync_in_progress`` refusal payload if a sync runs, else ``None``.

    Tree-reading tools call this at entry and return the payload verbatim when it
    is not ``None`` (query-conventions: a tree read refuses while a sync runs,
    rather than report a tree mid-modification). Config- and network-only tools
    do not call it. The reason is phrased for an LLM client.
    """
    if is_syncing():
        return {"status": SYNC_IN_PROGRESS, "reason": SYNC_IN_PROGRESS_REASON}
    return None


def status() -> SyncStatus:
    """The current or most recent :class:`SyncStatus`."""
    with _lock:
        return _status


def try_begin(repositories: tuple[str, ...]) -> SyncStatus | None:
    """Claim the right to start a sync, or report the one already running.

    Returns ``None`` when the caller may start (the phase moves to
    :attr:`SyncPhase.RUNNING` synchronously, so a concurrent call cannot also
    claim it), or the current :class:`SyncStatus` when a sync is already in
    flight — this daemon's or an orphaned subprocess's — and nothing was
    started.

    A successful claim also clears the interrupted-run pointer's sync entry
    (``interrupt-runs-on-shutdown``): the new sync supersedes the interruption
    the status tool would otherwise recall across the restart.
    """
    global _status
    with _lock:
        if _status.phase is SyncPhase.RUNNING or _pid_file_alive():
            return _status
        interrupted_runs.clear(interrupted_runs.SYNC_KEY)
        _status = SyncStatus(
            phase=SyncPhase.RUNNING,
            repositories=tuple(repositories),
            started_at=time.time(),
            finished_at=None,
            results=(),
            pid=None,
        )
        return None


def record_spawned(pid: int) -> None:
    """Record the sync subprocess's *pid* once spawned, and write the PID file.

    Called by the runner between claiming the sync (``try_begin``) and it
    finishing; the PID file is what lets a restarted daemon detect this
    subprocess if the daemon dies before :func:`record_finish`.
    """
    _write_pid_file(pid)
    global _status
    with _lock:
        _status = replace(_status, pid=pid)


def record_finish(results: tuple[RepoSyncResult, ...], failure_tail: str | None = None) -> None:
    """Record the sync's outcome and clear the PID file.

    The phase is :attr:`SyncPhase.COMPLETED` when every result is ``ok`` and
    :attr:`SyncPhase.FAILED` otherwise. The runner always supplies one result
    per repository it was asked to sync, so an empty *results* means an
    auto-sync that reported nothing and counts as completed.

    *failure_tail* is the bounded tail of the failed sync's subprocess output
    (or the spawn-failure ``OSError`` text) carried into ``sync_status``'s
    failed ``reason``; the runner passes it only on the failure path, so a
    completed sync leaves it ``None``.

    A no-op — beyond clearing the PID file — once
    :func:`record_interrupted` already concluded the sync: the killed
    subprocess's exit landing after the shutdown kill must not rewrite the
    interrupted terminal state (the first terminal transition wins).
    """
    global _status
    phase = SyncPhase.COMPLETED if all(result.ok for result in results) else SyncPhase.FAILED
    with _lock:
        if _status.phase is SyncPhase.INTERRUPTED:
            _clear_pid_file()
            return
        _status = replace(
            _status,
            phase=phase,
            finished_at=time.time(),
            results=results,
            failure_tail=failure_tail,
        )
    _clear_pid_file()
    logger.debug("sync finished: %s (%s result(s))", phase, len(results))


def record_interrupted() -> SyncStatus | None:
    """Mark the in-flight sync ``interrupted`` — the shutdown's own stop.

    The synchronous half of the shutdown interrupt (``interrupt-runs-on-
    shutdown``, ADR 0039). Returns the interrupted :class:`SyncStatus`, or
    ``None`` when no sync was running to interrupt. The phase is terminal
    like :attr:`SyncPhase.COMPLETED` and :attr:`SyncPhase.FAILED`: the
    runner's later :func:`record_finish` never rewrites it.
    """
    global _status
    with _lock:
        if _status.phase is not SyncPhase.RUNNING:
            return None
        _status = replace(_status, phase=SyncPhase.INTERRUPTED, finished_at=time.time())
        return _status


def clear_pid_file() -> None:
    """Remove the PID file — the shutdown interrupt's cleanup after the kill.

    The interrupt confirms the process group's death before it returns, so
    the file's pid is dead by then; leaving it would risk a later pid reuse
    reading as a false orphan. A missing file is not an error.
    """
    _clear_pid_file()


def record_news(snapshot: NewsSnapshot) -> None:
    """Attach the post-sync unread-news *snapshot* to the tracked status.

    The runner counts the news after :func:`record_finish` and hands the
    result here; this module stays Portage-free, so the snapshot arrives as
    plain data. A no-op unless the tracked sync completed — news never rides
    a failed or still-running status — which also makes a stray call from a
    restarted daemon harmless.
    """
    global _status
    with _lock:
        if _status.phase is not SyncPhase.COMPLETED:
            logger.debug("dropped news snapshot: sync phase is %s", _status.phase)
            return
        _status = replace(_status, news=snapshot)
    logger.debug("recorded news snapshot: %s", snapshot.status)


def attach_journal(session: str, record_id: str) -> None:
    """Attach the deferred session-journal record to the tracked sync.

    The ``sync_repository`` handler records the call once the sync is
    claimed — the record id exists only then — and hands it here, so
    ``sync_status`` can finalize the record in place when it first observes
    the finished synchronization (design decision 7 of ``add-session-history``).
    The attach lands on the tracked status whatever its phase: a sync that
    finished in the meantime still receives its journal, which is the point —
    the next status poll finalizes it.
    """
    global _status
    with _lock:
        _status = replace(_status, journal=(session, record_id))
    logger.debug("attached journal record %s to the tracked sync", record_id)
