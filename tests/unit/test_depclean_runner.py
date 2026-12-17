"""Unit tests for the depclean run model (:mod:`mcp_gentoo.install_runner`).

``add-package-depclean``, tasks 2.2–2.5. ``_spawn`` is replaced with a fake
process whose stdout is a feed of real captured depclean lines (the
fragments derive from the ``d``-series fixtures under
``tests/integration/fixtures/emerge-output/`` — Portage 3.0.83 stand
captures, traps 69–74), so no test needs emerge, a network, or Portage.
``_enrich_targets`` is stubbed (the real one reads the vdb — its coverage
belongs to the integration suite), and the news/config stubs record what
the depclean runs must NOT carry. The journal-finalization tests run
inside the ``journal_session`` fixture so the deferred record is real.
"""

from __future__ import annotations

import io
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import read_journal_entries
from test_depclean_plan import D1_PLANNER, D2_EMPTY, D4_SET_ABORT

from mcp_gentoo import install_runner, install_state, session_journal
from mcp_gentoo.config_updates import ConfigUpdateSnapshot, ConfigUpdateSnapshotStatus
from mcp_gentoo.install_runner import RunRequest, build_command
from mcp_gentoo.install_state import ProblemClass, RunKind, RunOutcome, RunState
from mcp_gentoo.sync_state import NewsSnapshot, NewsSnapshotStatus

_NO_NEWS = NewsSnapshot(status=NewsSnapshotStatus.NO_UNREAD_NEWS)
_NO_CONFIGS = ConfigUpdateSnapshot(status=ConfigUpdateSnapshotStatus.NO_UPDATES_PENDING)

# --- a minimal real-unmerge fragment (u1's markers) ---------------------------------

U1_UNMERGE_MARKERS = """\
>>> 'Selected' packages are slated for removal.
>>> 'Protected' and 'omitted' packages will not be removed.

>>> Waiting 5 seconds before starting...
>>> (Control-C to abort)...
>>> Unmerging in: 5 4 3 2 1
>>> Unmerging (1 of 1) app-editors/nano-9.3...
"""

LOCK_LINES = [
    "* waiting for lock on /var/db/.pkg.portage_lockfile ...                 [ ok ]",
]


class FakeProcess:
    """Stands in for ``subprocess.Popen``: pid, return code, fed stdout."""

    def __init__(self, pid: int, returncode: int, lines: list[str] | None = None) -> None:
        self.pid = pid
        self.returncode = returncode
        self.stdout = io.BytesIO(b"".join(line.encode("utf-8") + b"\n" for line in lines or []))

    def wait(self) -> int:
        return self.returncode


def _fake_enrich(
    cpvs: tuple[str, ...],
) -> tuple[tuple[dict[str, Any], ...], tuple[str, ...]]:
    """The deterministic ``_enrich_targets`` stub: one file per candidate."""
    entries = tuple(
        {
            "cpv": cpv,
            "slot": "0",
            "file_count": 1,
            "file_size": 10,
            "files": [{"path": f"/etc/{cpv}.conf", "type": "file", "size": 10}],
        }
        for cpv in cpvs
    )
    return entries, ()


@pytest.fixture
def install_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """PID-file redirect, tracker reset, and the seams for every test."""
    monkeypatch.setenv(install_state.PID_FILE_ENV_VAR, str(tmp_path / "install.pid"))
    install_state.reset()
    monkeypatch.setattr(install_runner, "_count_news", lambda: _NO_NEWS)
    monkeypatch.setattr(install_runner, "_scan_config_updates", lambda: _NO_CONFIGS)
    monkeypatch.setattr(install_runner, "_enrich_targets", _fake_enrich)
    yield
    install_state.reset()


def _depclean_request(**overrides: Any) -> RunRequest:
    defaults: dict[str, Any] = {"kind": RunKind.DEPCLEAN, "targets": ()}
    defaults.update(overrides)
    return RunRequest(**defaults)  # type: ignore[arg-type]


def _feed(monkeypatch: pytest.MonkeyPatch, returncode: int, lines: list[str]) -> list[list[str]]:
    """Replace ``_spawn`` with a fake; return the list that captures commands."""
    seen: list[list[str]] = []

    def fake_spawn(command: list[str], env: dict[str, str]) -> FakeProcess:
        seen.append(command)
        assert env.get("LC_ALL") == "C"
        return FakeProcess(os.getpid(), returncode, lines)

    monkeypatch.setattr(install_runner, "_spawn", fake_spawn)
    return seen


