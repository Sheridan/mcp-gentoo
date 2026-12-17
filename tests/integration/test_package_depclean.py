"""Integration tests for the depclean capability (add-package-depclean task 6.1).

Two layers, following this suite's precedents — the offline compatibility
test for the capture-driven parsing, and the removal suite's live-server
discipline for the contract:

1. The captured depclean output (the raw ``d``-series fixtures — the
   byte-exact provenance the unit suite's inline fragments derive from,
   Portage 3.0.83 stand captures of 2026-12-17, traps 69–74) goes through
   the parser, and the report shape is asserted against it.
2. The guards and the two-phase contract run against a real server on the
   real host: the session gate, the latest-record gate, and the planner
   run, polled to a terminal state before anything else happens. The
   planner's outcome depends on the host — a fresh stand can abort the
   resolve (trap 71's classes) or find nothing to clean — so the
   assertions are shape-based and the test follows whichever branch the
   host took, never assuming content.

The executor branch is real when the host has candidates: ``depclean``
unmerges exactly the checked set on the VM's overlay — the disposable
disk — and the status carries the unmerged list and the leftover diff
from the check's journal snapshot. When the checked set is empty the
answer is ``noop``. Every run is polled to a terminal state before
returning, or teardown would orphan its emerge process.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from conftest import LiveServer, call_payload

from mcp_gentoo.depclean_plan import DepcleanCapture, DepcleanPlan

_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "emerge-output"
"""The raw captures the parser's grammar was verified against."""

POLL_S = 2.0
"""The poll cadence, the removal suite's number."""

PLANNER_TIMEOUT_S = 600.0
"""The cap on the planner: a full depgraph resolve plus the enrichment."""

EXECUTOR_TIMEOUT_S = 300.0
"""The cap on the executor: resolution plus the built-in 5-second countdown."""

SUMMARY_KEYS = {"installed", "world", "system", "required", "to_remove"}


def _parse_fixture(name: str) -> DepcleanPlan:
    """Feed one raw capture through the parser, line by line."""
    capture = DepcleanCapture()
    for line in (_FIXTURES / name).read_text(encoding="utf-8").splitlines():
        capture.feed(line)
    return capture.plan()


# --- layer 1: the raw captures through the parser --------------------------------------


def test_the_raw_planner_capture_parses_to_targets_and_summary() -> None:
    plan = _parse_fixture("d1-depclean-pretend.log")
    assert plan.cpvs == ("app-editors/nano-9.3",)
    assert plan.empty is False
    assert plan.summary == {
        "installed": 752,
        "world": 28,
        "system": 50,
        "required": 751,
        "to_remove": 1,
    }
    assert plan.notes == (
        "!!! 'app-editors/nano' (virtual/editor) is part of your system profile.",
        "!!! Unmerging it may be damaging to your system.",
    )


def test_the_raw_empty_capture_marks_the_empty_case() -> None:
    plan = _parse_fixture("d2-depclean-empty.log")
    assert plan.empty is True
    assert plan.cpvs == ()
    assert plan.summary is not None
    assert plan.summary["to_remove"] == 0


def test_the_raw_unresolved_deps_capture_parses_without_targets() -> None:
    plan = _parse_fixture("d3-depclean-unresolved-deps.log")
    assert plan.cpvs == ()
    assert plan.summary is None
    assert any("Dependencies could not be completely resolved" in line for line in plan.raw_lines)


def test_the_raw_set_abort_capture_surfaces_as_notes() -> None:
    plan = _parse_fixture("d4-depclean-set-abort.log")
    assert plan.cpvs == ()
    assert any("Aborting due to set configuration errors" in note for note in plan.notes)


def test_the_raw_batch_capture_parses_every_candidate() -> None:
    plan = _parse_fixture("d10-unmerge-batch-25.log")
    assert len(plan.cpvs) == 25
    assert plan.cpvs[0] == "app-arch/xz-utils-5.8.4"
    assert all(not cpv.startswith("=") for cpv in plan.cpvs)


