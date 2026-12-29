"""Install state: the single-slot run tracker, the PID file, and the guard predicates.

This is the state half of the installation run model (design decision 2 of
``add-package-installation``, ADR 0024). The Portage lock serializes merges,
so the daemon keeps exactly one run slot — install, update, pretend,
uninstall, and depclean runs share it — and a run outlives the call that
started it: the tracker here records what is running, which package it is on,
and how it ended, so ``install_status`` can be polled and the start tools can
refuse with ``install_in_progress`` while the slot is occupied.

Two layers cover two failure modes, mirroring :mod:`mcp_gentoo.sync_state`:

- an **in-memory** :class:`InstallRun` behind a lock is the source of truth
  for the running daemon — it serializes concurrent starts and feeds
  ``install_status``;
- a **PID file** holding the emerge subprocess's pid, checked with
  ``os.kill(pid, 0)``, survives a daemon restart: an emerge orphaned by a
  crash is still a live process, so a restarted daemon detects it and reports
  ``orphaned`` rather than starting a second run onto the same tree.

The runner (:mod:`mcp_gentoo.install_runner`) owns the subprocess and drives
every transition; the journal finalization is runner-side as well (design
decision 6), which keeps ``install_status`` strictly read-only. Nothing here
imports Portage or spawns anything.

The PID file location comes from :data:`PID_FILE_ENV_VAR` (the integration
suite's isolation seam) or :data:`DEFAULT_PID_FILE`.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from mcp_gentoo import interrupted_runs
from mcp_gentoo.depclean_plan import DepcleanPlan
from mcp_gentoo.sync_state import NewsSnapshot

if TYPE_CHECKING:
    from mcp_gentoo.config_updates import ConfigUpdateSnapshot

logger = logging.getLogger(__name__)

PID_FILE_ENV_VAR = "MCP_GENTOO_INSTALL_PID_FILE"
"""The PID-file override the integration suite sets to isolate the host."""

DEFAULT_PID_FILE = "/run/mcp-gentoo/install.pid"
"""The PID file in effect when :data:`PID_FILE_ENV_VAR` is unset."""

INSTALL_IN_PROGRESS = "install_in_progress"
"""The status a start tool returns while a run occupies the slot."""

INSTALL_IN_PROGRESS_REASON = (
    "an install, update, pretend, uninstall, or depclean run is already in "
    "progress; this daemon keeps a single run slot — poll the status tool of "
    "the run's kind (install_status, uninstall_status for an uninstall run, "
    "or depclean_status for a depclean run) for its progress"
)
"""The LLM-phrased reason carried with the :data:`INSTALL_IN_PROGRESS` refusal."""


class RunKind(StrEnum):
    """What the tracked run does: merge the targets, upgrade them, unmerge, or clean.

    The kind derives from the start call: ``update`` true is an ``UPDATE``
    run (the targets upgrade — a set or atoms), a plain merge is ``INSTALL``.
    Pretend is a mode (:attr:`InstallRun.pretend`), not a kind: a pretend
    install and a pretend update keep their kind so the status tells the
    whole story. Uninstall runs have no pretend mode — the removal check
    call is their planning mode (ADR 0025). A ``DEPCLEAN`` run has both
    phases (``add-package-depclean``): the pretend phase plans through
    ``emerge --depclean --pretend`` — the classic removal block, never the
    merge list (trap 69) — and the real phase executes ``emerge --unmerge``
    over the checked set, reusing the unmerge markers.
    """

    INSTALL = "install"
    UPDATE = "update"
    UNINSTALL = "uninstall"
    DEPCLEAN = "depclean"


class RunState(StrEnum):
    """The coarse progress state of a running run, from emerge's output.

    ``resolving`` is the dependency calculation (no package is being built
    yet — on a large set this alone can take minutes); ``building`` is a
    package's fetch/compile/merge pipeline; ``finishing`` is the post-merge
    tail (config protection, cleanup); ``unmerging`` is the unmerge phase of
    an uninstall or depclean run — the only phase the executor has (ADR
    0025, ``add-package-depclean``).
    """

    RESOLVING = "resolving"
    BUILDING = "building"
    FINISHING = "finishing"
    UNMERGING = "unmerging"


class BuildPhase(StrEnum):
    """The build phase inside the current package, from emerge's markers.

    The work-directory phase markers (``.prepared``, ``.unpacked``,
    ``.configured``) are the diagnostics capability's source of truth; this
    enum is what the live status can report from the output stream alone.
    """

    UNPACK = "unpack"
    PREPARE = "prepare"
    CONFIGURE = "configure"
    COMPILE = "compile"
    INSTALL = "install"
    MERGE = "merge"


class ProblemClass(StrEnum):
    """The stable failure vocabulary of a failed run (spec: package-installation).

    ``unknown`` is the honest fallback: emerge failed without a recognized
    marker, and the reason carries the captured text. Resolution-phase
    classes (``mask``, ``unstable``, ``blocker``, ``use-change``,
    ``slot-conflict``, ``license``) describe a run that never reached a
    build, so they carry no failed package.
    """

    FETCH = "fetch"
    DIGEST = "digest"
    MASK = "mask"
    UNSTABLE = "unstable"
    LIVE = "live"
    BLOCKER = "blocker"
    USE_CHANGE = "use-change"
    SLOT_CONFLICT = "slot-conflict"
    LICENSE = "license"
    COMPILE = "compile"
    CONFIGURE = "configure"
    SANDBOX = "sandbox"
    TEST = "test"
    DISK = "disk"
    OOM = "oom"
    LOCK = "lock"
    MERGE_COLLISION = "merge-collision"
    UNKNOWN = "unknown"


class RunOutcome(StrEnum):
    """The terminal state of a run: the first one recorded wins.

    A cancellation recorded while the process is still dying keeps
    :attr:`CANCELLED` — the runner's later outcome report is a no-op, so the
    cancel-versus-completion race settles on the first terminal transition
    (design decision 11).

    :attr:`INTERRUPTED` is the shutdown's own terminal state
    (``interrupt-runs-on-shutdown``, ADR 0039): a controlled stop that
    terminated the run's process group records it through
    :func:`record_interrupted`, and the runner's later outcome report is the
    same no-op — the interruption is never rewritten as a completion.
    """

    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


@dataclass(frozen=True, slots=True)
class InstallRun:
    """A snapshot of the tracked run, for ``install_status``.

    Attributes:
        kind: What the run does — merge atoms, update a set, or unmerge.
        targets: The atoms, the single ``@set`` name, or the concrete
            removal targets.
        pretend: Whether the run only resolves and plans.
        started_at: Epoch seconds the run began.
        finished_at: Epoch seconds it ended, ``None`` while running.
        state: The coarse progress state.
        current_package: The package being merged, from emerge's markers, or
            ``None`` while resolving or when no marker is recognized.
        phase: The build phase inside :attr:`current_package`, or ``None``.
        merged: The packages merged so far (the full list on completion).
        plan: The parsed merge plan of a pretend run — one enriched entry
            per merge-list line (source, verbatim symbols and their parsed
            positions, cpv/slot/repository, old installed specs, variables
            with change markers, size), as :mod:`mcp_gentoo.emerge_plan`
            reads them. Only pretend runs print the merge list (trap 57),
            so the plan belongs to them; a real run reports
            :attr:`merged`.
        blocks: The ``[blocks …]`` annotation lines of the plan, verbatim.
        totals: Portage's own ``Total: …`` summary — the official counts,
            the download size (raw and normalized), any fetch-restriction
            note — or ``None`` when the run printed no summary.
        resolution: The dependency-resolution timing line — seconds and
            the backtrack counters — or ``None``.
        notes: Portage's ``!!!`` problem notices after the plan (a broken
            world file, masked-or-missing members), verbatim and bounded.
        news_notices: The news-notice lines the run ends with, verbatim.
        pid: The emerge subprocess's pid once spawned, else ``None``.
        outcome: The terminal outcome, ``None`` while running.
        problem_class: The failure class of a failed run.
        failed_package: The package a build-phase failure belongs to, ``None``
            for resolution-phase problems.
        reason: The marker-extracted explanation of a failure, ``None``
            otherwise.
        work_dirs: Per-CPV build directories discovered in the run's output
            (the crash-summary lines), for the diagnostics tool.
        news: The post-success unread-news snapshot once recorded, ``None``
            until then (or for a run that never completed for real).
        config_updates: The post-success config-updates snapshot once
            recorded, ``None`` until then (or for a run that never completed
            for real).
        depclean_plan: The parsed (and enriched) shape of a depclean
            pretend run's output — the removal candidates, portage's
            summary block, the ``!!!`` notes, the raw lines, and the
            runner-attached enriched targets with their file snapshots.
            ``None`` for every other kind and for a depclean run that did
            not complete (``add-package-depclean``, design decision 6).
        journal: The ``(session, record_id)`` of the deferred session-journal
            record of the start call, or ``None`` for a pretend run or a
            start whose record could not be written. The runner finalizes it
            at the terminal outcome (design decision 6).
        flags: The run's start flags — the scope booleans the start call
            carried (``update``, ``deep``, ``newuse``, ``changed_use``,
            ``with_bdeps``, ``emptytree``, ``noreplace``, ``add_to_world``) —
            recorded at the claim and reported flat by ``install_status``,
            because the status is the only window clients poll and the scope
            used to be implicit in the tool's name.
    """

    kind: RunKind
    targets: tuple[str, ...]
    pretend: bool
    started_at: float
    finished_at: float | None
    state: RunState
    current_package: str | None
    phase: BuildPhase | None
    merged: tuple[str, ...]
    plan: tuple[dict[str, Any], ...]
    blocks: tuple[dict[str, Any], ...]
    totals: dict[str, Any] | None
    resolution: dict[str, Any] | None
    notes: tuple[str, ...]
    news_notices: tuple[str, ...]
    pid: int | None
    outcome: RunOutcome | None
    problem_class: ProblemClass | None
    failed_package: str | None
    reason: str | None
    work_dirs: MappingProxyType[str, str] = MappingProxyType({})
    news: NewsSnapshot | None = None
    config_updates: ConfigUpdateSnapshot | None = None
    depclean_plan: DepcleanPlan | None = None
    journal: tuple[str, str] | None = None
    flags: MappingProxyType[str, bool] = MappingProxyType({})

    @property
    def elapsed(self) -> float | None:
        """Seconds the run has taken — so far if running, total if finished."""
        if self.started_at is None:
            return None
        end = self.finished_at if self.finished_at is not None else time.time()
        return max(0.0, end - self.started_at)

    @property
    def running(self) -> bool:
        """Whether the run has no terminal outcome yet."""
        return self.outcome is None


@dataclass(frozen=True, slots=True)
class ActiveRun:
    """What the slot holds when a start refuses with ``install_in_progress``.

    Attributes:
        kind: The occupant's kind, ``None`` for a restart-detected orphan
            (the new daemon never saw it start).
        targets: The occupant's targets, empty for an orphan.
        pretend: The occupant's pretend flag, ``False`` for an orphan.
        started_at: Epoch seconds the occupant began, ``None`` for an orphan.
        pid: The occupant's emerge pid once known, ``None`` otherwise.
        orphaned: Whether the pid file names a live process from a previous
            daemon instance.
    """

    kind: RunKind | None
    targets: tuple[str, ...]
    pretend: bool
    started_at: float | None
    pid: int | None
    orphaned: bool

    @property
    def elapsed(self) -> float | None:
        """Seconds the occupant has run, ``None`` when unknown (orphan)."""
        if self.started_at is None:
            return None
        return max(0.0, time.time() - self.started_at)


_idle: InstallRun | None = None
"""The tracked run: ``None`` means no run since this daemon started."""

_lock = threading.Lock()
"""Guards :data:`_idle` and every transition; the journal lock is separate."""


def pid_file_path() -> str:
    """The PID file's path: the env override, else the default."""
    return os.environ.get(PID_FILE_ENV_VAR, DEFAULT_PID_FILE)


