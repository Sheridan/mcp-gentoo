"""The installation tools (capability: ``package-installation``).

The handler layer of the installation run model (ADR 0024): validate,
guard, claim the single run slot, journal the deferred record, and hand the
claimed :class:`~mcp_gentoo.install_runner.RunRequest` to the runner. The
tool descriptions — the handler docstrings — are the client-facing contract,
including the operator-only gates the authorization spec leaves textual:
the API is not partitioned by scope, so ``cancel_install`` and the
``emptytree`` flag say "only upon an explicit operator command" in their
descriptions and the prompts reinforce it.

The pre-launch guard order is deterministic and documented: target
validation (``invalid_atom`` / ``invalid_set``) → the ``update_required``
set guard → session gate (real runs only) → sync guard →
``EMERGE_DEFAULT_OPTS`` jobs gate (real runs only) → slot claim. The jobs
gate runs before the claim so a refusal never leaves the slot taken.

Every handler docstring is what MCP clients see as the tool description —
one source of truth for both (the project's registration convention).
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

from mcp_types import ToolAnnotations

from mcp_gentoo import (
    emerge_plan,
    install_runner,
    install_state,
    interrupted_runs,
    portage_read,
    portage_sets,
    session_journal,
    sync_state,
    timestamps,
)
from mcp_gentoo.config_updates import ConfigUpdateSnapshot, ConfigUpdateSnapshotStatus
from mcp_gentoo.install_runner import RunRequest
from mcp_gentoo.install_state import ActiveRun, RunKind
from mcp_gentoo.sync_state import NewsSnapshot, NewsSnapshotStatus
from mcp_gentoo.tool_registry import register_tools

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

INSTALL_IN_PROGRESS = install_state.INSTALL_IN_PROGRESS
PARALLEL_JOBS_UNSUPPORTED = "parallel_jobs_unsupported"
INVALID_SET = "invalid_set"
INVALID_ATOM = "invalid_atom"
UPDATE_REQUIRED = "update_required"
NO_ACTIVE_RUN = "no_active_run"
"""The refusal vocabulary of the installation tools (query-conventions)."""

MUTATING = ToolAnnotations(read_only_hint=False, destructive_hint=False)
"""The annotations of the start tool: host mutations, nothing destroyed."""

DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True)
"""The annotations of ``cancel_install``: it kills a running process group."""

READ_ONLY = ToolAnnotations(read_only_hint=True)
"""The annotations of ``install_status``: strictly read-only (ADR 0024)."""

HISTORY_HINT = (
    "the run is in progress — for the interval's history (what the run has "
    "merged since the last poll), call package_install_history windowed on "
    "observed_at"
)
"""The running payload's guidance: the interval lives in the emerge log,
reported by ``package_install_history``. Guidance text, not a spec
requirement (design decision 3 of ``add-status-observed-at``); it rides the
real runs' ``running`` only — a pretend run merges nothing (decision 4)."""

_REPORTED_KINDS = (str(RunKind.INSTALL), str(RunKind.UPDATE), str(RunKind.DEPCLEAN))
"""The kinds ``install_status`` reports — the interrupted-run pointer is
consulted for exactly these (an uninstall run belongs to
``uninstall_status`` alone, and the pointer names one slot run)."""


def _iso(epoch: float | None) -> str | None:
    """Render an epoch as host-local ISO-8601 with offset, the project's
    timestamp convention (``local-time-convention``)."""
    if epoch is None:
        return None
    return timestamps.format_local(epoch)


# --- the pre-launch guards ------------------------------------------------------------


