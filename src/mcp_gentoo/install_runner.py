"""The install runner: spawns ``emerge`` for one install/update/pretend/uninstall/depclean run.

The runner half of the installation run model (design decisions 1, 3, 6, 10,
11 of ``add-package-installation``; ADR 0024). The handler layer
(:mod:`mcp_gentoo.package_install`) validates, guards, claims the slot, and
journals the deferred record; this module owns the subprocess: it spawns
``emerge`` with a replaceable :func:`_spawn` seam (so no unit test needs
emerge or a network — the ``repo_sync._spawn`` pattern), reads its output
**incrementally, line by line** (a full pipe buffer would stall emerge),
feeds the observations to :mod:`mcp_gentoo.install_state`, classifies a
failure from emerge's own markers, finalizes the session-journal record at
the terminal outcome (design decision 6 — runner-side, so
``install_status`` stays read-only), and carries the post-success news
snapshot (design decision 12).

The command line is fixed by the contract, not by the caller: ``--color=n``
(the output is captured, and Portage colors even redirected output — trap
50), ``--keep-going=n`` always (the fail-fast invariant, and an explicit
command-line flag beats ``EMERGE_DEFAULT_OPTS``' implied ``-k`` — trap 54,
design decision 3), never ``--jobs`` and never ``--ignore-default-opts``
(design decision 4). ``LC_ALL=C`` pins the marker vocabulary against the
daemon's locale.

The marker vocabulary is the one verified on the QEMU stand against Portage
3.0.83 and recorded as traps 48–56 of ``docs/portage-api-traps.md``; the
raw captures live under ``tests/integration/fixtures/emerge-output/``.
Every parser here degrades honestly: an unrecognized failure classifies as
``unknown`` with the captured tail, never as a wrong verdict.
"""

from __future__ import annotations

import collections
import logging
import os
import re
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, replace
from typing import Any

from mcp_gentoo import (
    config_updates,
    install_state,
    news_snapshot,
    portage_files,
    portage_read,
    session_journal,
)
from mcp_gentoo.config_updates import ConfigUpdateSnapshot
from mcp_gentoo.depclean_plan import DepcleanCapture, DepcleanPlan
from mcp_gentoo.emerge_plan import PlanCapture
from mcp_gentoo.install_state import (
    BuildPhase,
    InstallRun,
    ProblemClass,
    RunKind,
    RunOutcome,
    RunState,
)
from mcp_gentoo.sync_state import NewsSnapshot

logger = logging.getLogger(__name__)

EMERGE = "emerge"
"""The emerge command the runner spawns; resolved on the daemon's PATH."""

_THREAD_NAME = "mcp-gentoo-install"
"""The background thread's name, for logs and diagnostics."""

_KILL_GRACE_SECONDS = 5.0
"""How long a cancelled run's process group gets to exit on SIGTERM before SIGKILL."""

_KILL_CONFIRM_SECONDS = 2.0
"""How long :func:`kill_group` waits for the SIGKILLed group's death to land.

The bounded tail of the shutdown kill (``interrupt-runs-on-shutdown``, ADR
0039): the whole sequence — grace plus this confirmation — bounds the stop's
interrupt work at a few seconds, far under the 90 s cap. A pid that is still
alive after the confirmation window is reported and the shutdown proceeds:
the host-state decision (kill everything we can) is made either way.
"""

_REASON_CAP = 300
"""The character cap on a classified failure's reason (one marker line)."""

_TAIL_CAP = 500
"""The character cap on the unrecognized-failure reason's captured tail."""

_TAIL_LINES = 200
"""The bounded line buffer kept for the unrecognized-failure tail."""

_RESOLUTION_CLASSES = frozenset(
    {
        ProblemClass.MASK,
        ProblemClass.UNSTABLE,
        ProblemClass.BLOCKER,
        ProblemClass.USE_CHANGE,
        ProblemClass.SLOT_CONFLICT,
        ProblemClass.LICENSE,
    }
)
"""Classes that describe a run which never reached a build — no failed package."""


