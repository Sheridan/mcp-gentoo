"""The config-file-updates capability (capability: ``config-file-updates``).

When a merge overwrites an admin-modified CONFIG_PROTECT file, Portage keeps
the live file and writes the package's new default beside it as
``._cfgNNNN_<name>`` (trap 51; the stand captures ``c0``–``c7`` under
``tests/integration/fixtures/emerge-output/``). This module is the
capability's core: the pending-update scanner and the shared guidance rule,
with the diff, draft, and resolver tool logic joining it in the increments
that follow.

The scanner mirrors ``portage.util.find_updated_config_files`` (the scan
emerge's own end-of-run notice runs, trap 58) in pure Python: the
``._cfg????_*`` pattern under each CONFIG_PROTECT entry minus
CONFIG_PROTECT_MASK, the ``.*~``/``.*.bak`` exclusions, hidden directories
pruned, and subdirectory files attributed to their own paths — the notice
attributes them to the parent directory, the state scan does not. The
Portage-facing reads (the CONFIG_PROTECT snapshot, the vdb owner lookup)
live in :mod:`mcp_gentoo.portage_config_updates`, so this module's core is
unit testable without Gentoo.

The guidance constant is the capability's single source of truth for the
resolution rule — the values from before the update win, the format is
always the new one — and the documentation/news detour for format-level
changes. Every conflict-facing response carries it verbatim (spec: the
guidance requirement); the wording lives here once and cannot drift between
tools.
"""

from __future__ import annotations

import difflib
import errno
import fnmatch
import hashlib
import logging
import os
import stat
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from mcp_types import ToolAnnotations

from mcp_gentoo import fs_io, portage_config_updates, session_journal
from mcp_gentoo.file_tools import type_name
from mcp_gentoo.fs_status import FsStatus, status_for_error
from mcp_gentoo.path_protection import MutationRequest, check_mutation
from mcp_gentoo.portage_config_updates import OwnedRecord
from mcp_gentoo.source_extraction import DEFAULT_SCRATCH_ROOT

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

CONFIG_UPDATE_GUIDANCE = (
    "Rule: the correct configuration values are the ones from before the "
    "update — the live file carries them — while the format is always the "
    "new one; each pending ._cfg file carries the package's new default. "
    "Before merging a format-level change, read the owning package's "
    "documentation (get_package_documentation, read_package_documentation) "
    "and check the host news (list_news): option renames and format "
    "migrations are documented there."
)
"""The resolution rule every conflict-facing response carries (spec)."""

# --- the pending scanner: pure filesystem, injected entries -----------------

_PENDING_PATTERN = "._cfg????_*"
"""The pending-file glob, verbatim from ``find_updated_config_files``: the
four ``?`` are portage's zero-padded version counter (trap 60)."""

_LIVE_NAME_OFFSET = 10
"""``._cfg`` + 4 digits + ``_`` — the prefix ``chk_updated_cfg_files``
strips to derive the live path."""

_NUMBER_SLICE = slice(5, 9)
"""The version-counter slice of a pending name."""


@dataclass(frozen=True, slots=True)
class PendingConflict:
    """One pending ``._cfg`` file and the live config it updates.

    Attributes:
        live_path: The absolute path of the live (admin-side) config file —
            the pending file's directory plus its basename minus the
            ``._cfgNNNN_`` prefix.
        pending_path: The absolute path of the pending file itself.
        pending_number: The version counter parsed from the name
            (``0000`` → 0), or ``None`` when the name does not carry four
            digits — the pattern allows any four characters, portage always
            writes digits.
    """

    live_path: str
    pending_path: str
    pending_number: int | None


@dataclass(frozen=True, slots=True)
class ScanProblem:
    """A CONFIG_PROTECT entry the scan could not walk.

    Attributes:
        path: The normalized entry path.
        reason: The LLM-readable explanation (spec: hide nothing).
    """

    path: str
    reason: str


@dataclass(frozen=True, slots=True)
class ScanResult:
    """The scanner's whole output.

    Attributes:
        conflicts: Every pending ``._cfg`` file found, sorted by live path,
            then pending number, then path.
        problems: The entries that exist but could not be read, sorted by
            path. Entries that do not exist are skipped silently, the way
            portage's own scan skips them.
    """

    conflicts: tuple[PendingConflict, ...]
    problems: tuple[ScanProblem, ...]


def _normalize(entry: str, root: str) -> str:
    """One CONFIG_PROTECT entry as an absolute path under *root*.

    The ``lstrip`` + ``join`` shape is portage's own
    (``ConfigProtect.updateprotect``): ``/etc`` under root ``/mnt/gentoo``
    is ``/mnt/gentoo/etc``.
    """
    return os.path.normpath(os.path.join(root, entry.lstrip(os.sep)))


def _is_directory(path: str) -> bool | None:
    """Whether *path* is a directory, ``None`` when it cannot be stat'ed.

    A symlink to a directory counts as one — ``find_updated_config_files``
    resolves the top-level link the same way.
    """
    try:
        mode = os.lstat(path).st_mode
    except OSError:
        return None
    if stat.S_ISDIR(mode):
        return True
    if stat.S_ISLNK(mode):
        try:
            return stat.S_ISDIR(os.stat(path).st_mode)
        except OSError:
            return False
    return False


def _mask_entries(mask: Sequence[str], root: str) -> tuple[tuple[str, bool], ...]:
    """The mask entries as ``(normalized path, is directory)`` pairs.

    A mask entry that does not exist is dropped: portage's
    ``ConfigProtect.updateprotect`` does not mask what is not there.
    """
    entries: list[tuple[str, bool]] = []
    for item in mask:
        path = _normalize(item, root)
        is_dir = _is_directory(path)
        if is_dir is None:
            continue
        entries.append((path, is_dir))
    return tuple(entries)


def _is_masked(path: str, masks: Sequence[tuple[str, bool]]) -> bool:
    """Whether *path* sits under (or is) a CONFIG_PROTECT_MASK entry.

    The boundary rule is portage's ``isprotected``: a directory mask covers
    the entry itself and everything under ``<entry>/`` — ``/etc/env`` does
    not mask ``/etc/env.d`` — while a file mask matches exactly.
    """
    for mask_path, is_dir in masks:
        if is_dir:
            if path == mask_path or path.startswith(mask_path + os.sep):
                return True
        elif path == mask_path:
            return True
    return False