# --- build_command: the two depclean shapes (task 2.2) -------------------------------


def test_build_command_depclean_pretend_is_the_verified_planner_shape() -> None:
    """The planner argv carries no ``--verbose`` — the 39-line classic shape."""
    command = build_command(_depclean_request(pretend=True))
    assert command == ["emerge", "--color=n", "--keep-going=n", "--pretend", "--depclean"]
    assert "--verbose" not in command


def test_build_command_depclean_pretend_maps_with_bdeps() -> None:
    command = build_command(_depclean_request(pretend=True, with_bdeps=True))
    assert command[-1] == "--with-bdeps=y"
    assert "--depclean" in command


def test_build_command_depclean_real_unmerges_the_checked_targets() -> None:
    command = build_command(
        _depclean_request(targets=("app-editors/nano-9.3", "app-doc/guide-1.0"))
    )
    assert command == [
        "emerge",
        "--color=n",
        "--keep-going=n",
        "--unmerge",
        "app-editors/nano-9.3",
        "app-doc/guide-1.0",
    ]


def test_build_command_depclean_shapes_keep_the_invariants() -> None:
    for request in (
        _depclean_request(pretend=True),
        _depclean_request(pretend=True, with_bdeps=True),
        _depclean_request(targets=("app-editors/nano-9.3",)),
    ):
        command = build_command(request)
        assert not any(token.startswith("--jobs") or token == "-j" for token in command)
        assert "--ignore-default-opts" not in command
        assert "--keep-going=n" in command  # the fail-fast invariant, always
        assert "--color=n" in command


# --- the run body (tasks 2.3–2.5) -----------------------------------------------------


