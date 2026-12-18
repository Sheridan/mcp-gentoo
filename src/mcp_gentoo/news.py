"""The news tools (capability: ``news``).

Six tools over the news adapter (:mod:`mcp_gentoo.portage_news`):
``list_news`` enumerates every GLEP 42 news item on disk with its read
state and host relevance, ``read_news`` returns one item's header and body,
``mark_news_read`` / ``mark_news_unread`` move items between the shared
Gentoo read-state lists, and ``count_unread_news`` / ``count_read_news``
report the per-repository and total counts.

The visibility model is disk-based (design decision 1): every subdirectory
of a repository's ``metadata/news`` is an item; an item is read when its
name sits in ``news-<repo>.read`` under ``/var/lib/gentoo/news`` and unread
otherwise. The mark tools write those same state lists through the typed
adapter and the write boundary recorded in ADR 0015 — direct atomic edits
under Portage's own locking, never an eselect or emerge subprocess — so
``eselect news`` and emerge observe every change and neither trips over the
other's files. The ``.skip`` bookkeeping file is never touched.

Relevance is reported, never enforced (spec: list_news reports per-item
relevance): the flag describes whether an item's ``Display-If-*``
restrictions match the host, and only the explicit ``relevant_only``
parameter narrows the listing. Reading never changes read state — marking
is the mark tools' job, and marking is idempotent with per-item outcomes
(design decision 6).

All news tools read tree data and refuse with ``sync_in_progress`` while a
repository synchronization runs (query-conventions): the readers through
:func:`mcp_gentoo.sync_guard.guard_during_sync`, the mark tools inline in
the handler body — the session gate first, then the sync check, the gate
order of ADR 0032. The mark tools are host writers like every mutator:
they refuse ``no_active_session`` when no session is active and record
their marks in the session journal (query-conventions). All Portage
access goes through the typed adapter, so no untyped Portage object
crosses this boundary (ADR 0003). The tool handler's docstring is what
MCP clients see as the tool description — one source of truth for both.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from mcp_gentoo import portage_news, session_journal, sync_state
from mcp_gentoo.portage_news import (
    NewsCountsResult,
    NewsEntry,
    NewsListResult,
    NewsMarkResult,
    NewsReadResult,
    resolve_news_language,
)
from mcp_gentoo.query_args import require_page, resolve_default_limit
from mcp_gentoo.sync_guard import guard_during_sync

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)


def _shape_entry(entry: NewsEntry) -> dict[str, Any]:
    """Shape one listing entry: the item's facts, state, and relevance."""
    return {
        "repository": entry.repository,
        "name": entry.name,
        "posted": entry.posted,
        "title": entry.title,
        "read": entry.read,
        "relevant": entry.relevant,
        "reason": entry.reason,
    }


def _shape_list(result: NewsListResult) -> dict[str, Any]:
    """Shape a listing: one newest-first page plus the matching ``total``."""
    return {
        "status": str(result.status),
        "entries": [_shape_entry(entry) for entry in result.entries],
        "total": result.total,
        "offset": result.offset,
        "limit": result.limit,
        "reason": result.reason,
    }


def _shape_read(result: NewsReadResult) -> dict[str, Any]:
    """Shape a read: the parsed header, the body, and the language served.

    ``header`` is ``None`` when no text was served; ``fallback`` notes a
    language switch; ``reason`` carries a validity problem or a missing
    text file — output hides nothing.
    """
    return {
        "status": str(result.status),
        "repository": result.repository,
        "item": result.item,
        "header": result.header,
        "body": result.body,
        "language": result.language,
        "fallback": result.fallback,
        "reason": result.reason,
    }


def _shape_mark(result: NewsMarkResult) -> dict[str, Any]:
    """Shape a mark result: the per-item outcomes of one call."""
    return {
        "status": str(result.status),
        "reason": result.reason,
        "applied": list(result.applied),
        "rejected": [
            {"item": rejected.item, "rejection": str(rejected.rejection), "reason": rejected.reason}
            for rejected in result.rejected
        ],
    }


def _shape_counts(result: NewsCountsResult, *, unread: bool) -> dict[str, Any]:
    """Shape a count report: one row per repository with news, plus the total.

    The row carries the requested metric only — ``unread`` or ``read`` —
    so each count tool answers its own question (the adapter computes both).
    """
    key = "unread" if unread else "read"
    return {
        "status": str(result.status),
        "counts": [
            {"repository": entry.repository, key: entry.unread if unread else entry.read}
            for entry in result.counts
        ],
        "total": result.total_unread if unread else result.total_read,
        "reason": result.reason,
    }