def _excluded(name: str) -> bool:
    """Whether the pending name carries one of portage's two exclusions.

    ``find_updated_config_files`` filters ``.*~`` and ``.*.bak`` (the
    latter case-insensitive); every pending name starts with ``._cfg``, so
    the leading-dot half of the patterns is implied.
    """
    if name.endswith("~"):
        return True
    return fnmatch.fnmatch(name.lower(), ".*.bak")


def _pending_number(name: str) -> int | None:
    """The version counter in a pending name, or ``None`` off-digits."""
    digits = name[_NUMBER_SLICE]
    return int(digits) if digits.isdigit() else None


def _live_basename(name: str) -> str | None:
    """The live basename a pending name maps to, ``None`` when empty.

    ``._cfg0000_`` with nothing after the prefix is not a portage artifact
    (``new_protect_filename`` always appends a real basename) and would map
    to the directory itself — skipped rather than reported as a nonsense
    row.
    """
    live = name[_LIVE_NAME_OFFSET:]
    return live or None


def _conflict_for(
    directory: str, name: str, masks: Sequence[tuple[str, bool]]
) -> PendingConflict | None:
    """One candidate pending name in *directory* as a conflict, or ``None``.

    The exclusions, the empty-basename guard, and the live-path mask check
    all apply; a conflict whose live path is masked is not reported because
    portage never produces one, so a match would be a stray file, not an
    update.
    """
    if _excluded(name):
        return None
    live_name = _live_basename(name)
    if live_name is None:
        return None
    live_path = os.path.join(directory, live_name)
    if _is_masked(live_path, masks):
        return None
    return PendingConflict(
        live_path=live_path,
        pending_path=os.path.join(directory, name),
        pending_number=_pending_number(name),
    )


def _scan_directory(
    top: str, masks: Sequence[tuple[str, bool]], out: list[PendingConflict]
) -> None:
    """Walk *top* the way ``find_updated_config_files``' find does.

    Hidden directories are pruned (``-name '.*' -type d -prune`` — and a
    directory whose name matches the pending pattern is always hidden, so
    directories never enter the results); symlinks and regular files match
    the pattern; symlinked subdirectories are not followed.
    """
    stack = [top]
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                if not entry.name.startswith("."):
                    stack.append(entry.path)
                continue
            if not fnmatch.fnmatch(entry.name, _PENDING_PATTERN):
                continue
            conflict = _conflict_for(current, entry.name, masks)
            if conflict is not None:
                out.append(conflict)


def _matches_file_entry(name: str, base: str) -> bool:
    """The single-file entry match: ``._cfg????_<base>``, spelled directly.

    Equivalent to the ``maxdepth 1`` find of ``find_updated_config_files``:
    the four characters after ``._cfg`` are unconstrained (the glob's
    ``?``), the separator is at index 9, and the basename must match
    exactly — no pattern escaping needed.
    """
    return (
        len(name) >= _LIVE_NAME_OFFSET
        and name[:5] == "._cfg"
        and name[9] == "_"
        and name[_LIVE_NAME_OFFSET:] == base
    )


def _scan_file_entry(
    entry_path: str,
    masks: Sequence[tuple[str, bool]],
    out: list[PendingConflict],
    problems: list[ScanProblem],
) -> None:
    """A single-file CONFIG_PROTECT entry: match ``._cfg????_<basename>``.

    The ``maxdepth 1`` branch of ``find_updated_config_files``: the pending
    file sits in the entry's own directory and carries the entry's basename.
    """
    if _is_masked(entry_path, masks):
        return
    parent, base = os.path.split(entry_path)
    try:
        names = os.listdir(parent)
    except OSError as exc:
        problems.append(
            ScanProblem(
                path=entry_path,
                reason=f"the entry's directory could not be read: {exc.strerror or exc}",
            )
        )
        return
    for name in names:
        if not _matches_file_entry(name, base):
            continue
        conflict = _conflict_for(parent, name, masks)
        if conflict is not None:
            out.append(conflict)


def _scan_entry(
    entry: str,
    root: str,
    masks: Sequence[tuple[str, bool]],
    conflicts: list[PendingConflict],
    problems: list[ScanProblem],
) -> None:
    """One CONFIG_PROTECT entry: walk it as a directory, or match its file."""
    path = _normalize(entry, root)
    is_dir = _is_directory(path)
    if is_dir is None:
        return  # not there: portage skips it, and nothing can be pending
    if not os.access(path, os.R_OK):
        problems.append(ScanProblem(path=path, reason="the entry could not be read"))
        return
    if is_dir:
        _scan_directory(path, masks, conflicts)
        return
    _scan_file_entry(path, masks, conflicts, problems)


def scan_pending(protect: Sequence[str], mask: Sequence[str], root: str = "/") -> ScanResult:
    """Scan the CONFIG_PROTECT state for pending ``._cfg`` updates.

    Args:
        protect: The CONFIG_PROTECT entries, verbatim — directory entries
            and single-file entries alike.
        mask: The CONFIG_PROTECT_MASK entries, verbatim.
        root: The EROOT the entries are relative to.

    Returns:
        The :class:`ScanResult` — every pending conflict with its live path
        and version number, plus the entries that exist but could not be
        read.
    """
    masks = _mask_entries(mask, root)
    conflicts: list[PendingConflict] = []
    problems: list[ScanProblem] = []
    for entry in protect:
        _scan_entry(entry, root, masks, conflicts, problems)
    conflicts.sort(
        key=lambda c: (
            c.live_path,
            c.pending_number is None,
            c.pending_number if c.pending_number is not None else 0,
            c.pending_path,
        )
    )
    problems.sort(key=lambda p: p.path)
    logger.debug(
        "config scan: %d pending conflict(s), %d problem(s) under root %r",
        len(conflicts),
        len(problems),
        root,
    )
    return ScanResult(conflicts=tuple(conflicts), problems=tuple(problems))


# --- list_config_files_updates --------------------------------------------------

DEFAULT_LIMIT = 512
"""The page size the tool defaults to (query conventions)."""