@dataclass(frozen=True, slots=True)
class RunRequest:
    """One claimed run, as the handler layer hands it to the runner.

    The slot is already claimed and the deferred journal record already
    written when this arrives; :func:`start_run` only spawns.

    Attributes:
        kind: Install (a plain merge of the targets), update (``update``
            true — the targets upgrade), uninstall (concrete removal
            targets — the handler never sends a pretend uninstall: the
            removal check call is its planning mode, ADR 0025), or depclean
            (``add-package-depclean``: the pretend phase plans through
            ``--depclean --pretend`` with no targets, the real phase
            unmerges the checked cpvs in :attr:`targets`).
        targets: The targets in final emerge form — bare atoms or
            ``@``-prefixed set names, normalized by the handler — or for
            uninstall the concrete package atoms (cpv or slot-qualified)
            the operator chose from a check report.
        pretend: Resolve and plan only; nothing merges.
        noreplace: Skip already-merged atoms on the command line (design
            decision 5); moot under ``update``, where ``--update`` implies
            ``--selective`` and the runner omits the flag.
        add_to_world: ``False`` maps to ``--oneshot`` (both merge kinds).
        update: ``--update`` — upgrade the targets to the best available
            version; implies ``--selective``.
        deep: ``--deep`` — consider the entire dependency tree; meaningful
            with ``update``, a no-op on the install path (no update
            decisions to deepen).
        newuse: ``--newuse`` — rebuild installed members whose USE flags
            changed since compilation; strictly subsumes ``changed_use``.
        changed_use: ``--changed-use`` — the narrower rebuild, enabled-flag
            changes only; subsumed when ``newuse`` is set.
        with_bdeps: ``--with-bdeps=y``.
        emptytree: ``--emptytree`` (operator-gated upstream).
    """

    kind: RunKind
    targets: tuple[str, ...]
    pretend: bool = False
    noreplace: bool = True
    add_to_world: bool = True
    update: bool = False
    deep: bool = False
    newuse: bool = False
    changed_use: bool = False
    with_bdeps: bool = False
    emptytree: bool = False


def build_command(request: RunRequest) -> list[str]:
    """Map a :class:`RunRequest` onto the emerge argv — pure, contract-fixed.

    The invariants live here and nowhere else: ``--keep-going=n`` always
    (fail-fast), ``--color=n`` always (captured output, trap 50), no
    ``--jobs`` and no ``--ignore-default-opts`` ever (the host's parallelism
    policy is judged by the pre-launch gate, not overridden — design
    decision 4), ``LC_ALL=C`` in the environment.

    The merge kinds share one flag assembly: ``--update`` (the UPDATE kind
    or ``update`` true), ``--noreplace`` only for an INSTALL kind without
    update (under update, ``--update`` implies ``--selective`` and the flag
    would be moot), ``--oneshot`` when ``add_to_world`` is false, then the
    scope flags in emerge's conventional order, then the targets verbatim —
    the handler normalizes set names to their ``@``-prefixed form, so the
    builder never prefixes ``@`` itself.
    """
    command = [EMERGE, "--color=n", "--keep-going=n"]
    if request.kind is RunKind.DEPCLEAN:
        # The depclean shapes (add-package-depclean, design decision 5):
        # the pretend phase plans through `--depclean --pretend` and the
        # real phase is the unmerge of the checked cpvs. The pretend shape
        # deliberately carries NO `--verbose`: verified on the stand, the
        # verbosity only adds the keep-reason dump for every installed
        # package (5182 lines vs 39) and prints nothing the removal block
        # lacks (trap 70) — the planner's contract is the classic block.
        if request.pretend:
            command.append("--pretend")
            command.append("--depclean")
            if request.with_bdeps:
                command.append("--with-bdeps=y")
            return command
        command.append("--unmerge")
        command.extend(request.targets)
        return command
    if request.pretend:
        command.append("--pretend")
        # Verbosity 3 is the only level that prints the merge list with
        # slots, repositories, the mask column, sizes, and the USE change
        # markers the planning report carries (design decision 17, trap 57).
        command.append("--verbose")
    if request.kind is RunKind.UNINSTALL:
        # The concrete targets go through verbatim: they are the cpvs and
        # slot-qualified atoms the check resolved and the operator chose, so
        # the unmerge acts on exactly what the operator approved (ADR 0025).
        command.append("--unmerge")
        command.extend(request.targets)
        return command
    if request.kind is RunKind.INSTALL and request.noreplace and not request.update:
        command.append("--noreplace")
    if request.update or request.kind is RunKind.UPDATE:
        command.append("--update")
    if not request.add_to_world:
        command.append("--oneshot")
    if request.deep:
        command.append("--deep")
    if request.newuse:
        command.append("--newuse")
    if request.changed_use:
        command.append("--changed-use")
    if request.with_bdeps:
        command.append("--with-bdeps=y")
    if request.emptytree:
        command.append("--emptytree")
    command.extend(request.targets)
    return command


# --- the marker vocabulary (verified: traps 48–56) --------------------------------

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
"""Portage colors output even when redirected (trap 50); strip it all."""

_EMERGING_RE = re.compile(r">>> Emerging (?:binary )?\((\d+) of (\d+)\) (\S+)")
"""The current package: ``>>> Emerging (1 of 1) cat/pkg-ver::repo`` (trap 55)."""

