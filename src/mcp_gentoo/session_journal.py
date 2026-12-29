"""The session journal — the daemon's durable audit trail of host mutations.

One journal lives under the configured data directory (``[paths] data``,
default ``/var/lib/mcp-gentoo``), at ``<data>/history``. Its unit is the
session: one user request on the host, however many tasks and changes it
involves — opened by ``start_session``, closed when the request is fulfilled,
explicitly or by lapse, and the only context a host mutation may run in
(``add-session-history``, design decisions 1–4).

Sessions nest as ``<YYYY.MM.DD>/<HH.MM.SS.mmm>`` beneath the journal root —
the local start datetime, milliseconds zero-padded so session ids sort
chronologically (``nest-session-directories``, design decision 1). One
session directory holds:

- ``session.json`` — the lifecycle: ``started_at`` and ``closed_at`` as
  epoch microseconds (``closed_at`` stays ``null`` until the session closes);
- ``tools_called.json`` — one JSON object keyed by record id: every recorded
  call with its ``tool``, ``parameters``, ``result`` (as returned, never
  capped), and ``finished`` flag;
- ``<id>.md`` — one file per comment: a local-time header line, then the
  text (design decision 8).

Record and comment ids are epoch-microsecond values assigned under the
journal lock with a monotonic guard, so two calls landing in the same
microsecond — or a clock stepping backwards — still carry distinct ids
(design decision 3). Writes go through a tempfile and ``os.replace``, the
project's atomic-write pattern, so a crash mid-write never leaves a torn
journal file.

Liveness derives from the journal alone (design decision 4): a session is
active when its directory is the most recent by id, carries no close time,
and its newest file was modified within 24 hours. Nothing keys on file create
time, which the host does not expose reliably (``st_birthtime`` is absent and
``st_ctime`` is inode-change time), and a restart adopts the most recent
qualifying session without any state beyond the directory itself. A comment
written into an older session updates that session's mtimes but never makes
it active.

``MCP_GENTOO_DATA_DIR`` overrides the configured directory — the
test-isolation seam that mirrors ``MCP_GENTOO_SYNC_PID_FILE``.
"""

from __future__ import annotations

import functools
import inspect
import json
import logging
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable, Coroutine, Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, overload

from mcp_gentoo.config import DEFAULT_DATA_DIR, ConfigError

logger = logging.getLogger(__name__)

DATA_DIR_ENV_VAR = "MCP_GENTOO_DATA_DIR"
"""The environment override for the data directory (the test-isolation seam).

When set, it wins over the configured ``[paths] data`` value — the same
override posture as :data:`mcp_gentoo.sync_state.PID_FILE_ENV_VAR`."""

JOURNAL_DIR_NAME = "history"
"""The journal directory's name under the data directory."""

SESSION_FILE = "session.json"
CALLS_FILE = "tools_called.json"
COMMENT_SUFFIX = ".md"
"""The three file kinds inside a session directory."""

SESSION_FILE_MODE = 0o600
"""Session files are root-only: the journal carries file content (secrets)."""

DATA_DIR_MODE = 0o700
"""Directories the journal creates are root-only, for the same reason."""

LIVENESS_WINDOW_SECONDS: int | None = None
"""A session lives this long past the modification of its newest file.

After the window an unclosed session is lapsed: no session is active, and a
mutation refuses with :data:`NO_ACTIVE_SESSION` until ``start_session`` opens
a new one (design decision 4).

Unset until the entry point bridges ``[sessions].liveness_window_seconds``
at startup (ADR 0033); :func:`resolve_liveness_window` fails loudly when
unconfigured. The shipped configuration's one-day window keeps the spec's
"modified 25 hours ago" scenario true.
"""


def configure_liveness_window(seconds: int) -> None:
    """Bridge the configured session liveness window; called once at startup.

    The loader has already validated the value (positive — the same domain
    call-time enforcement uses), so this only installs it.
    """
    global LIVENESS_WINDOW_SECONDS
    LIVENESS_WINDOW_SECONDS = seconds


