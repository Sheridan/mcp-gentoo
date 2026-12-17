"""The background file-search tools (capability: ``filesystem-tools``).

Searches run as background jobs, the way repository synchronization does
(design decision 10): ``search_files`` launches a search and returns its
id immediately; ``search_status`` polls by id for the job's phase,
progress, and a page of results. Several searches run concurrently, each
tracked independently — there is no job-count cap (the user's explicit
decision; resource responsibility sits with the token-authenticated client).
Jobs live in the server's memory and die with it: unlike ``emerge --sync``
there is no orphaned process to detect, so no PID file — a status call
after a restart reports ``not_found``, and a search already running is
never aborted (the sync precedent).

The worker walks each root without following symlinked directories,
matches the name pattern (case-sensitive unanchored regex, query-
conventions) against the full path, and — when a content pattern is given —
matches file lines line by line; an empty content pattern reads no content
at all. Per-file problems (unreadable, binary, non-UTF-8, blocking, special,
too large) are surfaced as error records with a reason, never dropped, and
missing roots are surfaced rather than silently skipped. Stored matches and
errors honour documented caps: exceeding one sets an explicit truncation
flag with the total count, so the job never drops results silently.

The sync guard applies at launch (query-conventions delta): a search whose
roots include a path under the repository base refuses with
``sync_in_progress`` while a synchronization runs; a search already running
is not aborted.

File I/O happens in the job's worker thread, so no read can stall the
event loop (design decision 3).
"""

from __future__ import annotations

import logging
import os
import re
import stat as stat_module
import threading
import time
import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from mcp_types import ToolAnnotations

from mcp_gentoo import repos_conf, sync_state, timestamps
from mcp_gentoo.file_tools import type_name, under_path
from mcp_gentoo.fs_inputs import FsInputError, compile_pattern, validate_path
from mcp_gentoo.fs_io import (
    BINARY_PROBE_BYTES,
    DEFAULT_READ_TIMEOUT_SECONDS,
    FULL_READ_MAX_BYTES,
    LINE_MAX_BYTES,
    read_bounded,
)
from mcp_gentoo.fs_status import OK, FsStatus, reason_for_error, status_for_error

if TYPE_CHECKING:
    from collections.abc import Callable

    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 512
"""The page size every paginated tool defaults to (query-conventions)."""

MAX_STORED_MATCHES = 10_000
"""The per-job match cap; beyond it the job reports truncation, not silence."""

MAX_STORED_ERRORS = 100
"""The per-job error-record cap; the total is always reported."""

MAX_MATCH_LINES_PER_FILE = 50
"""The per-file cap on recorded matching lines; ``lines_total`` tells the truth."""

MAX_TRACKED_JOBS = 256
"""How many jobs the registry keeps; the oldest completed job is evicted beyond it."""

_SEARCH_ID_LENGTH = 12
"""The search id length — hex characters, unique per job for any practical run."""


class SearchPhase(StrEnum):
    """The lifecycle phase of a tracked search."""

    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class MatchRecord:
    """One search match: a path, what it is, and the lines that matched.

    Attributes:
        path: The full path of the matched entry.
        type: The readable entry type (``file``, ``directory``, …).
        size: The entry's size in bytes, or ``None`` when not a file.
        lines: The recorded matching lines (content mode), each
            ``{line, text}`` with the text capped at ``LINE_MAX_BYTES``.
        lines_total: Every matching line the file carries — more than
            ``len(lines)`` means the per-file cap cut the sample.
    """

    path: str
    type: str
    size: int | None
    lines: tuple[dict[str, Any], ...]
    lines_total: int


@dataclass(frozen=True, slots=True)
class SkipRecord:
    """One per-file problem met during a search, with its classified status.

    Attributes:
        path: The path that could not be searched.
        status: The classified status (``permission_denied``, ``is_binary``,
            ``invalid_encoding``, ``read_timeout``, ``special_file``,
            ``file_too_large``, …).
        reason: The human- and LLM-readable reason.
    """

    path: str
    status: str
    reason: str