_COMPLETED_RE = re.compile(r">>> Completed \((\d+) of (\d+)\) (\S+)")
"""Per-package success: ``>>> Completed (1 of 1) cat/pkg-ver::repo``."""

_MERGING_RE = re.compile(r">>> Installing \((\d+) of (\d+)\) (\S+)")
"""The merge step: ``>>> Installing (1 of 1) cat/pkg-ver::repo``."""

_UNMERGING_RE = re.compile(r">>> Unmerging \((\d+) of (\d+)\) (\S+?)\.\.\.")
"""The per-package unmerge marker: ``>>> Unmerging (1 of 1) <cpv>...``
(fixture ``u1-unmerge-success.log``). Unmerge has no per-package completion
marker — the exit code is the outcome — and the ``(N of M)`` grammar mirrors
``Emerging``, so the same progress bookkeeping carries the run."""

_UNMERGE_LOCK_RE = re.compile(
    r"waiting for lock|Another Portage process|acquire the lock", re.IGNORECASE
)
"""The lock vocabulary of a *failed* unmerge or depclean run: a run that died
on the database lock classifies as ``lock``. The wait itself is informational
— a run that waited and continued exits 0 and never reaches the classifier
(fixture ``u2-lock-contention.log``)."""

_FAILED_TO_EMERGE_RE = re.compile(r">>> Failed to emerge (\S+), Log file:")
"""The per-package failure summary — names the failed CPV (trap 52)."""

_WORKDIR_RE = re.compile(r"Working directory: '([^']+)'")
"""The crash-summary work-directory line (trap 53)."""

_BUILD_LOG_RE = re.compile(r"The complete build log is located at '([^']+)'")
"""The crash-summary build-log line; its grandparent is the work directory."""

_PHASE_ERROR_RE = re.compile(r"\* ERROR: (\S+) failed \((\w+) phase\)")
"""The build-phase failure marker: ``* ERROR: cpv::repo failed (compile phase)``."""

_PHASE_MARKERS: tuple[tuple[re.Pattern[str], BuildPhase], ...] = (
    (re.compile(r">>> (?:Unpacking|Source unpacked)"), BuildPhase.UNPACK),
    (re.compile(r">>> (?:Preparing source|Source prepared)"), BuildPhase.PREPARE),
    (re.compile(r">>> (?:Configuring source|Source configured)"), BuildPhase.CONFIGURE),
    (re.compile(r">>> Compiling source"), BuildPhase.COMPILE),
    (re.compile(r">>> (?:Install \S+ into|Completed installing)"), BuildPhase.INSTALL),
    (re.compile(r">>> Installing \(\d+ of \d+\)"), BuildPhase.MERGE),
)
"""The phase lines, in the order the phases run (verified: trap 52–53, 55)."""

# The ordered problem-marker table: the first class with a match wins, and
# within a class the LAST matching line is the reason (the failure that ends
# the run is the last one emerge prints). Order carries two verified rules:
# the digest markers beat the fetch errors the re-fetch attempt produces
# (trap 52), and the specific mask reasons beat the generic ``masked by:``.
_MARKER_TABLE: tuple[tuple[ProblemClass, re.Pattern[str]], ...] = (
    (
        ProblemClass.DIGEST,
        re.compile(r"_checksum_failure_|Refetching\.\.\. File renamed|masked by: corruption"),
    ),
    (ProblemClass.SANDBOX, re.compile(r"ACCESS DENIED|[Ss]andbox violation")),
    (
        ProblemClass.BLOCKER,
        re.compile(r"\[blocks B|hard blocking|installed at the same time"),
    ),
    (
        ProblemClass.UNSTABLE,
        re.compile(r"masked by: missing keyword|keyword changes are necessary|masked by: keyword"),
    ),
    (ProblemClass.MASK, re.compile(r"masked by:|have been masked")),
    (ProblemClass.USE_CHANGE, re.compile(r"USE changes are necessary")),
    (
        ProblemClass.LICENSE,
        re.compile(
            r"license changes are necessary|licenses? (?:are )?not accepted|unaccepted license"
        ),
    ),
    (ProblemClass.SLOT_CONFLICT, re.compile(r"slot conflict|conflicting slots")),
    (
        ProblemClass.FETCH,
        re.compile(r"Couldn't download|[Ff]ailed to fetch|fetch failed|Connection refused"),
    ),
    (ProblemClass.DISK, re.compile(r"No space left on device|disk full")),
    (
        ProblemClass.OOM,
        re.compile(r"virtual memory exhausted|out of memory|Cannot allocate memory|\bKilled\b"),
    ),
    (
        ProblemClass.LOCK,
        re.compile(r"Another Portage process|Waiting for lock|acquire the lock"),
    ),
    (
        ProblemClass.MERGE_COLLISION,
        re.compile(r"[Cc]ollision|Refusing to merge|does not belong to"),
    ),
)
"""The failure-marker table, in classification priority (trap 52)."""