def resolve_liveness_window() -> int:
    """The configured session liveness window, in seconds.

    Raises:
        RuntimeError: When unconfigured — a programming error surfacing as
            a server fault, never as a caller refusal.
    """
    if LIVENESS_WINDOW_SECONDS is None:
        raise RuntimeError(
            "the session liveness window is not configured — the entry point "
            "must bridge [sessions].liveness_window_seconds before serving"
        )
    return LIVENESS_WINDOW_SECONDS


_DATE_NAME_RE = re.compile(r"\d{4}\.\d{2}\.\d{2}")
"""The date-directory grammar — the journal's first nesting level."""

_SESSION_NAME_RE = re.compile(r"\d{4}\.\d{2}\.\d{2}/\d{2}\.\d{2}\.\d{2}\.\d{3}")
"""The session-id grammar — the ``<date>/<time>`` path under the journal
root, and the traversal guard for ids."""

_TIME_NAME_RE = re.compile(r"\d{2}\.\d{2}\.\d{2}\.\d{3}")
"""The session-leaf grammar — the time component beneath a date directory."""

_ID_RE = re.compile(r"\d+")
"""The record- and comment-id grammar: epoch-microsecond digits."""

NO_ACTIVE_SESSION = "no_active_session"
"""The status a mutation tool reports when no session is active."""

NO_ACTIVE_SESSION_REASON = (
    "no session is active, and every host mutation happens inside a session — "
    "call start_session first, then repeat this call"
)
"""The LLM-phrased reason carried with the :data:`NO_ACTIVE_SESSION` refusal."""

SESSION_ALREADY_ACTIVE = "session_already_active"
"""The status ``start_session`` reports while a session is still active."""

NOT_FOUND = "not_found"
"""The status for an unknown session, record, or comment id (query-conventions)."""

INVALID_COMMENT = "invalid_comment"
"""The status ``add_session_comment`` reports for empty comment text."""


class SessionNotFound(Exception):
    """The named session directory does not exist in the journal.

    The tool layer turns this into a ``not_found`` status; the id grammar
    (:data:`_SESSION_NAME_RE` — the ``<date>/<time>`` path form) rejects
    every path-traversal form before the filesystem is consulted, so a
    missing session is the only failure a session id can carry.
    """

    def __init__(self, session: str) -> None:
        super().__init__(f"session not found: {session}")
        self.session = session


_configured_data_dir: str | None = None
"""The ``[paths] data`` value the entry point bridged at startup, if any."""

_journal_lock = threading.Lock()
"""Serializes every journal mutation: id assignment and read-modify-write.

The daemon is a single process, so one in-process lock covers the concurrent
tool calls; the atomic tempfile replace covers the crash between writes."""

_last_id_us = 0
"""The highest id handed out so far — the monotonic guard against clock steps."""


# --- The data directory and the journal root ------------------------------------


def resolve_data_dir() -> Path:
    """The data directory in effect: the env override, then the configured one.

    Unconfigured and unset, this is :data:`DEFAULT_DATA_DIR` — resolution
    never creates anything; only :func:`configure` does.
    """
    env = os.environ.get(DATA_DIR_ENV_VAR, "").strip()
    if env:
        return Path(env)
    if _configured_data_dir:
        return Path(_configured_data_dir)
    return Path(DEFAULT_DATA_DIR)


def journal_root() -> Path:
    """The journal directory: ``<data>/history``."""
    return resolve_data_dir() / JOURNAL_DIR_NAME


def configure(data_dir: str) -> Path:
    """Bridge the configured data directory and create the journal root.

    The entry point calls this at startup with ``ServerConfig.data_dir``;
    :data:`DATA_DIR_ENV_VAR` overrides it when set. The data directory and
    ``<data>/history`` are created when absent, root-only — the journal
    carries file content, so its home stays closed to everyone but root.

    Args:
        data_dir: The configured ``[paths] data`` value.

    Returns:
        The journal root in effect.

    Raises:
        ConfigError: When the directory cannot be created — startup fails
            loudly rather than serving mutations whose audit trail is broken.
    """
    global _configured_data_dir
    _configured_data_dir = data_dir
    data = resolve_data_dir()
    root = data / JOURNAL_DIR_NAME
    try:
        data.mkdir(parents=True, mode=DATA_DIR_MODE, exist_ok=True)
        root.mkdir(mode=DATA_DIR_MODE, exist_ok=True)
    except OSError as exc:
        raise ConfigError(f"cannot create the journal root {root}: {exc}") from exc
    return root


