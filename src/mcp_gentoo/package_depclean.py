"""The depclean tools: dependency cleaning on the two-phase removal contract.

The capability ``package-depclean`` (openspec change ``add-package-depclean``,
ADR 0030) cleans the host of packages the dependency graph no longer needs.
It is the removal capability's safety philosophy applied to a resolver-driven
operation (ADR 0025 continued):

- ``depclean_check`` starts the asynchronous ``emerge --depclean --pretend``
  planner run — the resolver's own answer, with every upstream protection
  (world, system, bdeps defaults) already baked into the list. The host is
  never changed; the journal write is the recording duty, not an
  environment mutation. The runner parses the classic removal block (trap
  69 — never the merge list), enriches every candidate with its vdb slot and
  file inventory, and finalizes the check record with the full decision
  snapshot; ``depclean_status`` reports the parsed list while it resolves.
- ``depclean`` takes **no package arguments** — depclean is a global
  operation whose target set is the resolver's answer, not a list the caller
  provides. It removes exactly the set the most recent finished-and-
  successful check record covers, via ``emerge --unmerge``: the list the
  operator saw is the list that is removed (structural approval, ADR 0025's
  principle). The latest-record gate refuses with ``check_required`` — an
  older successful record does not cover a later failed one, because the
  operator approves the set they saw last. The tree can change between
  check and run: targets are revalidated (``not_installed``), and a package
  that *became* needed is the accepted staleness — check again when the tree
  moved. Protecting a package from cleaning is the native world-set
  operation (``emerge --noreplace <atom>``), not a tool argument.
- ``depclean_status`` is the pollable window for both phases: the planner's
  paginated removal list with portage's own summary, notes, and raw lines;
  the executor's unmerged list and the leftover-file diff against the
  check's journal snapshot — leftovers go to the operator, and each
  confirmed path is removed with ``delete_path`` under the protection
  model, never automatically.

The runs share the single slot with install, update, pretend, and uninstall
runs; the jobs gate does not apply to either phase — the planner compiles
nothing and unmerge compiles nothing (the ``package-installation`` delta
records it). The depclean journal records read only ``depclean_check``
entries: the two removal capabilities' coverage never crosses over.

Failure classification stays minimal (design decision 8): ``lock`` when the
database lock killed the run, ``unknown`` otherwise — both verified abort
classes (set-configuration errors, unresolved dependencies after tree
drift) exit 1 before any removal list and surface their raw lines under
``unknown`` (trap 71). Unrecognized markers and reasons surface raw, never
dropped (query-conventions).
"""

from __future__ import annotations

import logging
import os
import stat as stat_module
import time
from typing import TYPE_CHECKING, Any

from mcp_types import ToolAnnotations

from mcp_gentoo import (
    install_runner,
    install_state,
    interrupted_runs,
    portage_read,
    session_journal,
    sync_state,
    timestamps,
)
from mcp_gentoo.install_runner import RunRequest
from mcp_gentoo.install_state import InstallRun, RunKind, RunOutcome
from mcp_gentoo.query_args import resolve_page
from mcp_gentoo.tool_registry import register_tools

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

CHECK_TOOL = "depclean_check"
DEPCLEAN_TOOL = "depclean"
STATUS_TOOL = "depclean_status"
"""The tool names the journal records carry (query-conventions)."""

CHECK_REQUIRED = "check_required"
NOT_INSTALLED = "not_installed"
"""The refusal vocabulary this capability adds to the existing conventions.

``no_active_session``, ``sync_in_progress``, and ``install_in_progress``
are the existing conventions' codes (query-conventions); ``check_required``
and ``not_installed`` carry the same codes and meanings as the removal
capability's — the gate reads this capability's own records, and the
revalidation guards this capability's own run.
"""

NOOP = "noop"
"""The non-started answer when the checked set is empty: an answer, not a
refusal — the record exists and succeeded, there is simply nothing to
unmerge."""

READ_ONLY = ToolAnnotations(read_only_hint=True)
"""The annotations of the check and status tools: the host is never changed
(the check's journal write is the recording duty, not an environment
mutation)."""

DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True)
"""The annotations of ``depclean``: it removes packages."""

