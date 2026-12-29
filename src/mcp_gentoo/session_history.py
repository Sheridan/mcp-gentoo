"""The session-history tools — the journal's client-facing surface.

Seven tools over the session journal (``mcp_gentoo.session_journal``): the
lifecycle pair (``start_session``, ``close_session``), the index
(``list_sessions``), the readers (``get_session_record`` — the entry point
into one session, ``get_session_meta`` — one recorded call's full payload,
``get_session_comment`` — one comment with the read tool's content modes),
and the annotator (``add_session_comment``).

The tools are the journal's only writers besides the gated mutation path,
and they answer to the session-history spec: unknown ids report
``not_found``, an empty comment reports ``invalid_comment``, a second start
while one session is active reports ``session_already_active``, and every
mutation outside a session is the gate's business (query-conventions), not
theirs. ``list_sessions`` paginates per query-conventions, most recent
first, with the active session marked by its state.

Registration follows the project's table pattern: the handler docstrings
are the client-facing descriptions, so the first sentence of each carries
the tool's summary verbatim into the README catalog.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from mcp.server import MCPServer
from mcp_types import ToolAnnotations

from mcp_gentoo import interrupted_runs, session_journal
from mcp_gentoo.query_args import resolve_page
from mcp_gentoo.session_journal import (
    INVALID_COMMENT,
    NOT_FOUND,
    SESSION_ALREADY_ACTIVE,
    SessionNotFound,
    session_already_active_reason,
)
from mcp_gentoo.text_modes import mode_shape, resolve_read_window, slice_text
from mcp_gentoo.tool_registry import register_tools

OK = "ok"
"""The success status, per the project-wide convention."""

READ_ONLY = ToolAnnotations(read_only_hint=True)
"""The annotation of the four tools that read the journal."""

WRITES_JOURNAL = ToolAnnotations(read_only_hint=False)
"""The annotation of the three tools that write the journal.

They write the journal, not the host: none carries ``destructive_hint``,
because a journal write destroys nothing on the host.
"""

_INSTRUCTIONS = (
    "Session {session} opened. Every host change you make is recorded "
    "automatically — you never write journal files yourself. The session "
    "spans the user's whole request — every task and change it involves. "
    "Stay in it, and call close_session when you are about to report the "
    "request's completion to the user. Decide that once: there is no "
    "fulfillment state to check beyond your own work. If the user returns "
    "with more after you have closed, start a new session — an early close "
    "is cheap, and a journal split in two costs far less than an agent "
    "that cannot decide when to close.\n"
    "\n"
    "Use add_session_comment to explain any change whose purpose is not "
    "obvious from the change itself — for example, when you act beyond the "
    "user's literal request, or make a change that could easily be mistaken "
    "for a mistake. One comment can cover several changes. You decide what "
    "counts as important; an extra note is better than a missing one. A "
    "comment may also land after the close, so one never has to precede it."
)
"""The annotation duty ``start_session`` returns (design decision 8).

