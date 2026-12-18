"""The filesystem tools (capability: ``filesystem-tools``).

The tool surface over the host's files and directories: metadata
(``stat_path``), directory listing (``list_directory``), content reading
(``read_file`` — full, head, tail, and a middle range), mount points
(``list_mounts``), and — in the mutation half of this module — create,
edit, delete, rename, copy, chown, and chmod. The background search tools
live in :mod:`mcp_gentoo.file_search`.

Conventions enforced here (``query-conventions`` capability): search
strings are case-sensitive regular expressions with search semantics;
unbounded lists paginate with ``offset``/``limit`` (the
server-configured default — 64 in the shipped configuration) and a
``total``; output hides nothing — per-file problems are listed with a
reason, and truncation exists only through pagination or an explicit flag,
never silently. Every failure carries a classified status from
:mod:`mcp_gentoo.fs_status` with a human- and LLM-readable reason, and OS
errors map through the errno table.

Reads are never restricted by protection: protected, special, and system
paths remain statable, listable, and readable — the protection model
(:mod:`mcp_gentoo.path_protection`) bounds mutations only. Blocking file
I/O runs off the event loop (``asyncio.to_thread``), and every read is
bounded: a blocking pseudo-file (``/proc/kmsg`` and friends) surfaces
``read_timeout`` instead of hanging the single uvicorn worker (design
decisions 2 and 3, verified on the target host).

The handler's docstring is what MCP clients see as the tool description —
one source of truth for both.
"""

from __future__ import annotations

import asyncio
import codecs
import difflib
import errno
import grp
import logging
import os
import pwd
import re
import select
import shutil
import stat as stat_module
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mcp_types import ToolAnnotations

from mcp_gentoo import repos_conf, session_journal, sync_state, timestamps
from mcp_gentoo.fs_inputs import (
    FsInputError,
    resolve_group,
    resolve_owner,
    validate_mode,
    validate_path,
)
from mcp_gentoo.fs_io import (
    BINARY_PROBE_BYTES,
    read_bounded,
    resolve_full_read_max_bytes,
    resolve_line_max_bytes,
    resolve_read_timeout_seconds,
)
from mcp_gentoo.fs_status import OK, FsStatus, reason_for_error, status_for_error
from mcp_gentoo.path_protection import MutationRequest, check_mutation
from mcp_gentoo.query_args import require_page, require_read_window, resolve_default_limit
from mcp_gentoo.text_modes import resolve_head_tail_lines

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

RANGE_SCAN_MAX_BYTES: int | None = None
"""The effective range-mode scan cap — unset until the bridge runs.

How far ``read_file``'s range mode scans forward to locate ``start_line``;
a range start beyond it refuses ``file_too_large``. The single source is
``[read_limits].range_scan_max_bytes`` (ADR 0033): the entry point bridges
it at startup (:func:`configure_read_limits`), and
:func:`resolve_range_scan_max_bytes` fails loudly when unconfigured.
"""

MOUNTINFO_PATH = "/proc/self/mountinfo"
"""The kernel's mount table — parsed directly, never via ``findmnt``."""

MOUNTINFO_MAX_BYTES: int | None = None
"""The scan cap for the mount table read — unset until the bridge runs.

The single source is ``[read_limits].mountinfo_max_bytes`` (ADR 0033);
:func:`resolve_mountinfo_max_bytes` fails loudly when unconfigured.
"""

_READ_CHUNK = 65536
"""The read granularity for the forward head scan."""

_TAIL_CHUNK = 4096
"""The read granularity for the backward tail scan.

Small on purpose: the scan stops as soon as it has one line more than the
caller asked for, so a small step reads only the bytes those lines occupy.
"""


def type_name(mode: int) -> str:
    """The readable entry type for a ``st_mode`` value."""
    if stat_module.S_ISREG(mode):
        return "file"
    if stat_module.S_ISDIR(mode):
        return "directory"
    if stat_module.S_ISLNK(mode):
        return "symlink"
    if stat_module.S_ISFIFO(mode):
        return "fifo"
    if stat_module.S_ISCHR(mode):
        return "character_device"
    if stat_module.S_ISBLK(mode):
        return "block_device"
    if stat_module.S_ISSOCK(mode):
        return "socket"
    return "unknown"


def _name_for_uid(uid: int) -> str | None:
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return None


def _name_for_gid(gid: int) -> str | None:
    try:
        return grp.getgrgid(gid).gr_name
    except KeyError:
        return None


def _decode_strict(data: bytes) -> tuple[str | None, str | None]:
    """Decode *data* as UTF-8, withholding an incomplete trailing sequence.

    Returns ``(text, error)``: exactly one is ``None``. The caller guarantees
    *data* starts on a character boundary — a backward tail read starts at an
    arbitrary byte offset, so ``_read_tail`` cuts it at its first newline
    before calling. The incremental decoder withholds an incomplete
    *trailing* sequence instead of raising, so a scan cap cutting a multi-byte
    character is not a decoding error.
    """
    try:
        decoder = codecs.getincrementaldecoder("utf-8")("strict")
        return decoder.decode(data), None
    except UnicodeDecodeError as exc:
        return None, str(exc)


def _decode_tail_buffer(buffer: bytes, reached_start: bool) -> tuple[str | None, str | None]:
    """Decode a tail buffer that may start mid-line.

    A backward read's buffer begins at an arbitrary byte offset, so everything
    before its first newline is a partial line the operation cannot return:
    it is cut. With ``reached_start`` the whole file is in hand and the buffer
    starts at byte zero — decoded as-is.
    """
    if reached_start:
        return _decode_strict(buffer)
    first_newline = buffer.find(b"\n")
    if first_newline == -1:
        return "", None  # no complete line in the buffer
    return _decode_strict(buffer[first_newline + 1 :])


def _truncate_lines(lines: list[str]) -> tuple[list[str], bool]:
    """Cap each line at the configured per-line cap; report whether any was cut."""
    cap = resolve_line_max_bytes()
    truncated = False
    result: list[str] = []
    for line in lines:
        if len(line) > cap:
            result.append(line[:cap])
            truncated = True
        else:
            result.append(line)
    return result, truncated


def _is_binary(data: bytes) -> bool:
    """The first-chunk binary probe: a NUL byte in the window means binary."""
    return b"\0" in data[:BINARY_PROBE_BYTES]


# --- stat_path ----------------------------------------------------------------


async def handle_stat_path(path: str) -> dict[str, Any]:
    """Report one path's metadata: type, size, mode, owner, group, modification time.

    Symlinks are followed: the result describes the link's target, which is
    what ``list_directory`` distinguishes from the link itself. Owner and
    group are reported by name when the system databases resolve them, and
    by numeric id with a note otherwise. Metadata is a read: protected,
    special, and system paths remain statable.

    Statuses: ``ok``; ``invalid_path`` (the argument is not an absolute
    path); ``not_found``, ``permission_denied``, ``read_only_fs``,
    ``io_error`` (OS errors through the errno table).

    Args:
        path: An absolute path to a file, directory, or other entry.

    Returns:
        A JSON-compatible dict with ``status``, ``path``, ``type``, ``size``
        (bytes), ``mode`` (four-digit octal, e.g. ``"0644"``), ``owner``
        (name or ``null``), ``owner_id``, ``group`` (name or ``null``),
        ``group_id``, ``modified`` (host-local ISO-8601 with offset), and ``reason`` (``null``
        on success; carries the note when an id has no name).
    """
    shape: dict[str, Any] = {
        "path": None,
        "type": None,
        "size": None,
        "mode": None,
        "owner": None,
        "owner_id": None,
        "group": None,
        "group_id": None,
        "modified": None,
    }
    try:
        target = validate_path(path)
    except FsInputError as exc:
        return {"status": str(exc.status), "reason": exc.reason, **shape}
    shape["path"] = target
    try:
        info = await asyncio.to_thread(os.stat, target)
    except OSError as exc:
        return {
            "status": str(status_for_error(exc)),
            "reason": reason_for_error(exc),
            **shape,
        }
    owner_name = _name_for_uid(info.st_uid)
    group_name = _name_for_gid(info.st_gid)
    notes: list[str] = []
    if owner_name is None:
        notes.append(f"owner uid {info.st_uid} has no name in the user database")
    if group_name is None:
        notes.append(f"group gid {info.st_gid} has no name in the group database")
    return {
        "status": OK,
        "reason": "; ".join(notes) if notes else None,
        "path": target,
        "type": type_name(info.st_mode),
        "size": info.st_size,
        "mode": f"{stat_module.S_IMODE(info.st_mode):04o}",
        "owner": owner_name,
        "owner_id": info.st_uid,
        "group": group_name,
        "group_id": info.st_gid,
        "modified": timestamps.format_local(info.st_mtime),
    }


# --- list_directory -----------------------------------------------------------


def _scan_directory(path: str) -> list[dict[str, Any]]:
    """The directory's immediate children, sorted by name, each with type and size.

    An entry whose metadata cannot be read is listed with type ``unknown``
    and the reason — output hides nothing.
    """
    entries: list[dict[str, Any]] = []
    with os.scandir(path) as scanner:
        for entry in scanner:
            record: dict[str, Any] = {
                "name": entry.name,
                "type": None,
                "size": None,
                "reason": None,
            }
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError as exc:
                record["type"] = "unknown"
                record["reason"] = reason_for_error(exc)
            else:
                entry_type = type_name(info.st_mode)
                record["type"] = entry_type
                record["size"] = info.st_size if entry_type == "file" else None
            entries.append(record)
    entries.sort(key=lambda record: record["name"])
    return entries