HISTORY_HINT = (
    "the run is in progress — for the interval's history (what the run has "
    "unmerged since the last poll), call package_uninstall_history windowed "
    "on observed_at"
)
"""The running payload's guidance: the interval lives in the emerge log,
reported by ``package_uninstall_history`` (the executor unmerges). Guidance
text, not a spec requirement (design decision 3 of
``add-status-observed-at``); it rides the executor's ``running`` only — the
planner unmerges nothing (decision 4)."""


def _iso(epoch: float | None) -> str | None:
    """Render an epoch as host-local ISO-8601 with offset, the project's
    timestamp convention (the ``install_status`` and ``uninstall_status``
    helper, mirrored)."""
    if epoch is None:
        return None
    return timestamps.format_local(epoch)


def _check_entries(session: str) -> list[dict[str, Any]]:
    """The session's ``depclean_check`` records, in journal order — every
    start, finished or not. The gate reads the most recent one; a record
    that never finished carries no decision (the journal's own ``finished``
    flag is the signal), and a refused start records nothing at all."""
    try:
        calls = session_journal.read_calls(session)
    except session_journal.SessionNotFound:
        return []
    return [
        entry
        for entry in calls.values()
        if isinstance(entry, dict) and entry.get("tool") == CHECK_TOOL
    ]


def _busy_payload(busy: install_state.ActiveRun) -> dict[str, Any]:
    """The ``install_in_progress`` refusal naming whatever holds the slot —
    the install and removal handlers' shape, mirrored: the holder's ``kind``
    is what tells the caller which status tool to poll."""
    if busy.orphaned:
        return {
            "status": install_state.INSTALL_IN_PROGRESS,
            "orphaned": True,
            "pid": busy.pid,
            "reason": (
                "the emerge process of a run started by a previous daemon "
                f"instance is still alive (pid {busy.pid}); its outcome is "
                "unknown — the status tool of its kind reports it as orphaned, "
                "and the process must be stopped before another run can start"
            ),
        }
    return {
        "status": install_state.INSTALL_IN_PROGRESS,
        "kind": str(busy.kind) if busy.kind is not None else None,
        "targets": list(busy.targets),
        "pretend": busy.pretend,
        "elapsed": busy.elapsed,
        "reason": install_state.INSTALL_IN_PROGRESS_REASON,
    }


def _record_deferred(
    tool: str, parameters: dict[str, Any], started: dict[str, Any], session: str
) -> None:
    """Write the start call's deferred journal record and attach it to the
    run — the install handler's convention, mirrored: a session that lapsed
    in between reports the audit gap in the response and the log, never
    silent; a record that could not be written leaves the run standing."""
    try:
        record_id = session_journal.record_success(
            tool, parameters, started, session=session, finished=False
        )
    except session_journal.SessionNotFound:
        started["audit_recorded"] = False
        started["audit_error"] = "the session lapsed before the record was written"
        logger.warning("%s started with no journal session; gap reported", tool)
        return
    if record_id is None:
        started["audit_recorded"] = False
        started["audit_error"] = "the journal write failed"
        logger.warning("%s journal write failed; the gap is in the response", tool)
        return
    install_state.attach_journal(session, record_id)


# --- the planner ------------------------------------------------------------------------


@session_journal.session_gated
def handle_depclean_check(with_bdeps: bool = False) -> dict[str, Any]:
    """Plan the dependency cleaning: start the asynchronous
    ``emerge --depclean --pretend`` run and answer ``started`` immediately.

    **This is the planning half of the two-phase contract: poll
    ``depclean_status`` for the parsed removal list, present it to the
    operator, and let them decide** — ``depclean`` then removes exactly the
    set this check's journal record covers. The planner run merges and
    unmerges nothing: the host is never changed, and the journal write is
    the recording duty that feeds the ``depclean`` gate, not an environment
    mutation — which is also why the check requires an active session.

    The removal list is the resolver's own answer: world and system members
    are kept by depclean itself, and a package in ``package.provided`` is
    kept while it is in world (the preamble's contrary claim is not the
    observed behavior — trap 73). To protect a specific package, add it to
    the world set (``emerge --noreplace <atom>``) and check again.

    Args:
        with_bdeps: Pass ``--with-bdeps=y`` to the planner run. The default
            (false) is portage-as-is: on the verified Portage (3.0.83) the
            depclean default already accounts for build dependencies, so
            the flag changes nothing there (trap 72).

    Returns:
        A JSON-compatible dict with ``status`` (``started``,
        ``no_active_session``, ``sync_in_progress``, or
        ``install_in_progress``), ``reason``, and — when started — ``kind``,
        ``pretend``, and ``with_bdeps``.
    """
    session = session_journal.active_session()
    guard = sync_state.guard_response()
    if guard is not None:
        return guard
    busy = install_state.try_begin(RunKind.DEPCLEAN, (), True, {"with_bdeps": with_bdeps})
    if busy is not None:
        return _busy_payload(busy)

    started: dict[str, Any] = {
        "status": "started",
        "kind": "depclean",
        "pretend": True,
        "with_bdeps": with_bdeps,
        "reason": (
            "the depclean check started in the background; poll depclean_status "
            "for the parsed removal list — it is the decision depclean acts on"
        ),
    }
    _record_deferred(CHECK_TOOL, {"with_bdeps": with_bdeps}, started, session)
    install_runner.start_run(
        RunRequest(kind=RunKind.DEPCLEAN, targets=(), pretend=True, with_bdeps=with_bdeps)
    )
    return started


