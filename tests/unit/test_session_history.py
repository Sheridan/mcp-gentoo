"""Unit tests for the session-history tools (add-session-history 3.1, 3.2).

The contract under test: the seven handlers over a temporary journal — the
lifecycle pair with its statuses and summary, the paginated index with the
active session marked, the entry-point record reader, the uncapped meta
reader, the comment reader with the ``read_file`` content modes, and the
annotator with its empty-text refusal. Everything runs under ``tmp_path``
through ``MCP_GENTOO_DATA_DIR``; no test writes under ``/var/lib``, and
nothing here imports Portage.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from mcp_gentoo import fs_io, session_history, session_journal


@pytest.fixture(autouse=True)
def isolated_journal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Point the journal at a temporary data directory for every test."""
    data = tmp_path / "data"
    monkeypatch.setenv(session_journal.DATA_DIR_ENV_VAR, str(data))
    session_journal.configure(str(data))
    yield data


def _start() -> str:
    result = session_history.handle_start_session()
    assert result["status"] == "ok"
    session = result["session"]
    assert isinstance(session, str)
    return session


# --- start_session / close_session --------------------------------------------------


def test_start_session_returns_the_id_and_the_duty() -> None:
    result = session_history.handle_start_session()
    assert result["status"] == "ok"
    assert result["reason"] is None
    session = result["session"]
    assert session_journal._SESSION_NAME_RE.fullmatch(session)
    instructions = result["instructions"]
    assert session in instructions
    assert "add_session_comment" in instructions
    assert "close_session" in instructions
    assert "whole request" in instructions
    assert "never write journal files" in instructions
    assert "new session" in instructions
    assert session_journal.current_session() == session


def test_a_second_start_refuses_and_names_the_active_session() -> None:
    session = _start()
    result = session_history.handle_start_session()
    assert result["status"] == "session_already_active"
    assert session in result["reason"]
    assert session_journal.current_session() == session


# --- the refusal's recall digest (interrupt-runs-on-shutdown, task 3.1) -------------------


def test_the_refusal_recalls_the_session_within_the_bound() -> None:
    """The digest: the eight newest recorded calls, newest first, plus the total."""
    session = _start()
    for index in range(10):
        session_journal.record_call(
            session, f"tool_{index}", {"i": index}, {"status": "ok", "i": index}
        )
    result = session_history.handle_start_session()
    assert result["status"] == "session_already_active"
    recall = result["recall"]
    assert recall["total_records"] == 10
    recent = recall["recent_calls"]
    assert len(recent) == 8  # the bound
    assert [entry["tool"] for entry in recent] == [f"tool_{i}" for i in range(9, 1, -1)]
    assert all(entry["finished"] is True for entry in recent)
    assert all(isinstance(entry["time"], str) and "T" in entry["time"] for entry in recent)
    # The refusal states the choice and points at the deep readers.
    assert "close_session" in result["reason"]
    assert "get_session_record" in result["reason"]
    assert "get_session_meta" in result["reason"]


def test_the_refusal_highlights_an_interrupted_run_inline() -> None:
    """The newest finished record carrying an interrupted result rides inline."""
    from mcp_gentoo import interrupted_runs

    session = _start()
    record_id = session_journal.record_call(
        session,
        "install_packages",
        {"targets": ["app-misc/hello"]},
        {"status": "started"},
        finished=False,
    )
    payload = interrupted_runs.interrupted_payload(
        kind="install",
        targets=("app-misc/hello",),
        started_at=1767000000.0,
        interrupted_at=1767000300.0,
        recovery=interrupted_runs.PACKAGE_RECOVERY,
    )
    session_journal.finalize_record(session, record_id, payload)
    result = session_history.handle_start_session()
    recall = result["recall"]
    highlighted = recall["interrupted_run"]
    assert highlighted is not None
    assert highlighted["kind"] == "install"
    assert highlighted["targets"] == ["app-misc/hello"]
    assert highlighted["recovery"] == interrupted_runs.PACKAGE_RECOVERY
    assert highlighted["interrupted_at"] is not None


def test_the_success_path_carries_no_digest() -> None:
    result = session_history.handle_start_session()
    assert result["status"] == "ok"
    assert "recall" not in result


def test_a_session_with_no_records_recalls_emptily() -> None:
    _start()
    result = session_history.handle_start_session()
    assert result["status"] == "session_already_active"
    recall = result["recall"]
    assert recall["recent_calls"] == []
    assert recall["total_records"] == 0
    assert recall["interrupted_run"] is None


def test_close_session_summarises_what_was_recorded() -> None:
    session = _start()
    session_journal.record_call(session, "flag_on", {"flags": ["ssl"]}, {"status": "ok"})
    session_journal.add_comment(session, "why")
    result = session_history.handle_close_session()
    assert result == {
        "status": "ok",
        "reason": None,
        "session": session,
        "records": 1,
        "comments": 1,
    }
    assert session_journal.current_session() is None