The requirement is a heuristic plus delegation on purpose: "important
change" has no crisp definition, and the journal stays useful
what/when/which-tool even when no comment ever arrives. The close timing
is scoped to the whole request on purpose: the first-use wording ("call
close_session when you are done working on the host") was read as per-task
closure and fragmented the journal (design decision 8, revision note).

The close trigger was revised a second time (reword-loop-prone-guidance):
the first revision's unfalsifiable fulfillment criterion invited
open-ended re-evaluation — "is it fulfilled?" has no answer a client can
check — so the text now names an observable event instead: close when
about to report the request's completion, decided once, with recording
stated automatic and an early close stated cheap. The scope sentence
(the whole request) stays; the fear framing around it goes.
"""


def _not_found_session(session: str) -> dict[str, Any]:
    """The ``not_found`` payload for an unknown session id."""
    return {
        "status": NOT_FOUND,
        "reason": f"no session named {session!r} in the journal — call list_sessions for the session ids",
    }


_RECALL_LIMIT = 8
"""The digest's bound: the refusal recalls the eight newest recorded calls.

A pointer, not a replay (design decision 5): eight entries keep the refusal
readable inside any client's context, and ``get_session_record`` is the deep
read for the full list.
"""


def _recall_digest(session: str) -> dict[str, Any]:
    """The bounded recall of one active session, for the ``start_session`` refusal.

    What the session did and where it stopped, built from the journal: the
    recent recorded calls — tool, local time, ``finished`` flag, newest
    first, bounded to :data:`_RECALL_LIMIT` — the total record count, and
    the interrupted run's story inline when the newest finished record
    carries one (kind, targets, time, recovery line). A session with no
    records recalls emptily: the digest degrades, it never fails.
    """
    try:
        calls = session_journal.read_calls(session)
    except session_journal.SessionNotFound:
        # The session directory vanished between the liveness check and the
        # read — a manual journal edit mid-call. The refusal stands and the
        # digest degrades to empty rather than failing the refusal path.
        calls = {}
    items = list(calls.items())
    recent = [
        {
            "record": record_id,
            "tool": entry.get("tool") if isinstance(entry, dict) else None,
            "time": session_journal.local_time_str(int(record_id)),
            "finished": entry.get("finished") if isinstance(entry, dict) else None,
        }
        for record_id, entry in reversed(items[-_RECALL_LIMIT:])
    ]
    interrupted: dict[str, Any] | None = None
    for _record_id, entry in reversed(items):
        if isinstance(entry, dict) and entry.get("finished"):
            result = entry.get("result")
            if (
                isinstance(result, dict)
                and result.get("status") == interrupted_runs.INTERRUPTED_STATUS
            ):
                interrupted = {
                    "kind": result.get("kind"),
                    "targets": result.get("targets"),
                    "interrupted_at": result.get("interrupted_at"),
                    "recovery": result.get("recovery"),
                }
            break  # only the newest finished record speaks
    return {
        "recent_calls": recent,
        "total_records": len(items),
        "interrupted_run": interrupted,
    }


def _session_state(session: str, closed_at: int | None) -> str:
    """The lifecycle state the readers report for one session."""
    if session == session_journal.current_session():
        return "active"
    if closed_at is not None:
        return "closed"
    return "lapsed"


# --- The tools -------------------------------------------------------------------


def handle_start_session() -> dict[str, Any]:
    """Open a session — the journaling context for one user request, however many changes it involves.

    A session spans the user's whole request: the tasks, the changes, and
    the verification that fulfill it. Stay in the session across all of
    them, and call ``close_session`` when you are about to report the
    request's completion — decide that once. Only one session is active at
    a time — a second start while one runs reports ``session_already_active``
    naming the running session, and carries a bounded ``recall`` digest of
    it: the eight newest recorded calls (tool, local time, ``finished``
    flag), the total record count, and — when the session's newest finished
    record carries one — an interrupted run's kind, targets, time, and
    recovery line inline. The refusal states the choice: continue under the
    session, or ``close_session`` and start fresh; ``get_session_record``
    and ``get_session_meta`` carry the full picture. The result carries the
    session id and the instruction text: what ``add_session_comment`` is
    for and when to call ``close_session``.

    Statuses: ``ok``; ``session_already_active``.

    Returns:
        A JSON-compatible dict with ``status``, ``reason`` (``null`` on
        success), ``session`` (the id on success), ``instructions`` (the
        annotation duty on success), and — on ``session_already_active`` —
        ``recall`` (the digest: ``recent_calls``, ``total_records``,
        ``interrupted_run``).
    """
    # Not the @session_gated pattern: the guard is inverted — this tool
    # refuses when a session *is* active, while the decorator refuses when
    # none is. A decorated start would refuse the very calls it exists for.
    active = session_journal.current_session()
    if active is not None:
        return {
            "status": SESSION_ALREADY_ACTIVE,
            "reason": session_already_active_reason(active),
            "session": active,
            "recall": _recall_digest(active),
        }
    session = session_journal.start_session()
    return {
        "status": OK,
        "reason": None,
        "session": session,
        "instructions": _INSTRUCTIONS.format(session=session),
    }


@session_journal.session_gated
def handle_close_session() -> dict[str, Any]:
    """Close the active session and report how much it recorded.

    Close when you are about to report the user's request completion —
    decide that once, do not re-verify. The session spans the whole
    request, so closing between its individual changes is not the default;
    but an early close is recoverable: if work continues, start a new
    session. Closing ends the session's authorship: further mutations
    refuse with ``no_active_session`` until a new session starts. The
    summary counts the recorded calls and the comments. Comments may still
    arrive after the close (the annotation duty outlives the session);
    they never reopen it.

    Statuses: ``ok``; ``no_active_session`` (query-conventions: no session
    is active, so there is nothing to close).

    Returns:
        A JSON-compatible dict with ``status``, ``reason`` (``null`` on
        success), ``session``, ``records``, and ``comments``.
    """
    active = session_journal.active_session()
    records, comments = session_journal.close_session(active)
    return {
        "status": OK,
        "reason": None,
        "session": active,
        "records": records,
        "comments": comments,
    }


def handle_list_sessions(
    offset: int = 0,
    limit: int | None = None,
) -> dict[str, Any]:
    """List the journal's sessions, most recent first, with the active one marked.

    One entry per session: its id, its local start time, its state
    (``active``, ``closed``, ``lapsed``, or ``unreadable`` — a session whose
    journal files cannot be read, surfaced rather than hidden), and its
    recorded-call and comment counts. Results paginate with ``offset``,
    ``limit`` (the server-configured default — 64 in the shipped
    configuration), and ``total``, sorted most recent first, so
    pages are stable for an unchanged journal.

    Statuses: ``ok``, or ``invalid_page`` when the pagination arguments are
    outside the query-conventions domain.

    Args:
        offset: How many sessions to skip (at least 0).
        limit: The page size (at least 1; the server-configured default —
            64 in the shipped configuration — when omitted; no hard maximum).

    Returns:
        A JSON-compatible dict with ``status``, ``reason`` (``null``),
        ``sessions`` (the page, each ``{session, started_at, state, records,
        comments}``), ``total``, ``offset``, and ``limit``.
    """
    limit, refusal = resolve_page(offset, limit)
    if refusal is not None:
        return {"status": refusal[0], "reason": refusal[1]}
    infos = session_journal.session_infos()
    sessions = [
        {
            "session": info.session,
            "started_at": (
                session_journal.local_time_str(info.started_at)
                if info.started_at is not None
                else None
            ),
            "state": info.state,
            "records": info.records,
            "comments": info.comments,
        }
        for info in infos[offset : offset + limit]
    ]
    return {
        "status": OK,
        "reason": None,
        "sessions": sessions,
        "total": len(infos),
        "offset": offset,
        "limit": limit,
    }


def handle_get_session_record(session: str) -> dict[str, Any]:
    """Report one session's lifecycle, its recorded calls, and its comments — the entry point into the session.

    The lifecycle carries the start and close times (local, ISO-8601 with
    offset) and the state. The recorded calls list one entry per journaled
    mutation — id, tool name, local time, and ``finished`` flag — and the
    comments list one entry per comment — id and local time. The ids are
    what ``get_session_meta`` and ``get_session_comment`` take.

    Statuses: ``ok``; ``not_found`` (no session carries the id).

    Args:
        session: The session id, as ``list_sessions`` reports it.

    Returns:
        A JSON-compatible dict with ``status``, ``reason``, ``session``,
        ``state``, ``started_at``, ``closed_at``, ``records`` (each
        ``{record, tool, time, finished}``), and ``comments`` (each
        ``{comment, time}``).
    """
    try:
        meta = session_journal.session_meta(session)
    except SessionNotFound:
        meta = None
    if meta is None:
        return _not_found_session(session)
    records = [
        {
            "record": record_id,
            "tool": entry.get("tool") if isinstance(entry, dict) else None,
            "time": session_journal.local_time_str(int(record_id)),
            "finished": entry.get("finished") if isinstance(entry, dict) else None,
        }
        for record_id, entry in session_journal.read_calls(session).items()
    ]
    comments = [
        {"comment": comment_id, "time": session_journal.local_time_str(int(comment_id))}
        for comment_id in session_journal.comment_ids(session)
    ]
    return {
        "status": OK,
        "reason": None,
        "session": session,
        "state": _session_state(session, meta.closed_at),
        "started_at": session_journal.local_time_str(meta.started_at),
        "closed_at": (
            session_journal.local_time_str(meta.closed_at) if meta.closed_at is not None else None
        ),
        "records": records,
        "comments": comments,
    }


def handle_get_session_meta(session: str, record: str) -> dict[str, Any]:
    """Return one recorded call's full stored payload: tool, parameters, and result.

    The record is stored exactly as returned by the tool — parameters and
    result never capped — and the response carries it whole, per the
    convention that tool output hides nothing. For large payloads this is a
    large answer by design: read one record at a time via
    ``get_session_record``'s ids.

    Statuses: ``ok``; ``not_found`` (no session carries the id, or the
    session carries no such record).

    Args:
        session: The session id.
        record: The record id, as ``get_session_record`` reports it.

    Returns:
        A JSON-compatible dict with ``status``, ``reason``, ``session``,
        ``record``, ``tool``, ``parameters``, ``result``, ``finished``, and
        ``time``.
    """
    try:
        entry = session_journal.read_record(session, record)
    except SessionNotFound:
        entry = None
    if entry is None:
        return {
            "status": NOT_FOUND,
            "reason": f"session {session!r} carries no record {record!r}",
        }
    return {
        "status": OK,
        "reason": None,
        "session": session,
        "record": record,
        "tool": entry.get("tool"),
        "parameters": entry.get("parameters"),
        "result": entry.get("result"),
        "finished": entry.get("finished"),
        "time": session_journal.local_time_str(int(record)),
    }


def handle_get_session_comment(
    session: str,
    comment: str,
    mode: str = "full",
    lines: int | None = None,
    start_line: int | None = None,
) -> dict[str, Any]:
    """Read one session comment: the whole text, its first or last N lines, or a middle range.

    ``mode`` selects ``full``, ``head``, ``tail``, or ``range`` — the
    ``read_file`` content conventions, so a comment reads exactly like the
    files the host carries. Head and tail count lines (the
    server-configured default — 20 in the shipped configuration — when
    ``lines`` is omitted); range reads the ``lines`` lines starting at the
    1-based ``start_line``, with their positions and whether content exists
    before and after them. Over-long lines come back truncated with an
    explicit ``line_truncated`` flag.

    Statuses: ``ok``; ``not_found`` (no session carries the id, or the
    session carries no such comment); ``invalid_chunk`` (the read-window
    arguments are outside the query-conventions domain).

    Args:
        session: The session id.
        comment: The comment id, as ``get_session_record`` reports it.
        mode: ``full``, ``head``, ``tail``, or ``range``.
        lines: The line count for head, tail, and range (at least 1; the
            server-configured default — 20 in the shipped configuration —
            when omitted).
        start_line: The 1-based line the range chunk starts at — required
            in range mode, at least 1; rejected in every other mode.

    Returns:
        A JSON-compatible dict with ``status``, ``reason`` (``null`` on
        success; a note when a range starts past the comment's end),
        ``session``, ``comment``, ``mode``, ``content`` (full mode, else
        ``null``), ``lines`` (head/tail/range, else ``null``),
        ``lines_returned``, ``more_exists``, ``line_truncated`` — and, in
        range mode, ``first_line``, ``last_line``, and ``more_before``.
    """
    shape: dict[str, Any] = {
        "session": session,
        "comment": comment,
        "mode": mode,
        **mode_shape(mode),
    }
    lines, refusal = resolve_read_window(mode, lines, start_line)
    if refusal is not None:
        return {"status": refusal[0], "reason": refusal[1]}
    try:
        text = session_journal.read_comment(session, comment)
    except SessionNotFound:
        text = None
    if text is None:
        return {
            "status": NOT_FOUND,
            "reason": f"session {session!r} carries no comment {comment!r}",
            **shape,
        }
    fragment = slice_text(text, mode, lines, start_line)
    reason = fragment.pop("reason")
    return {"status": OK, "reason": reason, **shape, **fragment}


def handle_add_session_comment(session: str, text: str) -> dict[str, Any]:
    """Add a comment to a session, explaining why its changes were made.

    The comment is the journal's human half: the recorded calls say what
    changed, the comment says why. Comments annotate the session's work as
    a whole — one comment can cover several changes made toward one purpose
    — and accumulate: every call appends its own file, and earlier comments
    are never touched. Comments are accepted for closed sessions: the duty
    to explain outlives the session. Empty text is refused — a comment with
    nothing in it explains nothing.

    Statuses: ``ok``; ``invalid_comment`` (empty text); ``not_found`` (no
    session carries the id).

    Args:
        session: The session id.
        text: The comment text — why the session's changes were made.

    Returns:
        A JSON-compatible dict with ``status``, ``reason``, ``session``, and
        on success ``comment`` (the new comment id) and ``time``.
    """
    if not text.strip():
        return {
            "status": INVALID_COMMENT,
            "reason": "comment text must not be empty — the comment says why the session's changes were made",
            "session": session,
        }
    try:
        comment_id = session_journal.add_comment(session, text)
    except SessionNotFound:
        return _not_found_session(session)
    return {
        "status": OK,
        "reason": None,
        "session": session,
        "comment": comment_id,
        "time": session_journal.local_time_str(int(comment_id)),
    }


_TOOL_HANDLERS: tuple[tuple[str, Callable[..., Any], ToolAnnotations], ...] = (
    ("start_session", handle_start_session, WRITES_JOURNAL),
    ("close_session", handle_close_session, WRITES_JOURNAL),
    ("list_sessions", handle_list_sessions, READ_ONLY),
    ("get_session_record", handle_get_session_record, READ_ONLY),
    ("get_session_meta", handle_get_session_meta, READ_ONLY),
    ("get_session_comment", handle_get_session_comment, READ_ONLY),
    ("add_session_comment", handle_add_session_comment, WRITES_JOURNAL),
)
"""Each tool's client-facing name, handler, and MCP annotation.

The names are the tool names the spec and the README catalog carry; the
handler's docstring is what MCP clients see as the description, so the
first sentence carries the tool's summary.
"""

TOOL_NAMES: tuple[str, ...] = tuple(name for name, _, _ in _TOOL_HANDLERS)
"""The MCP tool names clients see."""


def register(server: MCPServer[None]) -> None:
    """Register the session-history tools on *server*."""
    register_tools(server, _TOOL_HANDLERS)
