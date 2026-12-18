"""Unit tests for ``mcp_gentoo.session_journal``.

The contract under test (add-session-history tasks 1.2, 2.1–2.5, the
journal half of 4.1, and the session-gate decorator of
extract-session-guard-preamble tasks 1.1–1.2): the data-directory resolution
with the env override, journal-root creation, the session-directory naming
and its chronological sortability, the record writer with unique monotonic
ids, in-place finalization exactly once, the comment files, the liveness
rule and restart adoption, the audit-gap path of :func:`record_success`, and
the ``session_gated`` wrapper with its ``active_session()`` accessor.
Everything runs under ``tmp_path`` through ``MCP_GENTOO_DATA_DIR`` — no test
writes under ``/var/lib``, and nothing here imports Portage.
"""

from __future__ import annotations

import inspect
import json
import logging
import os
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio
import pytest

from mcp_gentoo import session_journal
from mcp_gentoo.config import DEFAULT_DATA_DIR, ConfigError
from mcp_gentoo.session_journal import SessionNotFound


@pytest.fixture(autouse=True)
def isolated_journal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Point the journal at a temporary data directory for every test."""
    data = tmp_path / "data"
    monkeypatch.setenv(session_journal.DATA_DIR_ENV_VAR, str(data))
    session_journal.configure(str(data))
    yield data


def _calls(session: str) -> dict[str, Any]:
    raw = (session_journal.journal_root() / session / session_journal.CALLS_FILE).read_text(
        encoding="utf-8"
    )
    return json.loads(raw)


def _meta(session: str) -> dict[str, Any]:
    raw = (session_journal.journal_root() / session / session_journal.SESSION_FILE).read_text(
        encoding="utf-8"
    )
    return json.loads(raw)


def _age_session(session: str, seconds: float) -> None:
    """Backdate every file in the session directory by *seconds*."""
    stale = time.time() - seconds
    path = session_journal.journal_root() / session
    for entry in path.iterdir():
        os.utime(entry, (stale, stale))


# --- 1.2 the data directory and the journal root -----------------------------------


def test_configure_creates_the_journal_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(session_journal.DATA_DIR_ENV_VAR, raising=False)
    monkeypatch.setattr(session_journal, "_configured_data_dir", None)
    data = tmp_path / "fresh"
    root = session_journal.configure(str(data))
    assert root == data / session_journal.JOURNAL_DIR_NAME
    assert root.is_dir()
    assert root.stat().st_mode & 0o777 == session_journal.DATA_DIR_MODE
    assert data.stat().st_mode & 0o777 == session_journal.DATA_DIR_MODE


def test_configure_is_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(session_journal.DATA_DIR_ENV_VAR, raising=False)
    data = tmp_path / "fresh"
    session_journal.configure(str(data))
    root = session_journal.configure(str(data))
    assert root.is_dir()


def test_env_override_wins_over_the_configured_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_data = tmp_path / "env-data"
    monkeypatch.setenv(session_journal.DATA_DIR_ENV_VAR, str(env_data))
    session_journal.configure(str(tmp_path / "configured-data"))
    assert session_journal.resolve_data_dir() == env_data
    assert session_journal.journal_root() == env_data / session_journal.JOURNAL_DIR_NAME


def test_unconfigured_resolves_the_default_without_creating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(session_journal.DATA_DIR_ENV_VAR, raising=False)
    monkeypatch.setattr(session_journal, "_configured_data_dir", None)
    assert session_journal.resolve_data_dir() == Path(DEFAULT_DATA_DIR)


def test_uncreatable_root_fails_startup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(session_journal.DATA_DIR_ENV_VAR, raising=False)
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    with pytest.raises(ConfigError, match="journal root"):
        session_journal.configure(str(blocker / "data"))


def test_session_files_are_root_only() -> None:
    session = session_journal.start_session()
    root = session_journal.journal_root()
    for name in (session_journal.SESSION_FILE, session_journal.CALLS_FILE):
        assert (root / session / name).stat().st_mode & 0o777 == session_journal.SESSION_FILE_MODE


# --- 2.1 session storage and naming --------------------------------------------------


def test_session_names_sort_chronologically() -> None:
    base = 1_765_718_405_000_000
    names = [
        session_journal._session_name(base),
        session_journal._session_name(base + 1_000),
        session_journal._session_name(base + 60_000_000),
        session_journal._session_name(base + 3_600_000_000),
    ]
    assert names == sorted(names)
    assert len(set(names)) == len(names)


def test_session_name_milliseconds_are_zero_padded() -> None:
    base = 1_765_718_405_000_000  # .000
    name = session_journal._session_name(base + 5_000)  # +5 ms
    assert name.endswith(".005")
    assert session_journal._SESSION_NAME_RE.fullmatch(name)


def test_start_session_creates_the_layout() -> None:
    session = session_journal.start_session()
    path = session_journal.journal_root() / session
    assert path.is_dir()
    assert session_journal._SESSION_NAME_RE.fullmatch(session)
    meta = _meta(session)
    assert isinstance(meta["started_at"], int)
    assert meta["closed_at"] is None
    assert _calls(session) == {}
    assert session_journal.current_session() == session


def test_two_starts_yield_distinct_sorted_ids() -> None:
    first = session_journal.start_session()
    second = session_journal.start_session()
    assert first != second
    assert second > first
    assert session_journal.current_session() == second


def test_start_session_creates_the_date_directory() -> None:
    session = session_journal.start_session()
    root = session_journal.journal_root()
    date_part, time_part = session.split("/")
    date_dir = root / date_part
    assert date_dir.is_dir()
    assert date_dir.stat().st_mode & 0o777 == session_journal.DATA_DIR_MODE
    assert (date_dir / time_part).is_dir()


def test_a_taken_name_bumps_across_midnight(monkeypatch: pytest.MonkeyPatch) -> None:
    # Two starts within one millisecond: the bump recomputes the whole
    # nested id, so a bump at 23:59:59.999 rolls the date over. The clock
    # is pinned to UTC so the wall-clock rendering is deterministic.
    original_tz = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time.tzset()
    try:
        frozen = int(
            datetime(2025, 12, 14, 23, 59, 59, 999_000, tzinfo=UTC).timestamp() * 1_000_000
        )
        monkeypatch.setattr(session_journal, "_now_us", lambda: frozen)
        first = session_journal.start_session()
        second = session_journal.start_session()
        assert first == "2025.12.14/23.59.59.999"
        assert second == "2025.12.15/00.00.00.000"
    finally:
        if original_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = original_tz
        time.tzset()


# --- 2.2 the record writer -----------------------------------------------------------


def test_record_entry_shape() -> None:
    session = session_journal.start_session()
    record_id = session_journal.record_call(
        session, "flag_on", {"flags": ["ssl"], "packages": ["dev-libs/openssl"]}, {"status": "ok"}
    )
    entry = _calls(session)[record_id]
    assert entry == {
        "tool": "flag_on",
        "parameters": {"flags": ["ssl"], "packages": ["dev-libs/openssl"]},
        "result": {"status": "ok"},
        "finished": True,
    }


def test_records_in_the_same_second_carry_distinct_ids() -> None:
    session = session_journal.start_session()
    first = int(session_journal.record_call(session, "flag_on", {}, {"status": "ok"}))
    second = int(session_journal.record_call(session, "flag_off", {}, {"status": "ok"}))
    assert second > first
    assert len(_calls(session)) == 2


def test_ids_stay_monotonic_when_the_clock_steps_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = session_journal.start_session()
    session_journal.record_call(session, "flag_on", {}, {"status": "ok"})
    monkeypatch.setattr(session_journal, "_last_id_us", 10**18)
    late = int(session_journal.record_call(session, "flag_off", {}, {"status": "ok"}))
    assert late > 10**18


def test_deferred_record_starts_unfinished() -> None:
    session = session_journal.start_session()
    record_id = session_journal.record_call(
        session, "sync_repository", {}, {"status": "started"}, finished=False
    )
    assert _calls(session)[record_id]["finished"] is False


# --- 2.3 finalization ------------------------------------------------------------------


def test_finalize_happens_exactly_once() -> None:
    session = session_journal.start_session()
    record_id = session_journal.record_call(
        session, "sync_repository", {}, {"status": "started"}, finished=False
    )
    final = {"status": "success", "repos": ["gentoo"]}
    assert session_journal.finalize_record(session, record_id, final) is True
    entry = _calls(session)[record_id]
    assert entry["finished"] is True
    assert entry["result"] == final
    assert session_journal.finalize_record(session, record_id, {"status": "other"}) is False
    assert _calls(session)[record_id]["result"] == final


def test_finalize_unknown_id_changes_nothing() -> None:
    session = session_journal.start_session()
    session_journal.record_call(session, "flag_on", {}, {"status": "ok"})
    assert session_journal.finalize_record(session, "12345", {"status": "x"}) is False


def test_finalize_targets_a_closed_session_without_reactivating() -> None:
    session = session_journal.start_session()
    record_id = session_journal.record_call(
        session, "sync_repository", {}, {"status": "started"}, finished=False
    )
    session_journal.close_session(session)
    assert session_journal.finalize_record(session, record_id, {"status": "success"}) is True
    assert session_journal.current_session() is None
    assert _calls(session)[record_id]["finished"] is True


# --- 2.4 comments ------------------------------------------------------------------------


def test_add_comment_writes_the_file() -> None:
    session = session_journal.start_session()
    comment_id = session_journal.add_comment(session, "Enabling ssl because the user asked for it.")
    path = session_journal.journal_root() / session / f"{comment_id}.md"
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    header, _, body = text.partition("\n\n")
    assert header.startswith("# Comment from ")
    assert body == "Enabling ssl because the user asked for it.\n"


def test_comments_accumulate_without_touching_earlier_ones() -> None:
    session = session_journal.start_session()
    first = session_journal.add_comment(session, "first")
    second = session_journal.add_comment(session, "second")
    assert first != second
    root = session_journal.journal_root() / session
    assert (root / f"{first}.md").read_text(encoding="utf-8").endswith("first\n")
    assert session_journal.comment_ids(session) == sorted([first, second])


def test_comment_ids_stay_distinct_when_the_clock_is_pinned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Two comments landing in the same microsecond must still carry distinct
    # ids and leave the first file untouched — the monotonic guard the
    # module docstring promises for record *and* comment ids.
    session = session_journal.start_session()
    monkeypatch.setattr(session_journal.time, "time_ns", lambda: 1_700_000_000_000_000_000)
    first = session_journal.add_comment(session, "first")
    second = session_journal.add_comment(session, "second")
    assert first != second
    assert int(second) == int(first) + 1
    root = session_journal.journal_root() / session
    assert (root / f"{first}.md").read_text(encoding="utf-8").endswith("first\n")
    assert (root / f"{second}.md").read_text(encoding="utf-8").endswith("second\n")


def test_comment_ids_stay_monotonic_when_the_clock_steps_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = session_journal.start_session()
    session_journal.add_comment(session, "first")
    monkeypatch.setattr(session_journal, "_last_id_us", 10**18)
    late = int(session_journal.add_comment(session, "second"))
    assert late > 10**18


def test_comment_is_accepted_for_a_closed_session() -> None:
    session = session_journal.start_session()
    session_journal.close_session(session)
    comment_id = session_journal.add_comment(session, "reason discovered after the close")
    assert (session_journal.journal_root() / session / f"{comment_id}.md").is_file()
    assert _meta(session)["closed_at"] is not None


def test_comment_unknown_session_raises() -> None:
    with pytest.raises(SessionNotFound):
        session_journal.add_comment("2026.12.14/14.30.05.000", "text")


# --- 2.5 liveness, lapse, and restart adoption -------------------------------------------


def test_a_fresh_unclosed_session_is_active() -> None:
    session = session_journal.start_session()
    assert session_journal.current_session() == session


def test_a_session_lapsed_past_the_window_is_not_active() -> None:
    session = session_journal.start_session()
    _age_session(session, session_journal.resolve_liveness_window() + 3600)
    assert session_journal.current_session() is None


def test_a_closed_session_is_not_active() -> None:
    session = session_journal.start_session()
    session_journal.close_session(session)
    assert session_journal.current_session() is None


def test_a_restart_adopts_the_fresh_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = session_journal.start_session()
    # Simulate the process state a restart wipes: no in-memory trace at all.
    monkeypatch.setattr(session_journal, "_configured_data_dir", None)
    monkeypatch.setattr(session_journal, "_last_id_us", 0)
    assert session_journal.current_session() == session


def test_a_late_comment_does_not_revive_an_older_session() -> None:
    older = session_journal.start_session()
    session_journal.close_session(older)
    newer = session_journal.start_session()
    session_journal.add_comment(older, "a reason written long after the close")
    assert session_journal.current_session() == newer
    assert _meta(older)["closed_at"] is not None


def test_an_empty_date_directory_does_not_hide_the_newest_session() -> None:
    # A newest date directory emptied by manual cleanup must not hide the
    # most recent session under an older day (design decision 3).
    session = session_journal.start_session()
    (session_journal.journal_root() / "2099.01.01").mkdir()
    assert session_journal.current_session() == session


def test_a_malformed_latest_directory_blocks_nothing_silently() -> None:
    """A grammar-matching directory without a readable ``session.json`` —
    a session that died mid-start — is not active, and is surfaced by the
    index as ``unreadable`` rather than hidden."""
    stray = session_journal.journal_root() / "2099.01.01" / "00.00.00.000"
    stray.mkdir(parents=True)
    assert session_journal.current_session() is None
    infos = {info.session: info for info in session_journal.session_infos()}
    assert infos["2099.01.01/00.00.00.000"].state == "unreadable"


def test_session_id_grammar_rejects_traversal() -> None:
    for bad in (
        "../evil",
        "a/b",
        "a/b/c",
        "",
        "/2026.12.14/14.30.05.000",
        "2026.12.14_14.30.05.000",
        "2026.12.14/14.30.05",
        "2026.12.14//14.30.05.000",
        "2026.12.14/14.30.05.000/",
        "2026.12.14/14.30.05.000/../../x",
    ):
        with pytest.raises(SessionNotFound):
            session_journal._require_session_dir(bad)
    assert session_journal._SESSION_NAME_RE.fullmatch("2026.12.15/09.14.23.456")


# --- The index states ---------------------------------------------------------------------


def test_session_infos_report_states_and_counts() -> None:
    active = session_journal.start_session()
    session_journal.record_call(active, "flag_on", {}, {"status": "ok"})
    session_journal.add_comment(active, "why")
    closed = session_journal.start_session()
    session_journal.close_session(closed)
    # The closed session is the most recent; the older open one is lapsed.
    infos = {info.session: info for info in session_journal.session_infos()}
    assert infos[closed].state == "closed"
    assert infos[closed].closed_at is not None
    assert infos[active].state == "lapsed"
    assert infos[active].records == 1
    assert infos[active].comments == 1
    assert [info.session for info in session_journal.session_infos()] == [closed, active]


def test_close_session_returns_the_summary_counts() -> None:
    session = session_journal.start_session()
    session_journal.record_call(session, "flag_on", {}, {"status": "ok"})
    session_journal.record_call(session, "chmod_path", {}, {"status": "ok"})
    session_journal.add_comment(session, "why")
    records, comments = session_journal.close_session(session)
    assert (records, comments) == (2, 1)


# --- 4.1 the shared helper: refusal and the audit gap ---------------------------------------


def test_refusal_payload_carries_the_status_and_reason() -> None:
    payload = session_journal.refusal()
    assert payload["status"] == session_journal.NO_ACTIVE_SESSION == "no_active_session"
    assert "start_session" in payload["reason"]


def test_record_success_returns_the_id_and_touches_the_payload() -> None:
    session = session_journal.start_session()
    payload: dict[str, Any] = {"status": "ok"}
    record_id = session_journal.record_success(
        "flag_on", {"flags": ["ssl"]}, payload, session=session
    )
    assert record_id is not None
    assert payload == {"status": "ok"}
    assert _calls(session)[record_id]["tool"] == "flag_on"


def test_record_success_deferred_returns_the_id_for_the_tracker() -> None:
    session = session_journal.start_session()
    payload: dict[str, Any] = {"status": "started"}
    record_id = session_journal.record_success(
        "sync_repository", {}, payload, session=session, finished=False
    )
    assert record_id is not None
    assert _calls(session)[record_id]["finished"] is False


def test_record_success_reports_the_audit_gap_on_write_failure(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    session = session_journal.start_session()

    def boom(*args: Any, **kwargs: Any) -> str:
        raise OSError("disk on fire")

    monkeypatch.setattr(session_journal, "record_call", boom)
    payload: dict[str, Any] = {"status": "ok"}
    with caplog.at_level(logging.WARNING, logger="mcp_gentoo.session_journal"):
        record_id = session_journal.record_success("flag_on", {}, payload, session=session)
    assert record_id is None
    assert payload["audit_recorded"] is False
    assert "disk on fire" in payload["audit_error"]
    assert payload["status"] == "ok"
    assert "disk on fire" in caplog.text


# --- The session-gate decorator (extract-session-guard-preamble 1.1–1.2) ---------------


def test_gated_sync_handler_refuses_before_the_body_runs() -> None:
    """No session: the exact ``refusal()`` payload, and the body never runs."""
    body_ran = False

    @session_journal.session_gated
    def handler() -> dict[str, Any]:
        nonlocal body_ran
        body_ran = True
        return {"status": "ok"}

    assert handler() == session_journal.refusal()
    assert body_ran is False


def test_gated_sync_handler_publishes_the_active_session() -> None:
    session = session_journal.start_session()
    observed: list[str] = []

    @session_journal.session_gated
    def handler() -> dict[str, Any]:
        observed.append(session_journal.active_session())
        return {"status": "ok"}

    assert handler() == {"status": "ok"}
    assert observed == [session]


def test_gated_async_handler_refuses_before_the_body_runs() -> None:
    body_ran = False

    @session_journal.session_gated
    async def handler() -> dict[str, Any]:
        nonlocal body_ran
        body_ran = True
        return {"status": "ok"}

    assert anyio.run(handler) == session_journal.refusal()
    assert body_ran is False


def test_gated_async_handler_publishes_the_active_session() -> None:
    session = session_journal.start_session()
    observed: list[str] = []

    @session_journal.session_gated
    async def handler() -> dict[str, Any]:
        observed.append(session_journal.active_session())
        return {"status": "ok"}

    assert anyio.run(handler) == {"status": "ok"}
    assert observed == [session]


def test_sequential_gated_calls_each_observe_their_own_session() -> None:
    """The token reset keeps one call's session from leaking into the next."""
    observed: list[str] = []

    @session_journal.session_gated
    def handler() -> dict[str, Any]:
        observed.append(session_journal.active_session())
        return {"status": "ok"}

    first = session_journal.start_session()
    handler()
    session_journal.close_session(first)
    second = session_journal.start_session()
    handler()
    assert observed == [first, second]


def test_active_session_outside_a_gate_raises() -> None:
    with pytest.raises(RuntimeError, match="session_gated"):
        session_journal.active_session()


def test_decorator_preserves_signature_docstring_and_async_kind() -> None:
    """The SDK resolves schemas through ``inspect.signature`` (which follows
    ``__wrapped__``) and classifies async-ness at registration — both must
    come back exactly as the undecorated handler declared them."""

    def original(path: str, limit: int = 10) -> dict[str, Any]:
        """The original docstring."""
        return {"path": path}

    decorated = session_journal.session_gated(original)
    assert inspect.signature(decorated) == inspect.signature(original)
    assert decorated.__name__ == original.__name__
    assert decorated.__doc__ == original.__doc__
    assert not inspect.iscoroutinefunction(decorated)

    async def async_original(path: str) -> dict[str, Any]:
        """The async original docstring."""
        return {"path": path}

    decorated_async = session_journal.session_gated(async_original)
    assert inspect.signature(decorated_async) == inspect.signature(async_original)
    assert decorated_async.__name__ == async_original.__name__
    assert decorated_async.__doc__ == async_original.__doc__
    assert inspect.iscoroutinefunction(decorated_async)
