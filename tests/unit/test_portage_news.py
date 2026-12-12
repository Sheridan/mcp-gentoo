"""Unit tests for the news adapter (:mod:`mcp_gentoo.portage_news`).

The adapter splits the same way ``portage_sets`` does: a pure core (the
header split, the name grammar, the state-list read, the ordering, the
pagination, the assembly) and thin wiring that touches Portage. Every test
here exercises the pure core directly, or the public entry points with
``_build_news_context`` and ``_build_news_item`` monkeypatched over tmp
directories — so the suite imports no Portage and runs on any machine (the
boundary audit in ``test_portage_boundary.py`` enforces this). Real-Portage
behaviour — the GLEP 42 parse of real items, the relevance of real
restrictions, the state files eselect writes — lives in
``tests/integration``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mcp_gentoo import portage_news
from mcp_gentoo.portage_news import (
    NewsCountStatus,
    NewsListStatus,
    NewsReadStatus,
    NewsRejection,
    _apply_marks,
    _assemble_counts,
    _assemble_entries,
    _invalid_reason,
    _item_dirs,
    _item_name_error,
    _language_error,
    _name_date,
    _order_rows,
    _page,
    _read_name_list,
    _read_names,
    _read_text,
    _Row,
    _split_item_text,
)

#: Default item text: a minimal GLEP 42 header over a body.
_ITEM_TEXT = "Title: The title\nAuthor: Someone <s@example.org>\nPosted: 2026-01-02\n\nThe body.\n"


def _write_item(base: Path, repo: str, item: str, lang: str = "en", text: str = _ITEM_TEXT) -> Path:
    """Write one item's language file under ``base/<repo>/metadata/news``."""
    item_dir = base / repo / "metadata" / "news" / item
    item_dir.mkdir(parents=True, exist_ok=True)
    path = item_dir / f"{item}.{lang}.txt"
    path.write_text(text, encoding="utf-8")
    return path


class _FakeNewsItem:
    """Stand-in for ``portage.news.NewsItem`` — validity and relevance are
    set per instance; the call records what relevance was judged against."""

    def __init__(self, *, valid: bool = True, relevant: bool = True) -> None:
        self.valid = valid
        self.relevant = relevant
        self.judged_with: dict[str, Any] = {}

    def isValid(self) -> bool:
        return self.valid

    def isRelevant(self, *, vardb: Any, config: Any, profile: Any) -> bool:
        self.judged_with = {"vardb": vardb, "config": config, "profile": profile}
        return self.relevant


class _FakePortdb:
    """Stand-in for ``portdbapi``: the configured repositories and their
    locations, nothing else."""

    def __init__(self, locations: dict[str, str]) -> None:
        self._locations = locations

    def getRepositories(self) -> list[str]:
        return list(self._locations)

    def getRepositoryPath(self, repo: str) -> str | None:
        return self._locations.get(repo)


class _FakeItemFactory:
    """``_build_news_item`` replacement: items whose name carries
    ``invalid`` parse as invalid, everything else as valid; relevance
    follows the ``relevant`` names."""

    def __init__(self, *, relevant: frozenset[str] = frozenset()) -> None:
        self.relevant = relevant
        self.built: list[str] = []

    def __call__(self, text_path: str, item: str) -> _FakeNewsItem:
        self.built.append(item)
        return _FakeNewsItem(
            valid="invalid" not in item,
            relevant=item in self.relevant,
        )


def _fake_context(
    tmp_path: Path, locations: dict[str, str], *, profile: str | None = "default/linux/amd64"
) -> portage_news._NewsContext:
    """A context over tmp directories with fakes for the Portage handles."""
    return portage_news._NewsContext(
        portdb=_FakePortdb(locations),
        vardb=object(),
        settings=object(),
        profile=profile,
        state_dir=str(tmp_path / "news-state"),
    )


def _row(name: str, posted: str | None, repo: str = "gentoo", **kwargs: Any) -> _Row:
    """One wiring row with sane defaults for the assembly tests."""
    return _Row(
        repository=repo,
        name=name,
        posted=posted,
        title=kwargs.get("title"),
        read=kwargs.get("read", False),
        reason=kwargs.get("reason"),
        text_path=kwargs.get("text_path"),
        item=kwargs.get("item"),
    )


# --- The pure core -------------------------------------------------------------


class TestNameDate:
    def test_extracts_the_date_prefix(self) -> None:
        assert _name_date("2026-01-02-plasma-6_8") == "2026-01-02"

    def test_returns_none_without_a_prefix(self) -> None:
        assert _name_date("not-a-date-item") is None
        assert _name_date("26-01-02-short") is None