# --- the executor -------------------------------------------------------------------------


@session_journal.session_gated
def handle_depclean() -> dict[str, Any]:
    """Remove the checked set by starting an asynchronous ``emerge --unmerge``
    run and answering ``started`` immediately.

    **The removal is global — this tool takes no package arguments.** Depclean
    is a global operation: its target set is the resolver's answer at check
    time, so the run unmerges exactly the packages the most recent finished-
    and-successful ``depclean_check`` record covers — the list the operator
    saw is the list that is removed. Without such a record the call refuses
    with ``check_required`` (an older successful record does not cover a
    later failed one: the operator approves the set they saw last).

    The tree can change between check and run: every target is revalidated
    as still installed (``not_installed`` otherwise — re-run the check), and
    a package that *became* needed in between is the accepted staleness —
    check again when the tree moved. **To protect a package from the
    cleaning, add it to the world set (``emerge --noreplace <atom>``) and
    check again** — that is the native workflow, not a tool argument.

    The run shares the single slot with install, update, pretend, and
    uninstall runs (a start while one runs reports ``install_in_progress``,
    naming the holder); the jobs gate does not apply — unmerge compiles
    nothing. Poll ``depclean_status`` for the outcome and the leftover-file
    report: the unmerge removes every recorded file, but whatever CONTENTS
    never recorded survives on disk — present those leftovers to the
    operator and remove each confirmed path with ``delete_path``.

    Returns:
        A JSON-compatible dict with ``status`` (``started``, ``noop``,
        ``no_active_session``, ``sync_in_progress``, ``check_required``,
        ``not_installed``, or ``install_in_progress``), ``reason``, and —
        when started — ``kind`` and ``targets``; on ``noop`` the check's
        summary block.
    """
    session = session_journal.active_session()
    guard = sync_state.guard_response()
    if guard is not None:
        return guard

    # The gate: the most recent depclean_check record must be finished and
    # successful — its targets are the run's targets, full stop.
    entries = _check_entries(session)
    if not entries:
        return {
            "status": CHECK_REQUIRED,
            "reason": (
                "the session's journal carries no depclean check record — run "
                "depclean_check first, poll depclean_status for the parsed "
                "removal list, and let the operator decide"
            ),
        }
    latest = entries[-1]
    if not latest.get("finished"):
        return {
            "status": CHECK_REQUIRED,
            "reason": (
                "the most recent depclean check is still running — poll "
                "depclean_status for its parsed removal list before deciding"
            ),
        }
    result = latest.get("result")
    if not isinstance(result, dict) or result.get("status") != "ok":
        detail = ""
        if isinstance(result, dict) and result.get("reason"):
            detail = f" ({result['reason']})"
        return {
            "status": CHECK_REQUIRED,
            "reason": (
                "the most recent depclean check failed"
                + detail
                + " — fix the problem and check again; an older successful record "
                "does not cover: the operator approves the set they saw last"
            ),
        }

    targets = [
        target
        for target in (result.get("targets") or [])
        if isinstance(target, dict) and target.get("cpv")
    ]
    if not targets:
        return {
            "status": NOOP,
            "reason": "the check found nothing to remove — the host is already clean",
            "summary": result.get("summary"),
        }
    cpvs = tuple(str(target["cpv"]) for target in targets)

    # The revalidation: the check record can be stale, and unmerging a
    # package that vanished is not what the operator approved.
    for cpv in cpvs:
        if not portage_read.installed_matches(f"={cpv}"):
            return {
                "status": NOT_INSTALLED,
                "package": cpv,
                "reason": (
                    f"{cpv!r} matches no installed version — the check record "
                    "can be stale; re-run depclean_check"
                ),
            }

    busy = install_state.try_begin(RunKind.DEPCLEAN, cpvs, False)
    if busy is not None:
        return _busy_payload(busy)

    started: dict[str, Any] = {
        "status": "started",
        "kind": "depclean",
        "targets": list(cpvs),
        "reason": (
            "the depclean unmerge run started in the background; poll "
            "depclean_status for its progress, the unmerged list, and the "
            "leftover-file report"
        ),
    }
    _record_deferred(DEPCLEAN_TOOL, {}, started, session)
    install_runner.start_run(RunRequest(kind=RunKind.DEPCLEAN, targets=cpvs, pretend=False))
    return started