# --- Time and id helpers ---------------------------------------------------------


def _now_us() -> int:
    """The current epoch time in microseconds."""
    return time.time_ns() // 1000


def _session_name(now_us: int) -> str:
    """The session id for *now_us*: local datetime, milliseconds zero-padded.

    The id is the session directory's path under the journal root —
    ``YYYY.MM.DD/HH.MM.SS.mmm``. Every field is fixed-width, so
    lexicographic order of the ids equals chronological order of the
    sessions — the fact the liveness rule keys on.
    """
    moment = datetime.fromtimestamp(now_us / 1_000_000).astimezone()
    return f"{moment:%Y.%m.%d}/{moment:%H.%M.%S}.{moment.microsecond // 1000:03d}"


def local_time_str(now_us: int) -> str:
    """An epoch-microsecond value rendered as local ISO-8601 with offset."""
    return datetime.fromtimestamp(now_us / 1_000_000).astimezone().isoformat(timespec="seconds")


def _next_id_us() -> int:
    """The next record or comment id, unique under the journal lock.

    The wall clock supplies the value; the guard raises it past anything
    already handed out, so same-microsecond collisions and backwards clock
    steps both stay impossible (design decision 3). Callers hold
    :data:`_journal_lock`.
    """
    global _last_id_us
    now = time.time_ns() // 1000
    if now <= _last_id_us:
        now = _last_id_us + 1
    _last_id_us = now
    return now


def _atomic_write(path: Path, text: str) -> None:
    """Write *text* to *path* atomically, root-only.

    The tempfile lands in the target directory so the replace is atomic on
    the same filesystem; a failure mid-write removes the tempfile and leaves
    the previous content intact.
    """
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, SESSION_FILE_MODE)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _write_json(path: Path, value: Any) -> None:
    _atomic_write(path, json.dumps(value, ensure_ascii=False, indent=1) + "\n")