class TestSplitItemText:
    def test_splits_header_and_body(self) -> None:
        header, body = _split_item_text("Title: T\nAuthor: A\n\nBody line.\n\nMore.\n")
        assert header == {"Title": "T", "Author": "A"}
        assert body == "Body line.\n\nMore."

    def test_no_blank_line_means_all_header(self) -> None:
        header, body = _split_item_text("Title: T\nPosted: 2026-01-02")
        assert header == {"Title": "T", "Posted": "2026-01-02"}
        assert body == ""

    def test_colonless_lines_are_ignored(self) -> None:
        header, _ = _split_item_text("Title: T\ngarbage line\nPosted: 2026-01-02")
        assert header == {"Title": "T", "Posted": "2026-01-02"}

    def test_repeated_key_takes_the_later_value(self) -> None:
        header, _ = _split_item_text("Title: first\nTitle: second\n\nbody")
        assert header == {"Title": "second"}

    def test_empty_text(self) -> None:
        assert _split_item_text("") == ({}, "")


class TestItemNameError:
    def test_rejects_empty_and_separators(self) -> None:
        assert _item_name_error("") is not None
        assert _item_name_error("a/b") is not None
        assert _item_name_error("../escape") is not None

    def test_rejects_hidden_entries(self) -> None:
        assert _item_name_error(".git") is not None
        assert _item_name_error(".") is not None

    def test_accepts_a_plain_name(self) -> None:
        assert _item_name_error("2026-01-02-plasma_6_8") is None


class TestLanguageError:
    def test_rejects_empty_separators_and_dots(self) -> None:
        assert _language_error("") is not None
        assert _language_error("a/b") is not None
        assert _language_error("../x") is not None
        assert _language_error(".en") is not None

    def test_accepts_plain_tags(self) -> None:
        assert _language_error("en") is None
        assert _language_error("ru") is None
        assert _language_error("pt_BR") is None


class TestStateListRead:
    def test_reads_names_and_skips_blanks(self, tmp_path: Path) -> None:
        path = tmp_path / "news-gentoo.read"
        path.write_text("2026-01-02-one\n\n  2026-01-03-two  \n", encoding="utf-8")
        assert _read_names(str(path)) == frozenset({"2026-01-02-one", "2026-01-03-two"})

    def test_missing_file_reads_empty(self, tmp_path: Path) -> None:
        assert _read_names(str(tmp_path / "absent")) == frozenset()


class TestTextRead:
    def test_reads_an_existing_file(self, tmp_path: Path) -> None:
        path = tmp_path / "item.en.txt"
        path.write_text("Title: T", encoding="utf-8")
        assert _read_text(str(path)) == "Title: T"

    def test_vanished_file_reads_none(self, tmp_path: Path) -> None:
        assert _read_text(str(tmp_path / "absent.txt")) is None


class TestItemDirs:
    def test_only_subdirectories_sorted_no_dots(self, tmp_path: Path) -> None:
        news = tmp_path / "metadata" / "news"
        news.mkdir(parents=True)
        (news / "2026-02-02-b").mkdir()
        (news / "2026-01-02-a").mkdir()
        (news / "Manifest").write_text("", encoding="utf-8")
        (news / "README").write_text("", encoding="utf-8")
        (news / ".hidden").mkdir()
        assert _item_dirs(str(news)) == ("2026-01-02-a", "2026-02-02-b")

    def test_unreadable_directory_reads_empty(self, tmp_path: Path) -> None:
        assert _item_dirs(str(tmp_path / "absent")) == ()


class TestOrderingAndPagination:
    def test_newest_first_with_name_ties(self) -> None:
        rows = (
            _row("2026-01-02-b", "2026-01-02"),
            _row("2026-03-02-c", "2026-03-02"),
            _row("2026-01-02-a", "2026-01-02"),
        )
        ordered = _order_rows(rows)
        assert [row.name for row in ordered] == [
            "2026-03-02-c",
            "2026-01-02-a",
            "2026-01-02-b",
        ]

    def test_undated_items_sort_last(self) -> None:
        ordered = _order_rows((_row("undated", None), _row("2026-01-02-x", "2026-01-02")))
        assert [row.name for row in ordered] == ["2026-01-02-x", "undated"]

    def test_page_slices_and_keeps_total(self) -> None:
        rows = tuple(_row(f"item-{i}", "2026-01-02") for i in range(5))
        page, total = _page(rows, 1, 2)
        assert [row.name for row in page] == ["item-1", "item-2"]
        assert total == 5

    def test_offset_past_the_end_is_an_empty_page(self) -> None:
        rows = (_row("item-0", "2026-01-02"),)
        page, total = _page(rows, 9, 2)
        assert page == ()
        assert total == 1