def orphan_pid() -> int | None:
    """The pid of a live orphaned run, or ``None`` when nothing is alive.

    A missing, unreadable, or stale file means no orphan. The semantics
    mirror :func:`mcp_gentoo.sync_state._pid_file_alive`: a pid that answers
    ``os.kill(pid, 0)`` is alive, ``PermissionError`` means it exists but is
    not ours to signal — still alive.
    """
    path = pid_file_path()
    try:
        with open(path, encoding="utf-8") as handle:
            pid = int(handle.read().strip())
    except (OSError, ValueError):
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        return pid
    except OSError:
        return None
    return pid


def _write_pid_file(pid: int) -> None:
    """Record *pid* in the PID file, creating its directory; log on failure."""
    path = pid_file_path()
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(f"{pid}\n")
    except OSError as exc:
        logger.warning("could not write install pid file %s: %s", path, exc)


def _clear_pid_file() -> None:
    """Remove the PID file; a missing one is not an error."""
    try:
        os.unlink(pid_file_path())
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning("could not remove install pid file %s: %s", pid_file_path(), exc)


def is_running() -> bool:
    """Whether the slot is occupied — the start tools' guard.

    True while this daemon tracks a running run, or when the PID file names a
    live subprocess (an orphan from a previous daemon instance).
    """
    with _lock:
        if _idle is not None and _idle.running:
            return True
    return orphan_pid() is not None


