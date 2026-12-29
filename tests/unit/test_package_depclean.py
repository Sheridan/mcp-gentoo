"""Unit tests for the depclean tools (:mod:`mcp_gentoo.package_depclean`).

The handlers are driven against fakes of every facade they touch — no
Gentoo, no Portage, no emerge (the unit/integration split; the real
matcher and the runner's parse live in ``tests/integration``). The check
records are planted the way the runner writes them — start the check,
finalize the deferred record with the decision snapshot — so the gate,
the revalidation, and the leftover diff run against real journal entries
inside the ``journal_session`` fixture.
"""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path
from typing import Any

import pytest
from conftest import read_journal_entries

from mcp_gentoo import (
    install_runner,
    install_state,
    interrupted_runs,
    package_depclean,
    portage_read,
    session_journal,
    sync_state,
)
from mcp_gentoo.depclean_plan import DepcleanPlan
from mcp_gentoo.install_runner import RunRequest
from mcp_gentoo.install_state import ProblemClass, RunKind, RunOutcome

CPV = "app-editors/nano-9.3"
CPV2 = "app-doc/guide-1.0"

SUMMARY = {"installed": 752, "world": 28, "system": 50, "required": 751, "to_remove": 1}

_ISO_WITH_OFFSET = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$")


def _assert_observed_at(result: dict[str, Any]) -> None:
    """Every status response carries the server's clock at the response
    moment — ISO-8601 with its UTC offset, the query-conventions
    convention — so a history window can anchor on it without conversion."""
    observed = result.get("observed_at")
    assert isinstance(observed, str), f"observed_at missing or not a string: {observed!r}"
    assert _ISO_WITH_OFFSET.match(observed), f"observed_at not ISO-8601 with offset: {observed!r}"


@pytest.fixture
def isolated_journal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the journal at a temporary data directory; no session open —
    the no-session gate's environment (the mutation-gate pattern)."""
    data = tmp_path / "journal-data"
    monkeypatch.setenv(session_journal.DATA_DIR_ENV_VAR, str(data))
    session_journal.configure(str(data))


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The facades the depclean handlers touch: the revalidation matcher and
    the sync guard. Each test overrides the knob it exercises."""
    knobs: dict[str, Any] = {"matches": {}, "guard": None}

    def fake_matches(atom: str) -> tuple[str, ...]:
        # The ``=cpv`` forms the revalidation passes normalize to the bare
        # cpv the knobs key on — the real matcher treats both as the same.
        return tuple(knobs["matches"].get(atom, knobs["matches"].get(atom.lstrip("="), [])))

    monkeypatch.setattr(portage_read, "installed_matches", fake_matches)
    monkeypatch.setattr(sync_state, "guard_response", lambda: knobs["guard"])
    return knobs


@pytest.fixture
def slot_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Redirect the run-slot PID file to tmp and reset the tracker and the
    leftover cache — the depclean start and the status window ride the
    shared slot, and the cache is daemon-local state the tests must not
    inherit."""
    monkeypatch.setenv(install_state.PID_FILE_ENV_VAR, str(tmp_path / "install.pid"))
    install_state.reset()
    package_depclean._LEFTOVER_CACHE.clear()
    yield  # type: ignore[misc]
    install_state.reset()
    package_depclean._LEFTOVER_CACHE.clear()


@pytest.fixture(autouse=True)
def started_runs(monkeypatch: pytest.MonkeyPatch) -> list[RunRequest]:
    """Capture what the handlers hand the runner; nothing spawns. Autouse so
    no test can ever reach the real ``emerge`` — on the dev host that is a
    side effect, and the planted check records would race live processes."""
    runs: list[RunRequest] = []
    monkeypatch.setattr(install_runner, "start_run", lambda request: runs.append(request))
    return runs


def _enriched(cpv: str, paths: tuple[str, ...] = ("/etc/x.conf",)) -> dict[str, Any]:
    """One enriched check target — the shape the runner's finalization writes."""
    return {
        "cpv": cpv,
        "slot": "0",
        "file_count": len(paths),
        "file_size": 10 * len(paths),
        "files": [{"path": path, "type": "file", "size": 10} for path in paths],
    }