_PHASE_CLASS_MAP: dict[str, ProblemClass] = {
    "compile": ProblemClass.COMPILE,
    "configure": ProblemClass.CONFIGURE,
    "test": ProblemClass.TEST,
}
"""The ``* ERROR: … failed (<phase> phase)`` phases with a dedicated class.

The other phases (``unpack``, ``install``, ``setup``, …) have no dedicated
enum value: the reason carries the marker text, and the class stays
``unknown`` rather than guessing — an unpack failure is a corrupt distfile
as often as it is a broken ``src_unpack``, and the LLM reads the reason
either way.
"""

_LIVE_VERSION_RE = re.compile(r"(?:^|-)(?:9999|_p\d+|\d{8})(?:-r\d+)?$")
"""The live-ebuild version shapes (``9999``, ``_p20240101``, ``20240101``)."""


@dataclass(frozen=True, slots=True)
class Classification:
    """The classified outcome of a failed run.

    Attributes:
        problem_class: The enum value the status reports.
        failed_package: The failed CPV for build-phase classes, ``None``
            for resolution-phase classes (the spec) and when no marker
            names one.
        reason: The marker line (capped), or for ``unknown`` the exit code
            with the captured output tail.
    """

    problem_class: ProblemClass
    failed_package: str | None
    reason: str


def strip_ansi(text: str) -> str:
    """Remove the ANSI escape sequences Portage emits even when redirected."""
    return _ANSI_RE.sub("", text)


def _strip_repo(cpv: str) -> str:
    """``cat/pkg-ver::repo`` → ``cat/pkg-ver`` — the status reports CPVs bare."""
    return cpv.split("::", 1)[0]


def _is_live_cpv(cpv: str) -> bool:
    """Whether *cpv* carries a live-ebuild version shape (heuristic, trap 52)."""
    version = cpv.rsplit("-", 1)[-1] if "-" in cpv else ""
    return bool(version) and bool(_LIVE_VERSION_RE.search(version))


def classify(
    lines: list[str],
    *,
    current_package: str | None,
    failed_to_emerge: str | None,
    exit_code: int,
    tail: collections.deque[str],
) -> Classification:
    """Classify a failed run from its captured output — pure.

    Scans the ordered :data:`_MARKER_TABLE` (first matching class wins,
    last matching line is the reason), then the ``* ERROR: … failed
    (<phase> phase)`` marker for the three phases with a dedicated class.
    An unrecognized failure is class ``unknown`` with the exit code and the
    captured tail — the honest degradation the spec demands. The live
    heuristic reclassifies a fetch/digest failure whose package carries a
    live version shape as ``live`` (design note: liveness-attributable
    fetch failure).
    """
    for problem, pattern in _MARKER_TABLE:
        match_line: str | None = None
        for line in lines:
            if pattern.search(line):
                match_line = line
        if match_line is not None:
            return _finish_class(problem, match_line, current_package, failed_to_emerge, tail)
    error_match: re.Match[str] | None = None
    for line in lines:
        found = _PHASE_ERROR_RE.search(line)
        if found:
            error_match = found
    if error_match is not None:
        cpv = _strip_repo(error_match.group(1))
        phase = error_match.group(2)
        problem = _PHASE_CLASS_MAP.get(phase, ProblemClass.UNKNOWN)
        reason = _clip(error_match.group(0), _REASON_CAP)
        return Classification(
            problem_class=problem,
            failed_package=None if problem in _RESOLUTION_CLASSES else cpv,
            reason=reason,
        )
    reason = f"emerge exited {exit_code}; last output: {''.join(tail).strip()[-_TAIL_CAP:]}"
    return Classification(
        problem_class=ProblemClass.UNKNOWN,
        failed_package=failed_to_emerge,
        reason=_clip(reason, _REASON_CAP + _TAIL_CAP),
    )


def _finish_class(
    problem: ProblemClass,
    line: str,
    current_package: str | None,
    failed_to_emerge: str | None,
    tail: collections.deque[str],
) -> Classification:
    """Shape one classified marker line into a :class:`Classification`."""
    if (
        problem in (ProblemClass.FETCH, ProblemClass.DIGEST)
        and current_package is not None
        and _is_live_cpv(current_package)
    ):
        problem = ProblemClass.LIVE
    failed = None
    if problem not in _RESOLUTION_CLASSES:
        failed = failed_to_emerge or current_package
    return Classification(
        problem_class=problem,
        failed_package=failed,
        reason=_clip(line.strip(), _REASON_CAP),
    )