async def handle_list_directory(
    path: str,
    offset: int = 0,
    limit: int | None = None,
) -> dict[str, Any]:
    """List a directory's immediate children: name, type, and size for files.

    The listing is a read and works on protected paths, on ``/``, and on
    directories holding special files; symlinks appear as ``symlink``
    entries and are not followed. Results paginate with ``offset``,
    ``limit`` (server-configured default — 64 in the shipped
    configuration), and ``total``, sorted deterministically by
    name, so pages are stable for an unchanged directory.

    Statuses: ``ok``; ``invalid_path``; ``not_found``; ``not_a_directory``
    (the target is a file); ``invalid_page`` (the pagination arguments are
    outside the query-conventions domain); ``permission_denied``,
    ``read_only_fs``, ``io_error`` (OS errors through the errno table).

    Args:
        path: An absolute path to a directory.
        offset: How many entries to skip (at least 0).
        limit: The page size (at least 1; the server-configured default —
            64 in the shipped configuration — when omitted; no hard maximum).

    Returns:
        A JSON-compatible dict with ``status``, ``path``, ``entries`` (the
        page, each ``{name, type, size, reason}``), ``total``, ``offset``,
        ``limit``, and ``reason`` (``null`` on success).
    """
    if limit is None:
        limit = resolve_default_limit()
    shape: dict[str, Any] = {
        "path": None,
        "entries": [],
        "total": 0,
        "offset": offset,
        "limit": limit,
    }
    try:
        target = validate_path(path)
    except FsInputError as exc:
        return {"status": str(exc.status), "reason": exc.reason, **shape}
    refusal = require_page(offset, limit)
    if refusal is not None:
        return {"status": refusal[0], "reason": refusal[1]}
    shape["path"] = target
    try:
        entries = await asyncio.to_thread(_scan_directory, target)
    except OSError as exc:
        return {"status": str(status_for_error(exc)), "reason": reason_for_error(exc), **shape}
    return {
        "status": OK,
        "reason": None,
        "path": target,
        "entries": entries[offset : offset + limit],
        "total": len(entries),
        "offset": offset,
        "limit": limit,
    }


# --- read_file ----------------------------------------------------------------


def configure_read_limits(
    *, range_scan_max_bytes: int, mountinfo_max_bytes: int, diff_max_lines: int
) -> None:
    """Apply the loader's file-tool read limits; called once at startup.

    The bridge globals start unset (ADR 0033): the loader has already
    validated every value, so this only installs them, and the resolver
    functions fail loudly until it runs.
    """
    global RANGE_SCAN_MAX_BYTES, MOUNTINFO_MAX_BYTES, DIFF_MAX_LINES
    RANGE_SCAN_MAX_BYTES = range_scan_max_bytes
    MOUNTINFO_MAX_BYTES = mountinfo_max_bytes
    DIFF_MAX_LINES = diff_max_lines


def resolve_range_scan_max_bytes() -> int:
    """The configured range-mode scan cap.

    Raises:
        RuntimeError: When unconfigured — a programming error surfacing as
            a server fault, never as a caller refusal.
    """
    if RANGE_SCAN_MAX_BYTES is None:
        raise RuntimeError(
            "the range scan cap is not configured — the entry point must "
            "bridge [read_limits].range_scan_max_bytes before serving"
        )
    return RANGE_SCAN_MAX_BYTES


def resolve_mountinfo_max_bytes() -> int:
    """The configured mount-table scan cap.

    Raises:
        RuntimeError: When unconfigured — a programming error surfacing as
            a server fault, never as a caller refusal.
    """
    if MOUNTINFO_MAX_BYTES is None:
        raise RuntimeError(
            "the mountinfo scan cap is not configured — the entry point must "
            "bridge [read_limits].mountinfo_max_bytes before serving"
        )
    return MOUNTINFO_MAX_BYTES


def resolve_diff_max_lines() -> int:
    """The configured diff line cap.

    Raises:
        RuntimeError: When unconfigured — a programming error surfacing as
            a server fault, never as a caller refusal.
    """
    if DIFF_MAX_LINES is None:
        raise RuntimeError(
            "the diff line cap is not configured — the entry point must "
            "bridge [read_limits].diff_max_lines before serving"
        )
    return DIFF_MAX_LINES


def _read_full(path: str, info: os.stat_result) -> dict[str, Any]:
    """The full-read core: whole content, or a classified refusal."""
    cap = resolve_full_read_max_bytes()
    timeout = resolve_read_timeout_seconds()
    data, timed_out = read_bounded(path, max_bytes=cap + 1, timeout=timeout)
    base = {"path": path, "mode": "full", "content": None, "lines": None, "bytes_read": len(data)}
    if timed_out:
        return {
            "status": str(FsStatus.READ_TIMEOUT),
            "reason": (
                f"the read of {path!r} did not complete within the "
                f"{timeout}-second bound per wait — the path may be "
                "a blocking pseudo-file"
            ),
            **base,
            "lines_returned": None,
            "more_exists": False,
            "line_truncated": False,
        }
    if len(data) > cap:
        size_note = (
            f"the file reports {info.st_size} bytes"
            if info.st_size > 0
            else f"the file is at least {cap + 1} bytes"
        )
        return {
            "status": str(FsStatus.FILE_TOO_LARGE),
            "reason": (
                f"{path!r} exceeds the {cap}-byte full-read limit: "
                f"{size_note} — head and tail modes remain available for it"
            ),
            **base,
            "lines_returned": None,
            "more_exists": False,
            "line_truncated": False,
        }
    if _is_binary(data):
        return {
            "status": str(FsStatus.IS_BINARY),
            "reason": f"{path!r} carries NUL bytes in its first {BINARY_PROBE_BYTES} bytes — it is binary, not text",
            **base,
            "lines_returned": None,
            "more_exists": False,
            "line_truncated": False,
        }
    text, error = _decode_strict(data)
    if error is not None or text is None:
        return {
            "status": str(FsStatus.INVALID_ENCODING),
            "reason": f"{path!r} is not valid UTF-8: {error}",
            **base,
            "lines_returned": None,
            "more_exists": False,
            "line_truncated": False,
        }
    return {
        "status": OK,
        "reason": None,
        "content": text,
        "lines": None,
        "lines_returned": None,
        "more_exists": False,
        "line_truncated": False,
        "bytes_read": len(data),
        "path": path,
        "mode": "full",
    }


def _read_head(path: str, lines: int) -> dict[str, Any]:
    """The head core: the first *lines* lines, or a classified refusal."""
    # One byte past the cap distinguishes "the file ends here" from "there
    # is more": reading cap+1 bytes makes EOF detection exact.
    cap = resolve_full_read_max_bytes()
    timeout = resolve_read_timeout_seconds()
    data, timed_out = read_bounded(path, max_bytes=cap + 1, timeout=timeout)
    cap_hit = len(data) > cap
    data = data[:cap]
    base = {"path": path, "mode": "head", "content": None, "bytes_read": len(data)}
    if timed_out:
        return {
            "status": str(FsStatus.READ_TIMEOUT),
            "reason": (
                f"the read of {path!r} did not complete within the "
                f"{timeout}-second bound per wait — the path may be "
                "a blocking pseudo-file"
            ),
            **base,
            "lines": None,
            "lines_returned": 0,
            "more_exists": True,
            "line_truncated": False,
        }
    if _is_binary(data):
        return {
            "status": str(FsStatus.IS_BINARY),
            "reason": (
                f"{path!r} carries NUL bytes in its first {BINARY_PROBE_BYTES} bytes — "
                "it is binary, not text"
            ),
            **base,
            "lines": None,
            "lines_returned": 0,
            "more_exists": True,
            "line_truncated": False,
        }
    text, error = _decode_strict(data)
    if error is not None or text is None:
        return {
            "status": str(FsStatus.INVALID_ENCODING),
            "reason": f"{path!r} is not valid UTF-8: {error}",
            **base,
            "lines": None,
            "lines_returned": 0,
            "more_exists": True,
            "line_truncated": False,
        }
    all_lines = text.splitlines()
    returned, truncated = _truncate_lines(all_lines[:lines])
    # A scan cap cutting mid-line leaves a partial last line: it counts as
    # "more exists", and the line itself comes back capped and flagged.
    return {
        "status": OK,
        "reason": None,
        "content": None,
        "lines": returned,
        "lines_returned": len(returned),
        "more_exists": len(all_lines) > lines or cap_hit,
        "line_truncated": truncated,
        "bytes_read": len(data),
    }


def _read_tail_backward(fd: int, size: int, lines: int) -> tuple[bytes, bool, bool] | None:
    """Read the file's end backward until *lines*+1 newlines or the start.

    Returns ``(buffer, reached_start, cap_hit)`` or ``None`` on timeout.
    The buffer is the contiguous tail bytes in forward order; the caller
    cuts it at its first newline when ``reached_start`` is False.
    """
    chunks: list[bytes] = []
    collected = 0
    newlines = 0
    pos = size
    cap = resolve_full_read_max_bytes()
    timeout = resolve_read_timeout_seconds()
    while pos > 0 and newlines <= lines and collected < cap:
        step = min(_TAIL_CHUNK, pos)
        pos -= step
        ready, _, _ = select.select([fd], [], [], timeout)
        if not ready:
            return None
        os.lseek(fd, pos, os.SEEK_SET)
        data = os.read(fd, step)
        if not data:
            break
        chunks.append(data)
        collected += len(data)
        newlines += data.count(b"\n")
    return b"".join(reversed(chunks)), pos == 0, collected >= cap