def _parallel_jobs_in(opts: str | None) -> bool:
    """Whether ``EMERGE_DEFAULT_OPTS`` enables emerge-level parallelism — pure.

    The gate's judgment, token by token: ``--jobs=N`` with N greater than
    one, ``-jN`` likewise, and a bare ``--jobs``/``-j`` — which the man page
    defines as *unbounded* parallelism, with or without a following count
    token. ``MAKEOPTS`` is not this string and is not emerge-level
    parallelism (design decision 4). The scan is a guard, not a shell
    parser: quoting edge cases in a hand-written option value are documented
    limitations, and anything unrecognized-shaped counts as parallel —
    refusing is the safe direction for a gate.
    """
    if not opts:
        return False
    tokens = opts.split()
    for index, token in enumerate(tokens):
        if token in ("--jobs", "-j"):
            following = tokens[index + 1] if index + 1 < len(tokens) else None
            if following is not None and following.isdigit():
                return int(following) > 1
            return True  # bare: unbounded per the man page
        if token.startswith("--jobs="):
            value = token.split("=", 1)[1]
            return not value.isdigit() or int(value) > 1
        if token.startswith("-j") and len(token) > 2 and token[2:].isdigit():
            return int(token[2:]) > 1
    return False


def _parallel_jobs_refusal(opts: str | None) -> dict[str, Any] | None:
    """The ``parallel_jobs_unsupported`` refusal, or ``None`` when clean."""
    if not _parallel_jobs_in(opts):
        return None
    return {
        "status": PARALLEL_JOBS_UNSUPPORTED,
        "reason": (
            f"EMERGE_DEFAULT_OPTS carries {opts!r}, which enables emerge-level "
            "parallelism; this service runs installs and updates with a single "
            "build job — remove the --jobs or -j option, or set --jobs=1 in the "
            "host's make.conf, then retry. Ask the operator before changing "
            "host configuration."
        ),
    }


def _busy_payload(busy: ActiveRun) -> dict[str, Any]:
    """The ``install_in_progress`` refusal naming whatever holds the slot."""
    if busy.orphaned:
        return {
            "status": INSTALL_IN_PROGRESS,
            "orphaned": True,
            "pid": busy.pid,
            "reason": (
                "the emerge process of a run started by a previous daemon "
                f"instance is still alive (pid {busy.pid}); its outcome is "
                "unknown — install_status reports it as orphaned, and the "
                "process must be stopped before another run can start"
            ),
        }
    return {
        "status": INSTALL_IN_PROGRESS,
        "kind": str(busy.kind) if busy.kind is not None else None,
        "targets": list(busy.targets),
        "pretend": busy.pretend,
        "elapsed": busy.elapsed,
        "reason": install_state.INSTALL_IN_PROGRESS_REASON,
    }


def _prelaunch(pretend: bool) -> dict[str, Any] | None:
    """The refusal payload when a start must not proceed, else ``None``.

    Order: the session gate (real runs only — a pretend run changes nothing
    and needs no session), the sync guard (the tree is being modified), the
    jobs gate (real runs only — pretend merges nothing). The slot claim is
    deliberately last, so no refusal leaves the slot taken.
    """
    # The session gate stays inline: @session_gated is the standard form, but
    # it would gate pretend runs too — a pretend run changes nothing and needs
    # no session (design decision 6 of ``extract-session-guard-preamble``).
    if not pretend and session_journal.current_session() is None:
        return session_journal.refusal()
    guard = sync_state.guard_response()
    if guard is not None:
        return guard
    if not pretend:
        refusal = _parallel_jobs_refusal(portage_read.get_emerge_default_opts())
        if refusal is not None:
            return refusal
    return None


def _start(
    tool: str, parameters: dict[str, Any], request: RunRequest, echo: dict[str, Any]
) -> dict[str, Any]:
    """Guard, claim, journal, and spawn — the shared body of the start tool.

    The echo doubles as the run's recorded flags: ``try_begin`` stores them
    on the tracked run, so ``install_status`` can report the scope a run
    started with.
    """
    refusal = _prelaunch(request.pretend)
    if refusal is not None:
        return refusal
    busy = install_state.try_begin(request.kind, request.targets, request.pretend, echo)
    if busy is not None:
        return _busy_payload(busy)
    started: dict[str, Any] = {
        "status": "started",
        "kind": str(request.kind),
        "targets": list(request.targets),
        "pretend": request.pretend,
        **echo,
        "reason": (
            f"the {str(request.kind)}{' (pretend)' if request.pretend else ''} run "
            "started in the background; poll install_status for its progress"
        ),
    }
    if not request.pretend:
        session = session_journal.current_session()
        if session is None:
            # The gate passed a moment ago and the session lapsed in between:
            # the run stands (the caller's intent is explicit), the audit gap
            # is logged, never silent — the record_success convention.
            logger.warning("%s started outside a session; no journal record", tool)
        else:
            record_id = session_journal.record_success(
                tool, parameters, started, session=session, finished=False
            )
            if record_id is not None:
                install_state.attach_journal(session, record_id)
    install_runner.start_run(request)
    return started


