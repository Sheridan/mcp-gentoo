"""Unit tests for the shared post-success news counter (:mod:`mcp_gentoo.news_snapshot`).

The four wrapper-mapping tests moved from ``test_repo_sync.py`` — both
runners' ``_count_news`` seams now delegate here. The facade
(:func:`mcp_gentoo.portage_news.count_news`) is replaced per test, so no test
reads the host's news through Portage.
"""

from __future__ import annotations

import pytest

from mcp_gentoo import news_snapshot, portage_news
from mcp_gentoo.portage_news import NewsCountEntry, NewsCountsResult, NewsCountStatus
from mcp_gentoo.sync_state import NewsSnapshotRow, NewsSnapshotStatus


def test_unread_snapshot_maps_unread_counts_and_omits_quiet_repos(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_count(repository: str | None) -> NewsCountsResult:
        assert repository is None  # the whole host, not one repository
        return NewsCountsResult(
            status=NewsCountStatus.OK,
            counts=(
                NewsCountEntry(repository="gentoo", unread=3, read=1),
                NewsCountEntry(repository="guru", unread=0, read=5),
            ),
            total_unread=3,
            total_read=6,
        )

    monkeypatch.setattr(portage_news, "count_news", fake_count)
    snapshot = news_snapshot.unread_snapshot(context="after sync")
    assert snapshot.status is NewsSnapshotStatus.UNREAD_NEWS
    assert snapshot.unread_total == 3
    assert snapshot.rows == (NewsSnapshotRow(repository="gentoo", unread=3),)


def test_unread_snapshot_maps_zero_unread_to_no_unread_news(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        portage_news,
        "count_news",
        lambda repository: NewsCountsResult(
            status=NewsCountStatus.OK,
            counts=(NewsCountEntry(repository="gentoo", unread=0, read=4),),
            total_unread=0,
            total_read=4,
        ),
    )
    snapshot = news_snapshot.unread_snapshot(context="after sync")
    assert snapshot.status is NewsSnapshotStatus.NO_UNREAD_NEWS
    assert snapshot.unread_total == 0
    assert snapshot.rows == ()


def test_unread_snapshot_maps_a_facade_failure_to_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        portage_news,
        "count_news",
        lambda repository: NewsCountsResult(
            status=NewsCountStatus.REPOSITORY_NOT_FOUND, reason="no such repository"
        ),
    )
    snapshot = news_snapshot.unread_snapshot(context="after sync")
    assert snapshot.status is NewsSnapshotStatus.UNAVAILABLE
    assert snapshot.reason == "no such repository"


def test_unread_snapshot_maps_an_exception_to_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(repository: str | None) -> NewsCountsResult:
        raise RuntimeError("portage exploded")

    monkeypatch.setattr(portage_news, "count_news", boom)
    snapshot = news_snapshot.unread_snapshot(context="after sync")
    assert snapshot.status is NewsSnapshotStatus.UNAVAILABLE
    assert snapshot.reason is not None
    assert "portage exploded" in snapshot.reason