def _read_tail(path: str, info: os.stat_result, lines: int) -> dict[str, Any]:
    """The tail core: the last *lines* lines, or a classified refusal."""
    base = {"path": path, "mode": "tail", "content": None}

    def refuse(
        status: FsStatus, reason: str, *, bytes_read: int, more_exists: bool
    ) -> dict[str, Any]:
        return {
            "status": str(status),
            "reason": reason,
            **base,
            "lines": None,
            "lines_returned": 0,
            "more_exists": more_exists,
            "line_truncated": False,
            "bytes_read": bytes_read,
        }

    size = info.st_size
    cap = resolve_full_read_max_bytes()
    timeout = resolve_read_timeout_seconds()
    if size > 0:
        # Seekable: read backward from the end — a huge file's tail costs
        # only the bytes those lines occupy.
        fd = os.open(path, os.O_RDONLY)
        try:
            backward = _read_tail_backward(fd, size, lines)
        finally:
            os.close(fd)
        if backward is None:
            return refuse(
                FsStatus.READ_TIMEOUT,
                f"the read of {path!r} did not complete within the {timeout}-second bound per wait",
                bytes_read=0,
                more_exists=True,
            )
        buffer, reached_start, _ = backward
    else:
        # Non-seekable (procfs sizes lie): read one byte past the cap so EOF
        # detection is exact, and refuse honestly when the true end is out
        # of reach rather than return the wrong lines.
        data, timed_out = read_bounded(path, max_bytes=cap + 1, timeout=timeout)
        if timed_out:
            return refuse(
                FsStatus.READ_TIMEOUT,
                f"the read of {path!r} did not complete within the "
                f"{timeout}-second bound per wait — the path may "
                "be a blocking pseudo-file",
                bytes_read=len(data),
                more_exists=True,
            )
        if len(data) > cap:
            return refuse(
                FsStatus.FILE_TOO_LARGE,
                f"{path!r} is non-seekable and larger than the "
                f"{cap}-byte scan cap, so its true tail is unreachable",
                bytes_read=len(data),
                more_exists=True,
            )
        buffer, reached_start = data, True
    if _is_binary(buffer):
        return refuse(
            FsStatus.IS_BINARY,
            f"{path!r} carries NUL bytes in the {BINARY_PROBE_BYTES} bytes read — "
            "the content read is binary, not text",
            bytes_read=len(buffer),
            more_exists=not reached_start,
        )
    text, error = _decode_tail_buffer(buffer, reached_start)
    if error is not None or text is None:
        return refuse(
            FsStatus.INVALID_ENCODING,
            f"{path!r} is not valid UTF-8: {error}",
            bytes_read=len(buffer),
            more_exists=not reached_start,
        )
    all_lines = text.splitlines()
    returned, truncated = _truncate_lines(all_lines[-lines:])
    return {
        "status": OK,
        "reason": None,
        "content": None,
        "lines": returned,
        "lines_returned": len(returned),
        "more_exists": not reached_start or len(all_lines) > lines,
        "line_truncated": truncated,
        "bytes_read": len(buffer),
    }


def _read_range(path: str, start_line: int, lines: int) -> dict[str, Any]:
    """The range core: the chunk starting at line *start_line*, or a refusal.

    One streaming loop over the file, no seeking — the same code serves
    seekable files and procfs, where sizes lie (design decision 14):

    1. **Skip** ``start_line - 1`` newlines under the range scan cap, so a
       range start beyond the cap refuses ``file_too_large`` and a start
       past EOF comes back empty with the file's line count in the note.
    2. **Accumulate** the chunk — ``lines`` lines plus one line of
       lookahead for the ``more_exists`` verdict — under the full-read
       bound, exactly like head's cap handling.

    The chunk starts on a line boundary (right after the skipped newline),
    so decoding never begins mid-line; a bound cutting mid-line leaves a
    partial last line that counts as "more exists" (head semantics). The
    binary probe runs on what the chunk holds — the content the caller
    actually receives.
    """
    base: dict[str, Any] = {
        "path": path,
        "mode": "range",
        "content": None,
        "lines": None,
        "lines_returned": 0,
        "more_exists": False,
        "line_truncated": False,
        "first_line": start_line,
        "last_line": None,
        "more_before": False,
    }
    cap = resolve_full_read_max_bytes()
    timeout = resolve_read_timeout_seconds()
    scan_cap = resolve_range_scan_max_bytes()

    def refuse(status: FsStatus, reason: str, *, bytes_read: int) -> dict[str, Any]:
        return {"status": str(status), "reason": reason, **base, "bytes_read": bytes_read}

    def past_eof(counted: int, trailing: bool, *, bytes_read: int) -> dict[str, Any]:
        total = counted + (1 if trailing else 0)
        return {
            "status": str(OK),
            "reason": (
                f"the range starts at line {start_line} but the file has "
                f"{total} line{'' if total == 1 else 's'} — the range starts past the end"
            ),
            **base,
            "lines": [],
            "lines_returned": 0,
            "bytes_read": bytes_read,
        }

    fd = os.open(path, os.O_RDONLY)
    try:
        # Phase 1: skip to the start line, counting newlines.
        scanned = 0
        counted = 0
        last_byte = b""
        buffer = bytearray()
        if start_line > 1:
            remaining = start_line - 1
            first = True
            while remaining > 0:
                ready, _, _ = select.select([fd], [], [], timeout)
                if not ready:
                    return refuse(
                        FsStatus.READ_TIMEOUT,
                        f"the read of {path!r} did not complete within the "
                        f"{timeout}-second bound per wait — the path may be "
                        "a blocking pseudo-file",
                        bytes_read=scanned,
                    )
                chunk = os.read(fd, _READ_CHUNK)
                if not chunk:
                    trailing = last_byte not in (b"", b"\n")
                    return past_eof(counted, trailing, bytes_read=scanned)
                scanned += len(chunk)
                last_byte = chunk[-1:]
                if first:
                    first = False
                    if _is_binary(chunk):
                        return refuse(
                            FsStatus.IS_BINARY,
                            f"{path!r} carries NUL bytes in its first "
                            f"{BINARY_PROBE_BYTES} bytes — it is binary, not text",
                            bytes_read=scanned,
                        )
                pos = 0
                skipped = 0
                while skipped < remaining:
                    newline = chunk.find(b"\n", pos)
                    if newline == -1:
                        pos = len(chunk)
                        break
                    pos = newline + 1
                    skipped += 1
                counted += skipped
                remaining -= skipped
                if remaining == 0:
                    # The start line begins inside this chunk, after the
                    # (start_line-1)-th newline; the overshoot seeds the chunk.
                    buffer += chunk[pos:]
                elif scanned >= scan_cap:
                    return refuse(
                        FsStatus.FILE_TOO_LARGE,
                        f"{path!r}: line {start_line} begins beyond the "
                        f"{scan_cap}-byte range scan cap — the scan read "
                        f"{scanned} bytes without reaching it; head and tail remain available",
                        bytes_read=scanned,
                    )

        # Phase 2: accumulate the chunk — `lines` lines plus one of lookahead.
        while buffer.count(b"\n") <= lines and len(buffer) <= cap:
            ready, _, _ = select.select([fd], [], [], timeout)
            if not ready:
                return refuse(
                    FsStatus.READ_TIMEOUT,
                    f"the read of {path!r} did not complete within the "
                    f"{timeout}-second bound per wait — the path may be "
                    "a blocking pseudo-file",
                    bytes_read=scanned + len(buffer),
                )
            chunk = os.read(fd, _READ_CHUNK)
            if not chunk:
                break
            scanned += len(chunk)
            buffer += chunk
        cap_hit = len(buffer) > cap
        data = bytes(buffer[:cap])

        if _is_binary(data[:BINARY_PROBE_BYTES]):
            return refuse(
                FsStatus.IS_BINARY,
                f"{path!r} carries NUL bytes in the first {BINARY_PROBE_BYTES} bytes of "
                "its chunk — the content read is binary, not text",
                bytes_read=scanned,
            )
        text, error = _decode_strict(data)
        if error is not None or text is None:
            return refuse(
                FsStatus.INVALID_ENCODING,
                f"{path!r} is not valid UTF-8: {error}",
                bytes_read=scanned,
            )
        all_lines = text.splitlines()
        if not all_lines:
            # The chunk is empty at EOF: the start line sits at or past the
            # end, and the file holds exactly the `counted` skipped lines.
            return past_eof(counted, False, bytes_read=scanned)
        returned, truncated = _truncate_lines(all_lines[:lines])
        return {
            "status": str(OK),
            "reason": None,
            "path": path,
            "mode": "range",
            "content": None,
            "lines": returned,
            "lines_returned": len(returned),
            "first_line": start_line,
            "last_line": start_line + len(returned) - 1 if returned else None,
            "more_before": start_line > 1 and bool(returned),
            "more_exists": len(all_lines) > lines or cap_hit,
            "line_truncated": truncated,
            "bytes_read": scanned,
        }
    finally:
        os.close(fd)


def _read_file_sync(path: str, mode: str, lines: int, start_line: int | None) -> dict[str, Any]:
    """The blocking core of ``read_file``; the handler runs it off the loop."""
    info = os.stat(path)  # follows symlinks; OSError maps in the handler
    if not stat_module.S_ISREG(info.st_mode):
        if stat_module.S_ISDIR(info.st_mode):
            # Let the open refuse: a directory read is an OS-level error.
            raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), path)
        return {
            "status": str(FsStatus.SPECIAL_FILE),
            "reason": (
                f"the path {path!r} is a special file ({type_name(info.st_mode)}): "
                "content reads refuse it — stat and listing remain available"
            ),
            "path": path,
            "mode": mode,
            "content": None,
            "lines": None,
            "lines_returned": 0,
            "more_exists": False,
            "line_truncated": False,
            "bytes_read": 0,
        }
    if mode == "full":
        return _read_full(path, info)
    if mode == "head":
        return _read_head(path, lines)
    if mode == "range":
        assert start_line is not None  # the handler validated it
        return _read_range(path, start_line, lines)
    return _read_tail(path, info, lines)


