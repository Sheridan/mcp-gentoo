"""Integration tests for the removal capability (add-package-removal task 6.1).

The two-phase contract runs against the real host inside the QEMU VM: a
curated package is installed, the check resolves it and snapshots its files
(a planted runtime file proves the snapshot carries what CONTENTS never
recorded), the uninstall removes the chosen concrete target, and the status
carries the unmerged package plus the leftover report — the journal
snapshot diffed against the real disk. The curated list
(``tests/packages_for_tests``) is the sanctioned source of packages, and
the install suite's discipline holds: every run is polled to a terminal
state before returning, or teardown would orphan its emerge process.

**Network-dependent by design**, like the install suite: the install that
precedes the removal can fail transiently on a mirror or a binhost blip,
so ``make qemu_test`` can occasionally go red with no code cause. A failure
here is worth re-running before suspecting the code.
"""

from __future__ import annotations

import json
import time
from typing import Any

from conftest import LiveServer, call_payload

REMOVAL_ATOM = "app-text/html2text"  # the lifecycle package (curated)
ABSENT_ATOM = "app-editors/mg"  # curated, never installed by the suite
SYSTEM_ATOM = "sys-apps/baselayout"  # a system-set member — refusal only
SET_NAME = "integration-removal"

#: The planted runtime file: the package never records it, so it survives
#: the unmerge and proves the leftover diff real.
PLANTED_DIR = "/var/lib/html2text"
PLANTED_FILE = "/var/lib/html2text/integration-data"

INSTALL_TIMEOUT_S = 900.0
"""The cap on the real install: the install suite's number."""

UNINSTALL_TIMEOUT_S = 300.0
"""The cap on the unmerge: resolution plus the built-in 5-second countdown."""

POLL_S = 2.0


def test_operated_atoms_are_curated(package_list: tuple[str, ...]) -> None:
    """The atoms this file installs or removes are curated entries — the
    list is the sanctioned source, and curation drift fails loudly here.
    ``SYSTEM_ATOM`` is deliberately absent: it is never installed or
    removed, only checked and refused — a system package that a test
    operated on would fail the curation's safety property by design."""
    assert REMOVAL_ATOM in package_list
    assert ABSENT_ATOM in package_list
    assert SYSTEM_ATOM not in package_list


def _installed(server: LiveServer, atom: str) -> bool:
    """Whether the package is installed, through the read-only ebuild map."""
    result = call_payload(server, "package_ebuild", {"atom": atom})
    assert result["status"] == "ok", result
    return any(entry["installed"] for entry in result["versions"])


def _poll_install_terminal(server: LiveServer, deadline_s: float) -> dict[str, Any]:
    deadline = time.monotonic() + deadline_s
    status = call_payload(server, "install_status", {})
    while status["status"] == "running":
        assert time.monotonic() < deadline, "the install did not reach a terminal state"
        time.sleep(POLL_S)
        status = call_payload(server, "install_status", {})
    return status


def _poll_uninstall_terminal(server: LiveServer, deadline_s: float) -> dict[str, Any]:
    deadline = time.monotonic() + deadline_s
    status = call_payload(server, "uninstall_status", {})
    while status["status"] == "running":
        assert time.monotonic() < deadline, "the unmerge did not reach a terminal state"
        time.sleep(POLL_S)
        status = call_payload(server, "uninstall_status", {})
    return status


def _ensure_installed(server: LiveServer) -> None:
    """The lifecycle prerequisite: a real install of the curated package,
    polled to its terminal state (the install suite's discipline)."""
    if _installed(server, REMOVAL_ATOM):
        return
    started = call_payload(server, "install_packages", {"targets": [REMOVAL_ATOM]})
    assert started["status"] == "started", started
    status = _poll_install_terminal(server, INSTALL_TIMEOUT_S)
    assert status["status"] == "completed", status


def _journal_entries(server: LiveServer) -> dict[str, Any]:
    calls_file = server.journal_root / str(server.session_id) / "tools_called.json"
    return json.loads(calls_file.read_text(encoding="utf-8"))


def test_check_uninstall_and_the_leftover_report(start_server: Any) -> None:
    """The whole contract end to end on the real host: the check resolves
    and snapshots, the gate admits only what was checked, the unmerge
    removes the chosen target, and the status reports the unmerged package
    plus the planted file that survived (spec: package-removal)."""
    server = start_server()
    _ensure_installed(server)
    planted_dir = call_payload(server, "create_path", {"path": PLANTED_DIR, "kind": "directory"})
    assert planted_dir["status"] == "ok", planted_dir
    planted = call_payload(server, "create_path", {"path": PLANTED_FILE, "kind": "file"})
    assert planted["status"] == "ok", planted
    try:
        check = call_payload(server, "uninstall_packages_check", {"atoms": [REMOVAL_ATOM]})
        assert check["status"] == "ok", check
        assert check["mode"] == "atoms"
        assert check["packages"], check
        (target,) = check["packages"]
        cpv = target["cpv"]
        assert "html2text" in cpv
        assert target["slot"] and target["file_count"] >= 1

        # The journal carries the decision with the full snapshot — the
        # planted file is in it: what CONTENTS never recorded survives.
        records = [
            entry
            for entry in _journal_entries(server).values()
            if entry["tool"] == "uninstall_packages_check"
        ]
        assert records and records[0]["finished"] is True
        snapshotted = {
            f["path"] for t in records[0]["result"]["targets"] for f in t.get("files", ())
        }
        assert PLANTED_FILE in snapshotted

        started = call_payload(server, "uninstall_packages", {"packages": [f"={cpv}"]})
        assert started["status"] == "started", started
        assert started["kind"] == "uninstall"

        status = _poll_uninstall_terminal(server, UNINSTALL_TIMEOUT_S)
        assert status["status"] == "completed", status
        assert cpv in status["unmerged"], status
        leftovers = status["leftovers"]
        assert leftovers["total"] >= 1, leftovers
        assert any(item["path"] == PLANTED_FILE for item in leftovers["files"]), leftovers
        # The direction to the operator is part of the report.
        assert "operator" in status["reason"], status

        # The journal's uninstall record is finalized by the runner with
        # the unmerged list — the audit trail closes itself (ADR 0025).
        entries = [
            entry
            for entry in _journal_entries(server).values()
            if entry["tool"] == "uninstall_packages"
        ]
        assert entries and all(entry["finished"] for entry in entries)
        assert any(
            entry["result"]["status"] == "completed" and cpv in entry["result"].get("unmerged", ())
            for entry in entries
        ), entries
    finally:
        # The planted file is ours; the VM overlay dies with the run, but a
        # suite that leaves litter leaves litter.
        call_payload(server, "delete_path", {"path": PLANTED_FILE})
        call_payload(server, "delete_path", {"path": PLANTED_DIR, "recursive": True})