def _clip(text: str, cap: int) -> str:
    """Clip *text* to *cap* characters, marking the cut."""
    text = " ".join(text.split())
    return text if len(text) <= cap else text[: cap - 1] + "…"


# --- the seams the unit suite replaces ----------------------------------------------


def _spawn(command: list[str], env: dict[str, str]) -> subprocess.Popen[bytes]:
    """Spawn *command*, merging stderr into stdout; the unit suite replaces this.

    ``start_new_session=True`` makes the child its own process-group leader,
    which is what lets :func:`cancel_active` kill the whole tree — emerge
    plus its compilers — and not orphan the children (design decision 11).
    """
    return subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=env,
        start_new_session=True,
    )


def _count_news() -> NewsSnapshot:
    """Build the post-success unread-news snapshot; the unit suite replaces this.

    The seam delegates to :func:`news_snapshot.unread_snapshot` — the shared
    never-raise counter (design decision 12's pattern, issue #6) — whose
    failure never takes the runner thread down: the run's own outcome is
    already recorded.
    """
    return news_snapshot.unread_snapshot(context="after an install run")


def _scan_config_updates() -> ConfigUpdateSnapshot:
    """Build the post-success config-updates snapshot; the unit suite replaces this.

    Design decision 12's pattern — the same never-raise seam shape as
    :func:`_count_news`, whose counter is the shared
    :func:`news_snapshot.unread_snapshot`: a thin wrapper over
    :func:`mcp_gentoo.config_updates.build_config_update_snapshot` — the
    state-based scan of design decision 1 — whose failure never takes the
    run down: the builder degrades to ``unavailable`` with the reason itself.
    """
    return config_updates.build_config_update_snapshot()


def _enrich_targets(
    cpvs: tuple[str, ...],
) -> tuple[tuple[dict[str, Any], ...], tuple[str, ...]]:
    """The vdb slots and file snapshots for the parsed removal candidates.

    The unit suite replaces this. The real one reads through the same typed
    adapters behind the removal check — :func:`portage_read.removal_target_facts`
    for the slots and :func:`portage_files.list_package_files` for the file
    inventory (vdb CONTENTS plus runtime files), per package with the entries
    filtered to the candidate cpvs — so the depclean check record carries the
    entry shape of the uninstall check record (ADR 0025 decision 2,
    add-package-depclean design decision 6). A candidate whose listing fails
    degrades to a warning, never a silent drop: the leftover diff reports
    what the snapshot knows. The slot scan reads every installed CPV's
    dependency strings — the cost class the removal check already accepts —
    and runs on the runner thread after the resolve, where it is free.
    """
    entries: list[dict[str, Any]] = []
    warnings: list[str] = []
    facts = {fact.cpv: fact for fact in portage_read.removal_target_facts(cpvs)}
    by_cp: dict[str, list[str]] = {}
    split = portage_read.split_cpv
    for cpv in cpvs:
        cat, pkg, _ver, _rev = split(cpv)
        by_cp.setdefault(f"{cat}/{pkg}", []).append(cpv)
    snapshots: dict[str, list[portage_files.FileEntry]] = {}
    for cp in sorted(by_cp):
        wanted = set(by_cp[cp])
        result = portage_files.list_package_files(cp)
        if result.status is not portage_files.FilesStatus.FOUND:
            for cpv in by_cp[cp]:
                warnings.append(f"the file snapshot for {cpv} is unavailable: {result.reason}")
            continue
        for entry in result.entries:
            if entry.cpv in wanted and entry.status is not portage_files.EntryStatus.MISSING:
                snapshots.setdefault(entry.cpv, []).append(entry)
    for cpv in cpvs:
        fact = facts.get(cpv)
        slot: str | None
        if fact is None:
            slot = None
            warnings.append(f"{cpv}: no installed vdb entry — its slot is unknown")
        else:
            slot = fact.slot
        file_entries = snapshots.get(cpv, [])
        entries.append(
            {
                "cpv": cpv,
                "slot": slot,
                "file_count": len(file_entries),
                "file_size": sum(entry.size or 0 for entry in file_entries if entry.type != "dir"),
                "files": [
                    {"path": entry.path, "type": entry.type, "size": entry.size}
                    for entry in file_entries
                ],
            }
        )
    return tuple(entries), tuple(warnings)


def _signal_group(pid: int, sig: signal.Signals) -> None:
    """Signal the process *group* led by *pid*; the unit suite replaces this."""
    try:
        pgid = os.getpgid(pid)
    except (ProcessLookupError, PermissionError):
        return
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError) as exc:
        logger.warning("could not signal install process group %s: %s", pgid, exc)