async def handle_read_file(
    path: str,
    mode: str = "full",
    lines: int | None = None,
    start_line: int | None = None,
) -> dict[str, Any]:
    """Read a file's content: the whole file, its first or last N lines, or a middle range.

    ``mode`` selects ``full``, ``head``, ``tail``, or ``range``. Head and
    tail count lines (the server-configured default — 20 in the shipped
    configuration — when ``lines`` is omitted); range reads the middle of
    the file: the ``lines`` lines starting at the 1-based ``start_line``, reported with
    their positions (``first_line``/``last_line``) and whether content
    exists before and after them (``more_before``/``more_exists``). A range
    start beyond the file's end returns zero lines with the file's line
    count in the note; a range start beyond the documented scan cap
    refuses ``file_too_large`` — head and tail stay available. The result
    reports the lines returned and whether more content exists beyond
    them. A full read above the documented size limit refuses with
    ``file_too_large`` and the size — head, tail, and range remain
    available for large files, and tail reads a large seekable file
    backward, so it costs only the lines it returns. Binary content (a NUL
    byte in the first chunk read) refuses with ``is_binary``; content that
    is not valid UTF-8 refuses with ``invalid_encoding``; over-long lines
    come back truncated with an explicit ``line_truncated`` flag; a read
    that blocks reports ``read_timeout`` rather than hanging. Symlinks are
    followed. Reading is never restricted by protection.

    Statuses: ``ok``; ``invalid_path``; ``not_found``; ``is_binary``;
    ``invalid_encoding``; ``file_too_large``; ``read_timeout``;
    ``special_file``; ``invalid_chunk`` (the read-window arguments are
    outside the query-conventions domain); ``permission_denied``,
    ``read_only_fs``, ``io_error`` (OS errors through the errno table).

    Args:
        path: An absolute path to a regular file.
        mode: ``full``, ``head``, ``tail``, or ``range``.
        lines: The line count for head, tail, and range (at least 1; the
            server-configured default — 20 in the shipped configuration —
            when omitted).
        start_line: The 1-based line the range chunk starts at — required
            in range mode, at least 1; rejected in every other mode.

    Returns:
        A JSON-compatible dict with ``status``, ``path``, ``mode``,
        ``content`` (full mode, else ``null``), ``lines`` (head/tail/range,
        else ``null``), ``lines_returned``, ``more_exists``,
        ``line_truncated``, ``bytes_read``, and ``reason`` (``null`` on
        success; a note when a range starts past the file's end). Range
        responses additionally carry ``first_line``, ``last_line``, and
        ``more_before``.
    """
    shape: dict[str, Any] = {
        "path": None,
        "mode": mode,
        "content": None,
        "lines": None,
        "lines_returned": 0,
        "more_exists": False,
        "line_truncated": False,
        "bytes_read": 0,
    }
    if mode == "range":
        shape["first_line"] = None
        shape["last_line"] = None
        shape["more_before"] = False
    try:
        target = validate_path(path)
    except FsInputError as exc:
        return {"status": str(exc.status), "reason": exc.reason, **shape}
    if lines is None:
        lines = resolve_head_tail_lines()
    refusal = require_read_window(mode, lines, start_line)
    if refusal is not None:
        return {"status": refusal[0], "reason": refusal[1]}
    shape["path"] = target
    try:
        return await asyncio.to_thread(_read_file_sync, target, mode, lines, start_line)
    except OSError as exc:
        return {"status": str(status_for_error(exc)), "reason": reason_for_error(exc), **shape}


# --- list_mounts ---------------------------------------------------------------


def _unescape_mount_path(path: str) -> str:
    """Undo the mountinfo octal escapes (``\\040`` space, ``\\011`` tab, …)."""
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), path)


def parse_mountinfo(text: str) -> list[dict[str, Any]]:
    """Parse ``/proc/self/mountinfo`` into mount records, in kernel order.

    Each record carries the mount point (unescaped), source, filesystem
    type, and read-only flag. Malformed lines are skipped — the kernel's
    own table is authoritative, and a line this parser cannot read says
    nothing about the mount table's contents.
    """
    mounts: list[dict[str, Any]] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 6 or "-" not in parts:
            continue
        separator = parts.index("-")
        if separator + 2 >= len(parts):
            continue
        mount_options = parts[5].split(",")
        super_options = parts[separator + 3].split(",") if separator + 3 < len(parts) else []
        mounts.append(
            {
                "mountpoint": _unescape_mount_path(parts[4]),
                "source": parts[separator + 2],
                "fstype": parts[separator + 1],
                "read_only": "ro" in mount_options or "ro" in super_options,
            }
        )
    return mounts


async def handle_list_mounts(
    offset: int = 0,
    limit: int | None = None,
) -> dict[str, Any]:
    """List the host's mount points: mount point, source, filesystem type, read-only flag.

    The table is parsed from the kernel's own mount info
    (``/proc/self/mountinfo``), never via a subprocess. Listing mounts is a
    system read: it remains callable during a synchronization and on
    protected paths. Results paginate with ``offset``, ``limit``
    (server-configured default — 64 in the shipped configuration), and
    ``total``; the order is the kernel's mount order, stable for an
    unchanged mount table.

    Statuses: ``ok``; ``invalid_path`` never applies (no path argument);
    ``invalid_page`` (the pagination arguments are outside the
    query-conventions domain); ``read_timeout``; ``permission_denied``,
    ``read_only_fs``, ``io_error`` (OS errors through the errno table).

    Args:
        offset: How many mounts to skip (at least 0).
        limit: The page size (at least 1; the server-configured default —
            64 in the shipped configuration — when omitted; no hard maximum).

    Returns:
        A JSON-compatible dict with ``status``, ``mounts`` (the page, each
        ``{mountpoint, source, fstype, read_only}``), ``total``, ``offset``,
        ``limit``, and ``reason`` (``null`` on success).
    """
    if limit is None:
        limit = resolve_default_limit()
    shape: dict[str, Any] = {"mounts": [], "total": 0, "offset": offset, "limit": limit}
    refusal = require_page(offset, limit)
    if refusal is not None:
        return {"status": refusal[0], "reason": refusal[1]}

    def read_mountinfo() -> str:
        data, timed_out = read_bounded(
            MOUNTINFO_PATH,
            max_bytes=resolve_mountinfo_max_bytes(),
            timeout=resolve_read_timeout_seconds(),
        )
        if timed_out:
            raise TimeoutError(f"the read of {MOUNTINFO_PATH} did not complete within the bound")
        return data.decode("utf-8", errors="replace")

    try:
        text = await asyncio.to_thread(read_mountinfo)
    except (OSError, TimeoutError) as exc:
        if isinstance(exc, TimeoutError):
            return {"status": str(FsStatus.READ_TIMEOUT), "reason": str(exc), **shape}
        return {"status": str(status_for_error(exc)), "reason": reason_for_error(exc), **shape}
    mounts = parse_mountinfo(text)
    return {
        "status": OK,
        "reason": None,
        "mounts": mounts[offset : offset + limit],
        "total": len(mounts),
        "offset": offset,
        "limit": limit,
    }


# --- mutation plumbing ---------------------------------------------------------

DEFAULT_FILE_MODE = 0o644
"""The creation default for files: owner writes, everyone else reads."""

DEFAULT_DIRECTORY_MODE = 0o755
"""The creation default for directories, applied to every created level."""

DIFF_MAX_LINES: int | None = None
"""The cap on returned diff lines — unset until the bridge runs.

Beyond it the diff is truncated with a flag. The single source is
``[read_limits].diff_max_lines`` (ADR 0033); :func:`resolve_diff_max_lines`
fails loudly when unconfigured.
"""

_TMP_PREFIX = ".mcp-gentoo-"
_TMP_SUFFIX = ".tmp"
"""The tempfile shape of the atomic write path; same directory as the target."""

_PSEUDO_FILESYSTEM_TYPES = frozenset({"proc", "sysfs"})
"""The mount types whose writes take the in-place path (design decision 2)."""

_SPECIAL_TYPES = frozenset({"fifo", "socket", "character_device", "block_device"})
"""The entry types a mutation refuses with ``special_file``."""

READ_ONLY = ToolAnnotations(read_only_hint=True)
"""The MCP annotation read tools carry: the call changes nothing."""

DESTRUCTIVE = ToolAnnotations(destructive_hint=True)
"""The MCP annotation mutation tools carry: the call changes the filesystem."""


def under_path(path: str, base: str) -> bool:
    """Whether *path* is *base* or lives under it (normalized, no prefix traps).

    ``/var/db/repos`` protects against ``/var/db/repos-gentoo`` sitting
    beside it: the comparison is segment-aware, not a bare string prefix.
    """
    normalized = os.path.normpath(path)
    normalized_base = os.path.normpath(base)
    return normalized == normalized_base or normalized.startswith(normalized_base + os.sep)


def mutation_sync_guard(paths: Sequence[str]) -> dict[str, str] | None:
    """The ``sync_in_progress`` refusal for mutations under the repository base.

    The query-conventions delta: while a synchronization runs, a filesystem
    tool that would mutate a path under the repository base refuses — the
    tree is being modified and the write would race it. Paths outside the
    base, and read-only tools, remain callable.
    """
    if not sync_state.is_syncing():
        return None
    base = repos_conf.repos_base()
    for path in paths:
        if under_path(path, base):
            return {
                "status": sync_state.SYNC_IN_PROGRESS,
                "reason": (
                    f"a repository synchronization is in progress and {path!r} is under "
                    f"the repository base {base!r}; the tree is being modified — try "
                    "again after the sync completes"
                ),
            }
    return None


class _MutationRefused(Exception):
    """A refusal raised inside a mutation's worker core.

    The worker runs off the event loop, so a refusal it discovers mid-work
    (a special file, a vanished entry) travels back as this exception and
    the handler shapes it into the classified response — the same statuses
    the pre-flight checks produce.
    """

    def __init__(self, status: FsStatus | str, reason: str) -> None:
        super().__init__(reason)
        self.status = str(status)
        self.reason = reason


def _log_mutation(
    operation: str, subject: str, outcome: str, *, resolved: str | None = None
) -> None:
    """The audit record every mutation leaves behind (ADR 0002 mechanism).

    The diff an edit returns is transient; the journal is the record of what
    changed — path, operation, and outcome, success or failure. A mutation
    that carries a resolved path (delete) records it too: the journal shows
    where the operation actually landed, not only where it was aimed.
    """
    if resolved is not None:
        logger.info(
            "filesystem mutation %s on %s (resolved %s): %s", operation, subject, resolved, outcome
        )
    else:
        logger.info("filesystem mutation %s on %s: %s", operation, subject, outcome)


def _finish(
    operation: str,
    subject: str,
    response: dict[str, Any],
    *,
    resolved: str | None = None,
    journal: tuple[str, dict[str, Any], str] | None = None,
) -> dict[str, Any]:
    """Log the mutation's outcome and hand the response back.

    When *journal* carries the session-gate context — the tool name, the
    call parameters, and the session id the gate admitted the call under
    (add-session-history) — a successful response is also recorded in the
    session journal; refused and failed responses are never recorded, so
    the journal answers "what changed", not "what was tried". A journal
    write failure does not undo the mutation: the response reports the
    audit gap (design decision 6).
    """
    _log_mutation(operation, subject, str(response["status"]), resolved=resolved)
    if journal is not None and response.get("status") == OK:
        tool, parameters, session = journal
        session_journal.record_success(tool, parameters, response, session=session)
    return response


