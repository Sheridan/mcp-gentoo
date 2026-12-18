"""Integration tests for the installation capability (add-package-installation task 6.5).

The lifecycle runs against the real host inside the QEMU VM: a real install
of a curated test package polled through the states the spec defines, a
masked package failing resolution as class ``mask``, a cancelled pretend
run, the guard refusals, and the journal's deferred record finalized by the
runner. The curated list (``tests/packages_for_tests``) is the sanctioned
source of packages — nothing outside it is installed or masked, and the
mask scenario restores the host in a ``finally``.

Every test polls its run to a terminal state before returning: a run left
in flight at server teardown would orphan its emerge process and the PID
file, and the next test's server would (correctly) refuse the slot.

**Network-dependent by design**, like the real-sync test: a genuine merge
can fail transiently on a mirror or a binhost blip, so ``make qemu_test``
can occasionally go red with no code cause. A failure here is worth
re-running before suspecting the code.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from conftest import LiveServer, call_payload

from mcp_gentoo import install_state

# The curated test packages this file operates on (tests/packages_for_tests):
INSTALL_ATOM = "app-text/html2text"  # the lifecycle install
MASK_ATOM = "net-misc/ipcalc-ng"  # the masked-failure scenario
# app-editors/mg stays untouched — the mask scenario restores its atom.

INSTALL_TIMEOUT_S = 900.0
"""The cap on the real install: a source build of a small package, generously."""

FAILURE_TIMEOUT_S = 180.0
"""The cap on a resolution failure — masking refuses before any build."""

PLAN_TIMEOUT_S = 300.0
"""The cap on a pretend run: resolution of a small set."""

SPAWN_TIMEOUT_S = 60.0
"""The cap on waiting for the run's emerge process to spawn."""

CANCEL_FINALIZE_TIMEOUT_S = 60.0
"""The cap on waiting for the runner to finalize a cancelled run's record:
the kill sequence (SIGTERM, grace, SIGKILL) runs before the runner observes
the outcome."""

POLL_S = 5.0


def test_operated_atoms_are_curated(package_list: tuple[str, ...]) -> None:
    """The atoms this file installs or masks are curated entries — the list
    is the sanctioned source, and curation drift fails loudly here instead
    of silently operating on an unvetted package (docs/test-packages.md)."""
    assert INSTALL_ATOM in package_list, package_list
    assert MASK_ATOM in package_list, package_list


def _poll_terminal(server: LiveServer, deadline_s: float) -> dict[str, Any]:
    """Poll ``install_status`` until the run reaches a terminal state."""
    deadline = time.monotonic() + deadline_s
    status = call_payload(server, "install_status", {})
    while status["status"] == "running":
        assert time.monotonic() < deadline, "the run did not reach a terminal state within the cap"
        time.sleep(POLL_S)
        status = call_payload(server, "install_status", {})
    return status


def _installed(server: LiveServer, atom: str) -> bool:
    """Whether the package is installed, through the read-only ebuild map."""
    result = call_payload(server, "package_ebuild", {"atom": atom})
    assert result["status"] == "ok", result
    return any(entry["installed"] for entry in result["versions"])


def test_pretend_install_reports_a_plan_and_changes_nothing(
    start_server: Any,
) -> None:
    """A pretend run resolves and plans without merging (spec: package-installation).

    The installed database is the oracle, read through the diagnostics
    map: identical before and after.
    """
    server = start_server()
    installed_before = _installed(server, INSTALL_ATOM)

    started = call_payload(server, "install_packages", {"targets": [INSTALL_ATOM], "pretend": True})
    assert started["status"] == "started", started
    assert started["pretend"] is True

    status = _poll_terminal(server, PLAN_TIMEOUT_S)
    assert status["status"] == "completed", status
    assert status["pretend"] is True
    assert status["kind"] == "install"
    if not installed_before:
        # A fresh plan lists the merge; an installed-and-up-to-date atom
        # under the --noreplace default legitimately plans nothing.
        assert any("html2text" in entry["cpv"] for entry in status["plan"]) or installed_before
    assert _installed(server, INSTALL_ATOM) is installed_before