def _read_json_object(path: Path) -> dict[str, Any] | None:
    """Read a JSON object file, or ``None`` when missing or malformed."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


# --- Session lifecycle ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SessionMeta:
    """One session's lifecycle, from its ``session.json``.

    Attributes:
        session: The session id — the directory's path under the journal root.
        started_at: The start time, epoch microseconds.
        closed_at: The close time, or ``None`` while the session is open.
    """

    session: str
    started_at: int
    closed_at: int | None


def _read_meta(root: Path, path: Path) -> SessionMeta | None:
    raw = _read_json_object(path / SESSION_FILE)
    if raw is None:
        return None
    started = raw.get("started_at")
    closed = raw.get("closed_at")
    if isinstance(started, bool) or not isinstance(started, int):
        return None
    if closed is not None and (isinstance(closed, bool) or not isinstance(closed, int)):
        return None
    return SessionMeta(session=_session_id(root, path), started_at=started, closed_at=closed)


def _session_id(root: Path, path: Path) -> str:
    """The session id of *path*: its path relative to the journal root."""
    return str(path.relative_to(root))


def _date_dirs(root: Path) -> list[Path]:
    """The date directories under *root*, oldest first, grammar-matched.

    Directories whose names violate the date grammar are not date directories
    and are ignored — a stray directory can neither block nor become the home
    of the active session.
    """
    if not root.is_dir():
        return []
    return sorted(
        (path for path in root.iterdir() if path.is_dir() and _DATE_NAME_RE.fullmatch(path.name)),
        key=lambda path: path.name,
    )


def _session_leaves(date_dir: Path) -> list[Path]:
    """The session directories inside one date directory, oldest first.

    Directories whose names violate the time grammar are not sessions and are
    ignored, like strays at the root.
    """
    return sorted(
        (
            path
            for path in date_dir.iterdir()
            if path.is_dir() and _TIME_NAME_RE.fullmatch(path.name)
        ),
        key=lambda path: path.name,
    )


def _session_dirs(root: Path) -> list[Path]:
    """The session directories under *root*, oldest first, grammar-matched.

    Sessions nest as ``<date>/<time>`` beneath the root: both components are
    fixed-width, so date directories sorted by name and the leaves inside
    each sorted by name give the ``(date, time)`` chronological order the
    liveness rule keys on.
    """
    leaves: list[Path] = []
    for date_dir in _date_dirs(root):
        leaves.extend(_session_leaves(date_dir))
    return leaves


def _newest_session_dir(root: Path) -> Path | None:
    """The newest session directory under *root*, or ``None``.

    Walks the date directories backwards and takes the newest leaf of the
    first one that holds a session — an empty newest date directory (only
    reachable through manual cleanup) must not hide an older day's session
    (design decision 3 of ``nest-session-directories``).
    """
    for date_dir in reversed(_date_dirs(root)):
        leaves = _session_leaves(date_dir)
        if leaves:
            return leaves[-1]
    return None


def _newest_mtime(path: Path) -> float | None:
    """The newest file modification time inside *path*, or ``None``.

    Session directories are flat by design — ``session.json``,
    ``tools_called.json``, and the comment files — so the scan does not
    recurse.
    """
    newest: float | None = None
    try:
        for entry in path.iterdir():
            if entry.is_file():
                mtime = entry.stat().st_mtime
                newest = mtime if newest is None else max(newest, mtime)
    except OSError:
        return None
    return newest


def current_session() -> str | None:
    """The active session id, or ``None`` when no session is active.

    A session is active only when its directory is the most recent by id,
    carries no close time, and its newest file was modified within
    :data:`LIVENESS_WINDOW_SECONDS` (design decision 4). The evaluation is
    derived from the journal on every call, which is what makes a restart
    adopt the most recent qualifying session without extra state — and what
    keeps a late comment into an older closed session from reviving it.
    """
    root = journal_root()
    latest = _newest_session_dir(root)
    if latest is None:
        return None
    meta = _read_meta(root, latest)
    if meta is None or meta.closed_at is not None:
        return None
    newest = _newest_mtime(latest)
    if newest is None:
        return None
    if time.time() - newest > resolve_liveness_window():
        return None
    return _session_id(root, latest)


def refusal() -> dict[str, Any]:
    """The refusal payload every gated mutation returns with no active session."""
    return {"status": NO_ACTIVE_SESSION, "reason": NO_ACTIVE_SESSION_REASON}


_active_session: ContextVar[str] = ContextVar("mcp_gentoo_active_session")
"""The session id the :func:`session_gated` wrapper validated for this call.