def _mount_fstype(path: str) -> str | None:
    """The filesystem type of *path*'s mount, from the kernel's mount table.

    The longest mount point that prefixes *path* wins — the same data
    ``list_mounts`` exposes. ``None`` when the table cannot be read; callers
    then take the atomic path, the real-filesystem assumption.
    """
    try:
        text = Path(MOUNTINFO_PATH).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    best_fstype: str | None = None
    best_length = -1
    for mount in parse_mountinfo(text):
        point: str = mount["mountpoint"]
        if point == "/" or path.startswith(point + "/") or path == point:
            if len(point) > best_length:
                best_fstype = mount["fstype"]
                best_length = len(point)
    return best_fstype


def _is_pseudo_filesystem(path: str) -> bool:
    """Whether *path*'s mount is procfs or sysfs — the in-place write territory."""
    return _mount_fstype(path) in _PSEUDO_FILESYSTEM_TYPES


def _write_in_place(path: str, data: bytes) -> None:
    """Write *data* over *path* directly — procfs/sysfs carry no atomicity.

    rename-over does not work on these filesystems (verified on the target
    host: EXDEV), so the write goes straight at the entry; a crash
    mid-write can leave a partial sysctl value, the documented consequence.
    """
    with open(path, "wb") as handle:
        handle.write(data)


def _write_atomic(path: str, data: bytes, info: os.stat_result) -> None:
    """Replace *path* with *data* atomically, preserving its owner and mode.

    The tempfile lives **in the target directory** — same filesystem, so the
    replace is atomic and no EXDEV or ``PrivateTmp`` surprise can occur.
    A new inode loses the original's owner and mode, so both are re-applied
    before the replace. A failure at any step leaves the target untouched
    and removes the temporary file.
    """
    directory = os.path.dirname(path) or "/"
    descriptor, temporary = tempfile.mkstemp(dir=directory, prefix=_TMP_PREFIX, suffix=_TMP_SUFFIX)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chown(temporary, info.st_uid, info.st_gid)
        os.chmod(temporary, stat_module.S_IMODE(info.st_mode))
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _write_target(path: str, data: bytes, info: os.stat_result) -> None:
    """The write-path selection: atomic on real filesystems, in-place on pseudo."""
    if _is_pseudo_filesystem(path):
        _write_in_place(path, data)
    else:
        _write_atomic(path, data, info)


def _classify_or_refuse(path: str) -> tuple[os.stat_result, str]:
    """The entry's ``lstat`` and type, raising the ``special_file`` refusal for specials."""
    info = os.lstat(path)
    kind = type_name(info.st_mode)
    if kind in _SPECIAL_TYPES:
        raise _MutationRefused(
            FsStatus.SPECIAL_FILE,
            f"the path {path!r} is a special file ({kind}): mutations refuse it — "
            "stat, listing, and name-only search remain available",
        )
    return info, kind


# --- create_path ---------------------------------------------------------------


def _create_directories(path: str) -> None:
    """Create *path* and its missing parents, each at the default mode.

    ``makedirs`` applies the umask, so every created level is chmod'ed to
    the default explicitly — the result never depends on the daemon's umask.
    """
    missing: list[str] = []
    current = path
    while not os.path.lexists(current):
        missing.append(current)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    os.makedirs(path, exist_ok=True)
    for directory in missing:
        os.chmod(directory, DEFAULT_DIRECTORY_MODE)


def _create_sync(path: str, kind: str, uid: int, gid: int, mode: int | None) -> dict[str, Any]:
    """The blocking core of ``create_path``; returns the notes and the mode.

    ``uid``/``gid`` of ``-1`` mark an omitted ownership parameter. When both
    are omitted the spec's default applies — ``root:root``, attempted
    explicitly so the result never depends on the daemon's inherited
    identity: production runs as root and always lands it; a non-root
    development daemon gets ``PermissionError`` and keeps the inherited
    ownership, logged at debug level (the default is not a request the
    daemon failed). When one is given, ``-1`` keeps that field inherited
    (``os.chown`` semantics). An explicitly requested owner or group the
    daemon cannot grant is a note, not a failure: the path exists, and
    output hides nothing.
    """
    if os.path.lexists(path):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), path)
    notes: list[str] = []
    if kind == "directory":
        _create_directories(path)
        final_mode = mode if mode is not None else DEFAULT_DIRECTORY_MODE
        os.chmod(path, final_mode)
    else:
        final_mode = mode if mode is not None else DEFAULT_FILE_MODE
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, final_mode)
        os.close(descriptor)
        # The open's mode is umask-masked; set it explicitly.
        os.chmod(path, final_mode)
    if uid != -1 or gid != -1:
        try:
            os.chown(path, uid, gid)
        except PermissionError as exc:
            notes.append(
                f"ownership {uid}:{gid} could not be set ({exc.strerror}); "
                "the path keeps its inherited ownership"
            )
    else:
        try:
            os.chown(path, 0, 0)
        except PermissionError as exc:
            logger.debug(
                "the default root:root ownership could not be set for %s "
                "(%s); a non-root daemon keeps the inherited ownership",
                path,
                exc.strerror,
            )
    return {"notes": notes, "mode": f"{final_mode:04o}"}


async def handle_create_path(
    path: str,
    kind: str = "file",
    owner: str | int | None = None,
    group: str | int | None = None,
    mode: int | None = None,
) -> dict[str, Any]:
    """Create a file or a directory with explicit, umask-independent defaults.

    A directory is created recursively, together with its missing parents —
    every created level at mode 0755. Created paths default to mode 0644
    (files) or 0755 (directories), set explicitly so the result never
    depends on the daemon's umask, and to root:root ownership — the spec's
    default, attempted explicitly; a non-root development daemon keeps its
    own inherited ownership. The optional ``owner``,
    ``group``, and ``mode`` parameters apply to the created target; an
    ownership the daemon cannot grant is reported in ``notes``, not failed.
    An existing target refuses with ``target_exists``; a file's parent
    directory must already exist.

    The protection model applies before anything is created: a path under a
    protected pattern, directly under ``/``, or under a pseudo-filesystem
    outside the kernel-tunable scope refuses with ``protected_path``.

    Host mutations run inside a session: with no active session the call
    refuses ``no_active_session`` — ``start_session`` opens one
    (query-conventions).

    Statuses: ``ok``; ``no_active_session``; ``invalid_path``; ``invalid_owner``; ``invalid_mode``;
    ``invalid_kind`` (the ``kind`` argument is neither ``file`` nor ``directory``);
    ``protected_path``; ``target_exists``; ``not_found`` (a missing parent
    for a file); ``permission_denied``, ``read_only_fs``, ``io_error`` (OS
    errors through the errno table).

    Args:
        path: An absolute path to create.
        kind: ``file`` or ``directory``.
        owner: The owner — a user name or numeric id; default root.
        group: The group — a group name or numeric id; default root.
        mode: The mode in octal (0–07777); default 0644 for files, 0755
            for directories.

    Returns:
        A JSON-compatible dict with ``status``, ``path``, ``kind``, ``mode``
        (the created path's octal mode), ``notes`` (what could not be
        applied, e.g. an ownership change a non-root daemon cannot grant),
        and ``reason`` (``null`` on success).
    """
    shape: dict[str, Any] = {"path": None, "kind": kind, "mode": None, "notes": []}
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    try:
        target = validate_path(path)
    except FsInputError as exc:
        return _finish("create", path, {"status": str(exc.status), "reason": exc.reason, **shape})
    shape["path"] = target
    try:
        if kind not in ("file", "directory"):
            raise FsInputError(
                FsStatus.INVALID_KIND, f"kind must be 'file' or 'directory'; got {kind!r}"
            )
        uid = resolve_owner(owner)
        gid = resolve_group(group)
        file_mode = validate_mode(mode) if mode is not None else None
    except FsInputError as exc:
        return _finish("create", path, {"status": str(exc.status), "reason": exc.reason, **shape})
    refusal = mutation_sync_guard([target])
    if refusal is not None:
        return _finish("create", target, {**refusal, **shape})
    violation = check_mutation(MutationRequest(operation="create", target=target))
    if violation is not None:
        return _finish(
            "create", target, {"status": violation.status, "reason": violation.reason, **shape}
        )
    try:
        result = await asyncio.to_thread(
            _create_sync,
            target,
            kind,
            # -1 marks an omitted ownership parameter: both omitted defaults
            # the new path to root:root, attempted explicitly (design
            # decision 8); one omitted keeps that field inherited.
            -1 if uid is None else uid,
            -1 if gid is None else gid,
            file_mode,
        )
    except OSError as exc:
        return _finish(
            "create",
            target,
            {"status": str(status_for_error(exc)), "reason": reason_for_error(exc), **shape},
        )
    return _finish(
        "create",
        target,
        {
            "status": OK,
            "reason": None,
            "path": target,
            "kind": kind,
            "mode": result["mode"],
            "notes": result["notes"],
        },
        journal=(
            "create_path",
            {"path": path, "kind": kind, "owner": owner, "group": group, "mode": mode},
            session,
        ),
    )


# --- delete_path ---------------------------------------------------------------


def _delete_sync(path: str, recursive: bool) -> list[str]:
    """The blocking core of ``delete_path``; returns everything removed.

    A symlink is removed as a link, its target untouched. A recursive delete
    removes the tree bottom-up, treating symlinked directories as links
    (the walk never follows them). A non-empty directory without the flag
    lets ``rmdir`` refuse: the ENOTEMPTY maps to ``not_empty_directory``.
    """
    _, kind = _classify_or_refuse(path)
    if kind == "directory":
        if not recursive:
            os.rmdir(path)
            return [path]
        deleted: list[str] = []
        for dirpath, dirnames, filenames in os.walk(path, topdown=False):
            for name in filenames:
                candidate = os.path.join(dirpath, name)
                os.unlink(candidate)
                deleted.append(candidate)
            for name in dirnames:
                candidate = os.path.join(dirpath, name)
                if os.path.islink(candidate):
                    os.unlink(candidate)
                else:
                    os.rmdir(candidate)
                deleted.append(candidate)
        os.rmdir(path)
        deleted.append(path)
        return deleted
    os.unlink(path)
    return [path]