class SearchJob:
    """One tracked background search.

    The worker thread mutates the state through the methods below; the
    status handler reads it through :meth:`snapshot`. A per-job lock
    guards the mutable fields, the registry lock guards the id table.
    """

    def __init__(
        self,
        search_id: str,
        roots: tuple[str, ...],
        name: str,
        content: str,
        name_re: re.Pattern[str] | None,
        content_re: re.Pattern[str] | None,
    ) -> None:
        self.search_id = search_id
        self.roots = roots
        self.name = name
        self.content = content
        self.name_re = name_re
        self.content_re = content_re
        self.started_at = time.time()
        self._lock = threading.Lock()
        self._phase = SearchPhase.RUNNING
        self._scanned = 0
        self._matches: list[MatchRecord] = []
        self._total_matches = 0
        self._matches_truncated = False
        self._errors: list[SkipRecord] = []
        self._total_errors = 0
        self._errors_truncated = False
        self._finished_at: float | None = None
        self._failure_reason: str | None = None

    def add_match(self, record: MatchRecord) -> None:
        with self._lock:
            self._total_matches += 1
            if len(self._matches) < MAX_STORED_MATCHES:
                self._matches.append(record)
            else:
                self._matches_truncated = True

    def add_error(self, path: str, status: FsStatus | str, reason: str) -> None:
        with self._lock:
            self._total_errors += 1
            if len(self._errors) < MAX_STORED_ERRORS:
                self._errors.append(SkipRecord(path=path, status=str(status), reason=reason))
            else:
                self._errors_truncated = True

    def mark_scanned(self, count: int = 1) -> None:
        with self._lock:
            self._scanned += count

    def finish(self) -> None:
        with self._lock:
            self._phase = SearchPhase.COMPLETED
            self._finished_at = time.time()

    def fail(self, reason: str) -> None:
        with self._lock:
            self._phase = SearchPhase.FAILED
            self._finished_at = time.time()
            self._failure_reason = reason

    @property
    def phase(self) -> SearchPhase:
        with self._lock:
            return self._phase

    @property
    def totals(self) -> tuple[int, int, int]:
        """The ``(matches, errors, scanned)`` counts, under the lock."""
        with self._lock:
            return self._total_matches, self._total_errors, self._scanned

    def snapshot(self, offset: int, limit: int) -> dict[str, Any]:
        """The status payload: phase, progress, a page of results, and the totals."""
        with self._lock:
            matches = self._matches[offset : offset + limit]
            errors = self._errors[offset : offset + limit]
            return {
                "search_id": self.search_id,
                "phase": str(self._phase),
                "roots": list(self.roots),
                "name": self.name,
                "content": self.content,
                "scanned": self._scanned,
                "matches": [_shape_match(record) for record in matches],
                "total_matches": self._total_matches,
                "matches_truncated": self._matches_truncated,
                "errors": [_shape_skip(record) for record in errors],
                "total_errors": self._total_errors,
                "errors_truncated": self._errors_truncated,
                # The project's timestamp convention (ADR 0031): the job's
                # epochs render through the shared helper; an epoch that has
                # not happened yet (the job still running) passes through as
                # None — the helper's overloads carry the optional contract.
                "started_at": timestamps.format_local(self.started_at),
                "finished_at": (
                    timestamps.format_local(self._finished_at)
                    if self._finished_at is not None
                    else None
                ),
                "reason": self._failure_reason,
            }


def _shape_match(record: MatchRecord) -> dict[str, Any]:
    return {
        "path": record.path,
        "type": record.type,
        "size": record.size,
        "lines": list(record.lines),
        "lines_total": record.lines_total,
    }


def _shape_skip(record: SkipRecord) -> dict[str, str]:
    return {"path": record.path, "status": record.status, "reason": record.reason}


_registry: dict[str, SearchJob] = {}
_registry_lock = threading.Lock()


def _register(job: SearchJob) -> None:
    """Add *job* to the registry, evicting the oldest completed job past the cap."""
    with _registry_lock:
        _registry[job.search_id] = job
        while len(_registry) > MAX_TRACKED_JOBS:
            for search_id, candidate in _registry.items():
                if candidate.phase is not SearchPhase.RUNNING:
                    del _registry[search_id]
                    break
            else:
                break  # every tracked job is running: nothing safe to evict


def get_search(search_id: str) -> SearchJob | None:
    """The tracked job for *search_id*, or ``None`` when unknown or evicted."""
    with _registry_lock:
        return _registry.get(search_id)


