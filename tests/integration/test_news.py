"""Integration tests for the news tools (add-news-tools tasks 1.4, 2.3).

Everything here runs against the real server subprocess and the real
Portage configuration inside the test VM: the VM is the isolation boundary
(ADR 0014), runs as root, and is disposable, so the tests write the real
``/var/lib/gentoo/news`` state files and observe them through ``eselect``.
``portage`` is not imported here; the tests assert through the tools' own
HTTP contract and plain filesystem facts.

The news fixture is a local git overlay carrying crafted ``metadata/news``
content — a valid multi-language item, a profile/installed-restricted item,
an invalid-format item, a textless item directory, and a ``README`` beside
the items — added through ``add_repository_from_url`` and filled by a real
``emerge --sync`` of the fixture (seconds: a local clone). Repository names
are uuid-unique and removed in teardown, and the fixture's state files are
deleted before and after every test, so tests never collide with each other
or with the host's real news state.
"""

from __future__ import annotations

import asyncio
import grp
import json
import shutil
import subprocess
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2
import pytest
from conftest import LiveServer
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from mcp_gentoo import sync_state

#: Cap on how long the fixture sync waits. A local git clone takes seconds;
#: the cap is a safety net against a hung sync, not an expectation.
SYNC_TIMEOUT_S = 120.0

#: The GLEP 42 state directory the shared Gentoo news state lives in.
STATE_DIR = Path("/var/lib/gentoo/news")

#: The item names the fixture carries, and what each one must show.
VALID = "2026-01-02-news-fixture-valid"
RESTRICTED = "2026-01-03-news-fixture-restricted"
INVALID = "2026-01-04-news-fixture-invalid"
NOTEXT = "2026-01-05-news-fixture-notext"
GHOST = "2026-01-09-news-fixture-ghost"
STALE = "2020-01-01-news-fixture-gone"

#: The fixture's items: name -> language -> GLEP 42 text.
_ITEMS: dict[str, dict[str, str]] = {
    VALID: {
        "en": (
            "Title: News fixture valid item\n"
            "Author: Test <test@example.invalid>\n"
            "Posted: 2026-01-02\n"
            "Revision: 1\n"
            "News-Item-Format: 2.0\n"
            "\n"
            "The valid fixture body.\n"
        ),
        "ru": (
            "Title: Контрольный пункт\n"
            "Author: Test <test@example.invalid>\n"
            "Posted: 2026-01-02\n"
            "Revision: 1\n"
            "News-Item-Format: 2.0\n"
            "\n"
            "Русское тело.\n"
        ),
    },
    RESTRICTED: {
        "en": (
            "Title: News fixture restricted item\n"
            "Author: Test <test@example.invalid>\n"
            "Posted: 2026-01-03\n"
            "Revision: 1\n"
            "News-Item-Format: 2.0\n"
            "Display-If-Installed: sys-fs/definitely-not-installed-fixture\n"
            "\n"
            "The restricted fixture body.\n"
        ),
    },
    INVALID: {
        "en": (
            "Title: News fixture invalid item\n"
            "Author: Test <test@example.invalid>\n"
            "Posted: 2026-01-04\n"
            "Revision: 1\n"
            "News-Item-Format: 9.9\n"
            "\n"
            "The invalid fixture body.\n"
        ),
    },
}

#: The textless item: a directory with a file that is not a language file.
_NOTEXT_FILE = "notes.txt"


# --- harness ------------------------------------------------------------------