_GLOB_CHARS = frozenset("*?[")
"""The characters a caller might mistake for a pattern.

Deletion performs no expansion — a path carrying these names one literal
file — and the ``not_found`` reason says so, because the confusion is the
LLM's most likely error (design decision 22).
"""


def _literal_path_hint(path: str) -> str:
    """The reason suffix a wildcard-carrying ``not_found`` gets."""
    return (
        " — the path is used literally: this tool performs no glob or pattern "
        "expansion, so a pattern-like string names one literal file"
    )


async def handle_delete_path(path: str, recursive: bool = False) -> dict[str, Any]:
    """Delete a path and return the list of everything removed.

    The path is one literal absolute path: no glob, regex, or pattern
    expansion exists — a pattern-like string names a single literal file,
    and a ``not_found`` on a path carrying ``*``, ``?``, or ``[`` says so
    in its reason. A directory is removed only when empty, unless
    ``recursive`` is set; a non-empty directory without the flag reports
    ``not_empty_directory``. A symlink is removed as a link, leaving its
    target intact. Special files (fifo, socket, device node) refuse with
    ``special_file``. The protection model applies first — including the
    descendant rule: a recursive delete of a directory containing protected
    paths refuses whole, naming them, so the caller can remove the
    unprotected entries individually.

    Every response carries ``resolved`` — the target's ``realpath`` at
    operation time — so a symlinked component's real destination is visible
    before the deletion lands; the audit journal records it too. The
    protection model already refuses deletes whose resolved form hits a
    protected pattern, so ``resolved`` covers the unprotected destinations.

    Host mutations run inside a session: with no active session the call
    refuses ``no_active_session`` — ``start_session`` opens one
    (query-conventions).

    Statuses: ``ok``; ``no_active_session``; ``invalid_path``; ``not_found``;
    ``not_empty_directory``; ``special_file``; ``protected_path``;
    ``permission_denied``, ``read_only_fs``, ``io_error`` (OS errors
    through the errno table).

    Args:
        path: An absolute path to remove — literal, fully specified.
        recursive: Remove a directory's whole tree, bottom-up.

    Returns:
        A JSON-compatible dict with ``status``, ``path``, ``resolved`` (the
        target's realpath at operation time), ``deleted`` (every path
        removed, in walk order), and ``reason`` (``null`` on success).
    """
    shape: dict[str, Any] = {"path": None, "resolved": None, "deleted": []}
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    try:
        target = validate_path(path)
    except FsInputError as exc:
        return _finish("delete", path, {"status": str(exc.status), "reason": exc.reason, **shape})
    shape["path"] = target
    resolved = os.path.realpath(target)
    shape["resolved"] = resolved
    refusal = mutation_sync_guard([target])
    if refusal is not None:
        return _finish("delete", target, {**refusal, **shape}, resolved=resolved)
    violation = check_mutation(
        MutationRequest(operation="delete", target=target, recursive=recursive)
    )
    if violation is not None:
        return _finish(
            "delete",
            target,
            {"status": violation.status, "reason": violation.reason, **shape},
            resolved=resolved,
        )
    try:
        deleted = await asyncio.to_thread(_delete_sync, target, recursive)
    except OSError as exc:
        status = status_for_error(exc)
        reason = reason_for_error(exc)
        if status is FsStatus.NOT_FOUND and _GLOB_CHARS & set(target):
            reason += _literal_path_hint(target)
        return _finish(
            "delete",
            target,
            {"status": str(status), "reason": reason, **shape},
            resolved=resolved,
        )
    except _MutationRefused as exc:
        return _finish(
            "delete",
            target,
            {"status": exc.status, "reason": exc.reason, **shape},
            resolved=resolved,
        )
    return _finish(
        "delete",
        target,
        {"status": OK, "reason": None, "path": target, "resolved": resolved, "deleted": deleted},
        resolved=resolved,
        journal=("delete_path", {"path": path, "recursive": recursive}, session),
    )


# --- rename_path / copy_path ---------------------------------------------------


def _preserve_ownership(source: str, destination: str) -> bool:
    """Best-effort ownership transfer for one copied entry."""
    try:
        info = os.lstat(source)
        os.lchown(destination, info.st_uid, info.st_gid)
        return True
    except OSError:
        return False


def _preserve_tree_ownership(source: str, destination: str) -> int:
    """Best-effort ownership pass over a copied tree; returns failure count."""
    failures = 0
    try:
        root_info = os.stat(source)
        os.lchown(destination, root_info.st_uid, root_info.st_gid)
    except OSError:
        failures += 1
    for dirpath, dirnames, filenames in os.walk(source, followlinks=False):
        relative = os.path.relpath(dirpath, source)
        target_dir = destination if relative == "." else os.path.join(destination, relative)
        for name in dirnames + filenames:
            try:
                info = os.lstat(os.path.join(dirpath, name))
                os.lchown(os.path.join(target_dir, name), info.st_uid, info.st_gid)
            except OSError:
                failures += 1
    return failures


def _copy_entry(source: str, destination: str) -> int:
    """Copy one entry; returns the count of entries whose ownership failed.

    A directory tree is copied with its symlinks preserved as links (the
    walk never follows them, so no cycle or escape); a single file resolves
    a symlink source to its content. Mode and timestamps are preserved by
    the copy itself; ownership is a best-effort pass reported by the count.
    """
    kind = type_name(os.lstat(source).st_mode)
    if kind == "directory":
        shutil.copytree(source, destination, symlinks=True, dirs_exist_ok=True)
        return _preserve_tree_ownership(source, destination)
    shutil.copyfile(source, destination)
    shutil.copystat(source, destination)
    return 0 if _preserve_ownership(source, destination) else 1


def _ownership_notes(failures: int) -> list[str]:
    if not failures:
        return []
    plural = "y" if failures == 1 else "ies"
    return [
        f"ownership of {failures} entr{plural} could not be preserved "
        "(the daemon lacks the privilege to chown them)"
    ]


def _rename_sync(source: str, destination: str, overwrite: bool) -> dict[str, Any]:
    """The blocking core of ``rename_path``.

    ``os.replace`` carries the move; a cross-device move (EXDEV) falls back
    to copy-then-delete and reports that it was not atomic.
    """
    _classify_or_refuse(source)
    if os.path.lexists(destination):
        _classify_or_refuse(destination)
        if not overwrite:
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), destination)
    notes: list[str] = []
    atomic = True
    try:
        os.replace(source, destination)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        failures = _copy_entry(source, destination)
        _delete_sync(source, recursive=True)
        notes.extend(_ownership_notes(failures))
        notes.append(
            "the move crossed filesystems and fell back to copy-then-delete; it was not atomic"
        )
        atomic = False
    return {"atomic": atomic, "notes": notes}


def _copy_sync(source: str, destination: str, overwrite: bool) -> dict[str, Any]:
    """The blocking core of ``copy_path``."""
    _classify_or_refuse(source)
    if os.path.lexists(destination):
        if not overwrite:
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), destination)
        _classify_or_refuse(destination)
    failures = _copy_entry(source, destination)
    return {"notes": _ownership_notes(failures)}