class TestAssembly:
    def test_entries_carry_state_relevance_and_reason(self) -> None:
        rows = (_row("2026-01-02-x", "2026-01-02", read=True, reason="broken"),)
        entries = _assemble_entries(rows, {"gentoo/2026-01-02-x": False})
        assert len(entries) == 1
        entry = entries[0]
        assert entry.read is True
        assert entry.relevant is False
        assert entry.reason == "broken"

    def test_title_falls_back_to_the_name(self) -> None:
        entries = _assemble_entries(
            (_row("2026-01-02-x", "2026-01-02"),), {"gentoo/2026-01-02-x": True}
        )
        assert entries[0].title == "2026-01-02-x"

    def test_counts_are_disk_based_and_ignore_stale_names(self) -> None:
        result = _assemble_counts(
            {"gentoo": frozenset({"a", "b", "c"}), "empty-repo": frozenset()},
            {"gentoo": frozenset({"a", "gone-in-sync"})},
        )
        assert result.status is NewsCountStatus.OK
        assert [(e.repository, e.unread, e.read) for e in result.counts] == [("gentoo", 2, 1)]
        assert result.total_unread == 2
        assert result.total_read == 1

    def test_invalid_reason_names_the_format_when_present(self) -> None:
        assert "3.0" in _invalid_reason({"News-Item-Format": "3.0"})
        assert "News-Item-Format missing" in _invalid_reason({})


# --- The wiring: public entry points over fakes --------------------------------