The wrapper sets it before the handler runs and resets the token in
``finally``, so :func:`active_session` reads exactly the id the gate admitted
the call under — never a stale one from a previous call, on any thread the
wrapper ran on."""


def active_session() -> str:
    """The session id the active :func:`session_gated` wrapper validated.

    A gated handler reads this for its journal record — typed ``str``, never
    ``None``: the wrapper has already refused the call with :func:`refusal`
    when no session is active, so the handler body only ever runs under a
    validated id.

    Raises:
        RuntimeError: When called outside a gated handler — a programming
            error (a handler missing ``@session_gated``), never a runtime
            condition.
    """
    try:
        return _active_session.get()
    except LookupError:
        raise RuntimeError(
            "active_session() was called outside a @session_gated handler — "
            "the decorator is the only publisher of the active session id"
        ) from None


@overload
def session_gated[**HandlerP, HandlerR](
    fn: Callable[HandlerP, Coroutine[Any, Any, HandlerR]],
) -> Callable[HandlerP, Coroutine[Any, Any, HandlerR]]: ...


@overload
def session_gated[**HandlerP, HandlerR](
    fn: Callable[HandlerP, HandlerR],
) -> Callable[HandlerP, HandlerR]: ...


def session_gated(fn: Any) -> Any:
    """Gate a tool handler on the session journal.

    The wrapper runs the session gate before the handler body: with no
    active session it refuses with :func:`refusal` and never calls the
    handler; otherwise it publishes the validated id through
    :func:`active_session` for the duration of the call and delegates. Sync
    and async handlers are both supported — the wrapper matches the
    handler's kind (the SDK classifies async-ness once at registration), and
    both wrappers carry :func:`functools.wraps`, so the resolved signature,
    docstring, and annotations stay the handler's own and the tool schema is
    untouched.

    Apply it above any other decorator on a handler: the session gate is the
    first gate of every mutation tool (query-conventions).
    """
    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def async_gated(*args: Any, **kwargs: Any) -> Any:
            session = current_session()
            if session is None:
                return refusal()
            token = _active_session.set(session)
            try:
                return await fn(*args, **kwargs)
            finally:
                _active_session.reset(token)

        return async_gated

    @functools.wraps(fn)
    def sync_gated(*args: Any, **kwargs: Any) -> Any:
        session = current_session()
        if session is None:
            return refusal()
        token = _active_session.set(session)
        try:
            return fn(*args, **kwargs)
        finally:
            _active_session.reset(token)

    return sync_gated


def session_already_active_reason(active: str) -> str:
    """The reason ``start_session`` refuses with while *active* runs.

    The refusal states the choice — continue under the session or close it
    and start fresh — and points at the journal readers for the full
    picture (``interrupt-runs-on-shutdown``, design decision 5): an active
    session at ``start_session`` time is the sign the client lost its
    context, and the refusal's ``recall`` block is its way back.
    """
    return (
        f"session {active} is still active, and only one session is active at "
        f"a time — the work can continue under it (every gated tool runs under "
        f"the adopted session), or call close_session on it and start a new "
        f"session; the recall block summarizes what the session recorded, and "
        f"get_session_record / get_session_meta carry the full picture"
    )


def start_session() -> str:
    """Open a new session and return its id.

    The caller refuses with :data:`SESSION_ALREADY_ACTIVE` first when
    :func:`current_session` is not ``None`` — the core assumes the refusal
    decision was made. The id is the session directory's path —
    ``<date>/<time>`` from the local start datetime, the date directory
    created on demand; a taken id (two starts within one millisecond, only
    reachable after a manual journal edit) bumps by one millisecond until
    free.
    """
    root = journal_root()
    with _journal_lock:
        root.mkdir(parents=True, mode=DATA_DIR_MODE, exist_ok=True)
        now = _now_us()
        name = _session_name(now)
        for _ in range(1000):
            if not (root / name).exists():
                break
            now += 1000
            name = _session_name(now)
        else:
            raise OSError(f"cannot allocate a session directory under {root}")
        path = root / name
        path.parent.mkdir(parents=True, mode=DATA_DIR_MODE, exist_ok=True)
        path.mkdir(mode=DATA_DIR_MODE)
        _write_json(path / SESSION_FILE, {"started_at": now, "closed_at": None})
        _write_json(path / CALLS_FILE, {})
    logger.info("session %s opened", name)
    return name


def _require_session_dir(session: str) -> Path:
    """The directory for *session*, or :class:`SessionNotFound`.

    The grammar check comes before the filesystem: an id that is not a
    ``<date>/<time>`` session path never resolves to a path, so no
    caller-supplied string can escape the journal root.
    """
    if not isinstance(session, str) or not _SESSION_NAME_RE.fullmatch(session):
        raise SessionNotFound(session)
    path = journal_root() / session
    if not path.is_dir():
        raise SessionNotFound(session)
    return path


def close_session(session: str) -> tuple[int, int]:
    """Close *session* and return ``(record_count, comment_count)``.

    Closing is idempotent at the core level: an already-closed session keeps
    its first close time. The tool layer refuses the call with
    :data:`NO_ACTIVE_SESSION` when no session is active, so the tool never
    closes a session twice.
    """
    path = _require_session_dir(session)
    with _journal_lock:
        meta = _read_meta(journal_root(), path)
        if meta is None:
            raise SessionNotFound(session)
        if meta.closed_at is None:
            _write_json(
                path / SESSION_FILE,
                {"started_at": meta.started_at, "closed_at": _now_us()},
            )
        records, comments = session_counts(path)
    logger.info("session %s closed: %d records, %d comments", session, records, comments)
    return records, comments


def session_counts(path: Path) -> tuple[int, int]:
    """The ``(records, comments)`` counts of one session directory."""
    calls = _read_json_object(path / CALLS_FILE) or {}
    comments = sum(1 for entry in path.iterdir() if entry.name.endswith(COMMENT_SUFFIX))
    return len(calls), comments


# --- Records ------------------------------------------------------------------------


def record_call(
    session: str, tool: str, parameters: Any, result: Any, *, finished: bool = True
) -> str:
    """Append one journal entry and return its record id.

    The entry carries the tool name, the call parameters, the result exactly
    as returned — never capped — and the ``finished`` flag: ``True`` for a
    mutation that completed, ``False`` for a deferred call whose work is
    still running (design decision 7). Raises whatever the filesystem raises
    on a write failure; :func:`record_success` is the gap-tolerant wrapper.
    """
    path = _require_session_dir(session)
    with _journal_lock:
        calls = _read_json_object(path / CALLS_FILE) or {}
        record_id = str(_next_id_us())
        calls[record_id] = {
            "tool": tool,
            "parameters": parameters,
            "result": result,
            "finished": finished,
        }
        _write_json(path / CALLS_FILE, calls)
    return record_id


def record_success(
    tool: str,
    parameters: Any,
    payload: dict[str, Any],
    *,
    session: str,
    finished: bool = True,
) -> str | None:
    """Record a mutation's successful call; return its record id, or ``None``.

    The journal-write-failure path (design decision 6): the mutation stands,
    the payload gains the audit-gap report — ``audit_recorded`` false and the
    reason — and the failure is logged at warning level. The gap is visible
    to the caller and to the log, never silent.
    """
    try:
        return record_call(session, tool, parameters, payload, finished=finished)
    except (OSError, TypeError, ValueError) as exc:
        payload["audit_recorded"] = False
        payload["audit_error"] = f"journal write failed: {exc}"
        logger.warning("session journal write failed for %s: %s", tool, exc)
        return None


def record_mutation(
    tool: str,
    parameters: Any,
    payload: dict[str, Any],
    *,
    session: str,
    success_status: str,
) -> None:
    """Record a mutation's payload when it reports *success_status*.

    The guard carries the handler's own success vocabulary: most tools
    succeed with ``ok``, but ``set_profile`` succeeds with ``switched`` and
    ``set_toolchain_version`` with ``activated`` — the handler names its
    success status, and every other outcome (refusal, failure) is left
    unrecorded: the journal answers "what changed", not "what was tried"
    (design decision 6). Success is handler knowledge, so the check lives
    here and the vocabulary lives at the call site.
    """
    if payload.get("status") != success_status:
        return
    record_success(tool, parameters, payload, session=session)


def finalize_record(session: str, record_id: str, result: Any) -> bool:
    """Finalize an unfinished record in place; return whether this call did it.

    The first finalize sets ``finished`` true with the final result; every
    later call finds the flag set and changes nothing — the flag is the
    dedup guard (design decision 7). A closed session still receives the
    update; finalization never reactivates it.
    """
    path = _require_session_dir(session)
    with _journal_lock:
        calls = _read_json_object(path / CALLS_FILE) or {}
        entry = calls.get(record_id)
        if not isinstance(entry, dict) or entry.get("finished"):
            return False
        entry["finished"] = True
        entry["result"] = result
        _write_json(path / CALLS_FILE, calls)
    return True


def read_record(session: str, record_id: str) -> dict[str, Any] | None:
    """One stored record as a dict, or ``None`` when the id is unknown."""
    path = _require_session_dir(session)
    entry = (_read_json_object(path / CALLS_FILE) or {}).get(record_id)
    return entry if isinstance(entry, dict) else None


def read_calls(session: str) -> dict[str, Any]:
    """Every stored record of *session*, in write order (the JSON key order).

    One read for the whole journal file — the entry-point reader builds its
    record list from this instead of re-reading per id.
    """
    path = _require_session_dir(session)
    return _read_json_object(path / CALLS_FILE) or {}


def record_ids(session: str) -> list[str]:
    """Every record id of *session*, in write order (the JSON key order)."""
    path = _require_session_dir(session)
    return list(_read_json_object(path / CALLS_FILE) or {})


def session_meta(session: str) -> SessionMeta | None:
    """One session's lifecycle, or ``None`` when unknown or malformed."""
    try:
        path = _require_session_dir(session)
    except SessionNotFound:
        return None
    return _read_meta(journal_root(), path)