def test_the_check_gate_is_structural(start_server: Any) -> None:
    """No check record → ``check_required``, and the revalidation precedes
    it: a package that is not installed reports ``not_installed`` even
    without any record (spec: the uninstall requirements)."""
    server = start_server()
    _ensure_installed(server)
    refused = call_payload(server, "uninstall_packages", {"packages": [REMOVAL_ATOM]})
    assert refused["status"] == "check_required", refused
    assert refused["packages"], refused

    # The curated-but-absent atom: revalidation first, so the refusal is
    # about the vanished package, not the missing record.
    absent = call_payload(server, "uninstall_packages", {"packages": [ABSENT_ATOM]})
    assert absent["status"] == "not_installed", absent
    assert ABSENT_ATOM in absent["reason"]


def test_system_members_refuse_without_the_override(start_server: Any) -> None:
    """The check flags a system-set member; the uninstall refuses it — and
    the override is never exercised here: the VM must survive the suite
    (spec: the system-approval requirement)."""
    server = start_server()
    check = call_payload(server, "uninstall_packages_check", {"atoms": [SYSTEM_ATOM]})
    assert check["status"] == "ok", check
    (target,) = check["packages"]
    assert target["in_system_set"] is True

    refused = call_payload(server, "uninstall_packages", {"packages": [f"={target['cpv']}"]})
    assert refused["status"] == "system_set_protected", refused
    assert target["cpv"] in refused["packages"]
    assert "explicit operator command" in refused["reason"]


def test_check_modes_and_refusals(start_server: Any) -> None:
    """The three modes and the refusal vocabulary end to end (spec: the
    check requirements)."""
    server = start_server()
    _ensure_installed(server)

    created = call_payload(server, "create_set", {"name": SET_NAME})
    assert created["status"] == "ok", created
    added = call_payload(server, "add_to_set", {"name": SET_NAME, "atoms": [REMOVAL_ATOM]})
    assert added["status"] == "ok", added
    try:
        by_set = call_payload(server, "uninstall_packages_check", {"set": SET_NAME})
        assert by_set["status"] == "ok", by_set
        assert by_set["mode"] == "set"
        assert by_set["total"] >= 1, by_set

        by_orphans = call_payload(server, "uninstall_packages_check", {"orphans": True})
        assert by_orphans["status"] in ("ok", "not_installed"), by_orphans
        assert by_orphans["mode"] == "orphans"

        world = call_payload(server, "uninstall_packages_check", {"set": "world"})
        assert world["status"] == "system_set", world
        unknown = call_payload(server, "uninstall_packages_check", {"set": "no_such_set_xyz"})
        assert unknown["status"] == "invalid_set", unknown
        both = call_payload(
            server, "uninstall_packages_check", {"atoms": [REMOVAL_ATOM], "orphans": True}
        )
        assert both["status"] == "invalid_target", both
        none = call_payload(server, "uninstall_packages_check", {})
        assert none["status"] == "invalid_target", none
    finally:
        removed = call_payload(
            server, "remove_from_set", {"name": SET_NAME, "atoms": [REMOVAL_ATOM]}
        )
        assert removed["status"] == "ok", removed
        deleted = call_payload(server, "delete_set", {"name": SET_NAME})
        assert deleted["status"] == "ok", deleted


def test_the_gates_and_the_idle_status(start_server: Any) -> None:
    """The session gate, the grammar-before-gate order, and the idle
    status window (spec: the guard requirements)."""
    sessionless = start_server(session=False)
    refused = call_payload(sessionless, "uninstall_packages_check", {"atoms": [REMOVAL_ATOM]})
    assert refused["status"] == "no_active_session", refused
    bad_atom = call_payload(sessionless, "uninstall_packages_check", {"atoms": ["category/*"]})
    assert bad_atom["status"] == "invalid_atom", bad_atom
    uninstall_refused = call_payload(
        sessionless, "uninstall_packages", {"packages": [REMOVAL_ATOM]}
    )
    assert uninstall_refused["status"] == "no_active_session", uninstall_refused

    server = start_server()
    idle = call_payload(server, "uninstall_status", {})
    assert idle["status"] == "idle", idle