def _run_search(job: SearchJob) -> None:
    """The worker body: walk every root, recording matches and skips."""
    try:
        for root in job.roots:
            _search_root(job, root)
    except Exception as exc:  # defensive: a job must never die silently
        job.fail(f"the search failed unexpectedly: {exc}")
        logger.exception("search %s failed", job.search_id)
    else:
        job.finish()
        matches, errors, scanned = job.totals
        logger.info(
            "search %s completed: %d match(es), %d error(s) over %d path(s)",
            job.search_id,
            matches,
            errors,
            scanned,
        )


def _search_root(job: SearchJob, root: str) -> None:
    """Walk one root deterministically; a directory root is scope, not candidate.

    The root directory itself is the caller's scope declaration and is not
    offered as a match — its children are. A file root is the entry and is
    considered directly, which makes per-file search a one-root search.
    """
    try:
        info = os.stat(root)  # follows symlinks: a symlinked root is searched
    except OSError as exc:
        job.add_error(root, status_for_error(exc), reason_for_error(exc))
        return
    if stat_module.S_ISDIR(info.st_mode):
        for dirpath, dirnames, filenames in os.walk(
            root,
            followlinks=False,
            onerror=lambda error: job.add_error(
                error.filename or root, status_for_error(error), reason_for_error(error)
            ),
        ):
            dirnames.sort()
            filenames.sort()
            for name in dirnames:
                _consider(job, os.path.join(dirpath, name))
            for name in filenames:
                _consider(job, os.path.join(dirpath, name))
    else:
        _consider(job, root)


def _consider(job: SearchJob, path: str) -> None:
    """One walked entry: name-match it, then content-match it when asked."""
    try:
        info = os.lstat(path)
    except OSError as exc:
        job.add_error(path, status_for_error(exc), reason_for_error(exc))
        return
    job.mark_scanned()
    entry_type = type_name(info.st_mode)
    if job.name_re is not None and not job.name_re.search(path):
        return
    if job.content_re is None:
        # Name-only mode: the entry is the match; no content is read.
        job.add_match(
            MatchRecord(
                path=path,
                type=entry_type,
                size=info.st_size if entry_type == "file" else None,
                lines=(),
                lines_total=0,
            )
        )
        return
    # Content mode: only regular files — or symlinks resolving to them —
    # carry content. Directory symlinks are not followed (the walk never
    # descends into them); special files are surfaced, not searched.
    size: int | None
    if entry_type == "symlink":
        try:
            target = os.stat(path)
        except OSError as exc:
            job.add_error(path, status_for_error(exc), reason_for_error(exc))
            return
        if not stat_module.S_ISREG(target.st_mode):
            return
        size = target.st_size
    elif stat_module.S_ISREG(info.st_mode):
        size = info.st_size
    else:
        if entry_type in ("fifo", "socket", "character_device", "block_device"):
            job.add_error(
                path,
                FsStatus.SPECIAL_FILE,
                f"the path {path!r} is a special file ({entry_type}): content search refuses it",
            )
        return
    _search_content(job, path, size)


def _search_content(job: SearchJob, path: str, size: int | None) -> None:
    """Read one regular file within the bounds and match its lines."""
    try:
        data, timed_out = read_bounded(
            path,
            max_bytes=FULL_READ_MAX_BYTES + 1,
            timeout=DEFAULT_READ_TIMEOUT_SECONDS,
        )
    except OSError as exc:
        job.add_error(path, status_for_error(exc), reason_for_error(exc))
        return
    if timed_out:
        job.add_error(
            path,
            FsStatus.READ_TIMEOUT,
            f"the read of {path!r} did not complete within the "
            f"{DEFAULT_READ_TIMEOUT_SECONDS}-second bound per wait — the path may be "
            "a blocking pseudo-file",
        )
        return
    if len(data) > FULL_READ_MAX_BYTES:
        job.add_error(
            path,
            FsStatus.FILE_TOO_LARGE,
            f"{path!r} exceeds the {FULL_READ_MAX_BYTES}-byte content-search cap",
        )
        return
    if b"\0" in data[:BINARY_PROBE_BYTES]:
        job.add_error(
            path,
            FsStatus.IS_BINARY,
            f"{path!r} carries NUL bytes in its first {BINARY_PROBE_BYTES} bytes — "
            "it is binary, not text",
        )
        return
    content_re = job.content_re
    if content_re is None:  # pragma: no cover — _consider routes here only in content mode
        return
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        job.add_error(path, FsStatus.INVALID_ENCODING, f"{path!r} is not valid UTF-8: {exc}")
        return
    matched: list[dict[str, Any]] = []
    total = 0
    for lineno, line in enumerate(text.splitlines(), start=1):
        if content_re.search(line):
            total += 1
            if len(matched) < MAX_MATCH_LINES_PER_FILE:
                matched.append({"line": lineno, "text": line[:LINE_MAX_BYTES]})
    if total:
        job.add_match(
            MatchRecord(
                path=path,
                type="file",
                size=size,
                lines=tuple(matched),
                lines_total=total,
            )
        )


