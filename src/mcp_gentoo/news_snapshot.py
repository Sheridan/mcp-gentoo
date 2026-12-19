"""The shared post-success unread-news counter (extract-shared-unread-news-snapshot).

Design decision 12's pattern — the never-raise post-success news counter
shared by the install runner (:mod:`mcp_gentoo.install_runner`) and the sync
runner (:mod:`mcp_gentoo.repo_sync`), which used to carry the same algorithm
verbatim except for the log context string (issue #6). The duplication is
unified here so a contract fix lands once: the facade call, the exception
swallow, the non-``OK`` mapping, and the row filtering all live in
:func:`unread_snapshot`, and both runners' ``_count_news`` seams delegate to
it.

The never-raise guarantee is the contract: a failed count is logged to stderr
(ADR 0002) and degrades to an ``unavailable`` snapshot with a reason — never
raised into the runner or sync thread, whose own outcome is already recorded.
The facade is reached through the module — ``portage_news.count_news`` — so
the unit suite's monkeypatch pattern keeps working, and the snapshot
vocabulary stays in :mod:`mcp_gentoo.sync_state`, Portage-free.
"""

from __future__ import annotations

import logging

from mcp_gentoo import portage_news
from mcp_gentoo.portage_news import NewsCountStatus
from mcp_gentoo.sync_state import NewsSnapshot, NewsSnapshotRow, NewsSnapshotStatus

logger = logging.getLogger(__name__)

_UNAVAILABLE_REASON = "the unread-news count could not be taken"
"""The fallback reason when the news facade reports a failure without one."""


def unread_snapshot(*, context: str) -> NewsSnapshot:
    """The post-success unread-news snapshot for the whole host.

    The whole duplicated algorithm of the two runners' ``_count_news`` seams,
    moved verbatim (design decision 12's pattern): the facade call, the
    exception swallow, the non-``OK`` status mapping, and the row filtering —
    with the never-raise guarantee: a failed count never takes the caller's
    thread down, because the run's or the sync's own outcome is already
    recorded.

    Args:
        context: Where the count ran — the caller's identity in the failure
            log line only (``"after sync"`` / ``"after an install run"``).

    Returns:
        The :class:`~mcp_gentoo.sync_state.NewsSnapshot`: ``ok`` with
        ``total_unread > 0`` yields ``unread_news`` with one row per
        repository that has unread items — mirroring the adapter's omission
        rule — and ``ok`` with zero yields ``no_unread_news``; a non-``ok``
        facade status or any exception yields ``unavailable`` with the
        reason.
    """
    try:
        result = portage_news.count_news(None)
    except Exception as exc:
        logger.error("unread-news count failed %s: %s", context, exc)
        return NewsSnapshot(
            status=NewsSnapshotStatus.UNAVAILABLE,
            reason=f"the unread-news count failed: {exc}",
        )
    if result.status is not NewsCountStatus.OK:
        return NewsSnapshot(
            status=NewsSnapshotStatus.UNAVAILABLE,
            reason=result.reason or _UNAVAILABLE_REASON,
        )
    rows = tuple(
        NewsSnapshotRow(repository=entry.repository, unread=entry.unread)
        for entry in result.counts
        if entry.unread > 0
    )
    if result.total_unread > 0:
        return NewsSnapshot(
            status=NewsSnapshotStatus.UNREAD_NEWS,
            unread_total=result.total_unread,
            rows=rows,
        )
    return NewsSnapshot(status=NewsSnapshotStatus.NO_UNREAD_NEWS)