@guard_during_sync
def handle_list_news(
    repository: str | None = None,
    relevant_only: bool = False,
    offset: int = 0,
    limit: int | None = None,
) -> dict[str, Any]:
    """List the GLEP 42 news items of the host's repositories.

    Read only: nothing is created, modified, or deleted — in particular,
    listing never changes any item's read state; marking is done with
    ``mark_news_read`` / ``mark_news_unread``. Every news item on disk is
    listed: every subdirectory of each configured repository's
    ``metadata/news`` directory (or of the named repository's), newest
    first. Each entry carries the repository, the item name, the posted
    date, the title, the read state (whether the item sits in the shared
    Gentoo read-state list that ``eselect news`` also reads), and its
    relevance — whether the item's ``Display-If-Installed``,
    ``Display-If-Profile``, and ``Display-If-Keyword`` restrictions match
    this host's installed packages, profile, and architecture. Relevance is
    reported, never enforced: without ``relevant_only`` every item is
    listed. Items whose text cannot be read or parsed are listed too, with
    the reason. The result paginates with ``offset``/``limit`` and
    ``total``.

    Args:
        repository: The repository name; omitted or ``null`` for every
            configured repository.
        relevant_only: When true, keep only the entries relevant to this
            host; when false (the default), keep every entry.
        offset: How many entries to skip (at least 0).
        limit: The page size (at least 1; the server-configured default —
            64 in the shipped configuration — when omitted; no hard maximum).

    Returns:
        A JSON-compatible dict with ``status`` (``ok``,
        ``invalid_page`` — the pagination arguments outside their domain —,
        or ``repository_not_found``), ``entries`` — a list of
        ``{"repository", "name", "posted", "title", "read", "relevant",
        "reason"}`` dicts, ``total`` (every matching entry), ``offset``,
        ``limit``, and ``reason`` (``null`` when ``ok`` and the result is
        not empty; otherwise the explanation, including a named repository
        that carries no news).
    """
    if limit is None:
        limit = resolve_default_limit()
    refusal = require_page(offset, limit)
    if refusal is not None:
        return {"status": refusal[0], "reason": refusal[1]}
    result: NewsListResult = portage_news.list_news(
        repository, relevant_only=relevant_only, offset=offset, limit=limit
    )
    payload = _shape_list(result)
    logger.debug(
        "list_news: %s, %s of %s entries (repository %s)",
        payload["status"],
        len(payload["entries"]),
        payload["total"],
        repository or "all",
    )
    return payload


@guard_during_sync
def handle_read_news(repository: str, item: str, language: str | None = None) -> dict[str, Any]:
    """Read one news item's header and body.

    Read only: reading never changes the item's read state — use
    ``mark_news_read`` to mark it. The item's GLEP 42 header fields
    (``Title``, ``Author``, ``Posted``, ``Revision``,
    ``News-Item-Format``, and any other header line) and the body text are
    returned. The ``language`` parameter selects the item's language file
    and falls back to English when the item does not ship the requested
    language; the fallback is reported. An item that fails GLEP 42
    validation still reads: its text is served with the validity problem as
    the reason.

    Args:
        repository: The repository carrying the item.
        item: The item name — one path component under the repository's
            ``metadata/news`` directory.
        language: The requested item language; the server-configured
            default (``[news].language`` — ``en`` in the shipped
            configuration) when omitted.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``,
        ``invalid_item_name``, ``invalid_language``, ``item_not_found``, or
        ``repository_not_found``), ``repository`` and ``item`` (echoed),
        ``header`` (the parsed fields, or ``null`` when no text was
        served), ``body``, ``language`` (the language actually served),
        ``fallback`` (``null`` unless a language switch happened), and
        ``reason`` (``null`` when the item reads cleanly).
    """
    if language is None:
        language = resolve_news_language()
    result: NewsReadResult = portage_news.read_news(repository, item, language)
    payload = _shape_read(result)
    logger.debug("read_news %s/%s: %s", repository, item, payload["status"])
    return payload


def handle_mark_news_read(repository: str, items: list[str]) -> dict[str, Any]:
    """Mark news items as read.

    Moves each item's name into the repository's shared read-state list —
    ``/var/lib/gentoo/news/news-<repo>.read``, the same file
    ``eselect news`` reads and writes — and out of the unread list, so the
    change is visible to eselect and emerge immediately. Marking is
    idempotent: an already-read item succeeds without the lists changing.
    The call applies partially: an item not present in the repository's
    ``metadata/news`` directory is reported per item and never blocks the
    others. The repository's ``.skip`` bookkeeping file is never touched.

    Args:
        repository: The repository whose state lists are edited.
        items: The item names to mark read.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``,
        ``no_active_session``, or ``repository_not_found``), ``reason``
        (``null`` when ``ok``), ``applied`` (the items now read, in input
        order), and ``rejected`` (``{"item", "rejection", "reason"}``
        entries — ``invalid_item_name`` or ``item_not_found``).
    """
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    guard = sync_state.guard_response()
    if guard is not None:
        return guard
    result: NewsMarkResult = portage_news.mark_news_read(repository, items)
    payload = _shape_mark(result)
    logger.debug(
        "mark_news_read %s: %s, %s applied, %s rejected",
        repository,
        payload["status"],
        len(payload.get("applied", [])),
        len(payload.get("rejected", [])),
    )
    session_journal.record_mutation(
        "mark_news_read",
        {"repository": repository, "items": items},
        payload,
        session=session,
        success_status="ok",
    )
    return payload


