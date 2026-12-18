"""Integration tests for the session history journal (add-session-history).

The tasks under test: 4.5 (the no-session refusal, live), 4.6 (the real
flow — session, real filesystem mutations, journal records, comments,
close summary), 5.2 (the data-directory protection scenarios of the
filesystem-protection delta), and 6.1 (the real-sync finalization of a
deferred journal record).

Everything runs against the real server subprocess; the journal lives
under the factory's per-start data directory (``MCP_GENTOO_DATA_DIR``), so
nothing here touches ``/var/lib``.
"""

from __future__ import annotations

import json
import time
import uuid

from conftest import call_payload

#: Cap on how long the real-sync test waits for ``emerge --sync`` to finish.
#: A genuine rsync of the gentoo tree takes minutes; the cap is a safety net
#: against a hung mirror, not an expectation.
SYNC_TIMEOUT_S = 900.0


def _scratch() -> str:
    """A uuid-unique scratch path under /tmp."""
    return f"/tmp/mcp-gentoo-history-{uuid.uuid4().hex[:12]}"


# --- 4.6: the real flow ---------------------------------------------------------------


def test_the_session_flow_end_to_end(start_server) -> None:
    """Session → real mutations → records → comment → close summary → on disk."""
    server = start_server(session=False)
    started = call_payload(server, "start_session", {})
    session = str(started["session"])
    assert started["status"] == "ok"
    assert started["reason"] is None
    assert "add_session_comment" in started["instructions"]
    assert "close_session" in started["instructions"]

    scratch = _scratch()
    created = call_payload(server, "create_path", {"path": scratch, "kind": "directory"})
    assert created["status"] == "ok"
    note = f"{scratch}/note.txt"
    assert call_payload(server, "create_path", {"path": note})["status"] == "ok"
    edited = call_payload(server, "edit_file", {"path": note, "content": "hello"})
    assert edited["status"] == "ok"

    record = call_payload(server, "get_session_record", {"session": session})
    assert record["status"] == "ok"
    assert record["state"] == "active"
    assert record["closed_at"] is None
    assert [entry["tool"] for entry in record["records"]] == [
        "create_path",
        "create_path",
        "edit_file",
    ]
    assert record["comments"] == []

    meta = call_payload(
        server,
        "get_session_meta",
        {"session": session, "record": record["records"][-1]["record"]},
    )
    assert meta["status"] == "ok"
    assert meta["tool"] == "edit_file"
    assert meta["parameters"] == {"path": note, "content": "hello", "replacements": None}
    assert meta["result"] == edited
    assert meta["finished"] is True

    comment = call_payload(
        server,
        "add_session_comment",
        {"session": session, "text": "Scratch setup for the flow test."},
    )
    assert comment["status"] == "ok"

    # The journal is durable state on disk, under the isolated data directory.
    session_dir = server.journal_root / session
    assert (session_dir / "session.json").is_file()
    calls = json.loads((session_dir / "tools_called.json").read_text(encoding="utf-8"))
    assert len(calls) == 3
    assert (session_dir / f"{comment['comment']}.md").is_file()

    closed = call_payload(server, "close_session", {})
    assert closed == {
        "status": "ok",
        "reason": None,
        "session": session,
        "records": 3,
        "comments": 1,
    }

    # The duty outlives the session: a comment still lands after the close,
    # and the session stays closed.
    late = call_payload(
        server, "add_session_comment", {"session": session, "text": "A late reason."}
    )
    assert late["status"] == "ok"
    listed = call_payload(server, "list_sessions", {})
    entry = next(item for item in listed["sessions"] if item["session"] == session)
    assert entry["state"] == "closed"
    assert entry["records"] == 3
    assert entry["comments"] == 2


# --- 4.5: the refusal without a session --------------------------------------------------


def test_a_mutation_without_a_session_refuses(start_server) -> None:
    """The gated live call refuses ``no_active_session`` and changes nothing."""
    server = start_server(session=False)
    scratch = _scratch()
    refused = call_payload(server, "create_path", {"path": f"{scratch}/x.txt"})
    assert refused["status"] == "no_active_session"
    assert "start_session" in refused["reason"]

    stat = call_payload(server, "stat_path", {"path": f"{scratch}/x.txt"})
    assert stat["status"] == "not_found"


# --- 5.2: the data-directory protection scenarios ------------------------------------------


def test_journal_files_are_protected_from_file_tools(start_server) -> None:
    """The four scenarios of the filesystem-protection delta, end to end."""
    server = start_server()
    session = server.session_id
    assert session is not None

    scratch = _scratch()
    assert (
        call_payload(server, "create_path", {"path": scratch, "kind": "directory"})["status"]
        == "ok"
    )
    calls_file = server.journal_root / session / "tools_called.json"
    before = calls_file.read_text(encoding="utf-8")

    # An edit targeting the journal refuses and writes nothing.
    refused = call_payload(server, "edit_file", {"path": str(calls_file), "content": "tampered"})
    assert refused["status"] == "protected_path"
    assert calls_file.read_text(encoding="utf-8") == before

    # A recursive delete over the session directory refuses whole.
    session_dir = server.journal_root / session
    refused = call_payload(server, "delete_path", {"path": str(session_dir), "recursive": True})
    assert refused["status"] == "protected_path"
    assert session_dir.is_dir()

    # Reads stay open on the protected tree.
    read = call_payload(server, "read_file", {"path": str(calls_file)})
    assert read["status"] == "ok"

    # The session tools write the journal directly — the file-tool protection
    # is not theirs.
    added = call_payload(
        server, "add_session_comment", {"session": session, "text": "Still writable."}
    )
    assert added["status"] == "ok"


# --- 6.1: the real-sync finalization ----------------------------------------------------------


def test_a_real_sync_finalizes_the_deferred_record(start_server) -> None:
    """A real synchronization finalizes the session record in place, once."""
    server = start_server()
    session = server.session_id
    assert session is not None

    started = call_payload(server, "sync_repository", {"repositories": ["gentoo"]})
    assert started["status"] == "started", started

    deadline = time.monotonic() + SYNC_TIMEOUT_S
    status = call_payload(server, "sync_status", {})
    while status["running"]:
        assert time.monotonic() < deadline, "the real sync did not finish within the cap"
        time.sleep(5)
        status = call_payload(server, "sync_status", {})
    assert status["status"] in ("completed", "failed")

    record = call_payload(server, "get_session_record", {"session": session})
    sync_entries = [entry for entry in record["records"] if entry["tool"] == "sync_repository"]
    assert len(sync_entries) == 1
    meta = call_payload(
        server,
        "get_session_meta",
        {"session": session, "record": sync_entries[0]["record"]},
    )
    assert meta["finished"] is True
    assert meta["result"]["status"] == status["status"]
    assert meta["result"]["results"]