# --- the handlers -----------------------------------------------------------------------


def handle_install_packages(
    targets: list[str],
    update: bool = False,
    deep: bool = False,
    newuse: bool = False,
    changed_use: bool = False,
    with_bdeps: bool = False,
    emptytree: bool = False,
    noreplace: bool = True,
    add_to_world: bool = True,
    pretend: bool = False,
) -> dict[str, Any]:
    """Install or upgrade packages by starting an asynchronous emerge run over atoms and sets, answering at once.

    Starts ``emerge`` in the background for one or more targets and answers
    ``started`` immediately — poll ``install_status`` for progress, the
    current package, and the outcome. A target is a bare package atom
    (``category/package`` and the Portage atom forms the query conventions
    accept) or an ``@``-prefixed set name (``@world``, ``@selected``,
    ``@system``, or a user set — ``list_sets`` shows what the host carries;
    the ``@`` is what identifies a set). Mixed lists are allowed. A set
    target requires ``update: true`` — without it the call is refused with
    ``update_required``, because ``emerge`` against a set without
    ``--update`` merges nothing on a healthy host and the run would
    complete with an empty list that reads as a success.

    The run fails fast: emerge stops at the first problem, and the status
    reports the classified problem, the failed package, and the marker
    reason; diagnose with ``package_install_work_files`` and the filesystem
    tools, fix with the configuration tools (keywords, masks, USE flags,
    licenses), and restart the same call — already-merged atoms are skipped
    (``noreplace``), so a restart only builds what is missing. Only one run
    (install, update, or pretend) is active at a time; a start while one
    runs reports ``install_in_progress``. Real runs require an active
    session and are journaled.

    The base run is a plain install of the targets — every scope flag
    defaults false, and false means the flag is absent and the host default
    applies. The canonical deep update is ``update``+``deep``+``newuse``
    (emerge's ``-uDN``); name the scope explicitly.

    Args:
        targets: One or more targets — bare package atoms (query
            conventions) and/or ``@``-prefixed set names.
        update: Upgrade the targets to the best available version
            (``--update``). Implies ``--selective``, so ``noreplace`` is
            moot: installed atoms rebuild only for a newer version or a
            USE-change rebuild.
        deep: Consider the entire dependency tree (``--deep``), catching
            updates in libraries no package lists directly. Meaningful with
            ``update``; a no-op without it (the install path resolves
            dependencies transitively anyway).
        newuse: Rebuild installed members whose USE flags changed since
            compilation (``--newuse``) — IUSE changes and toggled disabled
            flags included. Strictly subsumes ``changed_use``: passing both
            behaves as ``newuse`` alone.
        changed_use: The narrower rebuild — enabled-flag changes only
            (``--changed-use``).
        with_bdeps: Account for build-time dependencies in the calculation
            (``--with-bdeps=y``).
        emptytree: Rebuild the targets and their deep dependency tree as
            though nothing were installed (``--emptytree``). **Only call
            this upon an explicit operator command** — run a pretend run
            first and show the plan to the operator.
        noreplace: Whether already-installed atoms are skipped instead of
            remerged (``--noreplace``, the default — a restart of a failed
            run then builds only what is missing); false lets installed
            atoms remerge — unless ``update``, ``newuse``, or
            ``changed_use`` is set: all three imply ``--selective``, so
            with a rebuild flag, false skips up-to-date atoms instead of
            remerging them. Under ``update`` the runner omits the flag.
        add_to_world: Whether atom targets join the ``@world`` set for later
            updates; false installs oneshot (``--oneshot``), leaving them
            outside ``@world``.
        pretend: Plan only: the run resolves and reports the planning report
            through ``install_status`` without merging anything, and needs
            no session.

    The completed pretend run carries emerge's own planning output, parsed:
    one ``plan`` entry per merge line with its source (``ebuild`` or
    ``binary``), the verbatim symbol field and its parsed positions, the
    package identity (cpv, slot, repository), the old installed specs, the
    ``VAR="…"`` variables with USE-change markers (``*`` transitions, ``%``
    added or removed), and the per-package download size; plus ``blocks``
    (emerge's blocker annotations, verbatim), ``totals`` (its own
    ``Total: …`` counts and download size — never recomputed),
    ``resolution`` (the timing and backtrack counters), ``issues`` (the
    derived advisories: downgrades, fetch-restricted packages, interactive
    packages, forced reinstalls, unstable or missing keywords, unresolved
    blockers), ``notes`` (any ``!!!`` problem notices, such as a broken
    world file or masked members), and ``news_notices``.

    Returns:
        A JSON-compatible dict with ``status`` (``started``,
        ``no_active_session``, ``sync_in_progress``,
        ``parallel_jobs_unsupported``, ``invalid_atom``, ``invalid_set``,
        ``update_required``, or ``install_in_progress``), ``reason``, and —
        when started — ``kind``, ``targets``, ``pretend``, and the eight
        scope booleans echoed flat.
    """
    if not targets:
        return {
            "status": INVALID_ATOM,
            "reason": "at least one target is required — pass the atoms or @sets to merge",
        }
    for target in targets:
        if target.startswith("@"):
            name = target[1:]
            if not name or not portage_sets.set_exists(name):
                return {
                    "status": INVALID_SET,
                    "set": target,
                    "reason": (
                        f"the host carries no set named {target!r} — list_sets shows the "
                        "configured sets (built-in and user), and a set target carries "
                        "its @ prefix"
                    ),
                }
        elif not portage_read.is_valid_atom(target):
            return {
                "status": INVALID_ATOM,
                "atom": target,
                "reason": (
                    f"{target!r} is not a valid package atom — the accepted forms are "
                    "category/package, =category/package-version, operator forms, slot "
                    "suffixes, and USE-dependency suffixes (query conventions); a set "
                    "target carries the @ prefix"
                ),
            }
    if not update and any(target.startswith("@") for target in targets):
        return {
            "status": UPDATE_REQUIRED,
            "reason": (
                "a set target requires update: true — emerge against a set without "
                "--update merges nothing on a healthy host, so the run would complete "
                "with an empty list and read as a success; pass update to upgrade the "
                "set's members (deep and newuse widen the scope), or drop the @ "
                "targets to install atoms"
            ),
        }
    request = RunRequest(
        kind=RunKind.UPDATE if update else RunKind.INSTALL,
        targets=tuple(targets),
        pretend=pretend,
        noreplace=noreplace,
        add_to_world=add_to_world,
        update=update,
        deep=deep,
        newuse=newuse,
        changed_use=changed_use,
        with_bdeps=with_bdeps,
        emptytree=emptytree,
    )
    echo = {
        "update": update,
        "deep": deep,
        "newuse": newuse,
        "changed_use": changed_use,
        "with_bdeps": with_bdeps,
        "emptytree": emptytree,
        "noreplace": noreplace,
        "add_to_world": add_to_world,
    }
    return _start(
        "install_packages",
        {"targets": list(targets), **echo, "pretend": pretend},
        request,
        echo,
    )