def status() -> InstallRun | None:
    """The current or most recent :class:`InstallRun`, ``None`` when idle.

    ``None`` with a live PID file is the orphan case the status handler
    reports separately; ``None`` without one means no run since this daemon
    started (the journal is the durable memory of earlier instances).
    """
    with _lock:
        return _idle


def try_begin(
    kind: RunKind,
    targets: tuple[str, ...],
    pretend: bool,
    flags: Mapping[str, bool] | None = None,
) -> ActiveRun | None:
    """Claim the run slot, or report what already occupies it.

    Returns ``None`` when the caller may start — the phase moves to a running
    :class:`InstallRun` synchronously, so a concurrent call cannot also claim
    it — or the :class:`ActiveRun` holding the slot: this daemon's run, or a
    restart-detected orphan whose pid file names a live process. *flags* are
    the run's start booleans, recorded for ``install_status`` (the caller's
    mapping is copied; the run keeps its own).

    A successful claim also clears the interrupted-run pointer's slot entry
    (``interrupt-runs-on-shutdown``): the new run supersedes the interruption
    the status tools would otherwise recall across the restart.
    """
    global _idle
    with _lock:
        if _idle is not None and _idle.running:
            return ActiveRun(
                kind=_idle.kind,
                targets=_idle.targets,
                pretend=_idle.pretend,
                started_at=_idle.started_at,
                pid=_idle.pid,
                orphaned=False,
            )
        orphan = orphan_pid()
        if orphan is not None:
            return ActiveRun(
                kind=None,
                targets=(),
                pretend=False,
                started_at=None,
                pid=orphan,
                orphaned=True,
            )
        # The new run supersedes any interrupted run the pointer recalls
        # (interrupt-runs-on-shutdown, design decision 4): the report lives
        # exactly until it is replaced.
        interrupted_runs.clear(interrupted_runs.SLOT_KEY)
        _idle = InstallRun(
            kind=kind,
            targets=targets,
            pretend=pretend,
            flags=MappingProxyType(dict(flags or {})),
            started_at=time.time(),
            finished_at=None,
            state=RunState.RESOLVING,
            current_package=None,
            phase=None,
            merged=(),
            plan=(),
            blocks=(),
            totals=None,
            resolution=None,
            notes=(),
            news_notices=(),
            pid=None,
            outcome=None,
            problem_class=None,
            failed_package=None,
            reason=None,
        )
        return None


