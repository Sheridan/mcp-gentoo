"""Unit tests for the news tools (:mod:`mcp_gentoo.news`).

The handlers assemble payloads from the adapter's typed results; every
test here fakes the adapter call (``monkeypatch`` on ``portage_news``) and
pins the response shape clients see — the ``status``/field contract of the
news capability. Real-Portage behaviour lives in ``tests/integration``.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from mcp_gentoo import news, portage_news
from mcp_gentoo.portage_news import (
    NewsCountEntry,
    NewsCountsResult,
    NewsCountStatus,
    NewsEntry,
    NewsListResult,
    NewsListStatus,
    NewsMarkResult,
    NewsMarkStatus,
    NewsReadResult,
    NewsReadStatus,
    NewsRejection,
    RejectedItem,
)


@pytest.fixture
def fake_list(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Fake ``list_news``: one read relevant item and one unread broken item."""
    calls: list[dict[str, Any]] = []

    def _list_news(
        repository: str | None = None,
        *,
        relevant_only: bool = False,
        offset: int = 0,
        limit: int | None = None,
    ) -> NewsListResult:
        calls.append(
            {
                "repository": repository,
                "relevant_only": relevant_only,
                "offset": offset,
                "limit": limit,
            }
        )
        return NewsListResult(
            status=NewsListStatus.OK,
            entries=(
                NewsEntry(
                    repository="gentoo",
                    name="2026-01-02-good",
                    posted="2026-01-02",
                    title="Good item",
                    read=False,
                    relevant=True,
                    reason=None,
                ),
                NewsEntry(
                    repository="overlay",
                    name="2025-12-02-bad",
                    posted=None,
                    title="2025-12-02-bad",
                    read=True,
                    relevant=False,
                    reason="the item directory carries no 'en' text file",
                ),
            ),
            total=2,
            offset=offset,
            limit=limit,
            reason=None,
        )

    monkeypatch.setattr(portage_news, "list_news", _list_news)
    return calls


def test_list_news_shapes_every_entry_field(fake_list: list[dict[str, Any]]) -> None:
    payload = news.handle_list_news()
    assert payload == {
        "status": "ok",
        "entries": [
            {
                "repository": "gentoo",
                "name": "2026-01-02-good",
                "posted": "2026-01-02",
                "title": "Good item",
                "read": False,
                "relevant": True,
                "reason": None,
            },
            {
                "repository": "overlay",
                "name": "2025-12-02-bad",
                "posted": None,
                "title": "2025-12-02-bad",
                "read": True,
                "relevant": False,
                "reason": "the item directory carries no 'en' text file",
            },
        ],
        "total": 2,
        "offset": 0,
        "limit": 64,
        "reason": None,
    }
    assert len(fake_list) == 1


def test_list_news_passes_its_parameters_to_the_adapter(
    fake_list: list[dict[str, Any]],
) -> None:
    news.handle_list_news(repository="gentoo", relevant_only=True, offset=4, limit=10)
    assert fake_list == [{"repository": "gentoo", "relevant_only": True, "offset": 4, "limit": 10}]


def test_list_news_rejects_a_bad_page(fake_list: list[dict[str, Any]]) -> None:
    negative = news.handle_list_news(offset=-1)
    assert negative["status"] == "invalid_page"
    assert "offset must be at least 0, got -1" in negative["reason"]
    zero = news.handle_list_news(limit=0)
    assert zero["status"] == "invalid_page"
    assert "limit must be at least 1, got 0" in zero["reason"]
    assert fake_list == []


def test_list_news_payload_is_json_compatible(fake_list: list[dict[str, Any]]) -> None:
    payload = news.handle_list_news()
    assert json.loads(json.dumps(payload)) == payload


@pytest.fixture
def fake_read(monkeypatch: pytest.MonkeyPatch) -> NewsReadResult:
    def _read_news(repository: str, item: str, language: str | None = None) -> NewsReadResult:
        return NewsReadResult(
            status=NewsReadStatus.OK,
            repository=repository,
            item=item,
            header={"Title": "Good item", "Posted": "2026-01-02"},
            body="The body.",
            language="en",
            fallback=None,
            reason=None,
        )

    monkeypatch.setattr(portage_news, "read_news", _read_news)
    return _read_news("gentoo", "2026-01-02-good")


def test_read_news_default_is_the_configured_language(monkeypatch: pytest.MonkeyPatch) -> None:
    """The news bridge test (explicit-config-defaults task 9.1): an omitted
    ``language`` carries the server-configured default — a non-English
    configured language is what the tool layer resolves and serves. The
    English fallback when an item does not ship the language stays the
    canonical one the news spec pins."""
    seen: list[str | None] = []

    def _read_news(repository: str, item: str, language: str | None = None) -> NewsReadResult:
        seen.append(language)
        return NewsReadResult(
            status=NewsReadStatus.OK,
            repository=repository,
            item=item,
            header={"Title": "Gutes Stück", "Posted": "2026-01-02"},
            body="Der Text.",
            language=language or "en",
            fallback=None,
            reason=None,
        )

    monkeypatch.setattr(portage_news, "read_news", _read_news)
    monkeypatch.setattr(portage_news, "CONFIGURED_LANGUAGE", "de")
    payload = news.handle_read_news("gentoo", "2026-01-02-good")
    assert seen == ["de"]
    assert payload["language"] == "de"