async def handle_rename_path(
    source: str,
    destination: str,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Move a path to a new name or location.

    An existing destination refuses with ``target_exists`` unless
    ``overwrite`` is set — then the move follows POSIX rename semantics (an
    existing directory destination must be empty). A cross-filesystem move
    falls back to copy-then-delete and reports that it was not atomic. The
    protection model applies to source and destination: a protected source
    refuses (moving it away removes it from the protected location), and a
    protected destination refuses (the move would create there); a directory
    rename walks its subtree and refuses when any descendant is protected.

    Host mutations run inside a session: with no active session the call
    refuses ``no_active_session`` — ``start_session`` opens one
    (query-conventions).

    Statuses: ``ok``; ``no_active_session``; ``invalid_path``; ``not_found`` (the source);
    ``target_exists``; ``special_file``; ``protected_path``;
    ``permission_denied``, ``read_only_fs``, ``io_error`` (OS errors
    through the errno table).

    Args:
        source: An absolute path to move.
        destination: An absolute path to move it to.
        overwrite: Replace an existing destination.

    Returns:
        A JSON-compatible dict with ``status``, ``source``, ``destination``,
        ``atomic`` (whether the move was a single atomic replace), ``notes``
        (what the operation could not preserve or do atomically), and
        ``reason`` (``null`` on success).
    """
    shape: dict[str, Any] = {
        "source": None,
        "destination": None,
        "atomic": None,
        "notes": [],
    }
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    try:
        validated_source = validate_path(source)
        validated_destination = validate_path(destination)
    except FsInputError as exc:
        return _finish("rename", source, {"status": str(exc.status), "reason": exc.reason, **shape})
    shape["source"] = validated_source
    shape["destination"] = validated_destination
    # Both ends mutate: the source leaves, the destination is created.
    refusal = mutation_sync_guard([validated_source, validated_destination])
    if refusal is not None:
        return _finish("rename", f"{source} -> {destination}", {**refusal, **shape})
    violation = check_mutation(
        MutationRequest(
            operation="rename", target=validated_source, destination=validated_destination
        )
    )
    if violation is not None:
        return _finish(
            "rename",
            f"{source} -> {destination}",
            {"status": violation.status, "reason": violation.reason, **shape},
        )
    try:
        result = await asyncio.to_thread(
            _rename_sync, validated_source, validated_destination, overwrite
        )
    except OSError as exc:
        return _finish(
            "rename",
            f"{source} -> {destination}",
            {"status": str(status_for_error(exc)), "reason": reason_for_error(exc), **shape},
        )
    except _MutationRefused as exc:
        return _finish(
            "rename",
            f"{source} -> {destination}",
            {"status": exc.status, "reason": exc.reason, **shape},
        )
    return _finish(
        "rename",
        f"{source} -> {destination}",
        {
            "status": OK,
            "reason": None,
            "source": validated_source,
            "destination": validated_destination,
            "atomic": result["atomic"],
            "notes": result["notes"],
        },
        journal=(
            "rename_path",
            {"source": source, "destination": destination, "overwrite": overwrite},
            session,
        ),
    )


async def handle_copy_path(
    source: str,
    destination: str,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Duplicate a file or a whole directory tree.

    An existing destination refuses with ``target_exists`` unless
    ``overwrite`` is set. Copy resolves single-file symlinks to their
    content, preserves directory symlinks as links while recursing (the
    walk never follows them, so no cycle or escape), and preserves mode and
    timestamps; ownership is preserved when possible, and anything the copy
    could not preserve is reported in ``notes``. The protection model
    applies to the destination — a copy's source is a read, so a protected
    source with an open destination is allowed.

    Host mutations run inside a session: with no active session the call
    refuses ``no_active_session`` — ``start_session`` opens one
    (query-conventions).

    Statuses: ``ok``; ``no_active_session``; ``invalid_path``; ``not_found`` (the source);
    ``target_exists``; ``special_file``; ``protected_path`` (the
    destination); ``permission_denied``, ``read_only_fs``, ``io_error`` (OS
    errors through the errno table).

    Args:
        source: An absolute path to copy — a file or a directory.
        destination: An absolute path to copy it to.
        overwrite: Replace an existing destination.

    Returns:
        A JSON-compatible dict with ``status``, ``source``, ``destination``,
        ``notes`` (what the copy could not preserve), and ``reason``
        (``null`` on success).
    """
    shape: dict[str, Any] = {"source": None, "destination": None, "notes": []}
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    try:
        validated_source = validate_path(source)
        validated_destination = validate_path(destination)
    except FsInputError as exc:
        return _finish("copy", source, {"status": str(exc.status), "reason": exc.reason, **shape})
    shape["source"] = validated_source
    shape["destination"] = validated_destination
    # Only the destination mutates: a copy's source is a read.
    refusal = mutation_sync_guard([validated_destination])
    if refusal is not None:
        return _finish("copy", f"{source} -> {destination}", {**refusal, **shape})
    violation = check_mutation(
        MutationRequest(
            operation="copy", target=validated_source, destination=validated_destination
        )
    )
    if violation is not None:
        return _finish(
            "copy",
            f"{source} -> {destination}",
            {"status": violation.status, "reason": violation.reason, **shape},
        )
    try:
        result = await asyncio.to_thread(
            _copy_sync, validated_source, validated_destination, overwrite
        )
    except OSError as exc:
        return _finish(
            "copy",
            f"{source} -> {destination}",
            {"status": str(status_for_error(exc)), "reason": reason_for_error(exc), **shape},
        )
    except _MutationRefused as exc:
        return _finish(
            "copy",
            f"{source} -> {destination}",
            {"status": exc.status, "reason": exc.reason, **shape},
        )
    return _finish(
        "copy",
        f"{source} -> {destination}",
        {
            "status": OK,
            "reason": None,
            "source": validated_source,
            "destination": validated_destination,
            "notes": result["notes"],
        },
        journal=(
            "copy_path",
            {"source": source, "destination": destination, "overwrite": overwrite},
            session,
        ),
    )


# --- edit_file ------------------------------------------------------------------


def _edit_sync(
    path: str,
    content: str | None,
    replacements: list[dict[str, str]] | None,
) -> dict[str, Any]:
    """The blocking core of ``edit_file``; returns the diff and write state.

    Every check runs before any replacement: the size limit, the binary
    probe, and the decode. The write goes through the mount-selected path —
    atomic on real filesystems, in-place on procfs and sysfs.
    """
    # The lstat serves two masters: the special-file refusal and the
    # owner/mode the atomic write re-applies. Directories fail on the read
    # below (EISDIR → io_error); special files refuse here.
    info, _ = _classify_or_refuse(path)
    cap = resolve_full_read_max_bytes()
    timeout = resolve_read_timeout_seconds()
    data, timed_out = read_bounded(path, max_bytes=cap + 1, timeout=timeout)
    if timed_out:
        raise _MutationRefused(
            FsStatus.READ_TIMEOUT,
            f"the read of {path!r} did not complete within the {timeout}-second bound per wait",
        )
    if len(data) > cap:
        size_note = (
            f"the file reports {info.st_size} bytes"
            if info.st_size > 0
            else f"the file is at least {cap + 1} bytes"
        )
        raise _MutationRefused(
            FsStatus.FILE_TOO_LARGE,
            f"{path!r} exceeds the {cap}-byte edit limit: {size_note}",
        )
    if b"\0" in data[:BINARY_PROBE_BYTES]:
        raise _MutationRefused(
            FsStatus.IS_BINARY,
            f"{path!r} carries NUL bytes in its first {BINARY_PROBE_BYTES} bytes — "
            "it is binary, not text",
        )
    try:
        old_text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _MutationRefused(
            FsStatus.INVALID_ENCODING, f"{path!r} is not valid UTF-8: {exc}"
        ) from exc
    if content is not None:
        new_text = content
    else:
        new_text = old_text
        for replacement in replacements or ():
            old = replacement["old"]
            new = replacement["new"]
            count = new_text.count(old)
            if count == 0:
                raise _MutationRefused(
                    FsStatus.NO_MATCH,
                    f"the text {old!r} does not occur in {path!r}; nothing was written",
                )
            if count > 1:
                raise _MutationRefused(
                    FsStatus.AMBIGUOUS_MATCH,
                    f"the text {old!r} occurs {count} times in {path!r}; a replacement "
                    "must match exactly once, and nothing was written",
                )
            new_text = new_text.replace(old, new, 1)
    if new_text == old_text:
        return {"diff": "", "diff_truncated": False, "diff_lines_total": 0, "written": False}
    diff_lines = list(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=path,
            tofile=path,
        )
    )
    total = len(diff_lines)
    diff_cap = resolve_diff_max_lines()
    diff_truncated = total > diff_cap
    if diff_truncated:
        diff_lines = diff_lines[:diff_cap]
    _write_target(path, new_text.encode("utf-8"), info)
    return {
        "diff": "".join(diff_lines),
        "diff_truncated": diff_truncated,
        "diff_lines_total": total,
        "written": True,
    }