def _planted_check(
    targets: list[dict[str, Any]],
    *,
    status: str = "ok",
    finish: bool = True,
    summary: dict[str, int] | None = None,
    with_bdeps: bool = False,
) -> str:
    """Start a depclean check and finalize its record the way the runner
    does; return the record id. The tracker is reset afterwards so the
    planted record, not a half-finished run, is what the next call sees."""
    session = session_journal.current_session()
    assert session is not None
    payload = package_depclean.handle_depclean_check(with_bdeps=with_bdeps)
    assert payload["status"] == "started", payload
    # The most recent check record — a test may plant several.
    check_records = [
        rid
        for rid, entry in read_journal_entries().items()
        if entry["tool"] == package_depclean.CHECK_TOOL
    ]
    record_id = check_records[-1]
    if finish:
        result = {
            "status": status,
            "kind": "depclean",
            "targets": targets,
            "summary": summary if summary is not None else SUMMARY,
            "notes": [],
            "raw_lines": [],
            "warnings": [],
            "elapsed": 1.0,
        }
        if status != "ok":
            result["problem_class"] = "unknown"
            result["reason"] = "!!! Aborting due to set configuration errors"
        assert session_journal.finalize_record(session, record_id, result) is True
    install_state.reset()
    return record_id


# --- the planner: guards, start, and the deferred record (task 3.1) --------------------


def test_check_requires_a_session(isolated_journal: None, host: dict[str, Any]) -> None:
    payload = package_depclean.handle_depclean_check()
    assert payload["status"] == "no_active_session"


def test_check_refuses_during_a_sync(journal_session: str, host: dict[str, Any]) -> None:
    """The gate order is session → sync, so the sync refusal is only
    reachable inside a session."""
    host["guard"] = {"status": "sync_in_progress", "reason": "a sync is running"}
    payload = package_depclean.handle_depclean_check()
    assert payload == {"status": "sync_in_progress", "reason": "a sync is running"}


def test_check_starts_the_planner_and_journals_a_deferred_record(
    journal_session: str,
    host: dict[str, Any],
    slot_env: None,
    started_runs: list[RunRequest],
) -> None:
    payload = package_depclean.handle_depclean_check()
    assert payload["status"] == "started"
    assert payload["kind"] == "depclean"
    assert payload["pretend"] is True
    assert payload["with_bdeps"] is False
    (request,) = started_runs
    assert request.kind is RunKind.DEPCLEAN
    assert request.targets == ()
    assert request.pretend is True
    assert request.with_bdeps is False
    entries = [
        entry
        for entry in read_journal_entries().values()
        if entry["tool"] == package_depclean.CHECK_TOOL
    ]
    (deferred,) = entries
    assert deferred["finished"] is False
    assert deferred["result"]["status"] == "started"
    assert deferred["parameters"] == {"with_bdeps": False}


def test_check_with_bdeps_maps_to_the_request(
    journal_session: str,
    host: dict[str, Any],
    slot_env: None,
    started_runs: list[RunRequest],
) -> None:
    payload = package_depclean.handle_depclean_check(with_bdeps=True)
    assert payload["status"] == "started"
    assert payload["with_bdeps"] is True
    (request,) = started_runs
    assert request.with_bdeps is True


def test_check_refuses_behind_a_busy_slot(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    assert install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False) is None
    payload = package_depclean.handle_depclean_check()
    assert payload["status"] == install_state.INSTALL_IN_PROGRESS
    assert payload["kind"] == "install"


# --- the executor: the gate, the revalidation, the noop (task 3.2) ---------------------


def test_depclean_requires_a_session(isolated_journal: None, host: dict[str, Any]) -> None:
    assert package_depclean.handle_depclean()["status"] == "no_active_session"


def test_depclean_refuses_during_a_sync(journal_session: str, host: dict[str, Any]) -> None:
    host["guard"] = {"status": "sync_in_progress", "reason": "a sync is running"}
    assert package_depclean.handle_depclean()["status"] == "sync_in_progress"


def test_depclean_requires_a_check(journal_session: str, host: dict[str, Any]) -> None:
    payload = package_depclean.handle_depclean()
    assert payload["status"] == "check_required"
    assert "depclean_check" in payload["reason"]