def test_a_pretend_depclean_run_parses_and_enriches_the_plan(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _feed(monkeypatch, 0, D1_PLANNER.splitlines())
    install_state.try_begin(RunKind.DEPCLEAN, (), True)
    install_runner._run(_depclean_request(pretend=True))
    run = install_state.status()
    assert run is not None
    assert run.outcome is RunOutcome.COMPLETED
    plan = run.depclean_plan
    assert plan is not None
    assert plan.cpvs == ("app-editors/nano-9.3",)
    assert plan.summary is not None and plan.summary["to_remove"] == 1
    assert len(plan.notes) == 2
    # The enrichment seam's entries ride the plan — the journal and the
    # status report both read them from here.
    assert [entry["cpv"] for entry in plan.targets] == ["app-editors/nano-9.3"]
    assert plan.targets[0]["slot"] == "0"
    assert plan.warnings == ()
    # A depclean run changes no tree: no news, no config-updates snapshot.
    assert run.news is None
    assert run.config_updates is None


def test_an_empty_planner_run_completes_with_the_empty_plan(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _feed(monkeypatch, 0, D2_EMPTY.splitlines())
    install_state.try_begin(RunKind.DEPCLEAN, (), True)
    install_runner._run(_depclean_request(pretend=True))
    run = install_state.status()
    assert run is not None and run.outcome is RunOutcome.COMPLETED
    plan = run.depclean_plan
    assert plan is not None
    assert plan.empty is True
    assert plan.cpvs == ()
    assert plan.targets == ()
    assert plan.summary is not None and plan.summary["to_remove"] == 0


def test_a_real_depclean_run_carries_the_unmerged_list_and_no_news(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _feed(monkeypatch, 0, U1_UNMERGE_MARKERS.splitlines())
    install_state.try_begin(RunKind.DEPCLEAN, ("app-editors/nano-9.3",), False)
    install_runner._run(_depclean_request(targets=("app-editors/nano-9.3",)))
    run = install_state.status()
    assert run is not None
    assert run.outcome is RunOutcome.COMPLETED
    assert run.merged == ("app-editors/nano-9.3",)
    assert run.state is RunState.UNMERGING
    assert run.depclean_plan is None
    assert run.news is None
    assert run.config_updates is None


def test_the_set_abort_classifies_unknown_with_the_raw_lines(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _feed(monkeypatch, 1, D4_SET_ABORT.splitlines())
    install_state.try_begin(RunKind.DEPCLEAN, (), True)
    install_runner._run(_depclean_request(pretend=True))
    run = install_state.status()
    assert run is not None
    assert run.outcome is RunOutcome.FAILED
    assert run.problem_class is ProblemClass.UNKNOWN
    assert run.reason is not None
    assert "Aborting due to set configuration errors" in run.reason


def test_a_failed_depclean_run_on_the_lock_classifies_lock(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _feed(monkeypatch, 1, LOCK_LINES)
    install_state.try_begin(RunKind.DEPCLEAN, ("app-editors/nano-9.3",), False)
    install_runner._run(_depclean_request(targets=("app-editors/nano-9.3",)))
    run = install_state.status()
    assert run is not None
    assert run.outcome is RunOutcome.FAILED
    assert run.problem_class is ProblemClass.LOCK


# --- journal finalization: the check record is the decision (task 2.4) ---------------


@pytest.mark.usefixtures("journal_session")
def test_the_check_record_finalizes_cancelled_when_the_operator_kills(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = session_journal.current_session()
    assert session is not None
    record_id = session_journal.record_call(
        session,
        "depclean_check",
        {"with_bdeps": False},
        {"status": "started"},
        finished=False,
    )
    _feed(monkeypatch, 0, D1_PLANNER.splitlines())
    install_state.try_begin(RunKind.DEPCLEAN, (), True)
    install_state.attach_journal(session, record_id)
    install_state.record_cancelled()
    monkeypatch.setattr(install_runner, "_kill_sequence", lambda pid: None)
    install_runner._run(_depclean_request(pretend=True))
    entry = read_journal_entries()[record_id]
    assert entry["finished"] is True
    # The first terminal transition wins: the run records as cancelled even
    # though the fake process "exited" 0, and the check record follows.
    assert entry["result"]["status"] == "cancelled"
    assert entry["result"]["kind"] == "depclean"


@pytest.mark.usefixtures("journal_session")
def test_the_check_record_finalizes_in_a_closed_session_without_reactivating(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = session_journal.current_session()
    assert session is not None
    record_id = session_journal.record_call(
        session,
        "depclean_check",
        {"with_bdeps": False},
        {"status": "started"},
        finished=False,
    )
    _feed(monkeypatch, 0, D1_PLANNER.splitlines())
    install_state.try_begin(RunKind.DEPCLEAN, (), True)
    install_state.attach_journal(session, record_id)
    session_journal.close_session(session)
    install_runner._run(_depclean_request(pretend=True))
    # The closed session's journal is read directly: the finalization lands
    # in it and never reactivates the session (session-history).
    raw = (session_journal.journal_root() / session / session_journal.CALLS_FILE).read_text(
        encoding="utf-8"
    )
    entry = json.loads(raw)[record_id]
    assert entry["finished"] is True
    assert entry["result"]["status"] == "ok"
    assert session_journal.current_session() != session


@pytest.mark.usefixtures("journal_session")
def test_the_check_record_finalizes_with_the_decision_snapshot(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = session_journal.current_session()
    assert session is not None
    record_id = session_journal.record_call(
        session,
        "depclean_check",
        {"with_bdeps": False},
        {"status": "started"},
        finished=False,
    )
    _feed(monkeypatch, 0, D1_PLANNER.splitlines())
    install_state.try_begin(RunKind.DEPCLEAN, (), True)
    install_state.attach_journal(session, record_id)
    install_runner._run(_depclean_request(pretend=True))
    entry = read_journal_entries()[record_id]
    assert entry["finished"] is True
    result = entry["result"]
    # The gate reads status "ok" and the targets' cpv + file lists.
    assert result["status"] == "ok"
    assert [target["cpv"] for target in result["targets"]] == ["app-editors/nano-9.3"]
    assert result["targets"][0]["files"] == [
        {"path": "/etc/app-editors/nano-9.3.conf", "type": "file", "size": 10}
    ]
    assert result["summary"]["to_remove"] == 1
    assert result["notes"]


@pytest.mark.usefixtures("journal_session")
def test_the_check_record_finalizes_with_its_failure_on_an_abort(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = session_journal.current_session()
    assert session is not None
    record_id = session_journal.record_call(
        session,
        "depclean_check",
        {"with_bdeps": False},
        {"status": "started"},
        finished=False,
    )
    _feed(monkeypatch, 1, D4_SET_ABORT.splitlines())
    install_state.try_begin(RunKind.DEPCLEAN, (), True)
    install_state.attach_journal(session, record_id)
    install_runner._run(_depclean_request(pretend=True))
    entry = read_journal_entries()[record_id]
    assert entry["finished"] is True
    result = entry["result"]
    # The gate reads finished-and-successful records only: this one covers
    # nothing, and the raw abort text rides the reason.
    assert result["status"] == "failed"
    assert result["problem_class"] == "unknown"
    assert "Aborting due to set configuration errors" in result["reason"]