# --- Comments -------------------------------------------------------------------------


def add_comment(session: str, text: str) -> str:
    """Append a comment file to *session* and return its comment id.

    The file is ``<id>.md`` — a local-time header line, then the text — one
    file per call, so parallel writers cannot interleave inside one file
    (design decision 8). The id comes from the same monotonic guard record
    ids use, so two comments landing in one microsecond — or a clock
    stepping backwards — still carry distinct ids and never overwrite one
    another; the header keeps the wall clock. Comments are accepted for
    closed sessions: the tool is not gated by liveness. The caller
    validates the text; the core stores it exactly as given.
    """
    path = _require_session_dir(session)
    with _journal_lock:
        now = _now_us()
        comment_id = str(_next_id_us())
        header = f"# Comment from {local_time_str(now)}"
        _atomic_write(path / f"{comment_id}{COMMENT_SUFFIX}", f"{header}\n\n{text}\n")
    return comment_id


def read_comment(session: str, comment_id: str) -> str | None:
    """One comment's text, or ``None`` when the id is unknown."""
    path = _require_session_dir(session)
    if not _ID_RE.fullmatch(comment_id):
        return None
    comment_path = path / f"{comment_id}{COMMENT_SUFFIX}"
    try:
        return comment_path.read_text(encoding="utf-8")
    except OSError:
        return None


