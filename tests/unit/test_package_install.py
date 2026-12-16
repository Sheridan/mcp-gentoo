"""Unit tests for the installation tool handlers (:mod:`mcp_gentoo.package_install`).

The runner's ``start_run`` is replaced with a capture, the Portage reads the
handlers make (atom validation, set existence, the emerge default options)
are replaced at their facade seams, and the state module runs for real under
the PID-file env seam — so no test needs Portage, emerge, or a Gentoo host.
The journal tests run inside the ``journal_session`` fixture.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from mcp_gentoo import install_runner, install_state, package_install, session_journal, sync_state
from mcp_gentoo.config_updates import (
    ConfigUpdateSnapshot,
    ConfigUpdateSnapshotRow,
    ConfigUpdateSnapshotStatus,
)
from mcp_gentoo.install_runner import RunRequest
from mcp_gentoo.install_state import (
    BuildPhase,
    ProblemClass,
    RunKind,
    RunOutcome,
    RunState,
)
from mcp_gentoo.sync_state import NewsSnapshot, NewsSnapshotStatus


@pytest.fixture
def install_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """PID-file redirect and tracker reset; the runner spawn is captured."""
    monkeypatch.setenv(install_state.PID_FILE_ENV_VAR, str(tmp_path / "install.pid"))
    install_state.reset()
    yield
    install_state.reset()


@pytest.fixture
def capture(monkeypatch: pytest.MonkeyPatch) -> list[RunRequest]:
    """Capture the claimed requests instead of spawning threads."""
    seen: list[RunRequest] = []
    monkeypatch.setattr(install_runner, "start_run", seen.append)
    monkeypatch.setattr(
        install_runner, "_kill_sequence", lambda pid: None
    )  # the kill thread never touches the host
    return seen


def _no_portage(monkeypatch: pytest.MonkeyPatch, *, opts: str | None = None) -> None:
    """Replace the handlers' Portage reads: every atom valid, every set real."""
    monkeypatch.setattr(package_install.portage_read, "is_valid_atom", lambda atom: True)
    monkeypatch.setattr(package_install.portage_read, "get_emerge_default_opts", lambda: opts)
    monkeypatch.setattr(package_install.portage_sets, "set_exists", lambda name: True)


# --- validation ------------------------------------------------------------------------


def test_empty_atoms_refused(install_env: None, capture: list[RunRequest]) -> None:
    result = package_install.handle_install_packages([])
    assert result["status"] == "invalid_atom"
    assert not capture


def test_invalid_atom_refused(install_env: None, capture: list[RunRequest]) -> None:
    result = package_install.handle_install_packages(["category/*"])
    assert result["status"] == "invalid_atom"
    assert result["atom"] == "category/*"
    assert not capture


def test_unknown_set_refused(install_env: None, capture: list[RunRequest]) -> None:
    result = package_install.handle_install_updates("no_such_set")
    assert result["status"] == "invalid_set"
    assert result["set"] == "no_such_set"
    assert not capture


# --- the guard order ---------------------------------------------------------------------