def test_real_install_lifecycle_news_and_journal(start_server: Any) -> None:
    """The real lifecycle: started → running → completed, the news duty, and
    the journal's deferred record finalized by the runner (design decision 6)."""
    server = start_server()
    installed_before = _installed(server, INSTALL_ATOM)

    started = call_payload(server, "install_packages", {"targets": [INSTALL_ATOM]})
    assert started["status"] == "started", started
    assert started["kind"] == "install"
    assert INSTALL_ATOM in started["targets"]

    first = call_payload(server, "install_status", {})
    assert first["status"] in ("running", "completed"), first
    if first["status"] == "running":
        assert first["state"] in ("resolving", "building", "finishing")
        # The markers degrade honestly; the fields are always present.
        assert "current_package" in first and "phase" in first

    status = _poll_terminal(server, INSTALL_TIMEOUT_S)
    assert status["status"] == "completed", status
    if not installed_before:
        assert any("html2text" in cpv for cpv in status["merged"]), status
    assert "news" in status and "status" in status["news"]

    # The journal: the deferred start record, finalized by the runner with
    # the terminal result — the audit trail closes itself (ADR 0024).
    calls_file = server.journal_root / str(server.session_id) / "tools_called.json"
    entries: dict[str, Any] = json.loads(calls_file.read_text(encoding="utf-8"))
    records = [entry for entry in entries.values() if entry["tool"] == "install_packages"]
    assert records, "the start call is journaled"
    assert all(record["finished"] is True for record in records), records
    assert any(record["result"]["status"] == "completed" for record in records), records

    # The work-directory map answers for the installed package — the state
    # is honest either way (Portage may clean the directory on success).
    mapped = call_payload(server, "package_install_work_files", {"atom": INSTALL_ATOM})
    assert mapped["status"] == "ok", mapped
    assert mapped["build_state"] in ("stale", "missing", "failed", "fresh"), mapped


def test_masked_package_fails_resolution_as_mask(start_server: Any) -> None:
    """A masked package refuses at resolution: class ``mask``, no failed
    package, and the next step points at the reason — not a build directory
    (spec: the failed-status requirements)."""
    server = start_server()
    masked = call_payload(
        server, "mask_package", {"packages": [MASK_ATOM], "reason": "integration test"}
    )
    assert masked["status"] == "ok", masked
    try:
        started = call_payload(
            server, "install_packages", {"targets": [MASK_ATOM], "noreplace": False}
        )
        assert started["status"] == "started", started
        status = _poll_terminal(server, FAILURE_TIMEOUT_S)
        assert status["status"] == "failed", status
        assert status["problem_class"] == "mask", status
        assert status["failed_package"] is None, status
        assert status["reason"] and "mask" in status["reason"], status
        assert "resolution" in status["next_step"], status
        # The journal carries the failure too: the runner finalized it.
        calls_file = server.journal_root / str(server.session_id) / "tools_called.json"
        entries: dict[str, Any] = json.loads(calls_file.read_text(encoding="utf-8"))
        records = [entry for entry in entries.values() if entry["tool"] == "install_packages"]
        assert any(
            record["finished"] and record["result"]["status"] == "failed" for record in records
        ), records
    finally:
        unmasked = call_payload(server, "unmask_package", {"packages": [MASK_ATOM]})
        assert unmasked["status"] == "ok", unmasked


def test_cancel_stops_a_running_run(start_server: Any) -> None:
    """Cancellation on the operator's command: the state moves to
    ``cancelled`` synchronously and the slot frees (spec: cancel_install).

    The run is a pretend world update — the window is resolution-only and
    touches nothing; a real cancel would need the same authorization dance
    without the safety. The cancellation is journaled in the caller's
    session even though the pretend run carries no run record of its own
    (spec: the cancellation session gate).
    """
    server = start_server()
    started = call_payload(
        server,
        "install_packages",
        {
            "targets": ["@world"],
            "update": True,
            "pretend": True,
            "deep": True,
            "newuse": True,
            "with_bdeps": True,
        },
    )
    assert started["status"] == "started", started

    running = call_payload(server, "install_status", {})
    assert running["status"] == "running", running
    assert running["kind"] == "update"

    cancelled = call_payload(server, "cancel_install", {})
    assert cancelled["status"] == "cancelled", cancelled

    status = call_payload(server, "install_status", {})
    assert status["status"] == "cancelled", status

    # The cancellation carries the journal record: the pretend start
    # recorded nothing, so the cancellation is the trace the run leaves.
    calls_file = server.journal_root / str(server.session_id) / "tools_called.json"
    entries: dict[str, Any] = json.loads(calls_file.read_text(encoding="utf-8"))
    records = [entry for entry in entries.values() if entry["tool"] == "cancel_install"]
    assert len(records) == 1, records
    assert records[0]["finished"] is True
    assert records[0]["result"]["status"] == "cancelled"
    assert records[0]["result"]["pid"] == cancelled["pid"]
    assert not [entry for entry in entries.values() if entry["tool"] == "install_packages"]

    again = call_payload(server, "cancel_install", {})
    assert again["status"] == "no_active_run", again

    # ``no_active_run`` records nothing: the journal still carries exactly
    # the one cancellation entry (success-only recording, ADR 0021).
    entries_after: dict[str, Any] = json.loads(calls_file.read_text(encoding="utf-8"))
    assert [entry for entry in entries_after.values() if entry["tool"] == "cancel_install"] == (
        records
    )