def test_depclean_refuses_while_the_check_runs(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    _planted_check([_enriched(CPV)], finish=False)
    payload = package_depclean.handle_depclean()
    assert payload["status"] == "check_required"
    assert "still running" in payload["reason"]


def test_a_failed_latest_check_does_not_cover(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    """An older successful record does not cover: the operator approves the
    set they saw last."""
    _planted_check([_enriched(CPV)])
    _planted_check([], status="failed")
    payload = package_depclean.handle_depclean()
    assert payload["status"] == "check_required"
    assert "failed" in payload["reason"]
    assert "does not cover" in payload["reason"]


def test_an_empty_checked_set_is_a_noop(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    _planted_check([], summary={**SUMMARY, "to_remove": 0})
    payload = package_depclean.handle_depclean()
    assert payload["status"] == "noop"
    assert "already clean" in payload["reason"]
    assert payload["summary"]["to_remove"] == 0


def test_depclean_revalidates_its_targets(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    _planted_check([_enriched(CPV)])
    # CPV is not in the matches knobs: it vanished after the check.
    payload = package_depclean.handle_depclean()
    assert payload["status"] == "not_installed"
    assert payload["package"] == CPV


def test_depclean_starts_the_unmerge_of_the_checked_set(
    journal_session: str,
    host: dict[str, Any],
    slot_env: None,
    started_runs: list[RunRequest],
) -> None:
    host["matches"][CPV] = [CPV]
    host["matches"][CPV2] = [CPV2]
    _planted_check([_enriched(CPV), _enriched(CPV2)])
    payload = package_depclean.handle_depclean()
    assert payload["status"] == "started"
    assert payload["kind"] == "depclean"
    assert payload["targets"] == [CPV, CPV2]
    # The planner start is the first request; the executor is the last.
    planner, executor = started_runs[0], started_runs[-1]
    assert planner.kind is RunKind.DEPCLEAN and planner.pretend is True
    request = executor
    assert request.kind is RunKind.DEPCLEAN
    assert request.targets == (CPV, CPV2)
    assert request.pretend is False
    entries = [
        entry
        for entry in read_journal_entries().values()
        if entry["tool"] == package_depclean.DEPCLEAN_TOOL
    ]
    (deferred,) = entries
    assert deferred["finished"] is False
    assert deferred["result"]["status"] == "started"


def test_depclean_refuses_behind_a_busy_slot(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    host["matches"][CPV] = [CPV]
    _planted_check([_enriched(CPV)])
    assert install_state.try_begin(RunKind.UPDATE, ("@world",), False) is None
    payload = package_depclean.handle_depclean()
    assert payload["status"] == install_state.INSTALL_IN_PROGRESS
    assert payload["kind"] == "update"


# --- the status window (task 3.3) --------------------------------------------------------


def test_status_idle(journal_session: str, host: dict[str, Any], slot_env: None) -> None:
    payload = package_depclean.handle_depclean_status()
    assert payload["status"] == "idle"
    _assert_observed_at(payload)
    assert "history_hint" not in payload


def test_status_reports_another_kind_as_idle(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    assert install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False) is None
    payload = package_depclean.handle_depclean_status()
    assert payload["status"] == "idle"
    assert "install" in payload["reason"]
    _assert_observed_at(payload)
    assert "history_hint" not in payload


def test_status_running_planner(journal_session: str, host: dict[str, Any], slot_env: None) -> None:
    assert install_state.try_begin(RunKind.DEPCLEAN, (), True) is None
    payload = package_depclean.handle_depclean_status()
    assert payload["status"] == "running"
    assert payload["state"] == "resolving"
    assert payload["pretend"] is True
    assert "removal list" in payload["reason"]
    _assert_observed_at(payload)
    # The planner unmerges nothing — a hint pointing at the unmerge history
    # would promise what the run cannot deliver (design decision 4).
    assert "history_hint" not in payload


def test_status_running_executor_carries_the_history_hint(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    """The real (non-pretend) run's ``running`` payload points the poller at
    the interval's unmerge history — the hint speaks of the interval as a
    whole, never of one package."""
    assert install_state.try_begin(RunKind.DEPCLEAN, (CPV,), False) is None
    payload = package_depclean.handle_depclean_status()
    assert payload["status"] == "running"
    assert payload["pretend"] is False
    assert "package_uninstall_history" in payload["history_hint"]
    assert "unmerged since the last poll" in payload["history_hint"]
    _assert_observed_at(payload)


def _completed_planner_plan() -> DepcleanPlan:
    return DepcleanPlan(
        cpvs=(CPV,),
        summary=SUMMARY,
        notes=("!!! 'app-editors/nano' (virtual/editor) is part of your system profile.",),
        raw_lines=(" * Always study the list of packages to be cleaned",),
        targets=(_enriched(CPV, ("/usr/bin/nano", "/usr/share/nano/nanorc")),),
    )


def test_status_completed_planner_reports_the_removal_list(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    assert install_state.try_begin(RunKind.DEPCLEAN, (), True) is None
    install_state.record_outcome(RunOutcome.COMPLETED, depclean_plan=_completed_planner_plan())
    payload = package_depclean.handle_depclean_status()
    assert payload["status"] == "completed"
    assert payload["pretend"] is True
    removals = payload["removals"]
    assert removals["total"] == 1
    entry = removals["entries"][0]
    assert entry["cpv"] == CPV
    assert entry["slot"] == "0"
    assert entry["file_count"] == 2
    # The full file lists never enter the response.
    assert "files" not in entry
    assert payload["summary"] == SUMMARY
    assert payload["notes"]
    assert "resolver" in payload["reason"]
    _assert_observed_at(payload)
    assert "history_hint" not in payload


def test_status_completed_empty_planner_says_the_host_is_clean(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    assert install_state.try_begin(RunKind.DEPCLEAN, (), True) is None
    install_state.record_outcome(
        RunOutcome.COMPLETED, depclean_plan=DepcleanPlan(cpvs=(), empty=True, summary=SUMMARY)
    )
    payload = package_depclean.handle_depclean_status()
    assert payload["status"] == "completed"
    assert payload["removals"]["total"] == 0
    assert "already clean" in payload["reason"]


def test_status_paginates_the_removal_list(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    assert install_state.try_begin(RunKind.DEPCLEAN, (), True) is None
    plan = DepcleanPlan(
        cpvs=(CPV, CPV2),
        targets=(_enriched(CPV), _enriched(CPV2)),
    )
    install_state.record_outcome(RunOutcome.COMPLETED, depclean_plan=plan)
    payload = package_depclean.handle_depclean_status(offset=1, limit=1)
    assert payload["removals"]["total"] == 2
    assert [entry["cpv"] for entry in payload["removals"]["entries"]] == [CPV2]


def test_status_pagination_domain_is_enforced(host: dict[str, Any]) -> None:
    negative = package_depclean.handle_depclean_status(offset=-1)
    assert negative["status"] == "invalid_page"
    assert "offset must be at least 0, got -1" in negative["reason"]
    zero = package_depclean.handle_depclean_status(limit=0)
    assert zero["status"] == "invalid_page"
    assert "limit must be at least 1, got 0" in zero["reason"]


def test_status_completed_executor_reports_leftovers(
    journal_session: str,
    host: dict[str, Any],
    slot_env: None,
    started_runs: list[RunRequest],
    tmp_path: Path,
) -> None:
    survivor = tmp_path / "survivor.conf"
    survivor.write_text("data", encoding="utf-8")
    host["matches"][CPV] = [CPV]
    _planted_check(
        [
            _enriched(
                CPV,
                (str(survivor), "/etc/gone.conf"),
            )
        ]
    )
    assert package_depclean.handle_depclean()["status"] == "started"
    install_state.record_outcome(RunOutcome.COMPLETED, merged=(CPV,))
    payload = package_depclean.handle_depclean_status()
    assert payload["status"] == "completed"
    assert payload["pretend"] is False
    assert payload["unmerged"] == [CPV]
    leftovers = payload["leftovers"]
    assert leftovers["snapshot_available"] is True
    assert leftovers["total"] == 1
    assert leftovers["files"][0]["path"] == str(survivor)
    assert leftovers["by_package"] == [{"cpv": CPV, "count": 1, "size": survivor.stat().st_size}]
    assert "delete_path" in payload["reason"]
    _assert_observed_at(payload)
    assert "history_hint" not in payload


def test_status_completed_executor_without_a_snapshot(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    assert install_state.try_begin(RunKind.DEPCLEAN, (CPV,), False) is None
    install_state.record_outcome(RunOutcome.COMPLETED, merged=(CPV,))
    payload = package_depclean.handle_depclean_status()
    assert payload["status"] == "completed"
    assert payload["leftovers"]["snapshot_available"] is False
    assert "snapshot is unavailable" in payload["reason"]


def test_status_failed_planner_and_executor_next_steps(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    assert install_state.try_begin(RunKind.DEPCLEAN, (), True) is None
    install_state.record_outcome(
        RunOutcome.FAILED, problem_class=ProblemClass.UNKNOWN, reason="!!! Aborting"
    )
    payload = package_depclean.handle_depclean_status()
    assert payload["status"] == "failed"
    assert payload["problem_class"] == "unknown"
    assert "depclean_check again" in payload["next_step"]
    _assert_observed_at(payload)
    assert "history_hint" not in payload

    install_state.reset()
    assert install_state.try_begin(RunKind.DEPCLEAN, (CPV,), False) is None
    install_state.record_outcome(RunOutcome.FAILED, problem_class=ProblemClass.LOCK, reason="lock")
    payload = package_depclean.handle_depclean_status()
    assert payload["problem_class"] == "lock"
    assert "depclean_check first" in payload["next_step"]
    _assert_observed_at(payload)
    assert "history_hint" not in payload


def test_status_cancelled(journal_session: str, host: dict[str, Any], slot_env: None) -> None:
    assert install_state.try_begin(RunKind.DEPCLEAN, (), True) is None
    install_state.record_cancelled()
    payload = package_depclean.handle_depclean_status()
    assert payload["status"] == "cancelled"
    assert "cancel_install" in payload["reason"]
    _assert_observed_at(payload)
    assert "history_hint" not in payload


def test_status_detects_an_orphan(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    Path(install_state.pid_file_path()).write_text(f"{os.getpid()}\n", encoding="utf-8")
    install_state.reset()
    payload = package_depclean.handle_depclean_status()
    assert payload["status"] == "orphaned"
    assert payload["pid"] == os.getpid()
    _assert_observed_at(payload)
    assert "history_hint" not in payload


# --- interrupted runs (interrupt-runs-on-shutdown, task 2.2) -------------------------------


def test_depclean_status_reports_interrupted_after_the_restart(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    """The idle path consults the pointer and reports the interrupted run."""
    interrupted_runs.save(
        {
            interrupted_runs.SLOT_KEY: interrupted_runs.PointerEntry(
                kind="depclean",
                targets=(CPV,),
                session=None,
                record_id=None,
                interrupted_at=1767000300.0,
            )
        }
    )
    payload = package_depclean.handle_depclean_status()
    assert payload["status"] == "interrupted"
    assert payload["kind"] == "depclean"
    assert payload["targets"] == [CPV]
    assert payload["reason"] == interrupted_runs.INTERRUPTED_REASON
    assert payload["recovery"] == interrupted_runs.PACKAGE_RECOVERY
    _assert_observed_at(payload)


def test_depclean_status_interrupted_is_superseded_by_a_new_run(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    interrupted_runs.save(
        {
            interrupted_runs.SLOT_KEY: interrupted_runs.PointerEntry(
                kind="depclean",
                targets=(CPV,),
                session=None,
                record_id=None,
                interrupted_at=1767000300.0,
            )
        }
    )
    assert install_state.try_begin(RunKind.DEPCLEAN, (), True) is None
    payload = package_depclean.handle_depclean_status()
    assert payload["status"] == "running"
    assert interrupted_runs.read_slot() is None


def test_depclean_status_falls_back_to_idle_without_a_pointer(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    payload = package_depclean.handle_depclean_status()
    assert payload["status"] == "idle"


def test_depclean_status_reports_an_in_memory_interruption(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    assert install_state.try_begin(RunKind.DEPCLEAN, (CPV,), False) is None
    install_state.record_interrupted()
    payload = package_depclean.handle_depclean_status()
    assert payload["status"] == "interrupted"
    assert payload["reason"] == interrupted_runs.INTERRUPTED_REASON
    assert payload["recovery"] == interrupted_runs.PACKAGE_RECOVERY


# --- registration and the operator contract (tasks 3.2, 3.4) ----------------------------


def test_registration_exposes_the_three_tools_with_annotations() -> None:
    from conftest import unit_server_config

    from mcp_gentoo.server import build_server

    server = build_server(unit_server_config(host="::1"))
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    assert set(package_depclean.TOOL_NAMES) <= set(tools)
    assert tools[package_depclean.CHECK_TOOL].annotations.read_only_hint is True
    assert tools[package_depclean.DEPCLEAN_TOOL].annotations.destructive_hint is True
    assert tools[package_depclean.STATUS_TOOL].annotations.read_only_hint is True


def test_the_depclean_description_carries_the_operator_contract() -> None:
    doc = package_depclean.handle_depclean.__doc__ or ""
    assert "no package arguments" in doc
    assert "--noreplace" in doc
    assert "check again" in doc
    check_doc = package_depclean.handle_depclean_check.__doc__ or ""
    assert "never changed" in check_doc
    assert "recording duty" in check_doc