def record_spawned(pid: int) -> None:
    """Record the emerge subprocess's *pid* once spawned, and write the PID file.

    Called by the runner between claiming the slot (:func:`try_begin`) and
    the run finishing; the PID file is what lets a restarted daemon detect
    this subprocess if the daemon dies before the outcome lands.
    """
    _write_pid_file(pid)
    global _idle
    with _lock:
        if _idle is not None:
            _idle = replace(_idle, pid=pid)


def record_progress(
    *,
    state: RunState | None = None,
    current_package: str | None = None,
    phase: BuildPhase | None = None,
    clear_phase: bool = False,
    merged: tuple[str, ...] | None = None,
    work_dir: tuple[str, str] | None = None,
) -> None:
    """Apply the runner's incremental observations to the tracked run.

    Every argument is optional and only the given ones replace the tracked
    values — the runner calls this when a marker matches, never per output
    line. ``clear_phase`` resets the phase to unknown: a new package's
    ``Emerging`` marker must not inherit the previous package's phase. A
    no-op once the run has a terminal outcome (a late observation from a
    dying process must not rewrite history).
    """
    global _idle
    with _lock:
        if _idle is None or not _idle.running:
            return
        changes: dict[str, Any] = {}
        if state is not None:
            changes["state"] = state
        if current_package is not None:
            changes["current_package"] = current_package
        if phase is not None:
            changes["phase"] = phase
        if clear_phase:
            changes["phase"] = None
        if merged is not None:
            changes["merged"] = merged
        if work_dir is not None:
            cpv, path = work_dir
            changes["work_dirs"] = _replace_mapping(_idle.work_dirs, cpv, path)
        if changes:
            _idle = replace(_idle, **changes)