def _call(server: LiveServer, tool: str, arguments: dict[str, Any]) -> Any:
    """One authenticated tool call through a real session; the raw result."""

    async def run() -> Any:
        async with httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {server.token}"}, timeout=120
        ) as http:
            async with streamable_http_client(server.mcp_url, http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return await session.call_tool(tool, arguments)

    return asyncio.run(run())


def _payload(result: Any) -> dict[str, Any]:
    """Parse a successful call's JSON payload."""
    assert not result.is_error
    return json.loads(result.content[0].text)


def _make_news_fixture(tmp_path: Path) -> str:
    """Create the fixture git repository; return its ``file://`` URI.

    The tree carries ``metadata/news`` with the crafted items and a
    ``README`` beside them — the sync artifact the listing must not treat
    as an item.
    """
    repo = tmp_path / "news-overlay.git"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "mcp-gentoo-test")
    news = repo / "metadata" / "news"
    news.mkdir(parents=True)
    (news / "README").write_text("A sync artifact beside the items.\n", encoding="utf-8")
    for item, languages in _ITEMS.items():
        item_dir = news / item
        item_dir.mkdir()
        for lang, text in languages.items():
            (item_dir / f"{item}.{lang}.txt").write_text(text, encoding="utf-8")
    notext = news / NOTEXT
    notext.mkdir()
    (notext / _NOTEXT_FILE).write_text("No language file here.\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "news fixture")
    return f"file://{repo}"


def _state_path(name: str, kind: str) -> Path:
    """One of the fixture repository's shared state files."""
    return STATE_DIR / f"news-{name}.{kind}"


def _clean_state(name: str) -> None:
    """Delete the fixture's state files so every test starts fresh."""
    for kind in ("read", "unread", "skip"):
        _state_path(name, kind).unlink(missing_ok=True)


def _state_names(name: str, kind: str) -> list[str]:
    path = _state_path(name, kind)
    return path.read_text(encoding="utf-8").split() if path.exists() else []


def _assert_glep42_ownership(path: Path) -> None:
    """The GLEP 42 contract: root-owned, portage-grouped, group-writable."""
    info = path.stat()
    assert info.st_uid == 0, f"{path} is not root-owned"
    assert info.st_gid == grp.getgrnam("portage").gr_gid, f"{path} is not portage-grouped"
    assert info.st_mode & 0o020, f"{path} is not group-writable"


@dataclass(frozen=True)
class NewsFixture:
    """A running server plus the synced fixture overlay's name."""

    server: LiveServer
    name: str


@pytest.fixture
def news_fixture(start_server: Any, tmp_path: Path) -> Iterator[NewsFixture]:
    """Add and sync the fixture overlay; tear it down after the test.

    The state files are cleaned before the sync and again in teardown, so
    no test inherits — or leaks — read state.
    """
    server = start_server()
    uri = _make_news_fixture(tmp_path)
    name = f"mcp-gentoo-news-{uuid.uuid4().hex[:12]}"
    added = _payload(
        _call(
            server,
            "add_repository_from_url",
            {"name": name, "url": uri, "sync_type": "git"},
        )
    )
    assert added["status"] == "ok", added

    started = _payload(_call(server, "sync_repository", {"repositories": [name]}))
    assert started["status"] == "started", started
    deadline = time.monotonic() + SYNC_TIMEOUT_S
    status = _payload(_call(server, "sync_status", {}))
    while status["running"]:
        assert time.monotonic() < deadline, "the fixture sync did not finish within the cap"
        time.sleep(1)
        status = _payload(_call(server, "sync_status", {}))
    assert status["status"] == "completed", status
    results = {entry["repository"]: entry for entry in status["results"]}
    assert results[name]["ok"], results

    # ``emerge --sync`` ends with a news scan (the emaint SyncRepos module
    # calls display_news_notification), which files the relevant fresh items
    # into the repository's .unread and .skip lists. Cleaning the state
    # after the sync gives every test a pristine baseline — the scan's
    # writes are emerge's, and the tests assert on what the tools do.
    _clean_state(name)

    yield NewsFixture(server=server, name=name)

    _call(server, "remove_repository", {"name": name})
    _clean_state(name)


def _list(fixture: NewsFixture, **params: Any) -> dict[str, Any]:
    """``list_news`` on the fixture repository with the given parameters."""
    params.setdefault("limit", 50)
    return _payload(_call(fixture.server, "list_news", {"repository": fixture.name, **params}))


def _read(fixture: NewsFixture, item: str, **params: Any) -> dict[str, Any]:
    """``read_news`` on the fixture repository."""
    return _payload(
        _call(fixture.server, "read_news", {"repository": fixture.name, "item": item, **params})
    )


def _mark(
    fixture: NewsFixture, tool: str, items: list[str], repo: str | None = None
) -> dict[str, Any]:
    """One mark call against the fixture repository (or an override)."""
    return _payload(
        _call(
            fixture.server,
            tool,
            {"repository": fixture.name if repo is None else repo, "items": items},
        )
    )


# --- the read side (task 1.4) --------------------------------------------------


def test_list_news_lists_every_fixture_item(news_fixture: NewsFixture) -> None:
    """The listing carries every item on disk — newest first — with its
    repository, facts, and fresh unread state; the README beside the items
    is not an item."""
    payload = _list(news_fixture)
    assert payload["status"] == "ok"
    assert payload["total"] == 4
    names = [entry["name"] for entry in payload["entries"]]
    assert names == [NOTEXT, INVALID, RESTRICTED, VALID]
    for entry in payload["entries"]:
        assert entry["repository"] == news_fixture.name
        assert entry["posted"] == entry["name"][:10]
        assert entry["title"]
        assert entry["read"] is False


def test_list_news_reports_relevance_and_reasons(news_fixture: NewsFixture) -> None:
    """The unrestricted item is relevant; the restricted, invalid, and
    textless items are not — and the broken ones carry a reason."""
    payload = _list(news_fixture)
    by_name = {entry["name"]: entry for entry in payload["entries"]}
    assert by_name[VALID]["relevant"] is True
    assert by_name[VALID]["reason"] is None
    assert by_name[RESTRICTED]["relevant"] is False
    assert by_name[INVALID]["relevant"] is False
    assert by_name[INVALID]["reason"], "an invalid item carries a reason"
    assert by_name[NOTEXT]["relevant"] is False
    assert by_name[NOTEXT]["reason"], "a textless item carries a reason"

    narrowed = _list(news_fixture, relevant_only=True)
    assert narrowed["total"] == 1
    assert [entry["name"] for entry in narrowed["entries"]] == [VALID]


def test_list_news_paginates(news_fixture: NewsFixture) -> None:
    """Pages are stable and the total counts every matching item."""
    first = _list(news_fixture, offset=0, limit=2)
    assert len(first["entries"]) == 2
    assert first["total"] == 4
    second = _list(news_fixture, offset=2, limit=2)
    assert len(second["entries"]) == 2
    assert first["total"] == second["total"] == 4
    names = [entry["name"] for entry in first["entries"]] + [
        entry["name"] for entry in second["entries"]
    ]
    assert names == [NOTEXT, INVALID, RESTRICTED, VALID]


def test_list_news_covers_every_repository(news_fixture: NewsFixture) -> None:
    """Without a repository named, the listing spans the host's
    repositories and attributes every entry."""
    payload = _payload(_call(news_fixture.server, "list_news", {"limit": 1000}))
    assert payload["status"] == "ok"
    assert payload["total"] >= 4
    fixture_entries = [
        entry for entry in payload["entries"] if entry["repository"] == news_fixture.name
    ]
    assert len(fixture_entries) == 4


def test_read_news_returns_header_and_body(news_fixture: NewsFixture) -> None:
    """The parsed GLEP 42 header and the body text come back verbatim."""
    payload = _read(news_fixture, VALID)
    assert payload["status"] == "ok"
    assert payload["repository"] == news_fixture.name
    assert payload["item"] == VALID
    header = payload["header"]
    assert header["Title"] == "News fixture valid item"
    assert header["Posted"] == "2026-01-02"
    assert header["News-Item-Format"] == "2.0"
    assert payload["body"] == "The valid fixture body."
    assert payload["language"] == "en"
    assert payload["fallback"] is None
    assert payload["reason"] is None


def test_read_news_serves_the_requested_language_and_falls_back(
    news_fixture: NewsFixture,
) -> None:
    """The ru file is served when requested; a missing language falls back
    to English with a reported note."""
    ru = _read(news_fixture, VALID, language="ru")
    assert ru["status"] == "ok"
    assert ru["language"] == "ru"
    assert ru["header"]["Title"] == "Контрольный пункт"
    assert ru["body"] == "Русское тело."
    assert ru["fallback"] is None

    xx = _read(news_fixture, VALID, language="xx")
    assert xx["status"] == "ok"
    assert xx["language"] == "en"
    assert xx["fallback"] and "xx" in xx["fallback"]


def test_read_news_reports_its_failure_statuses(news_fixture: NewsFixture) -> None:
    """Unknown item, unknown repository, traversal-shaped item and language
    names are reported, never resolved."""
    unknown = _read(news_fixture, "2026-01-09-news-fixture-ghost")
    assert unknown["status"] == "item_not_found"
    assert unknown["reason"]

    unknown_repo = _payload(
        _call(
            news_fixture.server,
            "read_news",
            {"repository": "mcp-gentoo-news-nope", "item": VALID},
        )
    )
    assert unknown_repo["status"] == "repository_not_found"

    bad_item = _read(news_fixture, "../escape")
    assert bad_item["status"] == "invalid_item_name"

    bad_lang = _read(news_fixture, VALID, language="../x")
    assert bad_lang["status"] == "invalid_language"


def test_read_news_invalid_item_still_reads(news_fixture: NewsFixture) -> None:
    """The invalid item's text is served with the validity problem as the
    reason — output hides nothing."""
    payload = _read(news_fixture, INVALID)
    assert payload["status"] == "ok"
    assert payload["body"] == "The invalid fixture body."
    assert payload["reason"], "the validity problem is reported"


def test_read_news_textless_item_reads_empty_with_a_reason(news_fixture: NewsFixture) -> None:
    """The item exists on disk but ships no language file: an empty
    successful read with the reason, not ``item_not_found``."""
    payload = _read(news_fixture, NOTEXT)
    assert payload["status"] == "ok"
    assert payload["body"] == ""
    assert payload["header"] == {}
    assert payload["reason"], "the missing text file is reported"


def test_count_news_matches_the_listing(news_fixture: NewsFixture) -> None:
    """The counts are disk-based: every fixture item unread, nothing read;
    the named form reports one repository; an unknown one is a status."""
    unread = _payload(
        _call(news_fixture.server, "count_unread_news", {"repository": news_fixture.name})
    )
    assert unread["status"] == "ok"
    assert unread["counts"] == [{"repository": news_fixture.name, "unread": 4}]
    assert unread["total"] == 4

    read = _payload(
        _call(news_fixture.server, "count_read_news", {"repository": news_fixture.name})
    )
    assert read["status"] == "ok"
    assert read["counts"] == [{"repository": news_fixture.name, "read": 0}]
    assert read["total"] == 0

    listed = _list(news_fixture)
    assert unread["total"] + read["total"] == listed["total"]

    unknown = _payload(_call(news_fixture.server, "count_unread_news", {"repository": "nope"}))
    assert unknown["status"] == "repository_not_found"


# --- the write side (task 2.3) -------------------------------------------------


def test_mark_news_read_roundtrip(news_fixture: NewsFixture) -> None:
    """Marking read moves the item into the shared read-state list with
    GLEP 42 ownership; marking unread restores the unread state."""
    marked = _mark(news_fixture, "mark_news_read", [VALID])
    assert marked == {"status": "ok", "reason": None, "applied": [VALID], "rejected": []}

    entry = next(entry for entry in _list(news_fixture)["entries"] if entry["name"] == VALID)
    assert entry["read"] is True

    read_file = _state_path(news_fixture.name, "read")
    assert read_file.exists()
    assert _state_names(news_fixture.name, "read") == [VALID]
    assert VALID not in _state_names(news_fixture.name, "unread")
    _assert_glep42_ownership(read_file)
    _assert_glep42_ownership(STATE_DIR)

    unmarked = _mark(news_fixture, "mark_news_unread", [VALID])
    assert unmarked["applied"] == [VALID]
    entry = next(entry for entry in _list(news_fixture)["entries"] if entry["name"] == VALID)
    assert entry["read"] is False
    assert _state_names(news_fixture.name, "unread") == [VALID]
    assert VALID not in _state_names(news_fixture.name, "read")


def test_marking_is_idempotent(news_fixture: NewsFixture) -> None:
    """Marking an already-marked item succeeds without the lists changing."""
    first = _mark(news_fixture, "mark_news_read", [VALID])
    assert first["applied"] == [VALID]
    second = _mark(news_fixture, "mark_news_read", [VALID])
    assert second == {"status": "ok", "reason": None, "applied": [VALID], "rejected": []}
    assert _state_names(news_fixture.name, "read") == [VALID]
    entry = next(entry for entry in _list(news_fixture)["entries"] if entry["name"] == VALID)
    assert entry["read"] is True


def test_mark_batch_reports_per_item_outcomes(news_fixture: NewsFixture) -> None:
    """An unknown name is reported per item and never blocks the others."""
    marked = _mark(news_fixture, "mark_news_read", [VALID, GHOST])
    assert marked["status"] == "ok"
    assert marked["applied"] == [VALID]
    assert len(marked["rejected"]) == 1
    rejected = marked["rejected"][0]
    assert rejected["item"] == GHOST
    assert rejected["rejection"] == "item_not_found"
    assert GHOST in rejected["reason"]
    assert _state_names(news_fixture.name, "read") == [VALID]


def test_mark_batch_reports_invalid_names(news_fixture: NewsFixture) -> None:
    """A traversal-shaped name is rejected per item; the others land."""
    marked = _mark(news_fixture, "mark_news_read", ["../escape", VALID])
    assert marked["applied"] == [VALID]
    assert len(marked["rejected"]) == 1
    assert marked["rejected"][0]["item"] == "../escape"
    assert marked["rejected"][0]["rejection"] == "invalid_item_name"


def test_mark_unknown_repository(news_fixture: NewsFixture) -> None:
    """A repository that is not configured is a call-level status."""
    marked = _mark(news_fixture, "mark_news_read", [VALID], repo="mcp-gentoo-news-nope")
    assert marked["status"] == "repository_not_found"
    assert marked["reason"]
    assert marked["applied"] == []


def test_counts_reflect_the_marking(news_fixture: NewsFixture) -> None:
    """After marking one of the four items, the counts and the listing
    agree: three unread, one read."""
    _mark(news_fixture, "mark_news_read", [VALID])
    unread = _payload(
        _call(news_fixture.server, "count_unread_news", {"repository": news_fixture.name})
    )
    read = _payload(
        _call(news_fixture.server, "count_read_news", {"repository": news_fixture.name})
    )
    assert (unread["counts"][0]["unread"], read["counts"][0]["read"]) == (3, 1)
    assert unread["total"] + read["total"] == 4


def test_stale_state_names_are_ignored(news_fixture: NewsFixture) -> None:
    """A name in a state list whose item is gone from disk is ignored by
    listing and counting (spec: state outlives the item)."""
    _state_path(news_fixture.name, "read").write_text(f"{VALID}\n{STALE}\n", encoding="utf-8")
    payload = _list(news_fixture)
    assert payload["total"] == 4
    assert STALE not in [entry["name"] for entry in payload["entries"]]
    by_name = {entry["name"]: entry for entry in payload["entries"]}
    assert by_name[VALID]["read"] is True

    unread = _payload(
        _call(news_fixture.server, "count_unread_news", {"repository": news_fixture.name})
    )
    read = _payload(
        _call(news_fixture.server, "count_read_news", {"repository": news_fixture.name})
    )
    assert unread["counts"][0]["unread"] == 3
    assert read["counts"][0]["read"] == 1


@pytest.mark.skipif(shutil.which("eselect") is None, reason="eselect is not installed")
def test_eselect_observes_the_marking(news_fixture: NewsFixture) -> None:
    """The shared state files are the ones eselect reads: marking unread
    raises eselect's unread count, marking read lowers it again, and the
    ``.skip`` bookkeeping file is never created (ADR 0015)."""

    def unread_count() -> int:
        done = subprocess.run(
            ["eselect", "news", "count"], capture_output=True, text=True, check=True
        )
        return int(done.stdout.strip())

    baseline = unread_count()
    assert _mark(news_fixture, "mark_news_unread", [VALID])["applied"] == [VALID]
    assert unread_count() == baseline + 1
    assert _mark(news_fixture, "mark_news_read", [VALID])["applied"] == [VALID]
    assert unread_count() == baseline
    assert not _state_path(news_fixture.name, "skip").exists()


# --- the session gate (session-gate-boundary task 1.2) ----------------------------


@pytest.fixture
def fake_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A synchronization as far as the daemon is concerned.

    The ``test_sync_guard.py`` fixture, local to keep this file
    self-contained: a dummy process's pid goes into the PID file the
    liveness-probe seam names, so the server's ``is_syncing`` reports the
    sync running without a real ``emerge --sync``.
    """
    dummy = subprocess.Popen(["sleep", "120"])
    try:
        pid_file = tmp_path / "sync.pid"
        pid_file.write_text(f"{dummy.pid}\n", encoding="utf-8")
        monkeypatch.setenv(sync_state.PID_FILE_ENV_VAR, str(pid_file))
        yield
    finally:
        dummy.terminate()
        dummy.wait(timeout=10)


def test_mark_without_a_session_is_refused(news_fixture: NewsFixture, start_server: Any) -> None:
    """The mark is a host write: with no session active it refuses
    ``no_active_session`` and neither state list changes (spec: news
    session gate)."""
    sessionless = start_server(session=False)
    refused = _payload(
        _call(
            sessionless,
            "mark_news_read",
            {"repository": news_fixture.name, "items": [VALID]},
        )
    )
    assert refused["status"] == "no_active_session", refused
    assert refused["reason"], refused
    assert _state_names(news_fixture.name, "read") == []
    assert _state_names(news_fixture.name, "unread") == []


def test_mark_is_journaled(news_fixture: NewsFixture) -> None:
    """A mark inside the session succeeds and the journal carries the call
    record with the applied and rejected items (spec: news session gate)."""
    marked = _mark(news_fixture, "mark_news_read", [VALID, GHOST])
    assert marked["status"] == "ok", marked
    assert marked["applied"] == [VALID]

    calls_file = (
        news_fixture.server.journal_root / str(news_fixture.server.session_id) / "tools_called.json"
    )
    entries: dict[str, Any] = json.loads(calls_file.read_text(encoding="utf-8"))
    records = [entry for entry in entries.values() if entry["tool"] == "mark_news_read"]
    assert records, "the mark is journaled"
    record = records[-1]
    assert record["finished"] is True
    assert record["parameters"] == {"repository": news_fixture.name, "items": [VALID, GHOST]}
    result = record["result"]
    assert result["status"] == "ok"
    assert result["applied"] == [VALID]
    assert [rejected["item"] for rejected in result["rejected"]] == [GHOST]


def test_session_gate_precedes_the_sync_guard(fake_sync: None, start_server: Any) -> None:
    """No session and a sync running: the session gate answers first —
    ``no_active_session``, not ``sync_in_progress`` (spec: the gate order).
    The repository name is a placeholder: the gate fires at handler entry,
    before any repository resolution."""
    sessionless = start_server(session=False)
    refused = _payload(
        _call(
            sessionless,
            "mark_news_unread",
            {"repository": "mcp-gentoo-news-nope", "items": [VALID]},
        )
    )
    assert refused["status"] == "no_active_session", refused