class TestListNews:
    def test_lists_items_across_repositories_newest_first(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_item(tmp_path, "gentoo", "2026-01-02-gentoo-item")
        _write_item(tmp_path, "overlay", "2026-03-02-overlay-item", text="Title: O\n\nbody")
        monkeypatch.setattr(
            portage_news,
            "_build_news_context",
            lambda: _fake_context(
                tmp_path,
                {"gentoo": str(tmp_path / "gentoo"), "overlay": str(tmp_path / "overlay")},
            ),
        )
        monkeypatch.setattr(portage_news, "_build_news_item", _FakeItemFactory())
        result = portage_news.list_news()
        assert result.status is NewsListStatus.OK
        assert result.total == 2
        assert [(e.repository, e.name) for e in result.entries] == [
            ("overlay", "2026-03-02-overlay-item"),
            ("gentoo", "2026-01-02-gentoo-item"),
        ]
        assert result.entries[0].title == "O"
        assert result.entries[1].title == "The title"

    def test_read_state_comes_from_the_state_list(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_item(tmp_path, "gentoo", "2026-01-02-read-me")
        _write_item(tmp_path, "gentoo", "2026-01-03-unread-me")
        state = tmp_path / "news-state"
        state.mkdir()
        (state / "news-gentoo.read").write_text("2026-01-02-read-me\n", encoding="utf-8")
        monkeypatch.setattr(
            portage_news,
            "_build_news_context",
            lambda: _fake_context(tmp_path, {"gentoo": str(tmp_path / "gentoo")}),
        )
        monkeypatch.setattr(portage_news, "_build_news_item", _FakeItemFactory())
        result = portage_news.list_news()
        states = {e.name: e.read for e in result.entries}
        assert states == {"2026-01-03-unread-me": False, "2026-01-02-read-me": True}

    def test_relevance_filter_and_judgement(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_item(tmp_path, "gentoo", "2026-01-02-mine")
        _write_item(tmp_path, "gentoo", "2026-01-03-theirs")
        factory = _FakeItemFactory(relevant=frozenset({"2026-01-02-mine"}))
        monkeypatch.setattr(
            portage_news,
            "_build_news_context",
            lambda: _fake_context(tmp_path, {"gentoo": str(tmp_path / "gentoo")}),
        )
        monkeypatch.setattr(portage_news, "_build_news_item", factory)
        all_items = portage_news.list_news()
        assert all_items.total == 2
        relevant = {e.name for e in all_items.entries if e.relevant}
        assert relevant == {"2026-01-02-mine"}
        narrowed = portage_news.list_news(relevant_only=True)
        assert narrowed.total == 1
        assert [e.name for e in narrowed.entries] == ["2026-01-02-mine"]

    def test_invalid_and_textless_items_are_listed_with_a_reason(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_item(tmp_path, "gentoo", "2026-01-02-invalid-item")
        (tmp_path / "gentoo" / "metadata" / "news" / "2026-01-03-no-text").mkdir(parents=True)
        monkeypatch.setattr(
            portage_news,
            "_build_news_context",
            lambda: _fake_context(tmp_path, {"gentoo": str(tmp_path / "gentoo")}),
        )
        monkeypatch.setattr(portage_news, "_build_news_item", _FakeItemFactory())
        result = portage_news.list_news()
        by_name = {e.name: e for e in result.entries}
        assert by_name["2026-01-02-invalid-item"].reason is not None
        assert by_name["2026-01-02-invalid-item"].relevant is False
        assert "no 'en' text file" in (by_name["2026-01-03-no-text"].reason or "")
        # Neither is relevant, and the relevance filter drops both.
        assert portage_news.list_news(relevant_only=True).total == 0

    def test_sync_artifacts_are_not_items(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_item(tmp_path, "gentoo", "2026-01-02-real")
        news = tmp_path / "gentoo" / "metadata" / "news"
        (news / "Manifest").write_text("", encoding="utf-8")
        (news / "timestamp.chk").write_text("", encoding="utf-8")
        monkeypatch.setattr(
            portage_news,
            "_build_news_context",
            lambda: _fake_context(tmp_path, {"gentoo": str(tmp_path / "gentoo")}),
        )
        monkeypatch.setattr(portage_news, "_build_news_item", _FakeItemFactory())
        assert portage_news.list_news().total == 1

    def test_unknown_repository_is_a_status(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            portage_news,
            "_build_news_context",
            lambda: _fake_context(tmp_path, {"gentoo": str(tmp_path / "gentoo")}),
        )
        result = portage_news.list_news(repository="nope")
        assert result.status is NewsListStatus.REPOSITORY_NOT_FOUND
        assert "nope" in (result.reason or "")

    def test_named_repository_without_news_carries_a_reason(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "quiet").mkdir()
        monkeypatch.setattr(
            portage_news,
            "_build_news_context",
            lambda: _fake_context(tmp_path, {"quiet": str(tmp_path / "quiet")}),
        )
        result = portage_news.list_news(repository="quiet")
        assert result.status is NewsListStatus.OK
        assert result.total == 0
        assert result.reason is not None

    def test_profile_restricted_items_explain_the_missing_profile(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_item(tmp_path, "gentoo", "2026-01-02-restricted")
        monkeypatch.setattr(
            portage_news,
            "_build_news_context",
            lambda: _fake_context(tmp_path, {"gentoo": str(tmp_path / "gentoo")}, profile=None),
        )
        monkeypatch.setattr(portage_news, "_build_news_item", _FakeItemFactory())
        monkeypatch.setattr(portage_news, "_has_profile_restriction", lambda item: True)
        entry = portage_news.list_news().entries[0]
        assert entry.relevant is False
        assert "profile" in (entry.reason or "")


class TestReadNews:
    def test_returns_header_and_body(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _write_item(tmp_path, "gentoo", "2026-01-02-item")
        monkeypatch.setattr(
            portage_news,
            "_build_news_context",
            lambda: _fake_context(tmp_path, {"gentoo": str(tmp_path / "gentoo")}),
        )
        monkeypatch.setattr(portage_news, "_build_news_item", _FakeItemFactory())
        result = portage_news.read_news("gentoo", "2026-01-02-item")
        assert result.status is NewsReadStatus.OK
        assert result.header == {
            "Title": "The title",
            "Author": "Someone <s@example.org>",
            "Posted": "2026-01-02",
        }
        assert result.body == "The body."
        assert result.language == "en"
        assert result.fallback is None
        assert result.reason is None

    def test_requested_language_is_served_when_present(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_item(
            tmp_path, "gentoo", "2026-01-02-item", lang="ru", text="Title: Заголовок\n\nТело."
        )
        _write_item(tmp_path, "gentoo", "2026-01-02-item", lang="en")
        monkeypatch.setattr(
            portage_news,
            "_build_news_context",
            lambda: _fake_context(tmp_path, {"gentoo": str(tmp_path / "gentoo")}),
        )
        monkeypatch.setattr(portage_news, "_build_news_item", _FakeItemFactory())
        result = portage_news.read_news("gentoo", "2026-01-02-item", language="ru")
        assert result.language == "ru"
        assert result.header is not None
        assert result.header["Title"] == "Заголовок"
        assert result.fallback is None

    def test_missing_language_falls_back_to_english_with_a_note(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_item(tmp_path, "gentoo", "2026-01-02-item")
        monkeypatch.setattr(
            portage_news,
            "_build_news_context",
            lambda: _fake_context(tmp_path, {"gentoo": str(tmp_path / "gentoo")}),
        )
        monkeypatch.setattr(portage_news, "_build_news_item", _FakeItemFactory())
        result = portage_news.read_news("gentoo", "2026-01-02-item", language="ru")
        assert result.language == "en"
        assert result.fallback is not None
        assert "ru" in result.fallback

    def test_item_without_any_text_reads_empty_with_a_reason(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "gentoo" / "metadata" / "news" / "2026-01-02-item").mkdir(parents=True)
        monkeypatch.setattr(
            portage_news,
            "_build_news_context",
            lambda: _fake_context(tmp_path, {"gentoo": str(tmp_path / "gentoo")}),
        )
        result = portage_news.read_news("gentoo", "2026-01-02-item")
        assert result.status is NewsReadStatus.OK
        assert result.body == ""
        assert result.reason is not None

    def test_invalid_item_reads_with_the_validity_reason(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_item(tmp_path, "gentoo", "2026-01-02-invalid-item")
        monkeypatch.setattr(
            portage_news,
            "_build_news_context",
            lambda: _fake_context(tmp_path, {"gentoo": str(tmp_path / "gentoo")}),
        )
        monkeypatch.setattr(portage_news, "_build_news_item", _FakeItemFactory())
        result = portage_news.read_news("gentoo", "2026-01-02-invalid-item")
        assert result.status is NewsReadStatus.OK
        assert result.body == "The body."
        assert result.reason is not None

    def test_unknown_item_and_repository_are_statuses(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            portage_news,
            "_build_news_context",
            lambda: _fake_context(tmp_path, {"gentoo": str(tmp_path / "gentoo")}),
        )
        missing = portage_news.read_news("gentoo", "2026-01-02-gone")
        assert missing.status is NewsReadStatus.ITEM_NOT_FOUND
        unknown_repo = portage_news.read_news("nope", "2026-01-02-item")
        assert unknown_repo.status is NewsReadStatus.REPOSITORY_NOT_FOUND

    def test_bad_names_are_rejected_before_any_io(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def explode() -> Any:
            raise AssertionError("the wiring must not run for an invalid name")

        monkeypatch.setattr(portage_news, "_build_news_context", explode)
        result = portage_news.read_news("gentoo", "../escape")
        assert result.status is NewsReadStatus.INVALID_ITEM_NAME
        assert result.reason is not None


class TestReadNameList:
    def test_reads_names_in_file_order(self, tmp_path: Path) -> None:
        path = tmp_path / "news-gentoo.unread"
        path.write_text("2026-01-03-b\n\n2026-01-02-a\n", encoding="utf-8")
        assert _read_name_list(str(path)) == ("2026-01-03-b", "2026-01-02-a")

    def test_missing_file_reads_empty(self, tmp_path: Path) -> None:
        assert _read_name_list(str(tmp_path / "absent")) == ()


class TestApplyMarks:
    """The pure list logic (design decision 6): moves between the two
    state lists, idempotent, per-item rejections, disjointness repair."""

    def test_mark_read_moves_a_name(self) -> None:
        result = _apply_marks(
            ("2026-01-02-a", "2026-01-03-b"),
            (),
            ("2026-01-02-a",),
            repository="gentoo",
            marking_read=True,
            present=lambda item: True,
        )
        assert result.new_unread == ("2026-01-03-b",)
        assert result.new_read == ("2026-01-02-a",)
        assert result.applied == ("2026-01-02-a",)
        assert result.rejected == ()

    def test_mark_unread_is_the_mirror(self) -> None:
        result = _apply_marks(
            (),
            ("2026-01-02-a",),
            ("2026-01-02-a",),
            repository="gentoo",
            marking_read=False,
            present=lambda item: True,
        )
        assert result.new_unread == ("2026-01-02-a",)
        assert result.new_read == ()

    def test_existing_order_is_preserved_and_new_names_appended(self) -> None:
        result = _apply_marks(
            (),
            ("x",),
            ("y", "x", "z"),
            repository="gentoo",
            marking_read=True,
            present=lambda item: True,
        )
        # x is already read: no duplicate; y and z append in input order.
        assert result.new_read == ("x", "y", "z")
        assert result.new_unread == ()
        assert result.applied == ("y", "x", "z")

    def test_marking_is_idempotent(self) -> None:
        result = _apply_marks(
            (),
            ("2026-01-02-a",),
            ("2026-01-02-a",),
            repository="gentoo",
            marking_read=True,
            present=lambda item: True,
        )
        assert result.new_unread == ()
        assert result.new_read == ("2026-01-02-a",)
        assert result.applied == ("2026-01-02-a",)
        assert result.rejected == ()

    def test_a_name_in_both_lists_is_repaired(self) -> None:
        # A crash between eselect's two rewrites can leave a name in both
        # lists; any mark touching it restores disjointness.
        result = _apply_marks(
            ("2026-01-02-a",),
            ("2026-01-02-a",),
            ("2026-01-02-a",),
            repository="gentoo",
            marking_read=True,
            present=lambda item: True,
        )
        assert result.new_unread == ()
        assert result.new_read == ("2026-01-02-a",)

    def test_rejections_never_block_the_others(self) -> None:
        result = _apply_marks(
            (),
            (),
            ("../escape", "2026-01-02-good", "2026-01-03-ghost"),
            repository="gentoo",
            marking_read=True,
            present=lambda item: item == "2026-01-02-good",
        )
        assert result.applied == ("2026-01-02-good",)
        assert [(r.item, r.rejection) for r in result.rejected] == [
            ("../escape", NewsRejection.INVALID_ITEM_NAME),
            ("2026-01-03-ghost", NewsRejection.ITEM_NOT_FOUND),
        ]
        ghost = result.rejected[1]
        assert "gentoo" in ghost.reason and "2026-01-03-ghost" in ghost.reason
        # The rejected names landed in neither list.
        assert result.new_read == ("2026-01-02-good",)
        assert result.new_unread == ()

    def test_input_duplicates_are_deduped(self) -> None:
        result = _apply_marks(
            (),
            (),
            ("2026-01-02-a", "2026-01-02-a"),
            repository="gentoo",
            marking_read=True,
            present=lambda item: True,
        )
        assert result.applied == ("2026-01-02-a",)
        assert result.new_read == ("2026-01-02-a",)

    def test_bad_language_is_rejected_before_any_io(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def explode() -> Any:
            raise AssertionError("the wiring must not run for an invalid language")

        monkeypatch.setattr(portage_news, "_build_news_context", explode)
        result = portage_news.read_news("gentoo", "2026-01-02-item", language="../x")
        assert result.status is NewsReadStatus.INVALID_LANGUAGE
        assert result.reason is not None


class TestCountNews:
    def test_counts_match_the_listing_states(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_item(tmp_path, "gentoo", "2026-01-02-a")
        _write_item(tmp_path, "gentoo", "2026-01-03-b")
        _write_item(tmp_path, "overlay", "2026-01-04-c")
        state = tmp_path / "news-state"
        state.mkdir()
        (state / "news-gentoo.read").write_text("2026-01-02-a\nstale-name\n", encoding="utf-8")
        monkeypatch.setattr(
            portage_news,
            "_build_news_context",
            lambda: _fake_context(
                tmp_path,
                {"gentoo": str(tmp_path / "gentoo"), "overlay": str(tmp_path / "overlay")},
            ),
        )
        result = portage_news.count_news()
        assert result.status is NewsCountStatus.OK
        assert [(e.repository, e.unread, e.read) for e in result.counts] == [
            ("gentoo", 1, 1),
            ("overlay", 1, 0),
        ]
        assert result.total_unread == 2
        assert result.total_read == 1

    def test_repositories_without_news_are_omitted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "quiet").mkdir()
        _write_item(tmp_path, "gentoo", "2026-01-02-a")
        monkeypatch.setattr(
            portage_news,
            "_build_news_context",
            lambda: _fake_context(
                tmp_path, {"gentoo": str(tmp_path / "gentoo"), "quiet": str(tmp_path / "quiet")}
            ),
        )
        result = portage_news.count_news()
        assert [e.repository for e in result.counts] == ["gentoo"]

    def test_unknown_repository_is_a_status(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            portage_news, "_build_news_context", lambda: _fake_context(tmp_path, {})
        )
        result = portage_news.count_news(repository="nope")
        assert result.status is NewsCountStatus.REPOSITORY_NOT_FOUND