def test_close_session_without_a_session_refuses() -> None:
    result = session_history.handle_close_session()
    assert result["status"] == "no_active_session"
    assert "start_session" in result["reason"]


# --- list_sessions --------------------------------------------------------------------


def test_list_sessions_paginates_most_recent_first_and_marks_active() -> None:
    older = _start()
    session_journal.close_session(older)
    newer = _start()
    session_journal.record_call(newer, "flag_on", {}, {"status": "ok"})

    page = session_history.handle_list_sessions()
    assert page["status"] == "ok"
    assert page["total"] == 2
    assert [entry["session"] for entry in page["sessions"]] == [newer, older]
    states = {entry["session"]: entry["state"] for entry in page["sessions"]}
    assert states[newer] == "active"
    assert states[older] == "closed"
    assert page["sessions"][0]["records"] == 1

    second = session_history.handle_list_sessions(offset=1, limit=1)
    assert [entry["session"] for entry in second["sessions"]] == [older]
    assert second["total"] == 2


def test_list_sessions_rejects_a_bad_page() -> None:
    negative = session_history.handle_list_sessions(offset=-1)
    assert negative["status"] == "invalid_page"
    assert "offset must be at least 0, got -1" in negative["reason"]
    zero = session_history.handle_list_sessions(limit=0)
    assert zero["status"] == "invalid_page"
    assert "limit must be at least 1, got 0" in zero["reason"]


def test_list_sessions_marks_an_empty_journal() -> None:
    page = session_history.handle_list_sessions()
    assert page["sessions"] == []
    assert page["total"] == 0


# --- get_session_record ------------------------------------------------------------------


def test_get_session_record_is_the_entry_point() -> None:
    session = _start()
    record = session_journal.record_call(session, "chmod_path", {"path": "/x"}, {"status": "ok"})
    comment = session_journal.add_comment(session, "why the mode changed")
    result = session_history.handle_get_session_record(session)
    assert result["status"] == "ok"
    assert result["state"] == "active"
    assert result["started_at"] is not None
    assert result["closed_at"] is None
    assert result["records"] == [
        {
            "record": record,
            "tool": "chmod_path",
            "time": result["records"][0]["time"],
            "finished": True,
        }
    ]
    assert [entry["comment"] for entry in result["comments"]] == [comment]


def test_get_session_record_reports_a_closed_session() -> None:
    session = _start()
    session_journal.close_session(session)
    result = session_history.handle_get_session_record(session)
    assert result["state"] == "closed"
    assert result["closed_at"] is not None


def test_get_session_record_reports_an_unknown_session() -> None:
    result = session_history.handle_get_session_record("2026.12.14/14.30.05.000")
    assert result["status"] == "not_found"
    assert "list_sessions" in result["reason"]


def test_get_session_record_rejects_a_traversal_id() -> None:
    result = session_history.handle_get_session_record("../../etc")
    assert result["status"] == "not_found"


# --- get_session_meta ----------------------------------------------------------------------


def test_get_session_meta_returns_the_full_payload() -> None:
    session = _start()
    parameters = {"flags": ["ssl"], "packages": ["dev-libs/openssl"]}
    result_payload = {"status": "ok", "applied": [{"atom": "dev-libs/openssl"}]}
    record = session_journal.record_call(session, "flag_on", parameters, result_payload)
    result = session_history.handle_get_session_meta(session, record)
    assert result["status"] == "ok"
    assert result["tool"] == "flag_on"
    assert result["parameters"] == parameters
    assert result["result"] == result_payload
    assert result["finished"] is True
    assert result["time"] is not None


def test_get_session_meta_reports_unknown_ids() -> None:
    session = _start()
    missing_record = session_history.handle_get_session_meta(session, "12345")
    assert missing_record["status"] == "not_found"
    missing_session = session_history.handle_get_session_meta("2026.12.14/14.30.05.000", "1")
    assert missing_session["status"] == "not_found"


# --- get_session_comment ---------------------------------------------------------------------


def _comment_with_text(session: str, text: str) -> str:
    return session_journal.add_comment(session, text)


def test_get_session_comment_full_mode() -> None:
    session = _start()
    comment = _comment_with_text(session, "line one\nline two\nline three")
    result = session_history.handle_get_session_comment(session, comment)
    assert result["status"] == "ok"
    assert result["mode"] == "full"
    assert result["content"].endswith("line one\nline two\nline three\n")
    assert result["lines"] is None
    # The read_file contract: full mode reports no line count, and nothing
    # was truncated.
    assert result["lines_returned"] is None
    assert result["line_truncated"] is False
    assert result["more_exists"] is False