async def handle_edit_file(
    path: str,
    content: str | None = None,
    replacements: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Replace a file's content and return the unified diff of the change.

    Exactly one of ``content`` (full replacement) or ``replacements`` (an
    ordered list of ``{old, new}`` objects) is given. Each ``old`` must
    match exactly once against the content as modified by the preceding
    replacements: zero matches report ``no_match`` and several report
    ``ambiguous_match``, both without writing. An edit that changes nothing
    returns an empty diff without rewriting the file. Every check — the size
    limit, the binary probe, the UTF-8 decode — runs before any replacement.
    The write is atomic on real filesystems (a concurrent reader sees the
    old or the new content, never a partial one) and in-place under procfs
    and sysfs, which carry no atomicity guarantee. The edit replaces the
    entry itself: a symlink at the path becomes a regular file, and hard
    links are broken by the replace.

    Host mutations run inside a session: with no active session the call
    refuses ``no_active_session`` — ``start_session`` opens one
    (query-conventions).

    Statuses: ``ok``; ``no_active_session``; ``invalid_path``;
    ``invalid_payload`` (the payload carries both or neither of ``content``
    and ``replacements``, or a replacement is not an object with exactly
    the string keys ``old`` and ``new``); ``not_found``; ``is_binary``;
    ``invalid_encoding``; ``file_too_large``; ``read_timeout``;
    ``no_match``; ``ambiguous_match``; ``special_file``; ``protected_path``;
    ``permission_denied``, ``read_only_fs``, ``io_error`` (OS errors through
    the errno table).

    Args:
        path: An absolute path to the file to edit.
        content: The complete new content (full-replacement mode).
        replacements: Ordered ``{old, new}`` replacements (exact strings,
            not patterns), each matching exactly once.

    Returns:
        A JSON-compatible dict with ``status``, ``path``, ``diff`` (the
        unified diff, empty for a no-op edit), ``diff_truncated``,
        ``diff_lines_total``, ``written``, and ``reason`` (``null`` on
        success).
    """
    shape: dict[str, Any] = {
        "path": None,
        "diff": "",
        "diff_truncated": False,
        "diff_lines_total": 0,
        "written": False,
    }
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    try:
        target = validate_path(path)
    except FsInputError as exc:
        return _finish("edit", path, {"status": str(exc.status), "reason": exc.reason, **shape})
    shape["path"] = target
    try:
        if (content is None) == (replacements is None):
            raise FsInputError(
                FsStatus.INVALID_PAYLOAD,
                "edit_file takes either content or replacements, exactly one",
            )
        if replacements is not None:
            for index, replacement in enumerate(replacements):
                if (
                    not isinstance(replacement, dict)
                    or set(replacement) != {"old", "new"}
                    or not all(isinstance(value, str) for value in replacement.values())
                ):
                    raise FsInputError(
                        FsStatus.INVALID_PAYLOAD,
                        f"replacements[{index}] must be an object with exactly the "
                        "string keys 'old' and 'new'",
                    )
    except FsInputError as exc:
        return _finish("edit", target, {"status": str(exc.status), "reason": exc.reason, **shape})
    refusal = mutation_sync_guard([target])
    if refusal is not None:
        return _finish("edit", target, {**refusal, **shape})
    violation = check_mutation(MutationRequest(operation="edit", target=target))
    if violation is not None:
        return _finish(
            "edit", target, {"status": violation.status, "reason": violation.reason, **shape}
        )
    try:
        result = await asyncio.to_thread(_edit_sync, target, content, replacements)
    except OSError as exc:
        return _finish(
            "edit",
            target,
            {"status": str(status_for_error(exc)), "reason": reason_for_error(exc), **shape},
        )
    except _MutationRefused as exc:
        return _finish("edit", target, {"status": exc.status, "reason": exc.reason, **shape})
    return _finish(
        "edit",
        target,
        {
            "status": OK,
            "reason": None,
            "path": target,
            "diff": result["diff"],
            "diff_truncated": result["diff_truncated"],
            "diff_lines_total": result["diff_lines_total"],
            "written": result["written"],
        },
        journal=(
            "edit_file",
            {"path": path, "content": content, "replacements": replacements},
            session,
        ),
    )


# --- chown_path / chmod_path ----------------------------------------------------


def _chown_sync(path: str, uid: int | None, gid: int | None, recursive: bool) -> dict[str, Any]:
    """The blocking core of ``chown_path``.

    A single target follows symlinks, as POSIX does. A recursive walk acts
    on the entries themselves — directory symlinks are not followed, file
    symlinks are chowned as links — and skips entries it cannot change,
    reporting the count.
    """
    _classify_or_refuse(path)
    os.chown(path, -1 if uid is None else uid, -1 if gid is None else gid)
    if not recursive:
        return {"notes": []}
    skipped = 0
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
        for name in dirnames + filenames:
            entry = os.path.join(dirpath, name)
            try:
                kind = type_name(os.lstat(entry).st_mode)
                if kind in _SPECIAL_TYPES:
                    skipped += 1
                    continue
                if kind == "symlink":
                    os.lchown(entry, -1 if uid is None else uid, -1 if gid is None else gid)
                else:
                    os.chown(entry, -1 if uid is None else uid, -1 if gid is None else gid)
            except OSError:
                skipped += 1
    notes: list[str] = []
    if skipped:
        notes.append(f"{skipped} entries could not be changed and were skipped")
    return {"notes": notes}


def _chmod_sync(path: str, mode: int, recursive: bool) -> dict[str, Any]:
    """The blocking core of ``chmod_path``.

    A single target follows symlinks, as POSIX does. A recursive walk skips
    symlinks and special files — Linux has no lchmod, and following a link
    would touch a target outside the tree — reporting the count. The walk
    runs bottom-up and the target itself is chmod'ed last: a mode without
    the execute bit would otherwise lock the walk out of the directory.
    """
    _classify_or_refuse(path)
    if not recursive:
        os.chmod(path, mode)
        return {"notes": []}
    skipped = 0
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False, topdown=False):
        for name in dirnames + filenames:
            entry = os.path.join(dirpath, name)
            kind = type_name(os.lstat(entry).st_mode)
            if kind == "symlink" or kind in _SPECIAL_TYPES:
                skipped += 1
                continue
            os.chmod(entry, mode)
    os.chmod(path, mode)
    notes: list[str] = []
    if skipped:
        notes.append(
            f"{skipped} entries (symlinks and special files) were skipped — "
            "Linux has no lchmod and following a link would leave the tree"
        )
    return {"notes": notes}


async def handle_chown_path(
    path: str,
    owner: str | int | None = None,
    group: str | int | None = None,
    recursive: bool = False,
) -> dict[str, Any]:
    """Set a path's owner and group, by name or numeric id, optionally recursively.

    An unresolvable name reports ``invalid_owner`` — as does a call naming
    neither an owner nor a group, which would change nothing. A single
    target acts on a symlink's target, as POSIX does. The protection model
    applies first — including the descendant rule: a recursive chown of a
    directory containing protected paths refuses whole, naming them.

    Host mutations run inside a session: with no active session the call
    refuses ``no_active_session`` — ``start_session`` opens one
    (query-conventions).

    Statuses: ``ok``; ``no_active_session``; ``invalid_path``; ``invalid_owner``; ``not_found``;
    ``special_file``; ``protected_path``; ``permission_denied``,
    ``read_only_fs``, ``io_error`` (OS errors through the errno table).

    Args:
        path: An absolute path to change.
        owner: The owner — a user name or numeric id; omitted keeps it.
        group: The group — a group name or numeric id; omitted keeps it.
        recursive: Apply to the whole tree, acting on entries themselves.

    Returns:
        A JSON-compatible dict with ``status``, ``path``, ``recursive``,
        ``notes`` (entries that could not be changed), and ``reason``
        (``null`` on success).
    """
    shape: dict[str, Any] = {"path": None, "recursive": recursive, "notes": []}
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    try:
        target = validate_path(path)
    except FsInputError as exc:
        return _finish("chown", path, {"status": str(exc.status), "reason": exc.reason, **shape})
    shape["path"] = target
    try:
        uid = resolve_owner(owner)
        gid = resolve_group(group)
        if uid is None and gid is None:
            raise FsInputError(FsStatus.INVALID_OWNER, "chown_path needs an owner and/or a group")
    except FsInputError as exc:
        return _finish("chown", path, {"status": str(exc.status), "reason": exc.reason, **shape})
    refusal = mutation_sync_guard([target])
    if refusal is not None:
        return _finish("chown", target, {**refusal, **shape})
    violation = check_mutation(
        MutationRequest(operation="chown", target=target, recursive=recursive)
    )
    if violation is not None:
        return _finish(
            "chown", target, {"status": violation.status, "reason": violation.reason, **shape}
        )
    try:
        result = await asyncio.to_thread(_chown_sync, target, uid, gid, recursive)
    except OSError as exc:
        return _finish(
            "chown",
            target,
            {"status": str(status_for_error(exc)), "reason": reason_for_error(exc), **shape},
        )
    except _MutationRefused as exc:
        return _finish("chown", target, {"status": exc.status, "reason": exc.reason, **shape})
    return _finish(
        "chown",
        target,
        {
            "status": OK,
            "reason": None,
            "path": target,
            "recursive": recursive,
            "notes": result["notes"],
        },
        journal=(
            "chown_path",
            {"path": path, "owner": owner, "group": group, "recursive": recursive},
            session,
        ),
    )


async def handle_chmod_path(
    path: str,
    mode: int,
    recursive: bool = False,
) -> dict[str, Any]:
    """Set a path's mode from an octal value, optionally recursively.

    A mode outside 0–07777 reports ``invalid_mode``. A single target acts on
    a symlink's target, as POSIX does. The protection model applies first —
    including the descendant rule: a recursive chmod of a directory
    containing protected paths refuses whole, naming them.

    Host mutations run inside a session: with no active session the call
    refuses ``no_active_session`` — ``start_session`` opens one
    (query-conventions).

    Statuses: ``ok``; ``no_active_session``; ``invalid_path``; ``invalid_mode``; ``not_found``;
    ``special_file``; ``protected_path``; ``permission_denied``,
    ``read_only_fs``, ``io_error`` (OS errors through the errno table).

    Args:
        path: An absolute path to change.
        mode: The mode in octal (0–07777), setuid/setgid/sticky included.
        recursive: Apply to the whole tree, skipping symlinks and special
            files (Linux has no lchmod) and reporting the count.

    Returns:
        A JSON-compatible dict with ``status``, ``path``, ``mode`` (the
        octal mode applied), ``recursive``, ``notes``, and ``reason``
        (``null`` on success).
    """
    shape: dict[str, Any] = {"path": None, "mode": None, "recursive": recursive, "notes": []}
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    try:
        target = validate_path(path)
    except FsInputError as exc:
        return _finish("chmod", path, {"status": str(exc.status), "reason": exc.reason, **shape})
    shape["path"] = target
    try:
        file_mode = validate_mode(mode)
    except FsInputError as exc:
        return _finish("chmod", path, {"status": str(exc.status), "reason": exc.reason, **shape})
    refusal = mutation_sync_guard([target])
    if refusal is not None:
        return _finish("chmod", target, {**refusal, **shape})
    violation = check_mutation(
        MutationRequest(operation="chmod", target=target, recursive=recursive)
    )
    if violation is not None:
        return _finish(
            "chmod", target, {"status": violation.status, "reason": violation.reason, **shape}
        )
    try:
        result = await asyncio.to_thread(_chmod_sync, target, file_mode, recursive)
    except OSError as exc:
        return _finish(
            "chmod",
            target,
            {"status": str(status_for_error(exc)), "reason": reason_for_error(exc), **shape},
        )
    except _MutationRefused as exc:
        return _finish("chmod", target, {"status": exc.status, "reason": exc.reason, **shape})
    return _finish(
        "chmod",
        target,
        {
            "status": OK,
            "reason": None,
            "path": target,
            "mode": f"{file_mode:04o}",
            "recursive": recursive,
            "notes": result["notes"],
        },
        journal=(
            "chmod_path",
            {"path": path, "mode": mode, "recursive": recursive},
            session,
        ),
    )


_TOOL_HANDLERS: tuple[tuple[str, Callable[..., Any], ToolAnnotations], ...] = (
    ("stat_path", handle_stat_path, READ_ONLY),
    ("list_directory", handle_list_directory, READ_ONLY),
    ("read_file", handle_read_file, READ_ONLY),
    ("list_mounts", handle_list_mounts, READ_ONLY),
    ("create_path", handle_create_path, DESTRUCTIVE),
    ("edit_file", handle_edit_file, DESTRUCTIVE),
    ("delete_path", handle_delete_path, DESTRUCTIVE),
    ("rename_path", handle_rename_path, DESTRUCTIVE),
    ("copy_path", handle_copy_path, DESTRUCTIVE),
    ("chown_path", handle_chown_path, DESTRUCTIVE),
    ("chmod_path", handle_chmod_path, DESTRUCTIVE),
)
"""Each tool's client-facing name, handler, and MCP annotation.

The names follow the ``handle_*`` → tool-name convention the project
establishes; the handler's docstring is what MCP clients see as the
description, so the name carries the capability, not the module's internal
prefix. The annotation tells clients which tools change the filesystem:
reads carry ``read_only_hint``, mutations carry ``destructive_hint``.
"""

TOOL_NAMES: tuple[str, ...] = tuple(name for name, _, _ in _TOOL_HANDLERS)
"""The MCP tool names clients see."""


def register(server: MCPServer[None]) -> None:
    """Register the filesystem tools on *server*.

    No description string is passed: the SDK takes each handler's
    docstring, which keeps the client-facing description and the API
    reference in sync by construction.
    """
    for name, handler, tool_annotations in _TOOL_HANDLERS:
        server.add_tool(handler, name=name, annotations=tool_annotations)
        logger.debug("registered tool %s", name)