READ_ONLY = ToolAnnotations(read_only_hint=True)
"""The registration annotations: the tool lists state and writes nothing."""


def _require_page(offset: int, limit: int) -> None:
    """Reject pagination arguments outside the query-conventions domain.

    ``offset`` at least 0 and ``limit`` at least 1 is the accepted domain;
    anything else is caller misuse, reported as a tool error rather than
    silently corrected — the convention the news and USE-flag tools follow.
    """
    if offset < 0:
        raise ValueError(f"offset must be at least 0, got {offset}")
    if limit < 1:
        raise ValueError(f"limit must be at least 1, got {limit}")


def _md5_of(path: str) -> str | None:
    """The md5 of *path*'s content, ``None`` when it cannot be read."""
    digest = hashlib.md5()  # noqa: S324 — the vdb record grammar is md5.
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(65536), b""):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def _row_facts(
    live_path: str, records: Sequence[OwnedRecord]
) -> tuple[str | None, bool | None, str | None]:
    """One row's owner, live-vs-record verdict, and reason.

    Trap 59: the ``obj`` record's md5 is the *new default's* after a
    conflict merge, so ``False`` means the conflict is unresolved — the
    live file still differs from what the package would install. The first
    record (sorted by CPV) speaks for the row; two packages claiming one
    config path is a collision portage's blocker would have caught.
    """
    if not records:
        return None, None, "the installed database names no owner for this path"
    record = records[0]
    try:
        st = os.lstat(live_path)
    except OSError:
        return record.cpv, None, "the live file does not exist"
    if record.kind == "obj":
        if not stat.S_ISREG(st.st_mode):
            return record.cpv, None, "the live path is not a regular file"
        digest = _md5_of(live_path)
        if digest is None:
            return record.cpv, None, "the live file could not be read"
        return record.cpv, digest == record.md5, None
    if not stat.S_ISLNK(st.st_mode):
        return record.cpv, None, "the live path is not a symlink"
    try:
        target = os.readlink(live_path)
    except OSError:
        return record.cpv, None, "the live symlink could not be read"
    return record.cpv, target == record.target, None


def _group(conflicts: Sequence[PendingConflict]) -> list[tuple[str, list[str]]]:
    """Group the scanner's conflicts by live path, pendings number-ordered.

    The scanner already sorts by ``(live_path, number, path)``, so each
    group's live paths appear once, in order.
    """
    groups: dict[str, list[str]] = {}
    for conflict in conflicts:
        groups.setdefault(conflict.live_path, []).append(conflict.pending_path)
    return list(groups.items())