def test_get_session_comment_head_and_tail() -> None:
    session = _start()
    comment = _comment_with_text(session, "one\ntwo\nthree\nfour")
    head = session_history.handle_get_session_comment(session, comment, mode="head", lines=2)
    assert head["status"] == "ok"
    assert len(head["lines"]) == 2
    assert head["lines"][0].startswith("# Comment from ")
    assert head["more_exists"] is True
    tail = session_history.handle_get_session_comment(session, comment, mode="tail", lines=2)
    assert tail["lines"] == ["three", "four"]
    assert tail["more_exists"] is True


def test_get_session_comment_range() -> None:
    session = _start()
    comment = _comment_with_text(session, "one\ntwo\nthree\nfour")
    # The file lines are: header, blank, one, two, three, four.
    result = session_history.handle_get_session_comment(
        session, comment, mode="range", lines=2, start_line=3
    )
    assert result["lines"] == ["one", "two"]
    assert result["first_line"] == 3
    assert result["last_line"] == 4
    assert result["more_before"] is True
    assert result["more_exists"] is True


def test_get_session_comment_range_past_the_end() -> None:
    session = _start()
    comment = _comment_with_text(session, "one\ntwo")
    result = session_history.handle_get_session_comment(
        session, comment, mode="range", lines=5, start_line=9
    )
    assert result["status"] == "ok"
    assert result["lines"] == []
    assert result["lines_returned"] == 0
    # The read_file contract: the past-the-end range echoes its start line.
    assert result["first_line"] == 9
    assert result["last_line"] is None
    # header + blank + two text lines
    assert "4 lines" in result["reason"]


def test_get_session_comment_truncates_over_long_lines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The alignment delta: over-long comment lines come back capped with
    the flag — exactly as ``read_file`` and the shared slicing core report
    them (the fs_io cap-bridge monkeypatch pattern)."""
    monkeypatch.setattr(fs_io, "LINE_MAX_BYTES", 10)
    session = _start()
    comment = _comment_with_text(session, "abcdefghijk\nshort")
    result = session_history.handle_get_session_comment(session, comment, mode="head", lines=10)
    assert result["status"] == "ok"
    assert result["line_truncated"] is True
    # header line, blank line, the capped long line, and the short line
    assert "abcdefghijk" not in result["lines"]
    assert "abcdefghij" in result["lines"]
    assert "short" in result["lines"]


def test_get_session_comment_rejects_bad_parameters() -> None:
    session = _start()
    comment = _comment_with_text(session, "text")
    mode = session_history.handle_get_session_comment(session, comment, mode="middle")
    assert mode["status"] == "invalid_chunk"
    assert "mode must be one of full, head, tail, range" in mode["reason"]
    lines = session_history.handle_get_session_comment(session, comment, lines=0)
    assert lines["status"] == "invalid_chunk"
    assert "lines must be at least 1, got 0" in lines["reason"]
    missing = session_history.handle_get_session_comment(session, comment, mode="range")
    assert missing["status"] == "invalid_chunk"
    assert "start_line" in missing["reason"]
    zero = session_history.handle_get_session_comment(session, comment, mode="range", start_line=0)
    assert zero["status"] == "invalid_chunk"
    assert "start_line must be at least 1, got 0" in zero["reason"]
    other = session_history.handle_get_session_comment(session, comment, start_line=2)
    assert other["status"] == "invalid_chunk"
    assert "range mode only" in other["reason"]


def test_get_session_comment_reports_unknown_ids() -> None:
    session = _start()
    missing = session_history.handle_get_session_comment(session, "12345")
    assert missing["status"] == "not_found"
    missing_session = session_history.handle_get_session_comment("2026.12.14/14.30.05.000", "1")
    assert missing_session["status"] == "not_found"


# --- add_session_comment ----------------------------------------------------------------------


def test_add_session_comment_returns_the_new_id() -> None:
    session = _start()
    result = session_history.handle_add_session_comment(session, "the user asked for ssl")
    assert result["status"] == "ok"
    assert result["session"] == session
    comment = result["comment"]
    stored = session_journal.read_comment(session, comment)
    assert stored is not None
    assert "the user asked for ssl" in stored


def test_add_session_comment_refuses_empty_text() -> None:
    session = _start()
    for text in ("", "   ", "\n"):
        result = session_history.handle_add_session_comment(session, text)
        assert result["status"] == "invalid_comment"
    assert session_journal.comment_ids(session) == []


def test_add_session_comment_reports_an_unknown_session() -> None:
    result = session_history.handle_add_session_comment("2026.12.14/14.30.05.000", "why")
    assert result["status"] == "not_found"


def test_add_session_comment_works_for_a_closed_session() -> None:
    session = _start()
    session_journal.close_session(session)
    result = session_history.handle_add_session_comment(session, "a reason found later")
    assert result["status"] == "ok"
    assert session_journal.current_session() is None