def _replace_mapping(
    mapping: MappingProxyType[str, str], key: str, value: str
) -> MappingProxyType[str, str]:
    """Return *mapping* with *key* set to *value*, as a fresh frozen mapping."""
    updated = dict(mapping)
    updated[key] = value
    return MappingProxyType(updated)


def record_outcome(
    outcome: RunOutcome,
    *,
    problem_class: ProblemClass | None = None,
    failed_package: str | None = None,
    reason: str | None = None,
    merged: tuple[str, ...] | None = None,
    plan: tuple[dict[str, Any], ...] | None = None,
    blocks: tuple[dict[str, Any], ...] | None = None,
    totals: dict[str, Any] | None = None,
    resolution: dict[str, Any] | None = None,
    notes: tuple[str, ...] | None = None,
    news_notices: tuple[str, ...] | None = None,
    depclean_plan: DepcleanPlan | None = None,
) -> InstallRun | None:
    """Record the run's terminal outcome; the first terminal transition wins.

    Returns the tracked run as it stands after the call (``None`` when no run
    is tracked — a stray report from a restarted daemon), or the already
    recorded run unchanged when the outcome was already terminal (the
    cancel-versus-completion race, design decision 11). Clears the PID file
    either way: the subprocess has exited.
    """
    global _idle
    with _lock:
        run = _idle
        if run is None:
            _clear_pid_file()
            return None
        if run.outcome is not None:
            _clear_pid_file()
            return run
        changes: dict[str, Any] = {
            "outcome": outcome,
            "finished_at": time.time(),
            "problem_class": problem_class,
            "failed_package": failed_package,
            "reason": reason,
        }
        for name, value in (
            ("merged", merged),
            ("plan", plan),
            ("blocks", blocks),
            ("totals", totals),
            ("resolution", resolution),
            ("notes", notes),
            ("news_notices", news_notices),
            ("depclean_plan", depclean_plan),
        ):
            if value is not None:
                changes[name] = value
        _idle = replace(run, **changes)
        finalized = _idle
    _clear_pid_file()
    logger.debug("install run finished: %s", outcome)
    return finalized


def record_cancelled() -> InstallRun | None:
    """Mark the tracked run ``cancelled`` the moment the operator's kill lands.

    Synchronous with the ``cancel_install`` call, ahead of the process
    actually dying: the status reports ``cancelled`` immediately, and the
    runner's later outcome report is a no-op. Returns the run as it stands
    after the call, ``None`` when no run is tracked.
    """
    global _idle
    with _lock:
        if _idle is None or not _idle.running:
            return _idle
        _idle = replace(_idle, outcome=RunOutcome.CANCELLED, finished_at=time.time())
        return _idle


