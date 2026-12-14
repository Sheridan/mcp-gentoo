"""Shared fixtures and helpers for the unit suite.

The :func:`journal_session` fixture is the session gate's counterpart in
tests (add-session-history): it points the journal at a temporary data
directory and opens a session for the duration of the test, so the gated
mutation tools run the way production runs them — inside a session — and
every mutation they perform lands in the temporary journal. Modules whose
tests call gated handlers opt in with
``pytestmark = pytest.mark.usefixtures("journal_session")``.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest

from mcp_gentoo import session_journal


@pytest.fixture
def journal_session(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Iterator[str]:
    """An open journal session under a temporary data directory.

    Yields the session id. ``MCP_GENTOO_DATA_DIR`` points the journal at a
    fresh ``tmp_path_factory`` directory — a sibling of the test's own
    ``tmp_path``, so modules asserting that directory's exact contents stay
    untouched, and no test writes under ``/var/lib``.

    The session is deliberately left open: every test gets a fresh journal
    directory, and closing in teardown would write through whatever the test
    patched — the atomic-write failure tests explode ``os.replace`` process-
    wide, and a journal close must not collide with a test's failure
    simulation.
    """
    data = tmp_path_factory.mktemp("journal-data")
    monkeypatch.setenv(session_journal.DATA_DIR_ENV_VAR, str(data))
    session_journal.configure(str(data))
    yield session_journal.start_session()


def read_journal_entries() -> dict[str, Any]:
    """The active session's recorded calls, in write order — ``{}`` when none.

    The helper adapted modules assert against: the fixture's journal must
    carry an entry for every mutation the test performed under it.
    """
    session = session_journal.current_session()
    if session is None:
        return {}
    raw = (session_journal.journal_root() / session / session_journal.CALLS_FILE).read_text(
        encoding="utf-8"
    )
    entries: dict[str, Any] = json.loads(raw)
    return entries