def _sync_guard(roots: list[str]) -> dict[str, str] | None:
    """The ``sync_in_progress`` refusal for launches rooted under the repository base.

    The guard applies at launch only (query-conventions delta): a search
    already running is never aborted when a synchronization starts.
    """
    if not sync_state.is_syncing():
        return None
    base = repos_conf.repos_base()
    for root in roots:
        if under_path(root, base):
            return {
                "status": sync_state.SYNC_IN_PROGRESS,
                "reason": (
                    f"a repository synchronization is in progress and the search root "
                    f"{root!r} is under the repository base {base!r}; the tree is being "
                    "modified — try again after the sync completes"
                ),
            }
    return None


def _require_page(offset: int, limit: int) -> None:
    """Reject pagination arguments outside the query-conventions domain."""
    if offset < 0:
        raise ValueError(f"offset must be at least 0, got {offset}")
    if limit < 1:
        raise ValueError(f"limit must be at least 1, got {limit}")


def handle_search_files(roots: list[str], name: str = "", content: str = "") -> dict[str, Any]:
    """Launch a background file search and return its id immediately.

    The search walks every root — files or directories — without following
    symlinked directories, and runs in its own thread while the server
    keeps serving. Several searches run concurrently, each under its own
    id; jobs live in the server's memory and die with it, and a search
    already running is never aborted. The ``name`` pattern (case-sensitive
    unanchored regex, query-conventions) matches full paths; the
    ``content`` pattern matches file lines line by line — when it is empty,
    only names are matched and no content is read. When both are given,
    both must match. Results are everything found: ``search_status``
    paginates them with a total, per-file problems are listed with a
    reason, and a job that exceeds its memory cap reports truncation
    instead of dropping matches silently.

    Statuses: ``ok`` (launched), ``invalid_path`` (a root is not an
    absolute path, or the list is empty), ``invalid_pattern`` (a pattern
    cannot compile or exceeds the cap), ``sync_in_progress`` (a root is
    under the repository base while a synchronization runs).

    Args:
        roots: One or more absolute paths to search — files or directories.
        name: An optional case-sensitive regular expression (search
            semantics) matched against full paths; empty matches every name.
        content: An optional case-sensitive regular expression matched
            against file lines; empty means name-only mode.

    Returns:
        A JSON-compatible dict with ``status``, ``search_id`` (poll
        ``search_status`` with it), ``roots``, ``name``, ``content``, and
        ``reason`` (``null`` on success).
    """
    shape: dict[str, Any] = {"search_id": None, "roots": [], "name": name, "content": content}
    try:
        validated = [validate_path(root) for root in roots]
    except FsInputError as exc:
        return {"status": str(exc.status), "reason": exc.reason, **shape}
    if not validated:
        return {
            "status": str(FsStatus.INVALID_PATH),
            "reason": "a search needs at least one root path",
            **shape,
        }
    try:
        name_re = compile_pattern(name, name="name pattern") if name else None
        content_re = compile_pattern(content, name="content pattern") if content else None
    except FsInputError as exc:
        return {"status": str(exc.status), "reason": exc.reason, **shape}
    refusal = _sync_guard(validated)
    if refusal is not None:
        return {**refusal, **shape}
    job = SearchJob(
        search_id=uuid.uuid4().hex[:_SEARCH_ID_LENGTH],
        roots=tuple(validated),
        name=name,
        content=content,
        name_re=name_re,
        content_re=content_re,
    )
    _register(job)
    threading.Thread(
        target=_run_search,
        args=(job,),
        daemon=True,
        name=f"file-search-{job.search_id}",
    ).start()
    logger.info(
        "search %s launched over %d root(s): name=%r content=%r",
        job.search_id,
        len(validated),
        name,
        content,
    )
    return {
        "status": OK,
        "reason": None,
        "search_id": job.search_id,
        "roots": validated,
        "name": name,
        "content": content,
    }