def handle_list_config_files_updates(offset: int = 0, limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
    """List the config files waiting for a merge decision after updates.

    Read only: nothing is created, modified, or deleted. When an update
    overwrites an admin-modified CONFIG_PROTECT file, Portage keeps the
    live file and lands the package's new default beside it as a
    ``._cfgNNNN_<name>`` file. This tool scans the host's CONFIG_PROTECT
    directories (minus CONFIG_PROTECT_MASK) and reports every conflicted
    live path with all of its pending versions, the owning package from
    the installed database, and whether the live file still differs from
    that database's record — after a conflict merge the record carries the
    *new default's* md5, so ``false`` means the conflict is unresolved and
    ``true`` means the live file matches what the package would install.
    Protect directories that cannot be read are listed as problems with a
    reason, never dropped. The result carries the resolution rule
    (``guidance``) once, and paginates with ``offset``/``limit`` and
    ``total``.

    Args:
        offset: How many entries to skip (at least 0).
        limit: The page size (at least 1, default 512, no hard maximum).

    Returns:
        A JSON-compatible dict with ``status`` (``ok`` or ``unavailable``),
        ``entries`` — a list of ``{"path", "pending", "owner",
        "live_matches_record", "reason"}`` dicts — ``total`` (every
        conflicted live path), ``offset``, ``limit``, ``problems`` — a list
        of ``{"path", "reason"}`` dicts for protect entries that could not
        be read, ``guidance`` (the resolution rule), and ``reason``
        (``null`` when ``ok``; otherwise the explanation).
    """
    _require_page(offset, limit)
    try:
        snapshot = portage_config_updates.config_protect_snapshot()
    except Exception as exc:
        logger.warning(
            "list_config_files_updates: the CONFIG_PROTECT snapshot failed",
            exc_info=True,
        )
        return {
            "status": "unavailable",
            "entries": [],
            "total": 0,
            "offset": offset,
            "limit": limit,
            "problems": [],
            "guidance": CONFIG_UPDATE_GUIDANCE,
            "reason": f"the host's CONFIG_PROTECT snapshot could not be read: {exc}",
        }
    scan = scan_pending(snapshot.protect, snapshot.mask, snapshot.root)
    groups = _group(scan.conflicts)
    owners = portage_config_updates.lookup_owned([path for path, _ in groups]) if groups else {}
    entries: list[dict[str, Any]] = []
    for path, pending in groups:
        owner, matches, reason = _row_facts(path, owners.get(path, ()))
        entries.append(
            {
                "path": path,
                "pending": pending,
                "owner": owner,
                "live_matches_record": matches,
                "reason": reason,
            }
        )
    logger.debug(
        "list_config_files_updates: %d conflicted path(s), %d problem(s)",
        len(entries),
        len(scan.problems),
    )
    return {
        "status": "ok",
        "entries": entries[offset : offset + limit],
        "total": len(entries),
        "offset": offset,
        "limit": limit,
        "problems": [{"path": problem.path, "reason": problem.reason} for problem in scan.problems],
        "guidance": CONFIG_UPDATE_GUIDANCE,
        "reason": None,
    }


# --- shared conflict lookup, classified reads, and the diff ---------------------


def _scan_conflicts(
    path: str,
) -> tuple[list[PendingConflict], tuple[str, str] | None]:
    """The pending conflicts for one live path, or the refusal to report.

    Returns ``(conflicts, None)`` when the scan found them, or
    ``([], (status, reason))`` — ``unavailable`` when the host's CONFIG_PROTECT
    snapshot could not be read, ``no_pending_update`` when nothing is pending
    for *path*.
    """
    try:
        snapshot = portage_config_updates.config_protect_snapshot()
    except Exception as exc:
        logger.warning("config-updates: the CONFIG_PROTECT snapshot failed", exc_info=True)
        return [], (
            "unavailable",
            f"the host's CONFIG_PROTECT snapshot could not be read: {exc}",
        )
    scan = scan_pending(snapshot.protect, snapshot.mask, snapshot.root)
    conflicts = [conflict for conflict in scan.conflicts if conflict.live_path == path]
    if not conflicts:
        return [], (
            "no_pending_update",
            f"no pending ._cfg update belongs to {path!r} — "
            "list_config_files_updates shows every conflict on the host",
        )
    return conflicts, None


def _select_pending(
    conflicts: Sequence[PendingConflict], pending: str | None
) -> tuple[PendingConflict | None, str | None]:
    """The chosen pending version and the refusal reason, when one applies.

    Without a selection the latest version wins — the highest number, the
    one ``accept_new`` installs. A selection that is not among the conflict's
    own pendings is refused with the available ones named.
    """
    if pending is None:
        return (
            max(conflicts, key=lambda c: (c.pending_number is not None, c.pending_number or 0)),
            None,
        )
    for conflict in conflicts:
        if conflict.pending_path == pending:
            return conflict, None
    available = ", ".join(conflict.pending_path for conflict in conflicts)
    return None, (
        f"the pending file {pending!r} does not belong to this conflict — "
        f"its pending updates are: {available}"
    )


def _read_config_text(path: str) -> tuple[str | None, str | None, str | None]:
    """One config file as text: ``(text, status, reason)``.

    The read failures carry the file tools' own status vocabulary
    (:mod:`mcp_gentoo.fs_status`) — a refused diff names its cause the way a
    refused ``read_file`` does.
    """
    try:
        st = os.lstat(path)
    except OSError as exc:
        return (
            None,
            str(status_for_error(exc)),
            f"{path} could not be stat'ed: {exc.strerror or exc}",
        )
    if not stat.S_ISREG(st.st_mode):
        return None, str(FsStatus.SPECIAL_FILE), f"{path} is not a regular file"
    if st.st_size > fs_io.FULL_READ_MAX_BYTES:
        return (
            None,
            str(FsStatus.FILE_TOO_LARGE),
            f"{path} exceeds the {fs_io.FULL_READ_MAX_BYTES}-byte full-read limit — read_file's range mode reaches it",
        )
    try:
        data, timed_out = fs_io.read_bounded(path)
    except OSError as exc:
        return (
            None,
            str(status_for_error(exc)),
            f"{path} could not be read: {exc.strerror or exc}",
        )
    if timed_out:
        return None, str(FsStatus.READ_TIMEOUT), f"{path} could not be read within the time limit"
    try:
        return data.decode("utf-8"), None, None
    except UnicodeDecodeError:
        return None, str(FsStatus.INVALID_ENCODING), f"{path} is not valid UTF-8 text"


def _diff_stats(
    live_lines: list[str], pending_lines: list[str]
) -> tuple[difflib.SequenceMatcher[Any], int, int, int]:
    """The matcher and the added/removed/changed line counts.

    ``autojunk`` is off: the junk heuristic misreads configs, where a common
    line (``}``, a blank, a repeated option) is content, not frequency noise.
    The counts follow the update direction — *added* lines the pending file
    brings, *removed* lines it drops, *changed* lines it rewrites (the
    pending side of a replace region).
    """
    matcher = difflib.SequenceMatcher(a=live_lines, b=pending_lines, autojunk=False)
    added = removed = changed = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "insert":
            added += j2 - j1
        elif tag == "delete":
            removed += i2 - i1
        elif tag == "replace":
            changed += j2 - j1
    return matcher, added, removed, changed


def handle_get_config_update_diff(path: str, pending: str | None = None) -> dict[str, Any]:
    """Diff a live config file against its pending update.

    Read only: nothing is created, modified, or deleted. The tool shows the
    unified diff of one conflicted config — the live file the admin side
    keeps against a pending ``._cfg`` file carrying the package's new
    default — with the line statistics (added, removed, changed, and the
    similarity ratio) that tell how big the change is. Without a selection
    the latest pending version is diffed; ``pending`` names an exact pending
    file when a conflict carries several. A diff past the full-read limit is
    truncated with an explicit announcement — never silently — and
    ``read_file``'s range mode reaches the full texts. The result carries
    the resolution rule (``guidance``); format-level statistics mean the
    documentation detour applies before any merge.

    Args:
        path: The absolute path of the live config file.
        pending: The exact pending file to diff against; omitted for the
            latest version.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``,
        ``no_pending_update``, ``unavailable``, or a classified filesystem
        status), ``path``, ``pending``, ``pending_number``, ``diff`` (the
        unified diff text), ``truncated``, ``added``, ``removed``,
        ``changed``, ``similarity``, ``guidance``, and ``reason`` (``null``
        when ``ok``; otherwise the explanation).
    """
    shape: dict[str, Any] = {
        "path": path,
        "pending": None,
        "pending_number": None,
        "diff": None,
        "truncated": False,
        "added": None,
        "removed": None,
        "changed": None,
        "similarity": None,
        "guidance": CONFIG_UPDATE_GUIDANCE,
        "reason": None,
    }
    if not os.path.isabs(path):
        return {
            **shape,
            "status": str(FsStatus.INVALID_PATH),
            "reason": f"{path!r} is not an absolute path",
        }
    conflicts, refusal = _scan_conflicts(path)
    if refusal is not None:
        return {**shape, "status": refusal[0], "reason": refusal[1]}
    chosen, reason = _select_pending(conflicts, pending)
    if chosen is None:
        return {**shape, "status": "no_pending_update", "reason": reason}
    shape["pending"] = chosen.pending_path
    shape["pending_number"] = chosen.pending_number
    live_text, live_status, live_reason = _read_config_text(chosen.live_path)
    if live_text is None:
        return {
            **shape,
            "status": live_status or str(FsStatus.IO_ERROR),
            "reason": live_reason or f"{chosen.live_path} could not be read",
        }
    pending_text, pending_status, pending_reason = _read_config_text(chosen.pending_path)
    if pending_text is None:
        return {
            **shape,
            "status": pending_status or str(FsStatus.IO_ERROR),
            "reason": pending_reason or f"{chosen.pending_path} could not be read",
        }
    live_lines = live_text.splitlines()
    pending_lines = pending_text.splitlines()
    matcher, added, removed, changed = _diff_stats(live_lines, pending_lines)
    diff_lines = list(
        difflib.unified_diff(
            live_lines,
            pending_lines,
            fromfile=f"{chosen.live_path} (live)",
            tofile=f"{chosen.pending_path} (pending)",
            lineterm="",
        )
    )
    text = "\n".join(diff_lines)
    if text:
        text += "\n"
    truncated = False
    encoded = text.encode("utf-8")
    if len(encoded) > fs_io.FULL_READ_MAX_BYTES:
        # Cut at a line boundary — the kept bytes are whole lines and decode
        # cleanly — then announce the truncation and point at read_file.
        cut = encoded[: fs_io.FULL_READ_MAX_BYTES]
        last_newline = cut.rfind(b"\n")
        text = cut[: last_newline + 1].decode("utf-8", "replace") if last_newline != -1 else ""
        shown = text.count("\n")
        text += (
            f"\n[diff truncated at {shown} of {len(diff_lines)} lines — "
            "read_file's range mode reaches the full texts]\n"
        )
        truncated = True
    logger.debug(
        "get_config_update_diff: %s vs %s — +%d/-%d/~%d, similarity %.3f%s",
        chosen.live_path,
        chosen.pending_path,
        added,
        removed,
        changed,
        matcher.ratio(),
        ", truncated" if truncated else "",
    )
    return {
        **shape,
        "status": "ok",
        "diff": text,
        "truncated": truncated,
        "added": added,
        "removed": removed,
        "changed": changed,
        "similarity": matcher.ratio(),
    }


# --- get_config_update_draft -----------------------------------------------------

DRAFT_SUBDIR = "config-updates"
"""The scratch subdirectory drafts land under, like extraction's tree."""

DRAFT_MODE = 0o600
"""Draft files are owner-read/write only: a config can carry secrets
(``mcp-gentoo.toml`` itself), and etc-update keeps its merge temps in a
secure directory for the same reason."""

DRAFT_DIR_MODE = 0o700


def build_merge_draft(
    live_text: str, pending_text: str, live_path: str, pending_path: str
) -> tuple[str, int]:
    """The two-way marker merge draft and its conflict-block count.

    Identical regions pass through byte-identical; every diverging region
    becomes a ``<<<<<<< current`` / ``=======`` / ``>>>>>>> update`` block
    naming both sides. Two-way by necessity: the merge base — the old
    package default — is generally unrecoverable (the vdb records only
    md5s, and the old version's documentation is removed with the old
    merge), and etc-update's own human merge is two-way for the same
    reason. Pure Python on ``difflib``: the unit suite stays independent
    of Gentoo (design decision 5).
    """
    live_lines = live_text.splitlines()
    pending_lines = pending_text.splitlines()
    matcher = difflib.SequenceMatcher(a=live_lines, b=pending_lines, autojunk=False)
    out: list[str] = []
    blocks = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            out.extend(live_lines[i1:i2])
            continue
        blocks += 1
        out.append(f"<<<<<<< {live_path} (current)")
        out.extend(live_lines[i1:i2])
        out.append("=======")
        out.extend(pending_lines[j1:j2])
        out.append(f">>>>>>> {pending_path} (update)")
    text = "\n".join(out)
    if out:
        text += "\n"
    return text, blocks


def unresolved_marker_count(text: str) -> int:
    """The number of conflict markers still present in *text*.

    The merge-time validation of the draft: a fully resolved draft carries
    no markers at all. Every ``<<<<<<<`` opener counts — a balanced block
    is still an unresolved draft — and so does a ``>>>>>>>`` closer whose
    opener is gone. A stray bare ``=======`` line in legitimate config
    content is not a marker and never counts.
    """
    depth = 0
    unresolved = 0
    for line in text.splitlines():
        if line.startswith("<<<<<<< "):
            unresolved += 1
            depth += 1
        elif line.startswith(">>>>>>> "):
            if depth > 0:
                depth -= 1
            else:
                unresolved += 1
    return unresolved


def _draft_path(live_path: str) -> str:
    """The deterministic draft path for one live config path.

    Deterministic per conflict, so re-calling the draft tool for the same
    conflict regenerates in place and replaces any in-progress edits — the
    tool description warns of it (spec: regeneration).
    """
    slug = live_path.lstrip(os.sep).replace(os.sep, "_")
    return os.path.join(DEFAULT_SCRATCH_ROOT, DRAFT_SUBDIR, slug)


def _write_draft(live_path: str, draft_text: str) -> tuple[str | None, str | None, str | None]:
    """Write the draft under the scratch root: ``(path, status, reason)``.

    The scratch root carries the protected-path check source extraction
    applies to its own root: a protected scratch root refuses the whole
    call. The file is created ``0600`` and chmod'ed to exactly that after
    the write, so a secret-bearing config never lands world-readable.
    """
    root = os.path.join(DEFAULT_SCRATCH_ROOT, DRAFT_SUBDIR)
    violation = check_mutation(MutationRequest(operation="create", target=root, recursive=True))
    if violation is not None:
        return (
            None,
            str(violation.status),
            (
                f"the scratch root {root!r} is a protected path — the draft tool "
                f"refuses to write there: {violation.reason}"
            ),
        )
    target = _draft_path(live_path)
    try:
        os.makedirs(os.path.dirname(target), mode=DRAFT_DIR_MODE, exist_ok=True)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, DRAFT_MODE)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(draft_text)
        os.chmod(target, DRAFT_MODE)
    except OSError as exc:
        return (
            None,
            str(status_for_error(exc)),
            f"the draft could not be written: {exc.strerror or exc}",
        )
    return target, None, None


