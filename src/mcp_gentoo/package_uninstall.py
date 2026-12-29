"""The removal tools (capability: ``package-removal``).

The handler layer of the two-phase removal contract (ADR 0025): the check
call resolves a removal request to concrete installed targets and records
the decision — including every target's full file snapshot — in the session
journal, and the uninstall starts the asynchronous ``emerge --unmerge`` run
over the operator-chosen concrete packages only. The journal is the seam
that makes the two phases safe: the unmerge destroys the vdb entry that
lists a package's files, so the snapshot the check recorded is the only
surviving record of what belonged to the package, and it is what the
leftover diff and the coverage gate read.

The safety principle is the module's axis: the check and the status are
read-only toward the host; every dangerous path carries an operator gate —
the structural ``check_required`` coverage gate, the textual
``allow_system_removal`` override ("only upon an explicit operator
command", the ``emptytree`` pattern), and the leftover-cleanup direction to
``delete_path`` after the operator confirms.

Every handler docstring is what MCP clients see as the tool description —
one source of truth for both (the project's registration convention).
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
    portage_files,
    portage_read,
    portage_sets,
    session_journal,
    sync_state,
    timestamps,
)
from mcp_gentoo.install_runner import RunRequest
from mcp_gentoo.install_state import InstallRun, RunKind
from mcp_gentoo.query_args import resolve_page
from mcp_gentoo.tool_registry import register_tools

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

CHECK_TOOL = "uninstall_packages_check"
UNINSTALL_TOOL = "uninstall_packages"
STATUS_TOOL = "uninstall_status"
"""The tool names the journal records carry (query-conventions)."""

INVALID_TARGET = "invalid_target"
CHECK_REQUIRED = "check_required"
SYSTEM_SET_PROTECTED = "system_set_protected"
INVALID_ATOM = "invalid_atom"
INVALID_SET = "invalid_set"
SYSTEM_SET = "system_set"
NOT_INSTALLED = "not_installed"
"""The refusal vocabulary of the removal tools (query-conventions).