def handle_search_status(
    search_id: str,
    offset: int = 0,
    limit: int = DEFAULT_LIMIT,
) -> dict[str, Any]:
    """Report a background search's phase, progress, and a page of results.

    The phase is ``running`` (with the number of paths scanned so far and
    the results found up to now), ``completed``, or ``failed``. Matches and
    errors paginate together with ``offset`` and ``limit`` (default 512);
    the totals — ``total_matches`` and ``total_errors`` — count everything
    the job found, and ``matches_truncated``/``errors_truncated`` flag a
    job that hit its storage cap. An unknown or evicted id reports
    ``not_found``: jobs live in the server's memory and die with it.

    Statuses: ``ok`` and ``not_found``.

    Every response carries ``observed_at`` — the server's clock at the
    response moment, in every state (the status convention). The job's
    ``started_at``/``finished_at`` render through the project's timestamp
    convention — host-local ISO-8601 with its UTC offset — and are ``null``
    while the moment has not happened (a running job has no ``finished_at``;
    a ``not_found`` response carries neither).

    Args:
        search_id: The id ``search_files`` returned.
        offset: How many entries to skip (at least 0).
        limit: The page size (at least 1, default 512, no hard maximum).

    Returns:
        A JSON-compatible dict with ``status``, ``observed_at`` (the
        server's clock at the response moment), ``search_id``, ``phase``,
        ``roots``, ``name``, ``content``, ``scanned``, ``matches`` (the
        page, each ``{path, type, size, lines, lines_total}``),
        ``total_matches``, ``matches_truncated``, ``errors`` (the page,
        each ``{path, status, reason}``), ``total_errors``,
        ``errors_truncated``, ``started_at`` and ``finished_at`` (host-local
        ISO-8601 with offset, or ``null``), and ``reason`` (``null`` unless
        the job failed).
    """
    observed_at = timestamps.format_local(time.time())
    shape: dict[str, Any] = {
        "search_id": search_id,
        "phase": None,
        "roots": [],
        "name": "",
        "content": "",
        "scanned": 0,
        "matches": [],
        "total_matches": 0,
        "matches_truncated": False,
        "errors": [],
        "total_errors": 0,
        "errors_truncated": False,
        "started_at": None,
        "finished_at": None,
    }
    job = get_search(search_id)
    if job is None:
        return {
            "status": str(FsStatus.NOT_FOUND),
            "observed_at": observed_at,
            "reason": (
                f"no search job with id {search_id!r} — jobs live in the server's "
                "memory and die with it; launch a new search with search_files"
            ),
            **shape,
        }
    _require_page(offset, limit)
    return {"status": OK, "observed_at": observed_at, **job.snapshot(offset, limit)}


READ_ONLY = ToolAnnotations(read_only_hint=True)
"""The MCP annotation both search tools carry: the call changes nothing."""

_TOOL_HANDLERS: tuple[tuple[str, Callable[..., Any], ToolAnnotations], ...] = (
    ("search_files", handle_search_files, READ_ONLY),
    ("search_status", handle_search_status, READ_ONLY),
)
"""Each tool's client-facing name, handler, and MCP annotation.

Both search tools are reads: a search changes nothing, it reports what
exists — hence ``read_only_hint`` on both.
"""

TOOL_NAMES: tuple[str, ...] = tuple(name for name, _, _ in _TOOL_HANDLERS)
"""The MCP tool names clients see."""


def register(server: MCPServer[None]) -> None:
    """Register the two search tools on *server*.

    No description string is passed: the SDK takes each handler's
    docstring, which keeps the client-facing description and the API
    reference in sync by construction.
    """
    for name, handler, tool_annotations in _TOOL_HANDLERS:
        server.add_tool(handler, name=name, annotations=tool_annotations)
        logger.debug("registered tool %s", name)