def record_interrupted() -> InstallRun | None:
    """Mark the tracked run ``interrupted`` — the shutdown's own stop.

    The synchronous half of the shutdown interrupt (``interrupt-runs-on-
    shutdown``, ADR 0039), the mirror of :func:`record_cancelled`: the state
    moves to :attr:`RunOutcome.INTERRUPTED` before the kill lands, so a
    status poll during the drain reports ``interrupted`` and the runner's
    later outcome report is a no-op — the first terminal transition wins and
    the interruption is never rewritten. Returns the run as it stands after
    the call, ``None`` when no run is tracked; a run that already concluded
    is left unchanged.
    """
    global _idle
    with _lock:
        if _idle is None or not _idle.running:
            return _idle
        _idle = replace(_idle, outcome=RunOutcome.INTERRUPTED, finished_at=time.time())
        return _idle


def clear_pid_file() -> None:
    """Remove the PID file — the shutdown interrupt's cleanup after the kill.

    The interrupt confirms the process group's death before it returns, so
    the file's pid is dead by then; leaving it would risk a later pid reuse
    reading as a false orphan. A missing file is not an error.
    """
    _clear_pid_file()


def record_news(snapshot: NewsSnapshot) -> None:
    """Attach the post-success unread-news *snapshot* to the tracked run.

    The runner counts the news after a successful real run and hands the
    result here; this module stays Portage-free, so the snapshot arrives as
    plain data. A no-op unless the tracked run completed — news never rides
    a failure, a cancellation, or a pretend run — which also makes a stray
    call from a restarted daemon harmless.
    """
    global _idle
    with _lock:
        if _idle is None or _idle.outcome is not RunOutcome.COMPLETED or _idle.pretend:
            logger.debug(
                "dropped news snapshot: run outcome is %s", _idle.outcome if _idle else None
            )
            return
        _idle = replace(_idle, news=snapshot)
    logger.debug("recorded news snapshot: %s", snapshot.status)


def record_config_updates(snapshot: ConfigUpdateSnapshot) -> None:
    """Attach the post-success config-updates *snapshot* to the tracked run.

    The mirror of :func:`record_news`, same guards: the runner scans after a
    successful real run and hands the result here; this module stays
    Portage-free, so the snapshot arrives as plain data. A no-op unless the
    tracked run completed — config updates never ride a failure, a
    cancellation, or a pretend run — which also makes a stray call from a
    restarted daemon harmless.
    """
    global _idle
    with _lock:
        if _idle is None or _idle.outcome is not RunOutcome.COMPLETED or _idle.pretend:
            logger.debug(
                "dropped config-updates snapshot: run outcome is %s",
                _idle.outcome if _idle else None,
            )
            return
        _idle = replace(_idle, config_updates=snapshot)
    logger.debug("recorded config-updates snapshot: %s", snapshot.status)


def attach_journal(session: str, record_id: str) -> None:
    """Attach the deferred session-journal record to the tracked run.

    The start handler records the call once the slot is claimed — the record
    id exists only then — and hands it here, so the runner can finalize the
    record in place at the terminal outcome (design decision 6 of
    ``add-package-installation``, evolving design decision 7 of
    ``add-session-history``). The attach lands on the tracked run whatever
    its outcome: a run that finished in the meantime still receives its
    journal, which is the point — the runner's finalization path covers it.
    """
    global _idle
    with _lock:
        if _idle is None:
            logger.debug("journal record %s: no run tracked; dropped", record_id)
            return
        _idle = replace(_idle, journal=(session, record_id))
    logger.debug("attached journal record %s to the tracked run", record_id)


def journal_reference() -> tuple[str, str] | None:
    """The tracked run's ``(session, record_id)``, for the runner's finalization."""
    with _lock:
        run = _idle
        return run.journal if run is not None else None


def reset() -> None:
    """Clear the tracked run — the unit suite's isolation seam."""
    global _idle
    with _lock:
        _idle = None