def _news_payload(snapshot: NewsSnapshot | None) -> dict[str, Any]:
    """The completed result's news block — the ``sync_status`` shape, reused."""
    if snapshot is None:
        return {
            "status": str(NewsSnapshotStatus.UNAVAILABLE),
            "reason": "no news snapshot was recorded for this run; poll install_status again or call list_news",
        }
    if snapshot.status is NewsSnapshotStatus.UNREAD_NEWS:
        return {
            "status": str(snapshot.status),
            "unread_total": snapshot.unread_total,
            "by_repository": [
                {"repository": row.repository, "unread": row.unread} for row in snapshot.rows
            ],
            "reason": (
                "the run brought unread news for the host's repositories — "
                "upgrades often carry post-upgrade instructions in them; use "
                "list_news to see them, read_news to read one, and "
                "mark_news_read to acknowledge"
            ),
        }
    if snapshot.status is NewsSnapshotStatus.NO_UNREAD_NEWS:
        return {
            "status": str(snapshot.status),
            "unread_total": 0,
            "by_repository": [],
            "reason": "the run brought no unread news",
        }
    return {
        "status": str(snapshot.status),
        "reason": snapshot.reason or "the unread-news count could not be taken",
    }


def _config_payload(snapshot: ConfigUpdateSnapshot | None) -> dict[str, Any]:
    """The completed result's config-updates block — the ``news`` block's shape."""
    if snapshot is None:
        return {
            "status": str(ConfigUpdateSnapshotStatus.UNAVAILABLE),
            "pending_total": 0,
            "by_path": [],
            "reason": (
                "no config-updates snapshot was recorded for this run; poll "
                "install_status again or call list_config_files_updates"
            ),
        }
    if snapshot.status is ConfigUpdateSnapshotStatus.UPDATES_PENDING:
        reason = (
            "the run left config files needing a merge decision — the "
            "correct values are the ones from before the update while the "
            "format is always the new one; use list_config_files_updates to "
            "see them, get_config_update_diff to inspect one, "
            "get_config_update_draft to draft a merge, and "
            "update_package_configuration to resolve"
        )
        if snapshot.problems:
            reason += "; " + "; ".join(snapshot.problems)
        return {
            "status": str(snapshot.status),
            "pending_total": sum(row.pending for row in snapshot.rows),
            "by_path": [{"path": row.path, "pending": row.pending} for row in snapshot.rows],
            "reason": reason,
        }
    reason = "the run brought no pending config updates"
    if snapshot.problems:
        reason += "; " + "; ".join(snapshot.problems)
    if snapshot.status is ConfigUpdateSnapshotStatus.NO_UPDATES_PENDING:
        return {
            "status": str(snapshot.status),
            "pending_total": 0,
            "by_path": [],
            "reason": reason,
        }
    return {
        "status": str(snapshot.status),
        "pending_total": 0,
        "by_path": [],
        "reason": snapshot.reason or "the config-updates scan could not be taken",
    }