@pytest.mark.usefixtures("journal_session")
def test_real_start_without_a_session_is_refused(
    install_env: None, capture: list[RunRequest], monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_portage(monkeypatch)
    # journal_session opened one; close it to exercise the gate.
    session = session_journal.current_session()
    assert session is not None
    session_journal.close_session(session)
    result = package_install.handle_install_packages(["app-misc/hello"])
    assert result["status"] == session_journal.NO_ACTIVE_SESSION
    assert not capture


def test_pretend_starts_without_a_session(
    install_env: None, capture: list[RunRequest], monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_portage(monkeypatch)
    result = package_install.handle_install_packages(["app-misc/hello"], pretend=True)
    assert result["status"] == "started"
    assert result["pretend"] is True
    assert capture[0].pretend is True


@pytest.mark.usefixtures("journal_session")
def test_sync_in_progress_refuses_the_start(
    install_env: None, capture: list[RunRequest], monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_portage(monkeypatch)
    monkeypatch.setattr(
        package_install.sync_state,
        "guard_response",
        lambda: {"status": sync_state.SYNC_IN_PROGRESS, "reason": "a sync runs"},
    )
    result = package_install.handle_install_packages(["app-misc/hello"])
    assert result["status"] == "sync_in_progress"
    assert not capture


# --- the jobs gate -------------------------------------------------------------------------


def test_parallel_jobs_detection_is_pure() -> None:
    assert not package_install._parallel_jobs_in(None)
    assert not package_install._parallel_jobs_in("")
    assert not package_install._parallel_jobs_in("--verbose --color=n")
    assert not package_install._parallel_jobs_in("--jobs=1")
    assert package_install._parallel_jobs_in("--jobs=8")
    assert package_install._parallel_jobs_in("-j4")
    assert package_install._parallel_jobs_in("--jobs")  # bare: unbounded
    assert package_install._parallel_jobs_in("-j")
    assert package_install._parallel_jobs_in("--jobs 4")
    assert not package_install._parallel_jobs_in("--jobs 1")
    assert package_install._parallel_jobs_in("--getbinpkg --jobs=2 --verbose")


@pytest.mark.usefixtures("journal_session")
def test_parallel_jobs_refuse_the_start_with_remediation(
    install_env: None, capture: list[RunRequest], monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_portage(monkeypatch, opts="--getbinpkg --jobs=8")
    result = package_install.handle_install_packages(["app-misc/hello"])
    assert result["status"] == "parallel_jobs_unsupported"
    assert "--jobs=1" in result["reason"]
    assert "Ask the operator" in result["reason"]
    assert not capture


@pytest.mark.usefixtures("journal_session")
def test_pretend_is_exempt_from_the_jobs_gate(
    install_env: None, capture: list[RunRequest], monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_portage(monkeypatch, opts="--jobs=8")
    result = package_install.handle_install_packages(["app-misc/hello"], pretend=True)
    assert result["status"] == "started"
    assert len(capture) == 1


# --- the slot --------------------------------------------------------------------------------


@pytest.mark.usefixtures("journal_session")
def test_second_start_refuses_with_install_in_progress(
    install_env: None, capture: list[RunRequest], monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_portage(monkeypatch)
    assert package_install.handle_install_packages(["app-misc/hello"])["status"] == "started"
    result = package_install.handle_install_updates("world")
    assert result["status"] == "install_in_progress"
    assert result["kind"] == "install"
    assert result["targets"] == ["app-misc/hello"]
    assert len(capture) == 1


def test_orphan_occupancy_refuses_with_the_pid(
    install_env: None, capture: list[RunRequest], monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_portage(monkeypatch)
    Path(install_state.pid_file_path()).parent.mkdir(parents=True, exist_ok=True)
    Path(install_state.pid_file_path()).write_text(f"{os.getpid()}\n", encoding="utf-8")
    result = package_install.handle_install_packages(["app-misc/hello"], pretend=True)
    assert result["status"] == "install_in_progress"
    assert result["orphaned"] is True
    assert result["pid"] == os.getpid()
    assert not capture


# --- the started payloads and the request mapping -------------------------------------------


@pytest.mark.usefixtures("journal_session")
def test_install_started_maps_the_request_and_journals_deferred(
    install_env: None, capture: list[RunRequest], monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_portage(monkeypatch)
    result = package_install.handle_install_packages(
        ["app-misc/hello", "dev-libs/foo"], add_to_world=False, noreplace=False
    )
    assert result["status"] == "started"
    assert result["kind"] == "install"
    assert result["targets"] == ["app-misc/hello", "dev-libs/foo"]
    assert result["add_to_world"] is False
    assert result["noreplace"] is False
    request = capture[0]
    assert request.kind is RunKind.INSTALL
    assert request.targets == ("app-misc/hello", "dev-libs/foo")
    assert request.add_to_world is False
    assert request.noreplace is False
    entries = _journal_entries()
    deferred = [entry for entry in entries.values() if entry["tool"] == "install_packages"]
    assert len(deferred) == 1
    assert deferred[0]["finished"] is False


@pytest.mark.usefixtures("journal_session")
def test_update_started_maps_typed_flags_and_set(
    install_env: None, capture: list[RunRequest], monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_portage(monkeypatch)
    result = package_install.handle_install_updates(
        "@world", deep=True, changed_use=True, with_bdeps=True
    )
    assert result["status"] == "started"
    assert result["kind"] == "update"
    request = capture[0]
    assert request.kind is RunKind.UPDATE
    assert request.targets == ("world",)  # the @ prefix normalized
    assert (request.deep, request.changed_use, request.with_bdeps) == (True, True, True)
    assert request.emptytree is False


@pytest.mark.usefixtures("journal_session")
def test_emptytree_flows_to_the_request(
    install_env: None, capture: list[RunRequest], monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_portage(monkeypatch)
    package_install.handle_install_updates("world", emptytree=True)
    assert capture[0].emptytree is True


@pytest.mark.usefixtures("journal_session")
def test_the_emptytree_description_carries_the_operator_gate() -> None:
    description = package_install.handle_install_updates.__doc__ or ""
    assert "explicit operator command" in description
    assert package_install.handle_cancel_install.__doc__ is not None
    assert "explicit operator command" in (package_install.handle_cancel_install.__doc__ or "")


# --- install_status payloads ------------------------------------------------------------------


def test_status_idle_before_any_run(install_env: None) -> None:
    result = package_install.handle_install_status()
    assert result["status"] == "idle"


def test_status_orphaned_from_the_pid_file(install_env: None) -> None:
    Path(install_state.pid_file_path()).parent.mkdir(parents=True, exist_ok=True)
    Path(install_state.pid_file_path()).write_text(f"{os.getpid()}\n", encoding="utf-8")
    result = package_install.handle_install_status()
    assert result["status"] == "orphaned"
    assert result["pid"] == os.getpid()


def test_status_idle_while_an_uninstall_run_holds_the_slot(install_env: None) -> None:
    # The slot's `merged` field carries the unmerged packages for an
    # uninstall run — install_status must not report them as a merged list.
    install_state.try_begin(RunKind.UNINSTALL, ("app-misc/hello",), False)
    install_state.record_outcome(RunOutcome.COMPLETED, merged=("app-misc/hello-2.12.3",))
    result = package_install.handle_install_status()
    assert result["status"] == "idle"
    assert "uninstall_status" in result["reason"]
    assert "merged" not in result
    assert "kind" not in result


def test_status_idle_while_an_uninstall_run_is_running(install_env: None) -> None:
    install_state.try_begin(RunKind.UNINSTALL, ("app-misc/hello",), False)
    install_state.record_progress(state=RunState.UNMERGING, current_package="app-misc/hello-2.12.3")
    result = package_install.handle_install_status()
    assert result["status"] == "idle"
    assert "state" not in result


def test_status_running_reports_package_and_phase(install_env: None) -> None:
    install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False)
    install_state.record_progress(
        state=RunState.BUILDING,
        current_package="app-misc/hello-2.12.3",
        phase=BuildPhase.COMPILE,
    )
    result = package_install.handle_install_status()
    assert result["status"] == "running"
    assert result["state"] == "building"
    assert result["current_package"] == "app-misc/hello-2.12.3"
    assert result["phase"] == "compile"
    assert result["kind"] == "install"


def test_status_running_degrades_to_unknown(install_env: None) -> None:
    install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False)
    result = package_install.handle_install_status()
    assert result["status"] == "running"
    assert result["state"] == "resolving"
    assert result["current_package"] == "unknown"
    assert result["phase"] == "unknown"


def test_status_completed_carries_merged_and_news(install_env: None) -> None:
    install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False)
    install_state.record_outcome(RunOutcome.COMPLETED, merged=("app-misc/hello-2.12.3",))
    install_state.record_news(NewsSnapshot(status=NewsSnapshotStatus.UNREAD_NEWS, unread_total=2))
    result = package_install.handle_install_status()
    assert result["status"] == "completed"
    assert result["merged"] == ["app-misc/hello-2.12.3"]
    assert result["news"]["status"] == "unread_news"
    assert result["news"]["unread_total"] == 2
    # A run whose snapshot was never recorded degrades honestly.
    assert result["config_updates"]["status"] == "unavailable"
    assert "no config-updates snapshot" in result["config_updates"]["reason"]
    assert result["started_at"].endswith("Z")


def test_status_completed_carries_the_config_updates_snapshot(install_env: None) -> None:
    install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False)
    install_state.record_outcome(RunOutcome.COMPLETED, merged=("app-misc/hello-2.12.3",))
    install_state.record_config_updates(
        ConfigUpdateSnapshot(
            status=ConfigUpdateSnapshotStatus.UPDATES_PENDING,
            rows=(
                ConfigUpdateSnapshotRow(path="/etc/ssh/sshd_config", pending=1),
                ConfigUpdateSnapshotRow(path="/etc/mcgtest.conf", pending=2),
            ),
        )
    )

    result = package_install.handle_install_status()

    assert result["status"] == "completed"
    block = result["config_updates"]
    assert block["status"] == "updates_pending"
    assert block["pending_total"] == 3
    assert block["by_path"] == [
        {"path": "/etc/ssh/sshd_config", "pending": 1},
        {"path": "/etc/mcgtest.conf", "pending": 2},
    ]
    # The reason carries the values-vs-format rule and points at the tools.
    assert "before the update" in block["reason"]
    assert "list_config_files_updates" in block["reason"]
    assert "update_package_configuration" in block["reason"]


def test_status_completed_config_updates_quiet_and_unavailable(install_env: None) -> None:
    install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False)
    install_state.record_outcome(RunOutcome.COMPLETED, merged=("app-misc/hello-2.12.3",))
    install_state.record_config_updates(
        ConfigUpdateSnapshot(status=ConfigUpdateSnapshotStatus.NO_UPDATES_PENDING)
    )

    result = package_install.handle_install_status()

    block = result["config_updates"]
    assert block["status"] == "no_updates_pending"
    assert block["pending_total"] == 0
    assert block["by_path"] == []
    assert "no pending config updates" in block["reason"]

    # An unavailable snapshot degrades with its reason; the run stays completed.
    install_state.reset()
    install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False)
    install_state.record_outcome(RunOutcome.COMPLETED, merged=("app-misc/hello-2.12.3",))
    install_state.record_config_updates(
        ConfigUpdateSnapshot(
            status=ConfigUpdateSnapshotStatus.UNAVAILABLE, reason="the scan failed"
        )
    )

    result = package_install.handle_install_status()

    assert result["status"] == "completed"
    block = result["config_updates"]
    assert block["status"] == "unavailable"
    assert block["reason"] == "the scan failed"


def test_status_completed_pretend_carries_the_plan(install_env: None) -> None:
    install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), True)
    install_state.record_outcome(
        RunOutcome.COMPLETED,
        plan=(
            {"source": "ebuild", "cpv": "app-misc/hello-2.12.3", "new": True, "symbols": "N"},
            {"source": "binary", "cpv": "dev-libs/foo-1.0", "update": True, "symbols": "gU"},
        ),
        blocks=({"source": "blocks", "text": "<x/y:1 (is soft blocking z)", "unresolved": False},),
        totals={
            "packages": 2,
            "counts": {"upgrades": 1},
            "size_of_downloads": "1 MiB",
            "size_kib": 1024,
        },
        resolution={"seconds": 1.5, "backtrack": 0, "max_backtrack": 20},
        notes=("!!! Problems have been detected with your world file",),
        news_notices=("* IMPORTANT: 2 news items need reading for repository 'gentoo'.",),
    )
    result = package_install.handle_install_status()
    assert result["status"] == "completed"
    assert result["pretend"] is True
    assert result["plan"] == [
        {"source": "ebuild", "cpv": "app-misc/hello-2.12.3", "new": True, "symbols": "N"},
        {"source": "binary", "cpv": "dev-libs/foo-1.0", "update": True, "symbols": "gU"},
    ]
    assert result["blocks"][0]["text"].startswith("<x/y:1")
    assert result["totals"]["packages"] == 2
    assert result["resolution"]["seconds"] == 1.5
    assert result["notes"] == ["!!! Problems have been detected with your world file"]
    assert result["news_notices"]
    assert "news" not in result
    assert "config_updates" not in result


def test_status_failed_classifies_with_next_steps(install_env: None) -> None:
    install_state.try_begin(RunKind.INSTALL, ("mcgtest/mcgtest-fail",), False)
    install_state.record_progress(phase=BuildPhase.COMPILE)
    install_state.record_outcome(
        RunOutcome.FAILED,
        problem_class=ProblemClass.COMPILE,
        failed_package="mcgtest/mcgtest-fail-1.0",
        reason="* ERROR: mcgtest/mcgtest-fail-1.0 failed (compile phase):",
    )
    result = package_install.handle_install_status()
    assert result["status"] == "failed"
    assert result["problem_class"] == "compile"
    assert result["failed_package"] == "mcgtest/mcgtest-fail-1.0"
    assert result["phase"] == "compile"
    assert "package_install_work_files" in result["next_step"]


def test_status_failed_resolution_points_at_the_reason(install_env: None) -> None:
    install_state.try_begin(RunKind.INSTALL, ("mcgtest/mcgtest-mask",), False)
    install_state.record_outcome(
        RunOutcome.FAILED,
        problem_class=ProblemClass.MASK,
        reason="- mcgtest/mcgtest-mask-1.0 (masked by: package.mask)",
    )
    result = package_install.handle_install_status()
    assert result["status"] == "failed"
    assert result["problem_class"] == "mask"
    assert result["failed_package"] is None
    assert "resolution" in result["next_step"]


def test_status_cancelled_explains_the_restart(install_env: None) -> None:
    install_state.try_begin(RunKind.UPDATE, ("world",), False)
    install_state.record_cancelled()
    result = package_install.handle_install_status()
    assert result["status"] == "cancelled"
    assert "restarting" in result["reason"]


# --- cancel_install ----------------------------------------------------------------------------


def test_cancel_without_a_run_reports_it(install_env: None) -> None:
    result = package_install.handle_cancel_install()
    assert result["status"] == "no_active_run"


# --- list_packages_updates: the planning query --------------------------------------------------


def test_list_query_starts_without_a_session(
    install_env: None, capture: list[RunRequest], monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_portage(monkeypatch)
    result = package_install.handle_list_packages_updates("world")
    assert result["status"] == "started"
    assert result["kind"] == "update"
    assert result["targets"] == ["world"]
    assert result["pretend"] is True
    request = capture[0]
    assert request.kind is RunKind.UPDATE
    assert request.pretend is True
    assert request.targets == ("world",)
    # The canonical update scope is the default (design decision 18).
    assert request.deep is True
    assert request.changed_use is True
    assert request.with_bdeps is False
    assert request.emptytree is False


def test_list_query_flags_can_narrow_the_scope(
    install_env: None, capture: list[RunRequest], monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_portage(monkeypatch)
    package_install.handle_list_packages_updates("world", deep=False, changed_use=False)
    request = capture[0]
    assert request.deep is False
    assert request.changed_use is False


def test_list_query_maps_the_typed_flags(
    install_env: None, capture: list[RunRequest], monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_portage(monkeypatch)
    package_install.handle_list_packages_updates(
        "@selected", deep=True, changed_use=True, with_bdeps=True, emptytree=True
    )
    request = capture[0]
    assert request.targets == ("selected",)
    assert (request.deep, request.changed_use, request.with_bdeps, request.emptytree) == (
        True,
        True,
        True,
        True,
    )


def test_list_query_refuses_an_unknown_set(
    install_env: None, capture: list[RunRequest], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(package_install.portage_sets, "set_exists", lambda name: False)
    result = package_install.handle_list_packages_updates("nope")
    assert result["status"] == "invalid_set"
    assert not capture


def test_list_query_is_exempt_from_the_jobs_gate(
    install_env: None, capture: list[RunRequest], monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_portage(monkeypatch, opts="--jobs=8")
    result = package_install.handle_list_packages_updates("world")
    assert result["status"] == "started"  # nothing merges — the gate does not apply


def test_list_query_refuses_during_an_active_run(
    install_env: None, capture: list[RunRequest], monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_portage(monkeypatch)
    busy = package_install.handle_install_packages(["app-misc/hello"], pretend=True)
    assert busy["status"] == "started"
    result = package_install.handle_list_packages_updates("world")
    assert result["status"] == "install_in_progress"
    assert len(capture) == 1


def test_list_query_is_registered_read_only() -> None:
    table = dict((name, annotations) for name, _, annotations in package_install._TOOL_HANDLERS)
    assert "list_packages_updates" in package_install.TOOL_NAMES
    assert table["list_packages_updates"].read_only_hint is True
    assert table["list_packages_updates"].destructive_hint is not True


def test_cancel_reports_the_terminated_pid(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(install_runner, "cancel_active", lambda: (True, 4242))
    result = package_install.handle_cancel_install()
    assert result["status"] == "cancelled"
    assert result["pid"] == 4242


def _journal_entries() -> dict[str, Any]:
    session = session_journal.current_session()
    assert session is not None
    import json

    raw = (session_journal.journal_root() / session / session_journal.CALLS_FILE).read_text(
        encoding="utf-8"
    )
    entries: dict[str, Any] = json.loads(raw)
    return entries