# --- the status window ----------------------------------------------------------------------

_LEFTOVER_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
"""Completed executor runs' leftover reports, keyed by the journal reference
and the run's identity — the diff is computed once, not per poll (the
removal capability's cache, mirrored). Daemon-local; a restart recomputes
from the journal, which is the source of truth."""


def _snapshot_files(session: str | None, cpvs: set[str]) -> dict[str, list[dict[str, Any]]]:
    """The check snapshots' file entries per CPV — the union over the
    session's ``depclean_check`` records, first entry per path winning (the
    removal capability's reader over its own records, mirrored). ``None``
    session (a restart lost the reference) yields nothing: the leftovers
    then read as none, and the reason says the snapshot was unavailable."""
    if session is None:
        return {}
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for entry in _check_entries(session):
        if not entry.get("finished"):
            continue
        result = entry.get("result")
        if not isinstance(result, dict) or result.get("status") != "ok":
            continue
        for target in result.get("targets", ()):
            if not isinstance(target, dict):
                continue
            cpv = str(target.get("cpv", ""))
            if cpv not in cpvs:
                continue
            bucket = out.setdefault(cpv, {})
            for file_entry in target.get("files", ()):
                if isinstance(file_entry, dict):
                    bucket.setdefault(str(file_entry.get("path")), file_entry)
    return {cpv: list(paths.values()) for cpv, paths in out.items()}


def _compute_leftovers(session: str | None, run: InstallRun) -> dict[str, Any]:
    """Diff the check snapshot against the disk: the files of the unmerged
    packages that still exist. ``merged`` is the acted-on list (the
    Unmerging markers); a completed run whose markers drifted falls back to
    the targets, so the diff still reports what should be gone. The removal
    capability's computation, mirrored over this capability's records."""
    acted = set(run.merged) or set(run.targets)
    snapshot = _snapshot_files(session, acted)
    files: list[dict[str, Any]] = []
    for cpv in sorted(snapshot):
        for entry in sorted(snapshot[cpv], key=lambda item: str(item.get("path"))):
            path = str(entry.get("path"))
            try:
                info = os.lstat(path)
            except OSError:
                continue  # gone — exactly what the unmerge was supposed to do
            is_dir = stat_module.S_ISDIR(info.st_mode)
            files.append(
                {
                    "cpv": cpv,
                    "path": path,
                    "size": None if is_dir else info.st_size,
                    "directory": is_dir,
                }
            )
    files.sort(key=lambda item: (str(item["cpv"]), str(item["path"])))
    by_package: list[dict[str, Any]] = []
    for cpv in sorted(acted):
        owned = [item for item in files if item["cpv"] == cpv]
        by_package.append(
            {
                "cpv": cpv,
                "count": len(owned),
                "size": sum(item["size"] or 0 for item in owned),
            }
        )
    return {
        "total": len(files),
        "total_size": sum(item["size"] or 0 for item in files),
        "by_package": by_package,
        "files": files,
        "snapshot_available": session is not None and bool(snapshot),
    }


