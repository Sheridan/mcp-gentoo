"""Unit tests for the removal tools (:mod:`mcp_gentoo.package_uninstall`).

The check handler is driven against fakes of every facade it touches — no
Gentoo, no Portage, no emerge (the unit/integration split; the real
matcher semantics live in ``tests/integration``). The journal assertions
run inside the ``journal_session`` fixture so the recorded check record is
real; the isolated-journal fixture covers the no-session gate.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from conftest import read_journal_entries

from mcp_gentoo import (
    install_runner,
    install_state,
    interrupted_runs,
    package_uninstall,
    portage_files,
    portage_read,
    portage_sets,
    session_journal,
    sync_state,
)
from mcp_gentoo.install_runner import RunRequest
from mcp_gentoo.install_state import ProblemClass, RunKind, RunOutcome
from mcp_gentoo.portage_files import EntryStatus, FileEntry, FilesStatus, PackageFilesResult
from mcp_gentoo.portage_read import (
    InstalledSearchMatch,
    InstalledSearchResult,
    InstalledTargetFacts,
    ReverseReference,
    SearchStatus,
)
from mcp_gentoo.portage_sets import SetEntry, SetKind, SetMember

CPV25 = "dev-java/openjdk-bin-25.0.5.1_p2"
CPV27 = "dev-java/openjdk-bin-27.0.1.1_p4"
OPENJDK = "dev-java/openjdk-bin"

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


def _entry(
    cpv: str, path: str, status: EntryStatus, size: int | None = 10, kind: str = "obj"
) -> FileEntry:
    return FileEntry(
        cpv=cpv,
        path=path,
        type=kind,
        mode="-rw-r--r--",
        size=size,
        owner="root",
        group="root",
        status=status,
    )


def _files_result(
    package: str, cpvs: Sequence[str], entries: Sequence[FileEntry]
) -> PackageFilesResult:
    return PackageFilesResult(
        status=FilesStatus.FOUND,
        package=package,
        reason=None,
        cpvs=tuple(cpvs),
        entries=tuple(entries),
        total_size=sum(e.size or 0 for e in entries if e.type != "dir"),
        runtime_directories=(),
        service_users=(),
        warnings=(),
    )


def _fake_split(cpv: str) -> tuple[str, str, str, str]:
    """The CPV split the handler groups by — the naive last-hyphen cut is
    enough for the fixture names (the real splitter is Portage's)."""
    cp, _, version = cpv.rpartition("-")
    cat, pkg = cp.split("/", 1)
    return cat, pkg, version, "r0"


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Plausible fake defaults for every facade the check touches; each
    test overrides the one it exercises. The mutable maps are the knobs:
    ``matches`` (atom -> installed CPVs), ``facts`` (cpv -> (slot, refs)),
    ``orphans`` (the orphan scope's matches), ``sets`` (name -> members),
    ``files`` (package cp -> listing result)."""
    knobs: dict[str, Any] = {
        "matches": {OPENJDK: [CPV25, CPV27]},
        "facts": {},
        "orphans": [],
        "sets": {
            "world": [SetMember(atom="world-sentinel", cp="world-sentinel")],
            "system": (),
            "tools": [SetMember(atom=OPENJDK, cp=OPENJDK)],
        },
        "kinds": {
            "world": SetKind.SYSTEM,
            "system": SetKind.SYSTEM,
            "tools": SetKind.USER,
        },
        "files": {},
        "guard": None,
    }

    monkeypatch.setattr(portage_read, "is_valid_atom", lambda atom: "*" not in atom)

    def fake_matches(atom: str) -> tuple[str, ...]:
        # The ``=cpv`` forms the uninstall passes normalize to the bare cpv
        # the knobs key on — the real matcher treats both as the same atom.
        return tuple(knobs["matches"].get(atom, knobs["matches"].get(atom.lstrip("="), [])))

    monkeypatch.setattr(portage_read, "installed_matches", fake_matches)

    def fake_facts(cpvs: Sequence[str]) -> tuple[InstalledTargetFacts, ...]:
        out = []
        for cpv in sorted(cpvs):
            slot, refs = knobs["facts"].get(cpv, ("0", ()))
            out.append(InstalledTargetFacts(cpv=cpv, slot=slot, references=tuple(refs)))
        return tuple(out)

    monkeypatch.setattr(portage_read, "removal_target_facts", fake_facts)
    monkeypatch.setattr(
        portage_read,
        "search_orphan_packages",
        lambda pattern: InstalledSearchResult(
            status=SearchStatus.FOUND,
            matches=tuple(
                InstalledSearchMatch(package=cpv.rpartition("-")[0], versions=(cpv,))
                for cpv in knobs["orphans"]
            ),
            unreadable=(),
            reason=None,
        ),
    )
    monkeypatch.setattr(portage_read, "split_cpv", _fake_split)
    monkeypatch.setattr(
        portage_sets,
        "list_sets",
        lambda: tuple(SetEntry(name=n, kind=k) for n, k in knobs["kinds"].items()),
    )
    monkeypatch.setattr(
        portage_sets,
        "resolve_set_members",
        lambda name: tuple(knobs["sets"].get(name, ())) if name in knobs["sets"] else None,
    )
    monkeypatch.setattr(
        portage_files,
        "list_package_files",
        lambda cp: knobs["files"].get(
            cp, _files_result(cp, [], [_entry("cat/x-1", "/usr/bin/x", EntryStatus.INSTALLED)])
        ),
    )
    monkeypatch.setattr(sync_state, "guard_response", lambda: knobs["guard"])
    return knobs


# --- task 3.1: modes, validation, and the guards --------------------------------------


def test_check_requires_exactly_one_mode(isolated_journal: None, host: dict[str, Any]) -> None:
    assert package_uninstall.handle_uninstall_packages_check()["status"] == "invalid_target"
    both = package_uninstall.handle_uninstall_packages_check(atoms=[OPENJDK], orphans=True)
    assert both["status"] == "invalid_target"
    assert "atoms" in both["reason"]


def test_check_validates_atoms_before_the_session_gate(
    isolated_journal: None, host: dict[str, Any]
) -> None:
    """The cheap validation precedes the gate: an invalid atom reports
    ``invalid_atom`` even with no session active (the install handlers'
    ordering)."""
    payload = package_uninstall.handle_uninstall_packages_check(atoms=["category/*"])
    assert payload["status"] == "invalid_atom"
    assert package_uninstall.handle_uninstall_packages_check(atoms=[])["status"] == "invalid_atom"


def test_check_rejects_unknown_and_system_sets(
    isolated_journal: None, host: dict[str, Any]
) -> None:
    assert (
        package_uninstall.handle_uninstall_packages_check(set="nosuch")["status"] == "invalid_set"
    )
    world = package_uninstall.handle_uninstall_packages_check(set="world")
    assert world["status"] == "system_set"
    assert "read-only" in world["reason"]


def test_check_requires_a_session(isolated_journal: None, host: dict[str, Any]) -> None:
    payload = package_uninstall.handle_uninstall_packages_check(atoms=[OPENJDK])
    assert payload["status"] == "no_active_session"
    assert "start_session" in payload["reason"]


def test_check_refuses_during_a_sync(journal_session: str, host: dict[str, Any]) -> None:
    """The gate order is session → sync (the install handlers' order), so
    the sync refusal is only reachable inside a session."""
    host["guard"] = {"status": "sync_in_progress", "reason": "a sync is running"}
    payload = package_uninstall.handle_uninstall_packages_check(atoms=[OPENJDK])
    assert payload == {"status": "sync_in_progress", "reason": "a sync is running"}


def test_pagination_domain_is_enforced(host: dict[str, Any]) -> None:
    negative = package_uninstall.handle_uninstall_packages_check(atoms=[OPENJDK], offset=-1)
    assert negative["status"] == "invalid_page"
    assert "offset must be at least 0, got -1" in negative["reason"]
    zero = package_uninstall.handle_uninstall_packages_check(atoms=[OPENJDK], limit=0)
    assert zero["status"] == "invalid_page"
    assert "limit must be at least 1, got 0" in zero["reason"]


# --- task 3.2: resolution ---------------------------------------------------------------


def test_atom_mode_resolves_targets(journal_session: str, host: dict[str, Any]) -> None:
    payload = package_uninstall.handle_uninstall_packages_check(atoms=[OPENJDK])
    assert payload["status"] == "ok"
    assert payload["mode"] == "atoms"
    assert [entry["cpv"] for entry in payload["packages"]] == [CPV25, CPV27]
    assert payload["total"] == 2
    assert payload["not_installed"] == []


def test_atom_mode_reports_not_installed(journal_session: str, host: dict[str, Any]) -> None:
    payload = package_uninstall.handle_uninstall_packages_check(atoms=["dev-libs/libev"])
    assert payload["status"] == "not_installed"
    assert payload["not_installed"][0]["atom"] == "dev-libs/libev"
    assert read_journal_entries() == {}, "a check with no targets records nothing"


def test_atom_mode_mixes_resolved_and_missing(journal_session: str, host: dict[str, Any]) -> None:
    payload = package_uninstall.handle_uninstall_packages_check(atoms=[OPENJDK, "dev-libs/libev"])
    assert payload["status"] == "ok"
    assert payload["total"] == 2
    assert [entry["atom"] for entry in payload["not_installed"]] == ["dev-libs/libev"]


def test_atom_mode_deduplicates_shared_targets(journal_session: str, host: dict[str, Any]) -> None:
    """Two atoms resolving to the same installed CPV yield one target."""
    host["matches"]["dev-java/openjdk-bin:25"] = [CPV25]
    payload = package_uninstall.handle_uninstall_packages_check(
        atoms=[OPENJDK, "dev-java/openjdk-bin:25"]
    )
    assert [entry["cpv"] for entry in payload["packages"]] == [CPV25, CPV27]


def test_set_mode_expands_members(journal_session: str, host: dict[str, Any]) -> None:
    """The ``@`` prefix is optional; members resolve through the matcher and
    a member with nothing installed reports ``not_installed``."""
    host["sets"]["tools"] = (
        SetMember(atom=OPENJDK, cp=OPENJDK),
        SetMember(atom="dev-libs/libev", cp="dev-libs/libev"),
    )
    host["matches"]["dev-libs/libev"] = []
    payload = package_uninstall.handle_uninstall_packages_check(set="@tools")
    assert payload["status"] == "ok"
    assert payload["mode"] == "set"
    assert payload["total"] == 2
    assert payload["not_installed"][0]["atom"] == "dev-libs/libev"


def test_orphans_mode_lists_orphan_versions(journal_session: str, host: dict[str, Any]) -> None:
    host["orphans"] = [CPV25, "dev-libs/libev-4.33"]
    payload = package_uninstall.handle_uninstall_packages_check(orphans=True)
    assert payload["status"] == "ok"
    assert payload["mode"] == "orphans"
    assert [entry["cpv"] for entry in payload["packages"]] == [CPV25, "dev-libs/libev-4.33"]


# --- task 3.3: the risk flags -----------------------------------------------------------


def test_runtime_references_mark_the_slot_active(
    journal_session: str, host: dict[str, Any]
) -> None:
    """RDEPEND/PDEPEND references mark the slot active; build-time ones are
    context and never mark (design decision 7)."""
    host["facts"] = {
        CPV25: (
            "25",
            (
                ReverseReference(
                    source_cpv="virtual/jdk-25-1", dep_type="RDEPEND", token=f"{OPENJDK}:25"
                ),
            ),
        ),
        CPV27: (
            "27",
            (
                ReverseReference(
                    source_cpv="cat/build-tool-1", dep_type="BDEPEND", token=f"{OPENJDK}:27"
                ),
            ),
        ),
    }
    payload = package_uninstall.handle_uninstall_packages_check(atoms=[OPENJDK])
    by_cpv = {entry["cpv"]: entry for entry in payload["packages"]}
    assert by_cpv[CPV25]["active_slot"] is True
    assert by_cpv[CPV27]["active_slot"] is False
    assert by_cpv[CPV25]["references"] == [
        {"source": "virtual/jdk-25-1", "dep_type": "RDEPEND", "token": f"{OPENJDK}:25"}
    ]


def test_system_set_membership_is_flagged(journal_session: str, host: dict[str, Any]) -> None:
    host["sets"]["system"] = (SetMember(atom=OPENJDK, cp=OPENJDK),)
    payload = package_uninstall.handle_uninstall_packages_check(atoms=[OPENJDK])
    assert all(entry["in_system_set"] for entry in payload["packages"])


# --- task 3.4: the snapshot, the journal record, pagination ------------------------------


def _snapshot_knobs(host: dict[str, Any]) -> None:
    """One listing for the openjdk package: both installed CPVs' entries,
    a runtime entry, and a missing one — the filtering the snapshot does."""
    host["files"][OPENJDK] = _files_result(
        OPENJDK,
        [CPV25, CPV27],
        [
            _entry(CPV25, "/usr/bin/java-25", EntryStatus.INSTALLED, size=100),
            _entry(CPV25, "/usr/lib/jvm-25", EntryStatus.INSTALLED, size=None, kind="dir"),
            _entry(CPV25, "/var/lib/openjdk-25/data", EntryStatus.RUNTIME, size=7),
            _entry(CPV25, "/etc/openjdk-25/gone", EntryStatus.MISSING, size=3),
            _entry(CPV27, "/usr/bin/java-27", EntryStatus.INSTALLED, size=200),
        ],
    )


def test_snapshot_filters_to_targets_and_skips_missing(
    journal_session: str, host: dict[str, Any]
) -> None:
    _snapshot_knobs(host)
    host["matches"][CPV25] = [CPV25]  # the operator chose slot 25 only
    payload = package_uninstall.handle_uninstall_packages_check(atoms=[CPV25])
    assert payload["status"] == "ok"
    (entry,) = payload["packages"]
    assert entry["file_count"] == 3  # two installed + one runtime; the missing one is not recorded
    assert entry["file_size"] == 107  # the dir and the missing entry contribute no size


def test_the_response_carries_summaries_and_the_journal_the_full_snapshot(
    journal_session: str, host: dict[str, Any]
) -> None:
    _snapshot_knobs(host)
    host["matches"][CPV25] = [CPV25]
    payload = package_uninstall.handle_uninstall_packages_check(atoms=[CPV25])
    (entry,) = payload["packages"]
    assert "files" not in entry, "the response paginates summaries, never the file lists"
    (record_id,) = read_journal_entries()
    record = read_journal_entries()[record_id]
    assert record["tool"] == "uninstall_packages_check"
    assert record["finished"] is True
    targets = record["result"]["targets"]
    assert len(targets) == 1
    assert [f["path"] for f in targets[0]["files"]] == [
        "/usr/bin/java-25",
        "/usr/lib/jvm-25",
        "/var/lib/openjdk-25/data",
    ]


def test_an_unavailable_listing_is_a_warning_not_a_drop(
    journal_session: str, host: dict[str, Any]
) -> None:
    host["matches"][CPV25] = [CPV25]
    host["files"][OPENJDK] = PackageFilesResult(
        status=FilesStatus.NOT_INSTALLED,
        package=OPENJDK,
        reason="the listing raced the database",
        cpvs=(),
        entries=(),
        total_size=0,
        runtime_directories=(),
        service_users=(),
        warnings=(),
    )
    payload = package_uninstall.handle_uninstall_packages_check(atoms=[OPENJDK])
    assert payload["status"] == "ok"
    assert payload["warnings"] and "listing" in payload["warnings"][0]


def test_the_check_result_paginates(journal_session: str, host: dict[str, Any]) -> None:
    host["orphans"] = [f"cat/pkg-{i:04d}-1" for i in range(5)]
    first = package_uninstall.handle_uninstall_packages_check(orphans=True, limit=2)
    assert [entry["cpv"] for entry in first["packages"]] == ["cat/pkg-0000-1", "cat/pkg-0001-1"]
    assert first["total"] == 5
    second = package_uninstall.handle_uninstall_packages_check(orphans=True, offset=4, limit=2)
    assert [entry["cpv"] for entry in second["packages"]] == ["cat/pkg-0004-1"]


def test_a_journal_failure_is_reported_not_swallowed(
    journal_session: str, host: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The audit-gap convention: the call stands, the gap says what it
    costs — an uninstall without a record refuses."""

    def unwritable(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(session_journal, "record_success", unwritable)
    payload = package_uninstall.handle_uninstall_packages_check(atoms=[OPENJDK])
    assert payload["status"] == "ok"
    assert payload["audit_recorded"] is False


# --- tasks 4.1/4.2/4.3: the uninstall, the status window, the registration --------------


@pytest.fixture
def slot_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Redirect the run-slot PID file to tmp and reset the tracker — the
    uninstall start and the status window ride the shared slot."""
    monkeypatch.setenv(install_state.PID_FILE_ENV_VAR, str(tmp_path / "install.pid"))
    install_state.reset()


@pytest.fixture
def started_runs(monkeypatch: pytest.MonkeyPatch) -> list[RunRequest]:
    """Capture what the handler hands the runner; nothing spawns."""
    runs: list[RunRequest] = []
    monkeypatch.setattr(install_runner, "start_run", lambda request: runs.append(request))
    return runs


def _check_one(journal_session: str, host: dict[str, Any]) -> str:
    """Run a check over CPV25 alone and return its journal record id."""
    host["matches"][CPV25] = [CPV25]
    payload = package_uninstall.handle_uninstall_packages_check(atoms=[CPV25])
    assert payload["status"] == "ok", payload
    (record_id,) = read_journal_entries()
    return str(record_id)


def test_uninstall_validates_packages(isolated_journal: None, host: dict[str, Any]) -> None:
    assert package_uninstall.handle_uninstall_packages([])["status"] == "invalid_atom"
    bad = package_uninstall.handle_uninstall_packages(["category/*"])
    assert bad["status"] == "invalid_atom"


def test_uninstall_requires_a_session(isolated_journal: None, host: dict[str, Any]) -> None:
    payload = package_uninstall.handle_uninstall_packages([f"={CPV25}"])
    assert payload["status"] == "no_active_session"


def test_uninstall_refuses_during_a_sync(journal_session: str, host: dict[str, Any]) -> None:
    host["guard"] = {"status": "sync_in_progress", "reason": "a sync is running"}
    payload = package_uninstall.handle_uninstall_packages([f"={CPV25}"])
    assert payload == {"status": "sync_in_progress", "reason": "a sync is running"}


def test_uninstall_requires_a_check(journal_session: str, host: dict[str, Any]) -> None:
    """No check record in the session → the structural gate refuses; the
    operator never saw a list, so nothing is removed (ADR 0025)."""
    host["matches"][CPV25] = [CPV25]  # installed — the refusal is the gate's, not staleness
    payload = package_uninstall.handle_uninstall_packages([f"={CPV25}"])
    assert payload["status"] == "check_required"
    assert CPV25 in payload["reason"]


def test_uninstall_names_the_uncovered_packages(journal_session: str, host: dict[str, Any]) -> None:
    """Coverage is the union over the session's check records; a package no
    record carried refuses with ``check_required`` naming it."""
    host["matches"][CPV25] = [CPV25]
    host["matches"][CPV27] = [CPV27]
    package_uninstall.handle_uninstall_packages_check(atoms=[CPV25])
    payload = package_uninstall.handle_uninstall_packages([f"={CPV25}", f"={CPV27}"])
    assert payload["status"] == "check_required"
    assert payload["packages"] == [CPV27]


def test_uninstall_revalidates_its_targets(journal_session: str, host: dict[str, Any]) -> None:
    """A covered package that is no longer installed refuses
    ``not_installed`` — the check record can be stale."""
    _check_one(journal_session, host)
    host["matches"][CPV25] = []
    payload = package_uninstall.handle_uninstall_packages([f"={CPV25}"])
    assert payload["status"] == "not_installed"
    assert CPV25 in payload["reason"]


def test_uninstall_refuses_system_members_without_approval(
    journal_session: str, host: dict[str, Any], slot_env: None, started_runs: list[RunRequest]
) -> None:
    host["sets"]["system"] = (SetMember(atom=OPENJDK, cp=OPENJDK),)
    _check_one(journal_session, host)
    payload = package_uninstall.handle_uninstall_packages([f"={CPV25}"])
    assert payload["status"] == "system_set_protected"
    assert payload["packages"] == [CPV25]
    assert "explicit operator command" in payload["reason"]
    assert started_runs == []
    # The override is the operator's explicit command — then the run starts.
    started = package_uninstall.handle_uninstall_packages([f"={CPV25}"], allow_system_removal=True)
    assert started["status"] == "started"


def test_uninstall_starts_and_journals_a_deferred_record(
    journal_session: str,
    host: dict[str, Any],
    slot_env: None,
    started_runs: list[RunRequest],
) -> None:
    _check_one(journal_session, host)
    started = package_uninstall.handle_uninstall_packages([f"={CPV25}"])
    assert started["status"] == "started"
    assert started["kind"] == "uninstall"
    assert started["targets"] == [f"={CPV25}"]
    assert started["allow_system_removal"] is False
    (request,) = started_runs
    assert request.kind is RunKind.UNINSTALL
    assert request.targets == (f"={CPV25}",)
    assert request.pretend is False
    entries = [
        entry
        for entry in read_journal_entries().values()
        if entry["tool"] == package_uninstall.UNINSTALL_TOOL
    ]
    (deferred,) = entries
    assert deferred["finished"] is False
    assert deferred["result"]["status"] == "started"
    assert deferred["result"]["targets"] == [f"={CPV25}"]


def test_uninstall_refuses_behind_a_busy_slot(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    _check_one(journal_session, host)
    assert install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False) is None
    payload = package_uninstall.handle_uninstall_packages([f"={CPV25}"])
    assert payload["status"] == install_state.INSTALL_IN_PROGRESS
    assert payload["kind"] == "install"


def test_uninstall_status_states(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    idle = package_uninstall.handle_uninstall_status()
    assert idle["status"] == "idle"
    _assert_observed_at(idle)
    assert "history_hint" not in idle

    assert install_state.try_begin(RunKind.UNINSTALL, (f"={CPV25}",), False) is None
    running = package_uninstall.handle_uninstall_status()
    assert running["status"] == "running"
    assert running["state"] == "resolving"
    assert running["kind"] == "uninstall"
    _assert_observed_at(running)
    # Uninstall runs have no pretend mode: every running response carries
    # the hint pointing at the unmerge history.
    assert "package_uninstall_history" in running["history_hint"]

    install_state.record_outcome(RunOutcome.COMPLETED, merged=(CPV25,))
    completed = package_uninstall.handle_uninstall_status()
    assert completed["status"] == "completed"
    assert completed["unmerged"] == [CPV25]
    # No journal reference attached: the snapshot is unavailable and the
    # report says so instead of pretending the disk is clean.
    assert completed["leftovers"]["total"] == 0
    assert completed["leftovers"]["snapshot_available"] is False
    assert "snapshot is unavailable" in completed["reason"]
    _assert_observed_at(completed)
    assert "history_hint" not in completed


def test_uninstall_status_reports_another_kind_as_idle(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    assert install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False) is None
    payload = package_uninstall.handle_uninstall_status()
    assert payload["status"] == "idle"
    assert "install" in payload["reason"]
    _assert_observed_at(payload)
    assert "history_hint" not in payload


def test_uninstall_status_detects_an_orphan(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    Path(install_state.pid_file_path()).write_text(f"{os.getpid()}\n", encoding="utf-8")
    install_state.reset()
    payload = package_uninstall.handle_uninstall_status()
    assert payload["status"] == "orphaned"
    assert payload["pid"] == os.getpid()
    _assert_observed_at(payload)
    assert "history_hint" not in payload


def test_uninstall_status_classifies_failures(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    assert install_state.try_begin(RunKind.UNINSTALL, (f"={CPV25}",), False) is None
    install_state.record_outcome(
        RunOutcome.FAILED, problem_class=ProblemClass.LOCK, reason="the lock held"
    )
    payload = package_uninstall.handle_uninstall_status()
    assert payload["status"] == "failed"
    assert payload["problem_class"] == "lock"
    assert payload["reason"] == "the lock held"
    _assert_observed_at(payload)
    assert "history_hint" not in payload


def test_uninstall_status_reports_cancelled(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    assert install_state.try_begin(RunKind.UNINSTALL, (f"={CPV25}",), False) is None
    install_state.record_outcome(RunOutcome.CANCELLED)
    payload = package_uninstall.handle_uninstall_status()
    assert payload["status"] == "cancelled"
    assert "check" in payload["reason"]
    _assert_observed_at(payload)
    assert "history_hint" not in payload


# --- interrupted runs (interrupt-runs-on-shutdown, task 2.2) -------------------------------


def test_uninstall_status_reports_interrupted_after_the_restart(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    """The idle path consults the pointer and reports the interrupted run."""
    interrupted_runs.save(
        {
            interrupted_runs.SLOT_KEY: interrupted_runs.PointerEntry(
                kind="uninstall",
                targets=(CPV25,),
                session=None,
                record_id=None,
                interrupted_at=1767000300.0,
            )
        }
    )
    payload = package_uninstall.handle_uninstall_status()
    assert payload["status"] == "interrupted"
    assert payload["kind"] == "uninstall"
    assert payload["targets"] == [CPV25]
    assert payload["reason"] == interrupted_runs.INTERRUPTED_REASON
    assert payload["recovery"] == interrupted_runs.PACKAGE_RECOVERY
    _assert_observed_at(payload)


def test_uninstall_status_interrupted_is_superseded_by_a_new_run(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    interrupted_runs.save(
        {
            interrupted_runs.SLOT_KEY: interrupted_runs.PointerEntry(
                kind="uninstall",
                targets=(CPV25,),
                session=None,
                record_id=None,
                interrupted_at=1767000300.0,
            )
        }
    )
    assert install_state.try_begin(RunKind.UNINSTALL, (f"={CPV25}",), False) is None
    payload = package_uninstall.handle_uninstall_status()
    assert payload["status"] == "running"
    assert interrupted_runs.read_slot() is None


def test_uninstall_status_falls_back_to_idle_without_a_pointer(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    payload = package_uninstall.handle_uninstall_status()
    assert payload["status"] == "idle"


def test_uninstall_status_reports_an_in_memory_interruption(
    journal_session: str, host: dict[str, Any], slot_env: None
) -> None:
    assert install_state.try_begin(RunKind.UNINSTALL, (f"={CPV25}",), False) is None
    install_state.record_interrupted()
    payload = package_uninstall.handle_uninstall_status()
    assert payload["status"] == "interrupted"
    assert payload["reason"] == interrupted_runs.INTERRUPTED_REASON
    assert payload["recovery"] == interrupted_runs.PACKAGE_RECOVERY


def test_completed_status_diffs_the_snapshot_against_the_disk(
    journal_session: str, host: dict[str, Any], slot_env: None, tmp_path: Path
) -> None:
    """The whole point of the snapshot: the files that survived the unmerge,
    reported per package, with the direction to ask the operator."""
    survivor = tmp_path / "var-lib-openjdk-data"
    survivor.write_text("runtime data", encoding="utf-8")
    gone = tmp_path / "etc-openjdk-conf"  # never created — the unmerge got it
    host["matches"][CPV25] = [CPV25]
    host["files"][OPENJDK] = _files_result(
        OPENJDK,
        [CPV25],
        [
            _entry(CPV25, str(gone), EntryStatus.INSTALLED, size=3),
            _entry(CPV25, str(survivor), EntryStatus.RUNTIME, size=12),
        ],
    )
    _check_one(journal_session, host)
    assert install_state.try_begin(RunKind.UNINSTALL, (f"={CPV25}",), False) is None
    install_state.attach_journal(journal_session, _last_check_record_id())
    install_state.record_outcome(RunOutcome.COMPLETED, merged=(CPV25,))
    payload = package_uninstall.handle_uninstall_status()
    assert payload["status"] == "completed"
    leftovers = payload["leftovers"]
    assert leftovers["total"] == 1
    assert leftovers["total_size"] == survivor.stat().st_size
    assert [item["path"] for item in leftovers["files"]] == [str(survivor)]
    assert leftovers["by_package"] == [{"cpv": CPV25, "count": 1, "size": survivor.stat().st_size}]
    assert "operator" in payload["reason"]


def _last_check_record_id() -> str:
    (record_id,) = (
        key
        for key, entry in read_journal_entries().items()
        if entry["tool"] == package_uninstall.CHECK_TOOL
    )
    return str(record_id)


def test_the_leftover_report_is_computed_once_and_paginated(
    journal_session: str,
    host: dict[str, Any],
    slot_env: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The diff is cached per completed run (design decision 9), and the
    file list paginates (query-conventions)."""
    first = tmp_path / "a"
    second = tmp_path / "b"
    first.write_text("1", encoding="utf-8")
    second.write_text("22", encoding="utf-8")
    host["matches"][CPV25] = [CPV25]
    host["files"][OPENJDK] = _files_result(
        OPENJDK,
        [CPV25],
        [
            _entry(CPV25, str(first), EntryStatus.RUNTIME, size=1),
            _entry(CPV25, str(second), EntryStatus.RUNTIME, size=2),
        ],
    )
    _check_one(journal_session, host)
    assert install_state.try_begin(RunKind.UNINSTALL, (f"={CPV25}",), False) is None
    install_state.attach_journal(journal_session, _last_check_record_id())
    install_state.record_outcome(RunOutcome.COMPLETED, merged=(CPV25,))
    computations = 0
    real = package_uninstall._compute_leftovers

    def counting(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal computations
        computations += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(package_uninstall, "_compute_leftovers", counting)
    page = package_uninstall.handle_uninstall_status(limit=1)
    again = package_uninstall.handle_uninstall_status(limit=1)
    assert computations == 1
    assert page["leftovers"]["total"] == 2
    assert [item["path"] for item in page["leftovers"]["files"]] == [str(first)]
    assert again["leftovers"]["files"] == page["leftovers"]["files"]


def test_the_three_tools_register_with_their_contracts() -> None:
    """Registration: the check and the status are reads, the uninstall is
    the destructive one (task 4.3)."""
    assert package_uninstall.TOOL_NAMES == (
        "uninstall_packages_check",
        "uninstall_packages",
        "uninstall_status",
    )

    class FakeServer:
        def __init__(self) -> None:
            self.added: list[tuple[str, Any]] = []

        def add_tool(self, handler: Any, *, name: str, annotations: Any) -> None:
            self.added.append((name, annotations))

    server = FakeServer()
    package_uninstall.register(server)  # type: ignore[arg-type]
    table = dict(server.added)
    assert list(table) == list(package_uninstall.TOOL_NAMES)
    assert table["uninstall_packages_check"].read_only_hint is True
    assert table["uninstall_packages"].read_only_hint is False
    assert table["uninstall_packages"].destructive_hint is True
    assert table["uninstall_status"].read_only_hint is True