def comment_ids(session: str) -> list[str]:
    """Every comment id of *session*, in write order (id order)."""
    path = _require_session_dir(session)
    ids = [
        entry.name[: -len(COMMENT_SUFFIX)]
        for entry in path.iterdir()
        if entry.is_file()
        and entry.name.endswith(COMMENT_SUFFIX)
        and _ID_RE.fullmatch(entry.name[: -len(COMMENT_SUFFIX)])
    ]
    return sorted(ids)


# --- The index -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SessionInfo:
    """One session's index entry, for ``list_sessions``.

    Attributes:
        session: The session id — the directory's path under the journal
            root.
        started_at: The start time in epoch microseconds, or ``None`` when
            ``session.json`` is missing or malformed (a session that died
            mid-start, surfaced rather than hidden).
        closed_at: The close time, or ``None`` while open.
        state: ``active``, ``closed``, ``lapsed``, or ``unreadable``.
        records: The recorded-call count.
        comments: The comment count.
    """

    session: str
    started_at: int | None
    closed_at: int | None
    state: str
    records: int
    comments: int


def session_infos() -> list[SessionInfo]:
    """Every session in the journal, most recent first.

    The state follows the liveness rule: the most recent unclosed session
    within the window is ``active``; a session with a close time is
    ``closed``; an older unclosed session is ``lapsed``. A grammar-matching
    directory whose ``session.json`` cannot be read is reported ``unreadable``
    with zero counts — tool output hides nothing.
    """
    root = journal_root()
    active = current_session()
    infos: list[SessionInfo] = []
    for path in reversed(_session_dirs(root)):
        meta = _read_meta(root, path)
        records, comments = session_counts(path)
        session = _session_id(root, path)
        if meta is None:
            state = "unreadable"
            started: int | None = None
            closed: int | None = None
        else:
            started, closed = meta.started_at, meta.closed_at
            if session == active:
                state = "active"
            elif closed is not None:
                state = "closed"
            else:
                state = "lapsed"
        infos.append(
            SessionInfo(
                session=session,
                started_at=started,
                closed_at=closed,
                state=state,
                records=records,
                comments=comments,
            )
        )
    return infos


def iter_session_ids() -> Iterator[str]:
    """Every session id in the journal, most recent first."""
    root = journal_root()
    for path in reversed(_session_dirs(root)):
        yield _session_id(root, path)