def test_the_raw_verbose_capture_still_parses_the_removal_list() -> None:
    # The verbosity only adds the keep-reason dump (trap 70); the removal
    # list and the summary parse the same as at the default verbosity.
    plan = _parse_fixture("d11-depclean-pretend-verbose.log")
    assert plan.cpvs == ("app-editors/nano-9.3",)
    assert plan.summary is not None
    assert plan.summary["to_remove"] == 1


# --- layer 2: the guards and the two-phase contract on the real host -------------------


def _poll_depclean_terminal(server: LiveServer, deadline_s: float, what: str) -> dict[str, Any]:
    deadline = time.monotonic() + deadline_s
    status = call_payload(server, "depclean_status", {})
    while status["status"] == "running":
        assert time.monotonic() < deadline, f"the depclean {what} did not reach a terminal state"
        time.sleep(POLL_S)
        status = call_payload(server, "depclean_status", {})
    return status


def test_the_gates_are_structural(start_server: Any) -> None:
    """The session gate and the latest-record gate refuse before any host
    state is touched — the same structural approval the removal capability
    enforces, on this capability's own records."""
    anonymous = start_server(session=False)
    assert call_payload(anonymous, "depclean_check", {})["status"] == "no_active_session"
    assert call_payload(anonymous, "depclean", {})["status"] == "no_active_session"
    assert call_payload(anonymous, "depclean_status", {})["status"] == "idle"

    server = start_server()
    payload = call_payload(server, "depclean", {})
    assert payload["status"] == "check_required"
    assert "depclean_check" in payload["reason"]
    # The status is strictly read-only and idles before any depclean run.
    assert call_payload(server, "depclean_status", {})["status"] == "idle"


def test_the_planner_and_the_executor_follow_the_host(start_server: Any) -> None:
    """The full two-phase contract against the real host, branch-tolerant:
    the planner completes with the host's own removal list (possibly
    empty), aborts (trap 71's classes — the gate then covers nothing), and
    the executor unmerges exactly the checked set or answers ``noop``."""
    server = start_server()
    started = call_payload(server, "depclean_check", {})
    assert started["status"] == "started"
    assert started["kind"] == "depclean"
    assert started["pretend"] is True

    status = _poll_depclean_terminal(server, PLANNER_TIMEOUT_S, "check")
    assert status["pretend"] is True

    if status["status"] == "failed":
        # The host aborted the resolve — the raw lines carry why, and the
        # gate covers nothing: the latest record is not a success.
        assert status["problem_class"] in ("lock", "unknown")
        assert status["reason"]
        refusal = call_payload(server, "depclean", {})
        assert refusal["status"] == "check_required"
        return

    assert status["status"] == "completed", status
    summary = status["summary"]
    assert isinstance(summary, dict) and SUMMARY_KEYS <= set(summary)

    # The full removal list — one page, whatever the host's answer is.
    full = call_payload(server, "depclean_status", {"offset": 0, "limit": 4096})
    assert full["status"] == "completed"
    entries = full["removals"]["entries"]
    cpvs = [entry["cpv"] for entry in entries]
    assert len(cpvs) == full["removals"]["total"]
    for entry in entries:
        # The full file lists never enter the response — the summaries do.
        assert "files" not in entry
        assert isinstance(entry["slot"], str)

    if not cpvs:
        assert "already clean" in full["reason"]
        noop = call_payload(server, "depclean", {})
        assert noop["status"] == "noop"
        assert "already clean" in noop["reason"]
        return

    run = call_payload(server, "depclean", {})
    assert run["status"] in ("started", "not_installed"), run
    if run["status"] == "not_installed":
        # A candidate vanished between the check and the start — the
        # revalidation caught it; the recovery is a fresh check.
        assert run["package"] in cpvs
        return

    assert run["targets"] == cpvs
    final = _poll_depclean_terminal(server, EXECUTOR_TIMEOUT_S, "run")
    assert final["pretend"] is False
    if final["status"] == "completed":
        assert set(final["unmerged"]) == set(cpvs)
        leftovers = final["leftovers"]
        # The check's journal snapshot is there to diff against.
        assert leftovers["snapshot_available"] is True
        assert leftovers["total"] >= 0
        assert final["reason"]
    else:
        assert final["status"] == "failed"
        assert final["problem_class"] in ("lock", "unknown")
        assert final["reason"]