MUTATING = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)
"""The draft tool's annotations (design decision 6): it writes under the
scratch root but never touches host state, re-running it regenerates the
draft in place, and the scratch root is outside the protected paths."""


def handle_get_config_update_draft(path: str, pending: str | None = None) -> dict[str, Any]:
    """Draft a marker merge of a live config file against its pending update.

    The draft lands under the scratch root as a two-way merge: identical
    regions of the live file and the pending ``._cfg`` update pass through
    unchanged, and every diverging region becomes a ``<<<<<<< current`` /
    ``=======`` / ``>>>>>>> update`` conflict block naming both sides —
    edit the draft with ``edit_file``, then apply it with
    ``update_package_configuration`` (merge). Re-calling for the same
    conflict regenerates the draft and replaces any in-progress edits.
    Writing the draft requires an active session: with no session the call
    refuses ``no_active_session`` and writes nothing, and a successful
    draft is recorded in the session journal — the journal is the durable
    breadcrumb for the temporary file. The draft file is owner-only
    (``0600``) because a config can carry secrets, and the cleanup hint
    says the scratch root is temporary. Without a selection the latest
    pending version is drafted; ``pending`` names an exact pending file.
    The result carries the resolution rule (``guidance``).

    Args:
        path: The absolute path of the live config file.
        pending: The exact pending file to draft against; omitted for the
            latest version.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``,
        ``no_active_session``, ``no_pending_update``, ``unavailable``,
        ``protected_path``, or a classified filesystem status), ``path``,
        ``pending``, ``pending_number``, ``draft_path``, ``blocks`` (the
        conflict-block count), ``cleanup_hint``, ``guidance``, and
        ``reason`` (``null`` when ``ok``; otherwise the explanation).
    """
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    shape: dict[str, Any] = {
        "path": path,
        "pending": None,
        "pending_number": None,
        "draft_path": None,
        "blocks": None,
        "cleanup_hint": None,
        "guidance": CONFIG_UPDATE_GUIDANCE,
        "reason": None,
    }
    if not os.path.isabs(path):
        return {
            **shape,
            "status": str(FsStatus.INVALID_PATH),
            "reason": f"{path!r} is not an absolute path",
        }
    conflicts, refusal = _scan_conflicts(path)
    if refusal is not None:
        return {**shape, "status": refusal[0], "reason": refusal[1]}
    chosen, reason = _select_pending(conflicts, pending)
    if chosen is None:
        return {**shape, "status": "no_pending_update", "reason": reason}
    shape["pending"] = chosen.pending_path
    shape["pending_number"] = chosen.pending_number
    live_text, live_status, live_reason = _read_config_text(chosen.live_path)
    if live_text is None:
        return {
            **shape,
            "status": live_status or str(FsStatus.IO_ERROR),
            "reason": live_reason or f"{chosen.live_path} could not be read",
        }
    pending_text, pending_status, pending_reason = _read_config_text(chosen.pending_path)
    if pending_text is None:
        return {
            **shape,
            "status": pending_status or str(FsStatus.IO_ERROR),
            "reason": pending_reason or f"{chosen.pending_path} could not be read",
        }
    draft_text, blocks = build_merge_draft(
        live_text, pending_text, chosen.live_path, chosen.pending_path
    )
    draft_path, status, write_reason = _write_draft(chosen.live_path, draft_text)
    if status is not None:
        return {**shape, "status": status, "reason": write_reason}
    logger.debug(
        "get_config_update_draft: %s vs %s — %d block(s) at %s",
        chosen.live_path,
        chosen.pending_path,
        blocks,
        draft_path,
    )
    payload = {
        **shape,
        "status": "ok",
        "draft_path": draft_path,
        "blocks": blocks,
        "cleanup_hint": (
            f"The draft is temporary: it lives under {DEFAULT_SCRATCH_ROOT}, "
            "which is cleared on reboot; delete it with delete_path once the "
            "merge is applied or abandoned."
        ),
    }
    session_journal.record_mutation(
        "get_config_update_draft",
        {"path": path, "pending": pending},
        payload,
        session=session,
        success_status="ok",
    )
    return payload