``invalid_atom``, ``invalid_set``, ``system_set``, ``not_installed``,
``sync_in_progress``, ``no_active_session``, and ``install_in_progress``
are the existing conventions' codes; ``invalid_target``, ``check_required``,
and ``system_set_protected`` are this capability's.
"""

RUNTIME_DEP_TYPES = ("RDEPEND", "PDEPEND")
"""The dependency variables that mark a slot active: what the system runs
today. Build-time references (``DEPEND``, ``BDEPEND``, ``IDEPEND``) are
reported as context and never mark (design decision 7)."""

READ_ONLY = ToolAnnotations(read_only_hint=True)
"""The annotations of the check and status tools: the host is never changed
(the check's journal write is the recording duty, not an environment
mutation)."""

DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True)
"""The annotations of ``uninstall_packages``: it removes packages."""

HISTORY_HINT = (
    "the run is in progress — for the interval's history (what the run has "
    "unmerged since the last poll), call package_uninstall_history windowed "
    "on observed_at"
)
"""The running payload's guidance: the interval lives in the emerge log,
reported by ``package_uninstall_history``. Guidance text, not a spec
requirement (design decision 3 of ``add-status-observed-at``); uninstall
runs have no pretend mode, so every ``running`` response carries it."""


def _selected_mode(atoms: list[str] | None, set: str | None, orphans: bool) -> str | None:
    """The selected mode name, or ``None`` when the selection is not exactly
    one of the three."""
    selected = [
        name
        for name, given in (
            ("atoms", atoms is not None),
            ("set", set is not None),
            ("orphans", orphans),
        )
        if given
    ]
    return selected[0] if len(selected) == 1 else None


def _resolve_atoms(atoms: list[str]) -> tuple[list[str], list[dict[str, Any]]]:
    """Atom mode: every atom to its installed CPVs through the vdb matcher —
    slot- and operator-aware, orphan-inclusive (the matcher ``emerge
    --unmerge`` acts through). Returns the ordered target list and the
    ``not_installed`` entries."""
    targets: list[str] = []
    not_installed: list[dict[str, Any]] = []
    seen: set[str] = set()
    for atom in atoms:
        matches = portage_read.installed_matches(atom)
        if not matches:
            not_installed.append(
                {
                    "atom": atom,
                    "reason": f"no installed version matches {atom!r}",
                }
            )
            continue
        for cpv in matches:
            if cpv not in seen:
                seen.add(cpv)
                targets.append(cpv)
    return targets, not_installed


def _resolve_set(name: str) -> tuple[list[str], list[dict[str, Any]]] | None:
    """Set mode: the user set's resolved members, each through the vdb
    matcher. ``None`` when the set vanished between the kind check and the
    resolution (the race guard); otherwise targets + ``not_installed``."""
    members = portage_sets.resolve_set_members(name)
    if members is None:
        return None
    targets: list[str] = []
    not_installed: list[dict[str, Any]] = []
    seen: set[str] = set()
    for member in members:
        matches = portage_read.installed_matches(member.atom)
        if not matches:
            not_installed.append(
                {
                    "atom": member.atom,
                    "reason": f"set member {member.atom!r} has no installed version",
                }
            )
            continue
        for cpv in matches:
            if cpv not in seen:
                seen.add(cpv)
                targets.append(cpv)
    return targets, not_installed


def _resolve_orphans() -> list[str]:
    """Orphan mode: every installed version absent from every configured
    tree — the ``search_packages`` orphan definition, list-all scope."""
    result = portage_read.search_orphan_packages(None)
    targets: list[str] = []
    seen: set[str] = set()
    for match in result.matches:
        for cpv in match.versions:
            if cpv not in seen:
                seen.add(cpv)
                targets.append(cpv)
    return targets


def _system_set_cps() -> set[str]:
    """The bare ``category/package`` names of the ``system`` set's members —
    the flag source for the removal report (the set is read-only context,
    never a refusal here: the check flags, ``uninstall_packages`` gates)."""
    members = portage_sets.resolve_set_members("system")
    return {member.cp for member in members} if members else set()


def _snapshot_entries(
    targets: list[str], warnings: list[str]
) -> dict[str, list[portage_files.FileEntry]]:
    """The pre-removal file snapshot, one list per target CPV.

    Per resolved package the whole ``portage_files`` adapter answer runs —
    database contents plus runtime files, service users and all — filtered
    to the target CPVs (a multi-slot package lists every installed version;
    only the chosen ones belong to the snapshot). ``missing`` entries are
    not recorded: the snapshot exists to find what *survives* the unmerge,
    and an entry absent at check time cannot survive it. A package whose
    listing fails is reported through *warnings*, never silently dropped.
    """
    by_cp: dict[str, list[str]] = {}
    split = portage_read.split_cpv
    for cpv in targets:
        cat, pkg, _ver, _rev = split(cpv)
        by_cp.setdefault(f"{cat}/{pkg}", []).append(cpv)
    snapshots: dict[str, list[portage_files.FileEntry]] = {}
    for cp in sorted(by_cp):
        wanted = set(by_cp[cp])
        result = portage_files.list_package_files(cp)
        if result.status is not portage_files.FilesStatus.FOUND:
            warnings.append(f"the file snapshot for {cp} is unavailable: {result.reason}")
            continue
        for entry in result.entries:
            if entry.cpv in wanted and entry.status is not portage_files.EntryStatus.MISSING:
                snapshots.setdefault(entry.cpv, []).append(entry)
    return snapshots


def handle_uninstall_packages_check(
    atoms: list[str] | None = None,
    set: str | None = None,
    orphans: bool = False,
    offset: int = 0,
    limit: int | None = None,
) -> dict[str, Any]:
    """Resolve a package-removal request to the exact installed packages it
    would remove, and record the decision — with every package's full file
    list — in the session journal. Synchronous and read-only toward the
    host; this is the removal's planning mode (uninstall runs have none).

    Exactly one mode: ``atoms`` (package atoms per the query conventions,
    resolved to every installed version and slot — a versionless atom names
    every match, the active slot marked), ``set`` (a user set from
    ``/etc/portage/sets``, the ``@`` prefix optional; system sets are
    read-only and report ``system_set``), or ``orphans`` (the installed
    versions absent from every configured tree — the ``search_packages``
    orphan definition). Each reported target carries its cpv, slot, the
    active-slot mark (a still-installed package's runtime dependencies name
    it), the ``system``-set flag, the reverse references behind the mark,
    and the snapshot's file count and size. Atoms or members with no
    installed version report ``not_installed``.

    Show the operator the resolved list before anything is removed, and
    pass only the concrete packages they choose to ``uninstall_packages``:
    a bare atom removes *every* installed slot of its package, so the
    slot-qualified targets from this report are the safe unit of choice.
    The journal record is what ``uninstall_packages`` gates on and what
    the leftover report diffs against.

    Args:
        atoms: One or more package atoms to resolve.
        set: A user set name to resolve (``@`` prefix optional).
        orphans: Resolve the orphan scope instead.
        offset: The page's starting offset (query-conventions).
        limit: The page size (the server-configured default — 64 in
            the shipped configuration — when omitted).

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``not_installed``,
        ``invalid_target``, ``invalid_atom``, ``invalid_set``, ``system_set``,
        ``no_active_session``, ``sync_in_progress``, or ``invalid_page`` —
        the pagination arguments outside their domain), ``reason``, ``mode``,
        the paginated ``packages`` page with ``total``, and the
        ``not_installed`` and ``warnings`` lists.
    """
    limit, refusal = resolve_page(offset, limit)
    if refusal is not None:
        return {"status": refusal[0], "reason": refusal[1]}
    mode = _selected_mode(atoms, set, orphans)
    if mode is None:
        return {
            "status": INVALID_TARGET,
            "reason": (
                "exactly one removal mode is required — pass the atoms to "
                "resolve, a user set name, or orphans: true; several at once "
                "or none resolve nothing"
            ),
        }
    if mode == "atoms":
        if not atoms:
            return {
                "status": INVALID_ATOM,
                "reason": "at least one package atom is required — pass the atoms to resolve",
            }
        for atom in atoms:
            if not portage_read.is_valid_atom(atom):
                return {
                    "status": INVALID_ATOM,
                    "atom": atom,
                    "reason": (
                        f"{atom!r} is not a valid package atom — the accepted forms are "
                        "category/package, =category/package-version, operator forms, slot "
                        "suffixes, and USE-dependency suffixes (query conventions)"
                    ),
                }
    elif mode == "set":
        set_name = set[1:] if set is not None and set.startswith("@") else (set or "")
        kinds = {entry.name: entry.kind for entry in portage_sets.list_sets()}
        if set_name not in kinds:
            return {
                "status": INVALID_SET,
                "set": set,
                "reason": (
                    f"the host carries no set named {set!r} — list_sets shows the "
                    "configured sets (built-in and user), and the @ prefix is optional"
                ),
            }
        if kinds[set_name] == portage_sets.SetKind.SYSTEM:
            return {
                "status": SYSTEM_SET,
                "set": set,
                "reason": (
                    f"{set_name!r} is a system set — system sets are read-only and no "
                    "removal target; user sets from /etc/portage/sets are the "
                    "removable kind"
                ),
            }
    else:
        set_name = ""
    # The session gate follows the argument validation above on purpose:
    # @session_gated is the standard form, but hoisting it above the
    # validation would flip which refusal wins when both apply (design
    # decision 6 of ``extract-session-guard-preamble``).
    if session_journal.current_session() is None:
        return session_journal.refusal()
    guard = sync_state.guard_response()
    if guard is not None:
        return guard

    if mode == "atoms":
        targets, not_installed = _resolve_atoms(atoms or [])
    elif mode == "set":
        resolved = _resolve_set(set_name)
        if resolved is None:
            return {
                "status": INVALID_SET,
                "set": set,
                "reason": (
                    f"the set {set!r} vanished between the kind check and its "
                    "resolution — re-run the check"
                ),
            }
        targets, not_installed = resolved
    else:
        targets, not_installed = _resolve_orphans(), []

    warnings: list[str] = []
    if not targets:
        detail = (
            "nothing installed matches the request — "
            + ", ".join(entry["atom"] for entry in not_installed)
            if not_installed
            else "the request resolved to no installed package"
        )
        return {
            "status": NOT_INSTALLED,
            "reason": detail,
            "mode": mode,
            "packages": [],
            "total": 0,
            "offset": offset,
            "limit": limit,
            "not_installed": not_installed,
            "warnings": warnings,
        }

    facts = portage_read.removal_target_facts(targets)
    system_cps = _system_set_cps()
    snapshots = _snapshot_entries(targets, warnings)
    split = portage_read.split_cpv

    # The journal record carries the full snapshot; the tool response carries
    # the decision summary (file count and size) — the full lists would blow
    # the response, and they stay readable from the session record.
    recorded: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    for fact in facts:
        cat, pkg, _ver, _rev = split(fact.cpv)
        entries = snapshots.get(fact.cpv, ())
        file_size = sum(entry.size or 0 for entry in entries if entry.type != "dir")
        summary: dict[str, Any] = {
            "cpv": fact.cpv,
            "slot": fact.slot,
            "active_slot": any(ref.dep_type in RUNTIME_DEP_TYPES for ref in fact.references),
            "in_system_set": f"{cat}/{pkg}" in system_cps,
            "references": [
                {"source": ref.source_cpv, "dep_type": ref.dep_type, "token": ref.token}
                for ref in fact.references
            ],
            "file_count": len(entries),
            "file_size": file_size,
        }
        summaries.append(summary)
        recorded.append(
            {
                **summary,
                "files": [
                    {"path": entry.path, "type": entry.type, "size": entry.size}
                    for entry in entries
                ],
            }
        )

    session = session_journal.current_session()
    parameters = {"atoms": atoms, "set": set, "orphans": orphans}
    record: dict[str, Any] = {
        "status": "ok",
        "mode": mode,
        "targets": recorded,
        "not_installed": not_installed,
        "warnings": warnings,
    }
    record_id = (
        session_journal.record_success(CHECK_TOOL, parameters, record, session=session)
        if session is not None
        else None
    )

    response: dict[str, Any] = {
        "status": "ok",
        "reason": None,
        "mode": mode,
        "packages": summaries[offset : offset + limit],
        "total": len(summaries),
        "offset": offset,
        "limit": limit,
        "not_installed": not_installed,
        "warnings": warnings,
    }
    if record_id is None:
        # The journal-write-failure convention: the call stands, the gap is
        # reported — and an uninstall without a record refuses, so the gap
        # says what it costs.
        response["audit_recorded"] = False
        response["audit_error"] = record.get("audit_error")
    logger.debug(
        "%s: mode %s, %s targets, %s not installed",
        CHECK_TOOL,
        mode,
        len(recorded),
        len(not_installed),
    )
    return response


# --- the journal seam: the check records the uninstall gates on and diffs -------


def _check_results(session: str) -> list[dict[str, Any]]:
    """The session's successful check records, in journal order. A check
    that was refused or never finished carries no decision and reads as
    absent — the gate sees only what the operator actually saw."""
    try:
        calls = session_journal.read_calls(session)
    except session_journal.SessionNotFound:
        return []
    results: list[dict[str, Any]] = []
    for entry in calls.values():
        if (
            isinstance(entry, dict)
            and entry.get("tool") == CHECK_TOOL
            and entry.get("finished")
            and isinstance(entry.get("result"), dict)
            and entry["result"].get("status") == "ok"
        ):
            results.append(entry["result"])
    return results


def _covered_cpvs(session: str) -> set[str]:
    """Every CPV the session's check records resolved — the union over the
    records: the operator may check several scopes before choosing, and a
    package any check carried is a package the operator saw."""
    covered: set[str] = set()
    for result in _check_results(session):
        for target in result.get("targets", ()):
            if isinstance(target, dict):
                covered.add(str(target.get("cpv")))
    return covered


def _snapshot_files(session: str | None, cpvs: set[str]) -> dict[str, list[dict[str, Any]]]:
    """The check snapshot's file entries per CPV — the union over the
    session's check records, first entry per path winning. ``None`` session
    (a restart lost the reference) yields nothing: the leftovers then read
    as none, and the reason says the snapshot was unavailable."""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    if session is None:
        return {}
    for result in _check_results(session):
        for target in result.get("targets", ()):
            if not isinstance(target, dict):
                continue
            cpv = str(target.get("cpv", ""))
            if cpv not in cpvs:
                continue
            bucket = out.setdefault(cpv, {})
            for entry in target.get("files", ()):
                if isinstance(entry, dict):
                    bucket.setdefault(str(entry.get("path")), entry)
    return {cpv: list(paths.values()) for cpv, paths in out.items()}


# --- the uninstall start ----------------------------------------------------------------


def _iso(epoch: float | None) -> str | None:
    """Render an epoch as host-local ISO-8601 with offset, the project's
    timestamp convention (the ``install_status`` helper, mirrored)."""
    if epoch is None:
        return None
    return timestamps.format_local(epoch)


def handle_uninstall_packages(
    packages: list[str],
    allow_system_removal: bool = False,
) -> dict[str, Any]:
    """Remove the chosen packages by starting an asynchronous
    ``emerge --unmerge`` run and answering ``started`` immediately.

    **This is the removal half of the two-phase contract (ADR 0025): run
    ``uninstall_packages_check`` first, show the operator the resolved list,
    and pass only the concrete targets they chose** — the ``=cpv`` and
    slot-qualified atoms from the report. A bare ``category/package`` atom
    removes *every* installed version and slot of its package, so the check
    report's concrete forms are the safe unit of choice. The call refuses
    with ``check_required`` when the session's journal carries no check
    record covering the requested packages — no record, no removal — and
    revalidates that every target is still installed (``not_installed``).

    Members of the ``system`` set refuse with ``system_set_protected``
    unless ``allow_system_removal`` is explicitly true. **Set it only upon
    an explicit operator command** — removing system packages can break the
    running system, and the operator decides when that is right.

    The run shares the single slot with install, update, and pretend runs
    (a start while one runs reports ``install_in_progress``, naming the
    holder); the jobs gate does not apply — unmerge compiles nothing. Poll
    ``uninstall_status`` for the outcome and the leftover-file report: the
    unmerge removes every recorded file, but whatever CONTENTS never
    recorded survives on disk — present those leftovers to the operator and
    remove each confirmed path with ``delete_path``.

    Args:
        packages: One or more concrete package atoms — the ``=cpv`` or
            slot-qualified forms the check report resolved.
        allow_system_removal: Override for the ``system``-set refusal; only
            upon an explicit operator command.

    Returns:
        A JSON-compatible dict with ``status`` (``started``, ``invalid_atom``,
        ``no_active_session``, ``sync_in_progress``, ``check_required``,
        ``not_installed``, ``system_set_protected``, or
        ``install_in_progress``), ``reason``, and — when started — ``kind``,
        ``targets``, and ``allow_system_removal``.
    """
    if not packages:
        return {
            "status": INVALID_ATOM,
            "reason": (
                "at least one package is required — pass the concrete targets "
                "the check resolved and the operator chose"
            ),
        }
    for package in packages:
        if not portage_read.is_valid_atom(package):
            return {
                "status": INVALID_ATOM,
                "atom": package,
                "reason": (
                    f"{package!r} is not a valid package atom — the accepted forms are "
                    "category/package, =category/package-version, operator forms, slot "
                    "suffixes, and USE-dependency suffixes (query conventions)"
                ),
            }
    # The session gate follows the atom validation above on purpose:
    # @session_gated is the standard form, but hoisting it above the
    # validation would flip which refusal wins when both apply (design
    # decision 6 of ``extract-session-guard-preamble``).
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    guard = sync_state.guard_response()
    if guard is not None:
        return guard

    # The revalidation: the check record can be stale, and unmerging a
    # package that vanished is not what the operator approved.
    resolved: dict[str, tuple[str, ...]] = {}
    for package in packages:
        matches = portage_read.installed_matches(package)
        if not matches:
            return {
                "status": NOT_INSTALLED,
                "package": package,
                "reason": (
                    f"{package!r} matches no installed version — the check record "
                    "can be stale; re-run uninstall_packages_check and choose again"
                ),
            }
        resolved[package] = matches

    covered = _covered_cpvs(session)
    uncovered = sorted(
        {cpv for matches in resolved.values() for cpv in matches if cpv not in covered}
    )
    if uncovered:
        return {
            "status": CHECK_REQUIRED,
            "packages": uncovered,
            "reason": (
                "the session's journal carries no check record covering "
                + ", ".join(uncovered)
                + " — run uninstall_packages_check, show the operator the resolved "
                "list, and uninstall only what they chose"
            ),
        }

    if not allow_system_removal:
        system_cps = _system_set_cps()
        split = portage_read.split_cpv
        system_targets = sorted(
            {
                cpv
                for matches in resolved.values()
                for cpv in matches
                if f"{split(cpv)[0]}/{split(cpv)[1]}" in system_cps
            }
        )
        if system_targets:
            return {
                "status": SYSTEM_SET_PROTECTED,
                "packages": system_targets,
                "reason": (
                    ", ".join(system_targets)
                    + " — member(s) of the system set; removing them can break the "
                    "running system; set allow_system_removal only upon an explicit "
                    "operator command"
                ),
            }

    busy = install_state.try_begin(RunKind.UNINSTALL, tuple(packages), False)
    if busy is not None:
        return _busy_payload(busy)

    started: dict[str, Any] = {
        "status": "started",
        "kind": "uninstall",
        "targets": list(packages),
        "allow_system_removal": allow_system_removal,
        "reason": (
            "the uninstall run started in the background; poll uninstall_status "
            "for its progress, the unmerged list, and the leftover-file report"
        ),
    }
    parameters = {"packages": list(packages), "allow_system_removal": allow_system_removal}
    try:
        record_id = session_journal.record_success(
            UNINSTALL_TOOL, parameters, started, session=session, finished=False
        )
    except session_journal.SessionNotFound:
        # The gate passed a moment ago and the session lapsed in between:
        # the run stands (the caller's intent is explicit and check-gated),
        # the audit gap is reported and logged, never silent.
        record_id = None
        started["audit_recorded"] = False
        started["audit_error"] = "the session lapsed before the record was written"
        logger.warning("uninstall_packages started with no journal session; gap reported")
    if record_id is None and "audit_recorded" not in started:
        logger.warning("uninstall_packages journal write failed; the gap is in the response")
    if record_id is not None:
        install_state.attach_journal(session, record_id)
    install_runner.start_run(
        RunRequest(kind=RunKind.UNINSTALL, targets=tuple(packages), pretend=False)
    )
    return started


def _busy_payload(busy: install_state.ActiveRun) -> dict[str, Any]:
    """The ``install_in_progress`` refusal naming whatever holds the slot —
    the install handlers' shape, mirrored: the holder's ``kind`` is what
    tells the caller which status tool to poll."""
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


# --- the status window --------------------------------------------------------------------

_LEFTOVER_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
"""Completed runs' leftover reports, keyed by the journal reference and the
run's identity — the diff is computed once, not per poll (design decision
9). The cache is daemon-local; a restart recomputes from the journal, which
is the source of truth."""


def _compute_leftovers(session: str | None, run: InstallRun) -> dict[str, Any]:
    """Diff the check snapshot against the disk: the files of the unmerged
    packages that still exist. ``merged`` is the acted-on list (the
    Unmerging markers); a completed run whose markers drifted falls back to
    the targets, so the diff still reports what should be gone."""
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


def handle_uninstall_status(offset: int = 0, limit: int | None = None) -> dict[str, Any]:
    """Report the current or most recent uninstall run — the pull-style
    window into the removal, and the only status that reads uninstall runs
    (``install_status`` reports install, update, and pretend runs).

    Read only toward the host and the journal. States: ``idle`` before any
    uninstall run; ``running`` with the coarse state (``resolving`` through
    the plan and the built-in safety countdown, ``unmerging`` per package);
    ``completed`` with the ``unmerged`` package list and the leftover
    report — the diff of the check's journal snapshot against the disk, so
    it survives a daemon restart; ``failed`` with the classified problem
    (``lock`` when the database lock killed it, ``unknown`` otherwise — the
    reason carries emerge's own raw lines); ``cancelled``; ``interrupted`` —
    a run the previous daemon's shutdown terminated, reported from its
    finalized journal record until a new run replaces it, with the recovery
    line; or ``orphaned`` with the surviving pid.

    A completed run's leftover report lists the files that survived the
    unmerge — whatever CONTENTS never recorded. **Present them to the
    operator and ask what to do with them before removing anything**; each
    confirmed path goes through ``delete_path``, which carries the
    protection model and its own audit entry.

    Every response carries ``observed_at`` — the server's clock at the
    response moment, in every state, usable verbatim as a history window
    bound. While the run is ``running`` the payload carries a
    ``history_hint``: the interval's history lives in the emerge log and
    ``package_uninstall_history`` reports it. The poll loop: report the
    current state, and window the history tool between the previous poll's
    ``observed_at`` and this one — bootstrap the first window from
    ``started_at``. Caveats: the package being unmerged may read
    ``failed: true`` in the history until its completion line lands — this
    status is authoritative for the run's state; the log is host-wide, so
    an operator's direct emerge falls inside the window too, and its lines
    may lag slightly.

    Args:
        offset: The leftover file list's starting offset (query-conventions).
        limit: The page size (the server-configured default — 64 in
            the shipped configuration — when omitted).

    Returns:
        A JSON-compatible dict with ``status`` (one of the states above,
        or ``invalid_page`` when the pagination arguments are outside
        their domain), ``observed_at`` (the server's clock at the response
        moment), ``kind``, ``targets``, ``started_at``, ``elapsed``, and
        the state-specific fields — ``unmerged`` and the paginated
        ``leftovers`` on completion; an ``interrupted`` report carries
        ``interrupted_at`` and the ``recovery`` line instead.
    """
    limit, refusal = resolve_page(offset, limit)
    if refusal is not None:
        return {"status": refusal[0], "reason": refusal[1]}
    observed_at = timestamps.format_local(time.time())
    run = install_state.status()
    if run is None or run.kind is not RunKind.UNINSTALL:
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
            interrupted = interrupted_runs.slot_report((str(RunKind.UNINSTALL),), observed_at)
            if interrupted is not None:
                return interrupted
            return {
                "status": "idle",
                "observed_at": observed_at,
                "reason": "no uninstall run has been started since the daemon started",
            }
        return {
            "status": "idle",
            "observed_at": observed_at,
            "reason": (
                f"the run slot holds a {run.kind} run — install_status reports it; "
                "no uninstall run is active or most recent"
            ),
        }
    payload: dict[str, Any] = {
        "observed_at": observed_at,
        "kind": "uninstall",
        "targets": list(run.targets),
        "started_at": _iso(run.started_at),
        "elapsed": run.elapsed,
    }
    if run.outcome is None:
        payload["status"] = "running"
        payload["state"] = str(run.state)
        payload["current_package"] = run.current_package or "unknown"
        payload["history_hint"] = HISTORY_HINT
        return payload
    payload["finished_at"] = _iso(run.finished_at)
    if run.outcome is install_state.RunOutcome.COMPLETED:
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
    elif run.outcome is install_state.RunOutcome.FAILED:
        payload["status"] = "failed"
        payload["problem_class"] = (
            str(run.problem_class) if run.problem_class is not None else "unknown"
        )
        payload["failed_package"] = run.failed_package
        payload["reason"] = run.reason
        payload["next_step"] = (
            "the reason carries emerge's own lines; fix the problem and restart — "
            "re-run uninstall_packages_check first if the target list may have "
            "changed, and a partial unmerge is repaired by the same restart"
        )
    elif run.outcome is install_state.RunOutcome.INTERRUPTED:
        payload["status"] = "interrupted"
        payload["reason"] = interrupted_runs.INTERRUPTED_REASON
        payload["recovery"] = interrupted_runs.PACKAGE_RECOVERY
    else:
        payload["status"] = "cancelled"
        payload["reason"] = (
            "the run was stopped by an operator command (cancel_install); the kill "
            "is best effort mid-unmerge — re-run uninstall_packages_check and "
            "restart the same removal to finish it"
        )
    return payload


def register(server: MCPServer[None]) -> None:
    """Register the removal tools on *server*."""
    register_tools(server, _TOOL_HANDLERS)


_TOOL_HANDLERS: tuple[tuple[str, Any, ToolAnnotations], ...] = (
    (CHECK_TOOL, handle_uninstall_packages_check, READ_ONLY),
    (UNINSTALL_TOOL, handle_uninstall_packages, DESTRUCTIVE),
    (STATUS_TOOL, handle_uninstall_status, READ_ONLY),
)
"""Each removal tool's client-facing name, handler, and annotations."""

TOOL_NAMES: tuple[str, ...] = tuple(name for name, _, _ in _TOOL_HANDLERS)
"""The MCP tool names clients see."""