def handle_install_status() -> dict[str, Any]:
    """Report the current or most recent install, update, or pretend run.

    An uninstall run belongs to ``uninstall_status`` alone: while the slot
    holds one, this tool reports ``idle`` and points there.

    Read only, and the pull-style window into a background run: ``idle``
    before any run since the daemon started; ``running`` with the coarse
    state (``resolving``, ``building``, ``finishing``), the current package
    and build phase when emerge's output markers are recognized (``unknown``
    when they are not), and the elapsed time; ``completed`` with the merged
    packages — or, for a pretend run, the merge ``plan`` — plus the
    unread-news and config-updates snapshots of a real run, because upgrades
    often carry post-upgrade instructions and leave modified CONFIG_PROTECT
    files waiting for a merge decision; ``failed`` with the classified
    ``problem_class``
    (the stable enum: fetch, digest, mask, unstable, live, blocker,
    use-change, slot-conflict, license, compile, configure, sandbox, test,
    disk, oom, lock, merge-collision, unknown), the failed package (null for
    resolution-phase problems, which have no build directory), the phase
    when known, and a reason extracted from emerge's own markers;
    ``cancelled``; ``interrupted`` — a run the previous daemon's shutdown
    terminated, reported from its finalized journal record until a new run
    replaces it, with the recovery line (restart the run — already-merged
    packages are skipped); or ``orphaned`` — a live emerge process
    from a previous daemon instance whose outcome is unknown. A completed
    pretend run carries the full planning report instead of ``merged``:
    the ``plan`` entries (source, verbatim symbols, cpv/slot/repository,
    old installed specs, variables with USE-change markers, per-package
    download sizes), ``blocks``, portage's own ``totals``, the
    ``resolution`` timing, the derived ``issues``, any ``notes`` portage
    raised, and its ``news_notices``. The result
    does not carry raw output tails: diagnose a failed build with
    ``package_install_work_files`` and the filesystem tools.

    Every response carries ``observed_at`` — the server's clock at the
    response moment, in every state, usable verbatim as a history window
    bound. While a real run is ``running`` the payload carries a
    ``history_hint``: the interval's history lives in the emerge log and
    ``package_install_history`` reports it. The poll loop: report the
    current state, and window the history tool between the previous
    poll's ``observed_at`` and this one — bootstrap the first window from
    ``started_at``. Caveats: the package being built may read
    ``failed: true`` in the history until its completion line lands — this
    status is authoritative for the run's state; the log is host-wide, so
    an operator's direct emerge falls inside the window too, and its lines
    may lag slightly. A pretend run merges nothing, so its ``running``
    payload carries no hint.

    Returns:
        A JSON-compatible dict with ``status`` (one of the states above),
        ``observed_at`` (the server's clock at the response moment),
        ``kind``, ``targets``, ``pretend``, the run's start flags (the scope
        booleans flat: ``update``, ``deep``, ``newuse``, ``changed_use``,
        ``with_bdeps``, ``emptytree``, ``noreplace``, ``add_to_world``),
        ``started_at``, ``elapsed``, and the state-specific fields — an
        ``interrupted`` report carries ``interrupted_at`` and the ``recovery``
        line instead.
    """
    observed_at = timestamps.format_local(time.time())
    run = install_state.status()
    if run is None or run.kind is RunKind.UNINSTALL:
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
            interrupted = interrupted_runs.slot_report(_REPORTED_KINDS, observed_at)
            if interrupted is not None:
                return interrupted
            return {
                "status": "idle",
                "observed_at": observed_at,
                "reason": "no install, update, or pretend run has been started since the daemon started",
            }
        return {
            "status": "idle",
            "observed_at": observed_at,
            "reason": (
                f"the run slot holds a {run.kind} run — uninstall_status reports it; "
                "no install, update, or pretend run is active or most recent"
            ),
        }
    payload: dict[str, Any] = {
        "observed_at": observed_at,
        "kind": str(run.kind),
        "targets": list(run.targets),
        "pretend": run.pretend,
        **run.flags,
        "started_at": _iso(run.started_at),
        "elapsed": run.elapsed,
    }
    if run.outcome is None:
        payload["status"] = "running"
        payload["state"] = str(run.state)
        payload["current_package"] = run.current_package or "unknown"
        payload["phase"] = str(run.phase) if run.phase is not None else "unknown"
        if not run.pretend:
            payload["history_hint"] = HISTORY_HINT
    elif run.outcome is install_state.RunOutcome.COMPLETED:
        payload["status"] = "completed"
        payload["finished_at"] = _iso(run.finished_at)
        if run.pretend:
            payload["plan"] = [dict(entry) for entry in run.plan]
            payload["blocks"] = [dict(block) for block in run.blocks]
            payload["totals"] = run.totals
            payload["resolution"] = run.resolution
            payload["issues"] = emerge_plan.derive_issues(list(run.plan), list(run.blocks))
            payload["notes"] = list(run.notes)
            payload["news_notices"] = list(run.news_notices)
        else:
            payload["merged"] = list(run.merged)
            payload["news"] = _news_payload(run.news)
            payload["config_updates"] = _config_payload(run.config_updates)
    elif run.outcome is install_state.RunOutcome.FAILED:
        payload["status"] = "failed"
        payload["finished_at"] = _iso(run.finished_at)
        payload["problem_class"] = (
            str(run.problem_class) if run.problem_class is not None else "unknown"
        )
        payload["failed_package"] = run.failed_package
        payload["phase"] = str(run.phase) if run.phase is not None else "unknown"
        payload["reason"] = run.reason
        if run.failed_package is not None:
            payload["next_step"] = (
                f"call package_install_work_files for {run.failed_package} to map "
                "the build directory, read the artifacts (temp/build.log) with "
                "the filesystem tools, fix the problem with the configuration "
                "tools, and restart the same run — merged packages are skipped"
            )
        else:
            payload["next_step"] = (
                "the run failed during dependency resolution — there is no build "
                "directory; apply the fix the reason names (keywords, masks, USE "
                "flags, and licenses have their own tools) and restart the same run"
            )
    elif run.outcome is install_state.RunOutcome.INTERRUPTED:
        payload["status"] = "interrupted"
        payload["finished_at"] = _iso(run.finished_at)
        payload["reason"] = interrupted_runs.INTERRUPTED_REASON
        payload["recovery"] = interrupted_runs.PACKAGE_RECOVERY
    else:
        payload["status"] = "cancelled"
        payload["finished_at"] = _iso(run.finished_at)
        payload["reason"] = (
            "the run was stopped by an operator command (cancel_install); the "
            "kill is best effort mid-merge — restarting the same run repairs "
            "any partial state, skipping already-merged packages"
        )
    return payload