def handle_depclean_status(offset: int = 0, limit: int | None = None) -> dict[str, Any]:
    """Report the current or most recent depclean run — the pull-style
    window into both phases, and the only status that reads depclean runs
    (``install_status`` may surface one by kind; ``uninstall_status`` never
    does).

    Read only toward the host and the journal. States: ``idle`` before any
    depclean run; ``running`` with the coarse state (``resolving`` through
    the planner, ``unmerging`` per package on the executor); ``completed`` —
    on the planner run, the parsed removal list (paginated, in depclean's
    own removal order) with portage's own summary block, the ``!!!`` notes,
    and the raw lines; on the executor run, the ``unmerged`` package list
    and the leftover report — the diff of the check's journal snapshot
    against the disk, so it survives a daemon restart; ``failed`` with the
    classified problem (``lock`` when the database lock killed it,
    ``unknown`` otherwise — the reason carries emerge's own raw lines);
    ``cancelled``; ``interrupted`` — a run the previous daemon's shutdown
    terminated, reported from its finalized journal record until a new run
    replaces it, with the recovery line; or ``orphaned`` with the surviving
    pid.

    A planner run's removal list is the decision ``depclean`` acts on:
    **present it to the operator and let them decide**. A completed
    executor run's leftover report lists the files that survived the
    unmerge — whatever CONTENTS never recorded. **Present them to the
    operator and ask what to do with them before removing anything**; each
    confirmed path goes through ``delete_path``, which carries the
    protection model and its own audit entry.

    Every response carries ``observed_at`` — the server's clock at the
    response moment, in every state, usable verbatim as a history window
    bound. While the executor run is ``running`` the payload carries a
    ``history_hint``: the interval's history lives in the emerge log and
    ``package_uninstall_history`` reports it. The poll loop: report the
    current state, and window the history tool between the previous poll's
    ``observed_at`` and this one — bootstrap the first window from
    ``started_at``. Caveats: the package being unmerged may read
    ``failed: true`` in the history until its completion line lands — this
    status is authoritative for the run's state; the log is host-wide, so
    an operator's direct emerge falls inside the window too, and its lines
    may lag slightly. The planner run unmerges nothing, so its ``running``
    payload carries no hint.

    Args:
        offset: The removal-list or leftover-file page's starting offset
            (query-conventions).
        limit: The page size (the server-configured default — 64 in
            the shipped configuration — when omitted).

    Returns:
        A JSON-compatible dict with ``status`` (one of the states above,
        or ``invalid_page`` when the pagination arguments are outside
        their domain), ``observed_at`` (the server's clock at the response
        moment), ``kind``, ``pretend``, ``targets``, ``started_at``,
        ``elapsed``, and the state-specific fields — ``removals``/
        ``summary``/``notes``/``raw_lines`` on a completed planner run,
        ``unmerged`` and the paginated ``leftovers`` on a completed
        executor run; an ``interrupted`` report carries ``interrupted_at``
        and the ``recovery`` line instead.
    """
    limit, refusal = resolve_page(offset, limit)
    if refusal is not None:
        return {"status": refusal[0], "reason": refusal[1]}
    observed_at = timestamps.format_local(time.time())
    run = install_state.status()
    if run is None or run.kind is not RunKind.DEPCLEAN:
        if run is None:
            pid = install_state.orphan_pid()
            if pid is not None:
                return {
                    "status": "orphaned",
                    "observed_at": observed_at,
                    "pid": pid,
                    "reason": (
                        "the emerge process of a run started by a previous daemon "
                        f"instance is still alive (pid {pid}); its outcome is unknown "
                        "— no run can start until that process is stopped"
                    ),
                }
            interrupted = interrupted_runs.slot_report((str(RunKind.DEPCLEAN),), observed_at)
            if interrupted is not None:
                return interrupted
            return {
                "status": "idle",
                "observed_at": observed_at,
                "reason": "no depclean run has been started since the daemon started",
            }
        return {
            "status": "idle",
            "observed_at": observed_at,
            "reason": (
                f"the run slot holds a {run.kind} run — the status tool of that "
                "kind reports it; no depclean run is active or most recent"
            ),
        }
    payload: dict[str, Any] = {
        "observed_at": observed_at,
        "kind": "depclean",
        "pretend": run.pretend,
        "targets": list(run.targets),
        "started_at": _iso(run.started_at),
        "elapsed": run.elapsed,
    }
    if run.outcome is None:
        payload["status"] = "running"
        payload["state"] = str(run.state)
        if run.pretend:
            payload["reason"] = "the check resolves — the parsed removal list appears on completion"
        else:
            payload["current_package"] = run.current_package or "unknown"
            payload["history_hint"] = HISTORY_HINT
        return payload
    payload["finished_at"] = _iso(run.finished_at)
    if run.outcome is RunOutcome.COMPLETED:
        if run.pretend:
            payload["status"] = "completed"
            plan = run.depclean_plan
            entries = [
                {key: value for key, value in target.items() if key != "files"}
                for target in (plan.targets if plan else ())
            ]
            payload["removals"] = {
                "entries": entries[offset : offset + limit],
                "total": len(entries),
                "offset": offset,
                "limit": limit,
            }
            payload["summary"] = plan.summary if plan else None
            payload["notes"] = list(plan.notes) if plan else []
            payload["raw_lines"] = list(plan.raw_lines) if plan else []
            payload["warnings"] = list(plan.warnings) if plan else []
            if not entries:
                payload["reason"] = (
                    "the check found nothing to remove — the host is already clean; "
                    "depclean would start nothing"
                )
            else:
                payload["reason"] = (
                    "the removal list above is the resolver's answer — present it "
                    "to the operator; depclean removes exactly this set"
                )
            return payload
        payload["status"] = "completed"
        payload["unmerged"] = list(run.merged)
        journal = install_state.journal_reference()
        session, record_id = journal if journal is not None else (None, None)
        key = (session, record_id, tuple(run.targets), run.finished_at)
        report = _LEFTOVER_CACHE.get(key)
        if report is None:
            report = _compute_leftovers(session, run)
            _LEFTOVER_CACHE[key] = report
        payload["leftovers"] = {
            "total": report["total"],
            "total_size": report["total_size"],
            "by_package": report["by_package"],
            "files": report["files"][offset : offset + limit],
            "offset": offset,
            "limit": limit,
            "snapshot_available": report["snapshot_available"],
        }
        if report["total"]:
            payload["reason"] = (
                f"{report['total']} file(s) belonging to the removed packages survived "
                "the unmerge — present the leftover files to the operator and ask "
                "what to do with them; remove each confirmed path with delete_path"
            )
        elif not report["snapshot_available"]:
            payload["reason"] = (
                "the unmerge completed, but the check's file snapshot is unavailable "
                "(no journal reference) — the leftovers cannot be reported"
            )
        else:
            payload["reason"] = (
                "the unmerge completed and every snapshotted file is gone — nothing "
                "survived to clean up"
            )
    elif run.outcome is RunOutcome.FAILED:
        payload["status"] = "failed"
        payload["problem_class"] = (
            str(run.problem_class) if run.problem_class is not None else "unknown"
        )
        payload["failed_package"] = run.failed_package
        payload["reason"] = run.reason
        if run.pretend:
            payload["next_step"] = (
                "the reason carries emerge's own lines; fix the problem and run "
                "depclean_check again — it re-resolves from the current tree"
            )
        else:
            payload["next_step"] = (
                "the reason carries emerge's own lines; fix the problem and restart — "
                "re-run depclean_check first if the tree may have changed, and a "
                "partial unmerge is repaired by the same restart"
            )
    elif run.outcome is RunOutcome.INTERRUPTED:
        payload["status"] = "interrupted"
        payload["reason"] = interrupted_runs.INTERRUPTED_REASON
        payload["recovery"] = interrupted_runs.PACKAGE_RECOVERY
    else:
        payload["status"] = "cancelled"
        payload["reason"] = (
            "the run was stopped by an operator command (cancel_install); the kill "
            "is best effort — re-run depclean_check and restart to finish the "
            "cleaning"
        )
    return payload


def register(server: MCPServer[None]) -> None:
    """Register the depclean tools on *server*."""
    register_tools(server, _TOOL_HANDLERS)


_TOOL_HANDLERS: tuple[tuple[str, Any, ToolAnnotations], ...] = (
    (CHECK_TOOL, handle_depclean_check, READ_ONLY),
    (DEPCLEAN_TOOL, handle_depclean, DESTRUCTIVE),
    (STATUS_TOOL, handle_depclean_status, READ_ONLY),
)
"""Each depclean tool's client-facing name, handler, and annotations."""

TOOL_NAMES: tuple[str, ...] = tuple(name for name, _, _ in _TOOL_HANDLERS)
"""The MCP tool names clients see."""