# --- update_package_configuration ---------------------------------------------------

ACTIONS = ("keep_existing", "accept_new", "merge")
"""The resolver's actions, the ``etc-update`` menu mapped: replace →
``accept_new``, keep → ``keep_existing``, merge → ``merge``."""

DESTRUCTIVE = ToolAnnotations(destructive_hint=True)
"""The resolver's annotations: it deletes pending files and rewrites the
live one — the destructive one of the capability, like the file mutators."""


def _pending_deletions(
    pending_paths: Sequence[str],
) -> tuple[list[str], str | None, str | None]:
    """Delete the pending files: ``(deleted, status, reason)``."""
    deleted: list[str] = []
    for path in pending_paths:
        try:
            os.unlink(path)
        except OSError as exc:
            return (
                deleted,
                status_for_error(exc),
                f"the pending file {path} could not be removed: {exc.strerror or exc}",
            )
        deleted.append(path)
    return deleted, None, None


def _install(
    data: bytes, live_path: str, attributes_from: str | None
) -> tuple[str | None, str | None]:
    """Atomically write *data* over *live_path* — the ADR 0009 pattern.

    Tempfile in the target directory, fsync, read-back verification, atomic
    ``os.replace``; then the owner and mode are restored from the live
    file's own pre-install facts — the pending file's when the live one is
    gone (the bug-#523684 case: portage produced the pending file for a
    config the admin deleted). A content-installed file whose attributes
    could not be restored reports the failure honestly.
    """
    directory = os.path.dirname(live_path) or os.sep
    st: os.stat_result | None = None
    try:
        st = os.lstat(live_path)
    except OSError:
        if attributes_from is not None:
            try:
                st = os.lstat(attributes_from)
            except OSError:
                st = None
    staged: str | None = None
    try:
        fd, staged = tempfile.mkstemp(dir=directory, prefix=f".{os.path.basename(live_path)}.")
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        with open(staged, "rb") as handle:
            if handle.read() != data:
                return str(FsStatus.IO_ERROR), "the staged file failed read-back verification"
        os.replace(staged, live_path)
        staged = None
    except OSError as exc:
        if staged is not None:
            try:
                os.unlink(staged)
            except OSError:
                pass
        return (
            status_for_error(exc),
            f"{live_path} could not be updated: {exc.strerror or exc}",
        )
    if st is not None:
        try:
            os.chmod(live_path, stat.S_IMODE(st.st_mode))
            os.chown(live_path, st.st_uid, st.st_gid)
        except OSError as exc:
            return (
                status_for_error(exc),
                f"{live_path} was updated but its owner and mode could not "
                f"be restored: {exc.strerror or exc}",
            )
    return None, None