@session_journal.session_gated
def handle_cancel_install() -> dict[str, Any]:
    """Stop the active install, update, or pretend run.

    **Call this only upon an explicit operator command** — cancellation
    kills work in progress, and the operator decides when that is right.
    The run's whole process group is terminated (emerge plus its compilers,
    so no orphan survives), the state moves to ``cancelled`` synchronously,
    and ``install_status`` carries the outcome; the run's journal record is
    finalized with it. Cancellation during a merge is best effort: restart
    the same run afterwards — already-merged packages are skipped. A run
    whose emerge survived a daemon restart is reported ``orphaned`` by
    ``install_status`` and cannot be stopped by this tool; its pid is named
    there for the operator to stop directly.

    Returns:
        A JSON-compatible dict with ``status`` (``cancelled``,
        ``no_active_session``, or ``no_active_run``), the terminated
        ``pid`` when one was known, and a ``reason``.
    """
    session = session_journal.active_session()
    cancelled, pid = install_runner.cancel_active()
    if not cancelled:
        return {
            "status": NO_ACTIVE_RUN,
            "reason": (
                "no install, update, or pretend run is active; install_status "
                "reports the current or most recent one"
            ),
        }
    payload = {
        "status": "cancelled",
        "pid": pid,
        "reason": (
            "termination requested: the run's process group receives SIGTERM and, "
            "after a grace period, SIGKILL; install_status and the run's journal "
            "record carry the cancelled outcome"
        ),
    }
    # The cancellation is a host mutation in its own right: the journal
    # records it in the caller's active session, so the history keeps the
    # fact "the run started and was then cancelled" — including for pretend
    # runs, which carry no run record of their own. ``no_active_run``
    # records nothing (success-only recording, ADR 0021).
    session_journal.record_mutation(
        "cancel_install",
        {},
        payload,
        session=session,
        success_status="cancelled",
    )
    return payload


# --- registration ------------------------------------------------------------------------

_TOOL_HANDLERS: tuple[tuple[str, Any, ToolAnnotations], ...] = (
    ("install_packages", handle_install_packages, MUTATING),
    ("install_status", handle_install_status, READ_ONLY),
    ("cancel_install", handle_cancel_install, DESTRUCTIVE),
)
"""Each installation tool's client-facing name, handler, and annotations."""

TOOL_NAMES: tuple[str, ...] = tuple(name for name, _, _ in _TOOL_HANDLERS)
"""The MCP tool names clients see."""


def register(server: MCPServer[None]) -> None:
    """Register the installation tools on *server*."""
    register_tools(server, _TOOL_HANDLERS)