def _pid_alive(pid: int) -> bool:
    """Whether *pid* still exists; the unit suite replaces this."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


# --- the run body -------------------------------------------------------------------


def _kill_sequence(pid: int) -> None:
    """SIGTERM the group, wait the grace, SIGKILL what is left (decision 11)."""
    _signal_group(pid, signal.SIGTERM)
    deadline = time.monotonic() + _KILL_GRACE_SECONDS
    while time.monotonic() < deadline and _pid_alive(pid):
        time.sleep(0.1)
    if _pid_alive(pid):
        _signal_group(pid, signal.SIGKILL)


def kill_group(pid: int) -> None:
    """The shutdown-side kill: bounded, and awaited to completion.

    The kill sequence's shape — SIGTERM the group, the grace, SIGKILL what is
    left (decision 11) — plus a bounded death confirmation, so the caller
    knows the group is dead when this returns (``interrupt-runs-on-shutdown``,
    ADR 0039). The waits are real sleeps: the shutdown awaits this through a
    thread offload (``asyncio.to_thread``), the ``cancel_active`` pattern —
    never on the event loop, which uvicorn's connection wait needs next.

    The difference from :func:`cancel_active`'s fire-and-forget half is the
    point: a daemon thread outliving the process is exactly the failure mode
    at shutdown, so the cleanup is the daemon's own and completes before the
    process exits.
    """
    _kill_sequence(pid)
    deadline = time.monotonic() + _KILL_CONFIRM_SECONDS
    while time.monotonic() < deadline and _pid_alive(pid):
        time.sleep(0.05)
    if _pid_alive(pid):
        logger.warning("process %s of an interrupted run is still alive after the kill", pid)


def _run(request: RunRequest) -> None:
    """The background body: spawn, read line by line, record the outcome.

    A spawn failure (emerge missing or unrunnable) is recorded as a failed
    run rather than raised into the void, so ``install_status`` reports the
    outcome either way. The output is read incrementally — never
    ``communicate()`` — because a full pipe buffer would stall emerge
    (design decision 10).
    """
    command = build_command(request)
    env = {**os.environ, "LC_ALL": "C"}
    try:
        process = _spawn(command, env)
    except OSError as exc:
        logger.error("could not start %s: %s", command[0], exc)
        install_state.record_outcome(
            RunOutcome.FAILED,
            problem_class=ProblemClass.UNKNOWN,
            reason=f"the emerge subprocess could not be started: {exc}",
        )
        _finalize_journal()
        return
    install_state.record_spawned(process.pid)
    run = install_state.status()
    if run is not None and run.outcome in (RunOutcome.CANCELLED, RunOutcome.INTERRUPTED):
        # The cancellation (or the shutdown interrupt) landed between the
        # claim and the spawn record — kill the child the caller could not
        # see yet.
        _kill_sequence(process.pid)
    current_package: str | None = None
    failed_to_emerge: str | None = None
    merged: list[str] = []
    capture = PlanCapture()
    depclean_capture = DepcleanCapture()
    planned_total: int | None = None
    tail: collections.deque[str] = collections.deque(maxlen=_TAIL_LINES)
    assert process.stdout is not None  # _spawn always pipes stdout
    for raw in process.stdout:
        line = strip_ansi(raw.decode("utf-8", errors="replace")).rstrip("\n")
        tail.append(line + "\n")
        # The captures read their grammars on every run: real runs never
        # print the merge list (trap 57), and only the depclean pretend's
        # output carries the classic removal block (trap 69) — the feeds
        # cost nothing and the notes/news notices ride along.
        capture.feed(line)
        depclean_capture.feed(line)
        emerging = _EMERGING_RE.search(line)
        if emerging:
            current_package = _strip_repo(emerging.group(3))
            planned_total = int(emerging.group(2))
            install_state.record_progress(
                state=RunState.BUILDING, current_package=current_package, clear_phase=True
            )
            continue
        unmerging = _UNMERGING_RE.search(line)
        if unmerging:
            # Only uninstall output carries this marker. Unmerge has no
            # per-package completion marker, so the list grows from the start
            # markers: it is what uninstall_status reports as the unmerged
            # packages, and on a completed run it is exactly the targets.
            unmerged = _strip_repo(unmerging.group(3))
            current_package = unmerged
            planned_total = int(unmerging.group(2))
            merged.append(unmerged)
            install_state.record_progress(
                state=RunState.UNMERGING,
                current_package=unmerged,
                clear_phase=True,
                merged=tuple(merged),
            )
            continue
        if _MERGING_RE.search(line):
            install_state.record_progress(state=RunState.BUILDING, phase=BuildPhase.MERGE)
            continue
        completed = _COMPLETED_RE.search(line)
        if completed:
            cpv = _strip_repo(completed.group(3))
            merged.append(cpv)
            state = RunState.BUILDING
            if planned_total is not None and len(merged) >= planned_total:
                state = RunState.FINISHING
            install_state.record_progress(state=state, merged=tuple(merged))
            continue
        for pattern, phase in _PHASE_MARKERS:
            if pattern.search(line):
                install_state.record_progress(phase=phase)
                break
        failed = _FAILED_TO_EMERGE_RE.search(line)
        if failed:
            failed_to_emerge = _strip_repo(failed.group(1))
            continue
        workdir = _WORKDIR_RE.search(line)
        if workdir and current_package is not None:
            install_state.record_progress(work_dir=(current_package, workdir.group(1)))
            continue
        build_log = _BUILD_LOG_RE.search(line)
        if build_log and current_package is not None:
            parent = os.path.dirname(os.path.dirname(build_log.group(1)))
            if parent:
                install_state.record_progress(work_dir=(current_package, parent))
    exit_code = process.wait() or 0
    logger.debug("%s exited %s", " ".join(command), exit_code)
    plan_fields: dict[str, Any] = {
        "plan": tuple(capture.entries),
        "blocks": tuple(capture.blocks),
        "totals": capture.totals,
        "resolution": capture.resolution,
        "notes": tuple(capture.notes),
        "news_notices": tuple(capture.news_notices),
    }
    if exit_code == 0:
        # Only pretend runs print the merge list (trap 57's captures): a
        # real run's completed list is the Completed markers, and nothing
        # substitutes for them when the format drifts — empty is honest.
        # For an uninstall run the same field carries the unmerged packages.
        depclean_field: DepcleanPlan | None = None
        if request.kind is RunKind.DEPCLEAN and request.pretend:
            # The planner's decision snapshot (add-package-depclean, design
            # decision 6): parse the classic removal block, then enrich
            # every candidate with its vdb slot and file inventory — the
            # vdb is intact here, and the journal record the gate reads is
            # finalized from this field.
            parsed = depclean_capture.plan()
            targets, warnings = _enrich_targets(parsed.cpvs)
            depclean_field = replace(parsed, targets=targets, warnings=tuple(warnings))
        install_state.record_outcome(
            RunOutcome.COMPLETED,
            merged=tuple(merged),
            depclean_plan=depclean_field,
            **plan_fields,
        )
        if (
            not request.pretend
            and request.kind is not RunKind.UNINSTALL
            and request.kind is not RunKind.DEPCLEAN
        ):
            # An uninstall or depclean run changes no tree, so it carries no
            # news snapshot (ADR 0025, add-package-depclean). The
            # config-updates snapshot rides the same condition: pretend runs
            # merge nothing, and the operator decision scopes it to
            # completed runs (design decision 1).
            install_state.record_news(_count_news())
            install_state.record_config_updates(_scan_config_updates())
    else:
        classified = _classified_lines(tail)
        classification = classify(
            classified,
            current_package=current_package,
            failed_to_emerge=failed_to_emerge,
            exit_code=exit_code,
            tail=tail,
        )
        if (
            request.kind in (RunKind.UNINSTALL, RunKind.DEPCLEAN)
            and classification.problem_class is ProblemClass.UNKNOWN
            and any(_UNMERGE_LOCK_RE.search(text) for text in classified)
        ):
            # A failed unmerge or depclean run whose closing text names the
            # database lock is the lock class, not the unknown fallback
            # (specs: uninstall_status, package-depclean).
            classification = Classification(
                problem_class=ProblemClass.LOCK,
                failed_package=classification.failed_package,
                reason=classification.reason,
            )
        install_state.record_outcome(
            RunOutcome.FAILED,
            problem_class=classification.problem_class,
            failed_package=classification.failed_package,
            reason=classification.reason,
            merged=tuple(merged),
            **plan_fields,
        )
    _finalize_journal()


def _classified_lines(tail: collections.deque[str]) -> list[str]:
    """The lines the failure classifier scans — the bounded tail, verbatim.

    The full output is not retained (a long build's stdout is megabytes);
    emerge's failure markers print in the run's closing sections, which the
    tail holds. The verified captures under
    ``tests/integration/fixtures/emerge-output/`` confirm marker positions.
    """
    return [line.rstrip("\n") for line in tail]


def _depclean_check_payload(run: InstallRun) -> dict[str, Any]:
    """The deferred depclean check record's terminal payload.

    On success the record carries the full decision snapshot: the enriched
    targets — cpv, slot, the file summary, and the uncapped file lists the
    leftover diff needs — plus portage's own summary block, notes, and raw
    lines (``status: ok`` is what the gate reads). A failed or cancelled
    planner run records the terminal result; the gate reads finished and
    successful records only, so it covers nothing either way (design
    decision 6, session-history's asynchronous planning-call duty).
    """
    if run.outcome is RunOutcome.COMPLETED:
        plan = run.depclean_plan
        return {
            "status": "ok",
            "kind": str(run.kind),
            "targets": [dict(target) for target in plan.targets] if plan else [],
            "summary": dict(plan.summary) if plan and plan.summary is not None else None,
            "notes": list(plan.notes) if plan else [],
            "raw_lines": list(plan.raw_lines) if plan else [],
            "warnings": list(plan.warnings) if plan else [],
            "elapsed": run.elapsed,
        }
    return {
        "status": str(run.outcome),
        "kind": str(run.kind),
        "problem_class": str(run.problem_class) if run.problem_class else None,
        "reason": run.reason,
        "elapsed": run.elapsed,
    }


def _finalize_journal() -> None:
    """Finalize the deferred session-journal record at the terminal outcome.

    Design decision 6: runner-side, exactly once (the journal's own
    ``finished`` flag is the dedup guard), targeting the initiating session
    even when it has closed, and never reactivating it. A journal that
    cannot be written never breaks the run's recorded outcome — the gap is
    logged (ADR 0002) and the record stays ``finished: false``, the
    documented "outcome unknown" signal.
    """
    reference = install_state.journal_reference()
    run = install_state.status()
    if reference is None or run is None or run.outcome is None:
        return
    session, record_id = reference
    payload: dict[str, Any]
    if run.kind is RunKind.DEPCLEAN and run.pretend:
        # The depclean check record is the decision the gate reads (design
        # decision 6): its terminal payload carries the enriched targets
        # with the file snapshots — the entry shape of the uninstall check
        # record — plus portage's own summary, notes, and raw lines.
        payload = _depclean_check_payload(run)
    else:
        payload = {
            "status": str(run.outcome),
            "kind": str(run.kind),
            "targets": list(run.targets),
            "pretend": run.pretend,
            "elapsed": run.elapsed,
        }
        if run.outcome is RunOutcome.COMPLETED:
            if run.kind in (RunKind.UNINSTALL, RunKind.DEPCLEAN):
                # The journal tells the truth about what the run did: an
                # uninstall or depclean run unmerged these packages, never
                # merged (ADR 0025, add-package-depclean).
                payload["unmerged"] = list(run.merged)
            else:
                payload["merged"] = list(run.merged)
                if run.pretend:
                    payload["plan"] = list(run.plan)
        elif run.outcome is RunOutcome.FAILED:
            payload["problem_class"] = str(run.problem_class) if run.problem_class else None
            payload["failed_package"] = run.failed_package
            payload["reason"] = run.reason
    try:
        session_journal.finalize_record(session, record_id, payload)
    except session_journal.SessionNotFound:
        logger.warning(
            "journal session %s is gone; install record %s stays unfinished", session, record_id
        )
    except (OSError, TypeError, ValueError) as exc:
        logger.warning("could not finalize install journal record %s: %s", record_id, exc)


def start_run(request: RunRequest) -> None:
    """Spawn the background thread for an already-claimed run.

    The handler layer has claimed the slot (:func:`install_state.try_begin`)
    and written the deferred journal record by the time this is called; the
    thread is a daemon so a stuck emerge never blocks interpreter exit.
    """
    thread = threading.Thread(target=_run, args=(request,), name=_THREAD_NAME, daemon=True)
    thread.start()
    logger.debug("started async %s run: %s", request.kind, ", ".join(request.targets))


def cancel_active() -> tuple[bool, int | None]:
    """Cancel the tracked run; return ``(cancelled, pid)``.

    Synchronous half: the state moves to ``cancelled`` before this returns,
    so ``install_status`` reports it immediately (design decision 11).
    Asynchronous half: a daemon thread signals the process group — SIGTERM,
    the grace period, SIGKILL — because the kill sequence must not block the
    caller. ``(False, None)`` when no run is active. A run whose pid is not
    recorded yet (the spawn window) is still cancelled: the runner checks
    the state right after recording the pid and kills then.
    """
    run = install_state.status()
    if run is None or not run.running:
        return (False, None)
    install_state.record_cancelled()
    pid = run.pid
    if pid is not None:
        thread = threading.Thread(
            target=_kill_sequence, args=(pid,), name=_THREAD_NAME + "-kill", daemon=True
        )
        thread.start()
    return (True, pid)