def handle_update_package_configuration(
    path: str, action: str, draft_path: str | None = None, notes: str | None = None
) -> dict[str, Any]:
    """Resolve one config-file conflict after an update.

    The session-gated resolver of the ``config-file-updates`` capability —
    it requires an active session and its successes are recorded in the
    session journal; refusals and failures are never recorded. It acts only
    on paths that actually hold a pending ``._cfg`` file: with no conflict
    there is nothing to resolve, and the tool is not a general config
    writer. The resolution rule applies to every action — the correct
    values are the ones from before the update (the live file carries
    them), while the format is always the new one; before merging a
    format-level change, read the owning package's documentation
    (``get_package_documentation``) and the news (``list_news``).

    Actions (the ``etc-update`` menu, mapped):

    - ``keep_existing`` — delete every pending file, leave the live file
      byte-identical: the pre-update values simply win.
    - ``accept_new`` — install the latest pending version's content over
      the live file atomically, preserving the live file's owner and mode,
      then delete the pending files: the package's new default wins.
    - ``merge`` — install a resolved draft (``draft_path``, generated by
      ``get_config_update_draft`` and edited with ``edit_file``): the draft
      is validated — it must exist under the scratch root and carry no
      unresolved conflict markers — then installed over the live file with
      the owner and mode preserved, and the pending files are deleted.
      Without a ``draft_path`` the call acknowledges a manual merge — the
      caller edited the live file directly through the file tools — and
      only cleans the pending files up; the server cannot verify a manual
      merge, so ``notes`` carries the caller's rationale into the journal.

    Statuses: ``ok``; ``no_active_session``; ``invalid_action``;
    ``invalid_path``; ``protected_path`` (the built-in floor or an
    operator ``[protected_paths]`` pattern covers the target — the
    protection model wins and the draft flow is the only path left);
    ``no_pending_update``; ``unsupported_file_type`` (the live path
    exists but is not a regular file); ``invalid_draft_path``;
    ``unresolved_markers``; ``invalid_encoding``; and the classified
    filesystem statuses of the failed write or deletion.

    Args:
        path: The absolute path of the live config file.
        action: ``keep_existing``, ``accept_new``, or ``merge``.
        draft_path: For ``merge`` — the resolved draft under the scratch
            root; omitted to acknowledge a manual merge.
        notes: Optional rationale, recorded in the journal with the
            resolution.

    Returns:
        A JSON-compatible dict with ``status``, ``path``, ``action``,
        ``removed_pending`` (every pending file deleted), ``live_updated``
        (whether the live file was rewritten), and ``reason`` (``null``
        when ``ok``; otherwise the explanation).
    """
    shape: dict[str, Any] = {
        "path": path,
        "action": action,
        "removed_pending": [],
        "live_updated": False,
        "reason": None,
    }
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    session_id: str = session
    if action not in ACTIONS:
        return {
            **shape,
            "status": "invalid_action",
            "reason": (
                f"{action!r} is not an action — the accepted actions are "
                "keep_existing, accept_new, and merge"
            ),
        }
    if not os.path.isabs(path):
        return {
            **shape,
            "status": str(FsStatus.INVALID_PATH),
            "reason": f"{path!r} is not an absolute path",
        }
    violation = check_mutation(MutationRequest(operation="edit", target=path))
    if violation is not None:
        return {**shape, "status": violation.status, "reason": violation.reason}
    conflicts, refusal = _scan_conflicts(path)
    if refusal is not None:
        return {**shape, "status": refusal[0], "reason": refusal[1]}
    pending_paths = [conflict.pending_path for conflict in conflicts]
    try:
        live_st: os.stat_result | None = os.lstat(path)
    except OSError:
        live_st = None  # the admin deleted the live file: portage forced the pending one
    if live_st is not None and not stat.S_ISREG(live_st.st_mode):
        return {
            **shape,
            "status": "unsupported_file_type",
            "reason": (
                f"{path} is not a regular file (it is a "
                f"{type_name(live_st.st_mode)}) — the resolver handles regular files"
            ),
        }

    def finish(status: str, reason: str | None = None, **extra: Any) -> dict[str, Any]:
        response = {**shape, "status": status, "reason": reason, **extra}
        if status == "ok":
            session_journal.record_success(
                "update_package_configuration",
                {"path": path, "action": action, "draft_path": draft_path, "notes": notes},
                response,
                session=session_id,
            )
        logger.debug("update_package_configuration: %s — %s", path, status)
        return response

    if action == "keep_existing":
        deleted, status, reason = _pending_deletions(pending_paths)
        if status is not None:
            return finish(status, reason, removed_pending=deleted)
        return finish("ok", removed_pending=deleted)

    chosen, _reason = _select_pending(conflicts, None)
    if chosen is None:  # unreachable while conflicts is non-empty; typed honestly
        return finish("no_pending_update", "no pending update could be selected")

    if action == "accept_new":
        try:
            with open(chosen.pending_path, "rb") as handle:
                data = handle.read()
        except OSError as exc:
            return finish(
                status_for_error(exc),
                f"the pending file {chosen.pending_path} could not be read: {exc.strerror or exc}",
            )
        status, reason = _install(data, path, attributes_from=chosen.pending_path)
        if status is not None:
            return finish(status, reason)
        deleted, status, reason = _pending_deletions(pending_paths)
        if status is not None:
            return finish(status, reason, live_updated=True, removed_pending=deleted)
        return finish("ok", live_updated=True, removed_pending=deleted)

    # merge
    if draft_path is None:
        deleted, status, reason = _pending_deletions(pending_paths)
        if status is not None:
            return finish(status, reason, removed_pending=deleted)
        return finish("ok", removed_pending=deleted)
    return _merge_with_draft(shape, finish, path, draft_path, pending_paths)