def test_cancel_without_a_session_is_refused(start_server: Any) -> None:
    """The cancellation is a host mutation in its own right: with no
    session active it refuses ``no_active_session`` and the run is
    untouched (spec: the cancellation session gate)."""
    sessionless = start_server(session=False)
    started = call_payload(
        sessionless,
        "install_packages",
        {"targets": ["@world"], "update": True, "pretend": True},
    )
    assert started["status"] == "started", started
    running = call_payload(sessionless, "install_status", {})
    assert running["status"] == "running", running

    refused = call_payload(sessionless, "cancel_install", {})
    assert refused["status"] == "no_active_session", refused

    untouched = call_payload(sessionless, "install_status", {})
    assert untouched["status"] == "running", untouched

    # The file's convention: poll the run to its terminal state before
    # returning, so the teardown never orphans the run's emerge process.
    status = _poll_terminal(sessionless, PLAN_TIMEOUT_S)
    assert status["status"] == "completed", status


def _wait_for_spawn(timeout_s: float = SPAWN_TIMEOUT_S) -> None:
    """Block until the run's emerge process has spawned.

    The PID file the runner writes at spawn is the signal: cancelling
    inside the spawn window would race the test for a known pid, and the
    journal record must carry the terminated pid.
    """
    path = Path(install_state.pid_file_path())
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.1)
    raise AssertionError(f"the run did not spawn within {timeout_s}s")


def test_cancel_of_a_real_run_is_journaled(start_server: Any) -> None:
    """The cancellation of a real run: the journal carries the cancellation
    in the caller's session — the ``cancelled`` status and the terminated
    pid — while the run's own deferred record is still finalized with the
    cancelled outcome (design decision 4, spec: the cancellation session
    gate)."""
    server = start_server()
    started = call_payload(
        server, "install_packages", {"targets": [INSTALL_ATOM], "noreplace": False}
    )
    assert started["status"] == "started", started

    _wait_for_spawn()
    running = call_payload(server, "install_status", {})
    assert running["status"] == "running", running

    cancelled = call_payload(server, "cancel_install", {})
    assert cancelled["status"] == "cancelled", cancelled
    assert cancelled["pid"] is not None, cancelled

    # The run's own record finalizes with the cancelled outcome: the
    # runner finalizes when it observes the killed process — poll for it.
    calls_file = server.journal_root / str(server.session_id) / "tools_called.json"
    deadline = time.monotonic() + CANCEL_FINALIZE_TIMEOUT_S
    start_records: list[dict[str, Any]] = []
    entries: dict[str, Any] = {}
    while True:
        entries = json.loads(calls_file.read_text(encoding="utf-8"))
        start_records = [e for e in entries.values() if e["tool"] == "install_packages"]
        if start_records and all(record["finished"] for record in start_records):
            break
        assert time.monotonic() < deadline, "the run's record was not finalized"
        time.sleep(POLL_S)
    assert any(record["result"]["status"] == "cancelled" for record in start_records), start_records

    # The cancellation itself is journaled too, with the terminated pid.
    cancel_records = [entry for entry in entries.values() if entry["tool"] == "cancel_install"]
    assert len(cancel_records) == 1, cancel_records
    assert cancel_records[0]["finished"] is True
    assert cancel_records[0]["result"]["status"] == "cancelled"
    assert cancel_records[0]["result"]["pid"] == cancelled["pid"]