def handle_mark_news_unread(repository: str, items: list[str]) -> dict[str, Any]:
    """Mark news items as unread again.

    Symmetric to ``mark_news_read``: each item's name moves into the
    repository's unread-state list — ``/var/lib/gentoo/news/news-<repo>.unread``
    — and out of the read list, so ``eselect news`` shows the item as new
    again. Marking is idempotent and the call applies partially, exactly as
    for ``mark_news_read``; the ``.skip`` file is never touched.

    Args:
        repository: The repository whose state lists are edited.
        items: The item names to mark unread.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``,
        ``no_active_session``, or ``repository_not_found``), ``reason``
        (``null`` when ``ok``), ``applied`` (the items now unread, in input
        order), and ``rejected`` (``{"item", "rejection", "reason"}``
        entries — ``invalid_item_name`` or ``item_not_found``).
    """
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    guard = sync_state.guard_response()
    if guard is not None:
        return guard
    result: NewsMarkResult = portage_news.mark_news_unread(repository, items)
    payload = _shape_mark(result)
    logger.debug(
        "mark_news_unread %s: %s, %s applied, %s rejected",
        repository,
        payload["status"],
        len(payload.get("applied", [])),
        len(payload.get("rejected", [])),
    )
    session_journal.record_mutation(
        "mark_news_unread",
        {"repository": repository, "items": items},
        payload,
        session=session,
        success_status="ok",
    )
    return payload


@guard_during_sync
def handle_count_unread_news(repository: str | None = None) -> dict[str, Any]:
    """Count the unread news items per repository and in total.

    An item is unread when it is on disk and its name is not in the
    repository's read-state list. The counts are disk-based and match the
    states ``list_news`` reports; items whose text cannot be parsed count
    too. A repository without a ``metadata/news`` directory is omitted, and
    names in a state list whose item is gone from disk are ignored.

    Args:
        repository: The repository name; omitted or ``null`` for every
            configured repository with news.

    Returns:
        A JSON-compatible dict with ``status`` (``ok`` or
        ``repository_not_found``), ``counts`` — a list of
        ``{"repository", "unread"}`` dicts sorted by repository name,
        ``total`` (the sum over repositories), and ``reason`` (``null``
        when ``ok``).
    """
    result: NewsCountsResult = portage_news.count_news(repository)
    payload = _shape_counts(result, unread=True)
    logger.debug("count_unread_news: %s, total %s", payload["status"], payload["total"])
    return payload


@guard_during_sync
def handle_count_read_news(repository: str | None = None) -> dict[str, Any]:
    """Count the read news items per repository and in total.

    An item is read when it is on disk and its name sits in the
    repository's read-state list — the same Gentoo state file
    ``eselect news`` maintains. The counts are disk-based and match the
    states ``list_news`` reports; items whose text cannot be parsed count
    too, and a repository without a ``metadata/news`` directory is omitted.

    Args:
        repository: The repository name; omitted or ``null`` for every
            configured repository with news.

    Returns:
        A JSON-compatible dict with ``status`` (``ok`` or
        ``repository_not_found``), ``counts`` — a list of
        ``{"repository", "read"}`` dicts sorted by repository name,
        ``total`` (the sum over repositories), and ``reason`` (``null``
        when ``ok``).
    """
    result: NewsCountsResult = portage_news.count_news(repository)
    payload = _shape_counts(result, unread=False)
    logger.debug("count_read_news: %s, total %s", payload["status"], payload["total"])
    return payload


_TOOL_HANDLERS: tuple[tuple[str, Callable[..., dict[str, Any]]], ...] = (
    ("list_news", handle_list_news),
    ("read_news", handle_read_news),
    ("mark_news_read", handle_mark_news_read),
    ("mark_news_unread", handle_mark_news_unread),
    ("count_unread_news", handle_count_unread_news),
    ("count_read_news", handle_count_read_news),
)
"""Each tool's client-facing name paired with its handler.

The names follow the ``handle_*`` → tool-name convention ``package_info``
establishes: the handler's docstring is what MCP clients see as the
description, so the name carries the capability.
"""

TOOL_NAMES: tuple[str, ...] = tuple(name for name, _ in _TOOL_HANDLERS)
"""The six MCP tool names clients see."""


def register(server: MCPServer[None]) -> None:
    """Register the six news tools on *server*.

    No description string is passed: the SDK takes each handler's docstring,
    which keeps the client-facing description and the API reference in sync
    by construction.
    """
    for name, handler in _TOOL_HANDLERS:
        server.add_tool(handler, name=name)
        logger.debug("registered tool %s", name)