def _merge_with_draft(
    shape: dict[str, Any],
    finish: Callable[..., dict[str, Any]],
    path: str,
    draft_path: str,
    pending_paths: list[str],
) -> dict[str, Any]:
    """The ``merge`` action with a draft: validate, install, clean up."""
    draft_root = os.path.join(DEFAULT_SCRATCH_ROOT, DRAFT_SUBDIR)
    normalized = os.path.normpath(draft_path)
    if not os.path.isabs(draft_path) or not (
        normalized == draft_root or normalized.startswith(draft_root + os.sep)
    ):
        return finish(
            "invalid_draft_path",
            f"the draft {draft_path!r} does not live under the scratch root "
            f"{draft_root} — drafts are generated by get_config_update_draft",
        )
    try:
        with open(normalized, "rb") as handle:
            draft_bytes = handle.read()
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            return finish(
                "invalid_draft_path",
                f"the draft {draft_path!r} does not exist — generate it with "
                "get_config_update_draft",
            )
        return finish(
            status_for_error(exc),
            f"the draft {draft_path!r} could not be read: {exc.strerror or exc}",
        )
    try:
        draft_text = draft_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return finish(
            str(FsStatus.INVALID_ENCODING),
            f"the draft {draft_path!r} is not valid UTF-8 text",
        )
    markers = unresolved_marker_count(draft_text)
    if markers:
        return finish(
            "unresolved_markers",
            f"the draft {draft_path!r} still carries {markers} unresolved "
            "conflict marker(s) — resolve them with edit_file before merging",
        )
    status, reason = _install(
        draft_bytes, path, attributes_from=pending_paths[0] if pending_paths else None
    )
    if status is not None:
        return finish(status, reason)
    deleted, status, reason = _pending_deletions(pending_paths)
    if status is not None:
        return finish(status, reason, live_updated=True, removed_pending=deleted)
    return finish("ok", live_updated=True, removed_pending=deleted)


# --- the completed-run snapshot ----------------------------------------------------


class ConfigUpdateSnapshotStatus(StrEnum):
    """What the post-merge config-updates snapshot reports.

    ``updates_pending`` carries the rows — at least one CONFIG_PROTECT path
    holds pending ``._cfg`` updates; ``no_updates_pending`` is the quiet
    success (nothing pending anywhere); ``unavailable`` means the scan could
    not be taken — or could not read every protected entry — and the reason
    explains (tool output hides nothing).
    """

    UPDATES_PENDING = "updates_pending"
    NO_UPDATES_PENDING = "no_updates_pending"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class ConfigUpdateSnapshotRow:
    """One conflicted live path inside a :class:`ConfigUpdateSnapshot`.

    Attributes:
        path: The live config file's path.
        pending: Its pending ``._cfg`` file count.
    """

    path: str
    pending: int


@dataclass(frozen=True, slots=True)
class ConfigUpdateSnapshot:
    """The pending config-updates state taken once, at completion.

    Attributes:
        status: The outcome of the scan.
        rows: One :class:`ConfigUpdateSnapshotRow` per conflicted live
            path, sorted by path; empty unless ``updates_pending``.
        problems: Preformatted descriptions of the protect entries the scan
            could not read — the snapshot hides nothing.
        reason: The explanation for an ``unavailable`` snapshot; ``None``
            otherwise.
    """

    status: ConfigUpdateSnapshotStatus
    rows: tuple[ConfigUpdateSnapshotRow, ...] = ()
    problems: tuple[str, ...] = ()
    reason: str | None = None


def build_config_update_snapshot() -> ConfigUpdateSnapshot:
    """The post-success snapshot: scan the host's pending config updates.

    The state-based scan of design decision 1 — the same source of truth
    emerge's own end-of-run notice scans — never a parse of emerge's output:
    it catches conflicts older than the run, and the notice would be
    ambiguous anyway (trap 58). A failure never propagates: the snapshot
    degrades to ``unavailable`` with the reason, the ``_count_news``
    contract.
    """
    try:
        host = portage_config_updates.config_protect_snapshot()
    except Exception as exc:
        logger.error("the config-updates scan failed: %s", exc)
        return ConfigUpdateSnapshot(
            status=ConfigUpdateSnapshotStatus.UNAVAILABLE,
            reason=f"the config-updates scan failed: {exc}",
        )
    result = scan_pending(host.protect, host.mask, host.root)
    counts: dict[str, int] = {}
    for conflict in result.conflicts:
        counts[conflict.live_path] = counts.get(conflict.live_path, 0) + 1
    rows = tuple(
        ConfigUpdateSnapshotRow(path=path, pending=pending)
        for path, pending in sorted(counts.items())
    )
    problems = tuple(f"{problem.path} — {problem.reason}" for problem in result.problems)
    if not rows and problems:
        return ConfigUpdateSnapshot(
            status=ConfigUpdateSnapshotStatus.UNAVAILABLE,
            problems=problems,
            reason=(
                "the config-updates scan could not read every protected "
                "entry: " + "; ".join(problems)
            ),
        )
    status = (
        ConfigUpdateSnapshotStatus.UPDATES_PENDING
        if rows
        else ConfigUpdateSnapshotStatus.NO_UPDATES_PENDING
    )
    return ConfigUpdateSnapshot(status=status, rows=rows, problems=problems)


_TOOL_HANDLERS: tuple[tuple[str, Callable[..., dict[str, Any]], ToolAnnotations], ...] = (
    ("list_config_files_updates", handle_list_config_files_updates, READ_ONLY),
    ("get_config_update_diff", handle_get_config_update_diff, READ_ONLY),
    ("get_config_update_draft", handle_get_config_update_draft, MUTATING),
    ("update_package_configuration", handle_update_package_configuration, DESTRUCTIVE),
)
"""Each tool's client-facing name, handler, and registration annotations.

The handler's docstring is what MCP clients see as the description — one
source of truth for both (the convention ``package_info`` establishes).
"""

TOOL_NAMES: tuple[str, ...] = tuple(name for name, _, _ in _TOOL_HANDLERS)
"""The MCP tool names clients see."""


def register(server: MCPServer[None]) -> None:
    """Register the config-file-updates tools on *server*.

    No description string is passed: the SDK takes each handler's docstring,
    which keeps the client-facing description and the API reference in sync
    by construction.
    """
    for name, handler, annots in _TOOL_HANDLERS:
        server.add_tool(handler, name=name, annotations=annots)
        logger.debug("registered tool %s", name)