def test_guards_and_refusals(start_server: Any) -> None:
    """The refusal vocabulary end to end: the session gate, the target
    grammars, the set guard, and the single slot (spec: the guard
    requirements)."""
    sessionless = start_server(session=False)
    refused = call_payload(sessionless, "install_packages", {"targets": [INSTALL_ATOM]})
    assert refused["status"] == "no_active_session", refused
    # Validation precedes the gates: the grammar refusals need no session.
    bad_atom = call_payload(sessionless, "install_packages", {"targets": ["category/*"]})
    assert bad_atom["status"] == "invalid_atom", bad_atom
    bad_set = call_payload(
        sessionless, "install_packages", {"targets": ["@no_such_set_xyz"], "update": True}
    )
    assert bad_set["status"] == "invalid_set", bad_set
    # The set guard also precedes the gates: a sessionless set target
    # without update reports update_required, not no_active_session.
    set_guard = call_payload(sessionless, "install_packages", {"targets": ["@world"]})
    assert set_guard["status"] == "update_required", set_guard
    assert "update: true" in set_guard["reason"], set_guard

    server = start_server()
    first = call_payload(
        server,
        "install_packages",
        {"targets": ["@world"], "update": True, "deep": True, "pretend": True},
    )
    assert first["status"] == "started", first
    second = call_payload(server, "install_packages", {"targets": [INSTALL_ATOM], "pretend": True})
    assert second["status"] == "install_in_progress", second
    assert second["kind"] == "update", second
    assert INSTALL_ATOM not in second["targets"]

    # Poll the first run to its terminal state: a run left in flight at
    # teardown would orphan its emerge process and the PID file.
    status = _poll_terminal(server, PLAN_TIMEOUT_S)
    assert status["status"] == "completed", status


@pytest.mark.parametrize("atom", [INSTALL_ATOM, MASK_ATOM])
def test_diagnostics_maps_answer_for_curated_packages(start_server: Any, atom: str) -> None:
    """The diagnostics maps answer on the real host: the ebuild map resolves
    through Portage (the repository need not sit at its default location),
    and the work-directory map is honest about what exists (spec:
    package-build-diagnostics)."""
    server = start_server()
    mapped = call_payload(server, "package_ebuild", {"atom": atom})
    assert mapped["status"] == "ok", mapped
    assert mapped["package"] == atom
    for entry in mapped["versions"]:
        assert entry["ebuild_path"] and entry["ebuild_path"].endswith(".ebuild"), entry
        assert entry["repo_location"], entry

    work = call_payload(server, "package_install_work_files", {"atom": atom})
    assert work["status"] == "ok", work
    assert work["package"] == atom
    assert work["build_state"] in ("missing", "fresh", "failed", "stale"), work
    if work["build_state"] != "missing":
        assert work["build_dir"], work
        assert work["artifacts"], work


def test_pretend_set_update_reports_the_plan(start_server: Any) -> None:
    """The planning lifecycle on the real host: started without a
    session (it changes nothing), the report arrives through
    install_status — entries, portage's own totals, issues (spec:
    the pretend requirements). Planning is the pretend mode of the
    unified start tool (unify-install-tools)."""
    server = start_server(session=False)
    started = call_payload(
        server,
        "install_packages",
        {"targets": ["@world"], "update": True, "deep": True, "newuse": True, "pretend": True},
    )
    assert started["status"] == "started", started
    assert started["pretend"] is True

    status = _poll_terminal(server, PLAN_TIMEOUT_S)
    assert status["status"] == "completed", status
    assert status["kind"] == "update"
    assert status["pretend"] is True
    # The run's start flags ride the status — the scope is inspectable
    # without the journal (unify-install-tools).
    assert status["update"] is True
    assert status["deep"] is True
    assert status["newuse"] is True
    for key in ("plan", "blocks", "totals", "resolution", "issues", "notes", "news_notices"):
        assert key in status, f"the report lacks {key}"
    for entry in status["plan"]:
        # Every entry carries the identity the parser promises — or the
        # raw line, never a silent drop.
        assert entry.get("cpv") or entry.get("text"), entry
    if status["totals"]:
        assert "packages" in status["totals"]

    # The report persists as the most recent run, and the slot frees: a
    # second query starts cleanly.
    again = call_payload(server, "install_status", {})
    assert again["status"] == "completed"
    second = call_payload(
        server, "install_packages", {"targets": ["@world"], "update": True, "pretend": True}
    )
    assert second["status"] == "started", second
    _poll_terminal(server, PLAN_TIMEOUT_S)