def test_read_news_shapes_header_body_and_language(fake_read: NewsReadResult) -> None:
    payload = news.handle_read_news("gentoo", "2026-01-02-good")
    assert payload == {
        "status": "ok",
        "repository": "gentoo",
        "item": "2026-01-02-good",
        "header": {"Title": "Good item", "Posted": "2026-01-02"},
        "body": "The body.",
        "language": "en",
        "fallback": None,
        "reason": None,
    }


def test_read_news_reports_a_not_found_status(monkeypatch: pytest.MonkeyPatch) -> None:
    def _read_news(repository: str, item: str, language: str | None = None) -> NewsReadResult:
        return NewsReadResult(
            status=NewsReadStatus.ITEM_NOT_FOUND,
            repository=repository,
            item=item,
            reason=f"the repository {repository!r} carries no news item named {item!r}",
        )

    monkeypatch.setattr(portage_news, "read_news", _read_news)
    payload = news.handle_read_news("gentoo", "2026-01-02-gone")
    assert payload["status"] == "item_not_found"
    assert payload["header"] is None
    assert payload["body"] == ""
    assert "2026-01-02-gone" in payload["reason"]


@pytest.mark.parametrize("tool", ["handle_mark_news_read", "handle_mark_news_unread"])
def test_mark_tools_shape_per_item_outcomes(
    tool: str, monkeypatch: pytest.MonkeyPatch, journal_session: str
) -> None:
    def _mark(repository: str, items: list[str]) -> NewsMarkResult:
        return NewsMarkResult(
            status=NewsMarkStatus.OK,
            applied=tuple(items[:1]),
            rejected=(
                RejectedItem(
                    item=items[1],
                    rejection=NewsRejection.ITEM_NOT_FOUND,
                    reason=f"the repository {repository!r} carries no news item named {items[1]!r}",
                ),
            ),
        )

    monkeypatch.setattr(portage_news, "mark_news_read", _mark)
    monkeypatch.setattr(portage_news, "mark_news_unread", _mark)
    payload = getattr(news, tool)("gentoo", ["2026-01-02-good", "2026-01-03-ghost"])
    assert payload == {
        "status": "ok",
        "reason": None,
        "applied": ["2026-01-02-good"],
        "rejected": [
            {
                "item": "2026-01-03-ghost",
                "rejection": "item_not_found",
                "reason": "the repository 'gentoo' carries no news item named '2026-01-03-ghost'",
            }
        ],
    }


def test_mark_reports_an_unknown_repository(
    monkeypatch: pytest.MonkeyPatch, journal_session: str
) -> None:
    def _mark(repository: str, items: list[str]) -> NewsMarkResult:
        return NewsMarkResult(
            NewsMarkStatus.REPOSITORY_NOT_FOUND,
            reason=f"no repository named {repository!r} is configured",
        )

    monkeypatch.setattr(portage_news, "mark_news_read", _mark)
    payload = news.handle_mark_news_read("nope", ["x"])
    assert payload["status"] == "repository_not_found"
    assert payload["applied"] == []
    assert payload["rejected"] == []


@pytest.mark.parametrize(
    ("tool", "key", "total"),
    [("handle_count_unread_news", "unread", 7), ("handle_count_read_news", "read", 3)],
)
def test_count_tools_shape_rows_and_totals(
    tool: str, key: str, total: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _count_news(repository: str | None = None) -> NewsCountsResult:
        return NewsCountsResult(
            status=NewsCountStatus.OK,
            counts=(
                NewsCountEntry(repository="gentoo", unread=5, read=2),
                NewsCountEntry(repository="overlay", unread=2, read=1),
            ),
            total_unread=7,
            total_read=3,
        )

    monkeypatch.setattr(portage_news, "count_news", _count_news)
    payload = getattr(news, tool)()
    assert payload == {
        "status": "ok",
        "counts": [
            {"repository": "gentoo", key: 5 if key == "unread" else 2},
            {"repository": "overlay", key: 2 if key == "unread" else 1},
        ],
        "total": total,
        "reason": None,
    }


def test_tool_names_and_registration() -> None:
    assert news.TOOL_NAMES == (
        "list_news",
        "read_news",
        "mark_news_read",
        "mark_news_unread",
        "count_unread_news",
        "count_read_news",
    )

    class _FakeServer:
        def __init__(self) -> None:
            self.added: list[str] = []

        def add_tool(self, handler: Any, name: str) -> None:
            self.added.append(name)

    server = _FakeServer()
    news.register(server)  # type: ignore[arg-type]
    assert server.added == list(news.TOOL_NAMES)
