"""Unit tests for the install run-state tracker (:mod:`mcp_gentoo.install_state`).

The tracker is pure in-memory state plus the PID file: the env seam redirects
the file, ``reset()`` isolates tests, and a live pid is simulated with the
test process's own pid (orphan detection) and an out-of-range pid (dead).
No Portage, no emerge, no threads beyond what the module itself owns.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from mcp_gentoo import install_state
from mcp_gentoo.config_updates import (
    ConfigUpdateSnapshot,
    ConfigUpdateSnapshotRow,
    ConfigUpdateSnapshotStatus,
)
from mcp_gentoo.install_state import (
    ActiveRun,
    BuildPhase,
    InstallRun,
    ProblemClass,
    RunKind,
    RunOutcome,
    RunState,
)
from mcp_gentoo.sync_state import NewsSnapshot, NewsSnapshotStatus

_DEAD_PID = 2**22 - 1  # above the kernel's pid_max: os.kill says ProcessLookupError


@pytest.fixture
def install_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Redirect the PID file to tmp and reset the tracker around each test."""
    monkeypatch.setenv(install_state.PID_FILE_ENV_VAR, str(tmp_path / "install.pid"))
    install_state.reset()
    yield
    install_state.reset()


def _claim(kind: RunKind = RunKind.INSTALL, pretend: bool = False) -> None:
    assert install_state.try_begin(kind, ("app-misc/hello",), pretend) is None


def test_try_begin_claims_the_slot(install_env: None) -> None:
    assert install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False) is None
    run = install_state.status()
    assert run is not None
    assert run.kind is RunKind.INSTALL
    assert run.targets == ("app-misc/hello",)
    assert run.pretend is False
    assert run.state is RunState.RESOLVING
    assert run.running
    assert run.merged == ()
    assert run.plan == ()


def test_try_begin_records_the_start_flags(install_env: None) -> None:
    flags = {
        "update": True,
        "deep": True,
        "newuse": True,
        "changed_use": False,
        "with_bdeps": False,
        "emptytree": False,
        "noreplace": True,
        "add_to_world": True,
    }
    assert install_state.try_begin(RunKind.UPDATE, ("@world",), False, flags) is None
    run = install_state.status()
    assert run is not None
    assert dict(run.flags) == flags
    # The run keeps its own copy: mutating the caller's mapping changes nothing.
    flags["update"] = False
    assert run.flags["update"] is True


def test_flags_default_to_empty(install_env: None) -> None:
    _claim()
    run = install_state.status()
    assert run is not None
    assert dict(run.flags) == {}


def test_try_begin_refuses_while_a_run_is_active(install_env: None) -> None:
    _claim()
    busy = install_state.try_begin(RunKind.UPDATE, ("world",), True)
    assert busy is not None
    assert isinstance(busy, ActiveRun)
    assert busy.kind is RunKind.INSTALL
    assert busy.targets == ("app-misc/hello",)
    assert busy.orphaned is False
    assert busy.pid is None


def test_try_begin_claims_an_uninstall_run(install_env: None) -> None:
    """The uninstall kind rides the same slot machinery (ADR 0025)."""
    assert (
        install_state.try_begin(RunKind.UNINSTALL, ("app-text/html2text-2.2.3-r1",), False) is None
    )
    run = install_state.status()
    assert run is not None
    assert run.kind is RunKind.UNINSTALL
    assert run.targets == ("app-text/html2text-2.2.3-r1",)
    assert run.pretend is False
    assert run.running


def test_busy_report_names_an_uninstall_holder(install_env: None) -> None:
    """A second start's refusal identifies the holding kind — the payload's
    ``kind`` is what tells the caller whether to poll install_status or
    uninstall_status."""
    assert (
        install_state.try_begin(RunKind.UNINSTALL, ("app-text/html2text-2.2.3-r1",), False) is None
    )
    busy = install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False)
    assert busy is not None
    assert busy.kind is RunKind.UNINSTALL
    assert busy.targets == ("app-text/html2text-2.2.3-r1",)


def test_try_begin_detects_an_orphan_pid_file(install_env: None) -> None:
    Path(install_state.pid_file_path()).write_text(f"{os.getpid()}\n", encoding="utf-8")
    busy = install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False)
    assert busy is not None
    assert busy.orphaned is True
    assert busy.pid == os.getpid()
    assert busy.kind is None
    assert install_state.is_running()


def test_dead_pid_file_is_not_an_orphan(install_env: None) -> None:
    Path(install_state.pid_file_path()).parent.mkdir(parents=True, exist_ok=True)
    Path(install_state.pid_file_path()).write_text(f"{_DEAD_PID}\n", encoding="utf-8")
    assert install_state.orphan_pid() is None
    assert not install_state.is_running()
    assert install_state.try_begin(RunKind.INSTALL, ("a/b",), False) is None


def test_record_spawned_writes_the_pid_file(install_env: None) -> None:
    _claim()
    install_state.record_spawned(os.getpid())
    assert Path(install_state.pid_file_path()).read_text(encoding="utf-8").strip() == str(
        os.getpid()
    )
    assert install_state.status() is not None
    assert install_state.status().pid == os.getpid()


def test_record_progress_updates_only_the_given_fields(install_env: None) -> None:
    _claim()
    install_state.record_progress(
        state=RunState.BUILDING, current_package="app-misc/hello-2.12.3", phase=BuildPhase.COMPILE
    )
    run = install_state.status()
    assert run is not None
    assert run.state is RunState.BUILDING
    assert run.current_package == "app-misc/hello-2.12.3"
    assert run.phase is BuildPhase.COMPILE
    install_state.record_progress(merged=("app-misc/hello-2.12.3",))
    run = install_state.status()
    assert run is not None
    assert run.merged == ("app-misc/hello-2.12.3",)
    assert run.current_package == "app-misc/hello-2.12.3"  # untouched


def test_record_progress_ignores_a_terminal_run(install_env: None) -> None:
    _claim()
    install_state.record_outcome(RunOutcome.COMPLETED)
    install_state.record_progress(current_package="late/noise", phase=BuildPhase.MERGE)
    run = install_state.status()
    assert run is not None
    assert run.current_package is None
    assert run.phase is None
    assert run.outcome is RunOutcome.COMPLETED


def test_clear_phase_resets_the_phase(install_env: None) -> None:
    _claim()
    install_state.record_progress(phase=BuildPhase.COMPILE)
    install_state.record_progress(current_package="dev-libs/foo-1.0", clear_phase=True)
    run = install_state.status()
    assert run is not None
    assert run.current_package == "dev-libs/foo-1.0"
    assert run.phase is None  # a new package never inherits the old phase


def test_record_outcome_completes_and_clears_the_pid_file(install_env: None) -> None:
    _claim()
    install_state.record_spawned(os.getpid())
    run = install_state.record_outcome(
        RunOutcome.COMPLETED,
        merged=("app-misc/hello-2.12.3",),
        plan=(("N", "app-misc/hello-2.12.3"),),
    )
    assert run is not None
    assert run.outcome is RunOutcome.COMPLETED
    assert run.merged == ("app-misc/hello-2.12.3",)
    assert run.plan == (("N", "app-misc/hello-2.12.3"),)
    assert run.finished_at is not None
    assert not Path(install_state.pid_file_path()).exists()
    assert not run.running


def test_the_first_terminal_transition_wins(install_env: None) -> None:
    _claim()
    install_state.record_cancelled()
    later = install_state.record_outcome(RunOutcome.FAILED, reason="too late")
    assert later is not None
    assert later.outcome is RunOutcome.CANCELLED
    assert later.reason is None


def test_record_outcome_without_a_run_clears_and_returns_none(install_env: None) -> None:
    assert install_state.record_outcome(RunOutcome.COMPLETED) is None


def test_record_news_rides_only_a_completed_real_run(install_env: None) -> None:
    snapshot = NewsSnapshot(status=NewsSnapshotStatus.UNREAD_NEWS, unread_total=3)
    _claim()
    install_state.record_news(snapshot)  # still running: dropped
    assert install_state.status().news is None
    install_state.record_outcome(RunOutcome.COMPLETED)
    install_state.record_news(snapshot)
    assert install_state.status().news is snapshot
    # A pretend run's completion never carries news.
    install_state.reset()
    _claim(pretend=True)
    install_state.record_outcome(RunOutcome.COMPLETED)
    install_state.record_news(snapshot)
    assert install_state.status().news is None


def test_record_config_updates_rides_only_a_completed_real_run(install_env: None) -> None:
    snapshot = ConfigUpdateSnapshot(
        status=ConfigUpdateSnapshotStatus.UPDATES_PENDING,
        rows=(ConfigUpdateSnapshotRow(path="/etc/x.conf", pending=1),),
    )
    _claim()
    install_state.record_config_updates(snapshot)  # still running: dropped
    assert install_state.status().config_updates is None
    install_state.record_outcome(RunOutcome.COMPLETED)
    install_state.record_config_updates(snapshot)
    assert install_state.status().config_updates is snapshot
    # A pretend run's completion never carries the snapshot.
    install_state.reset()
    _claim(pretend=True)
    install_state.record_outcome(RunOutcome.COMPLETED)
    install_state.record_config_updates(snapshot)
    assert install_state.status().config_updates is None
    # A failed run never carries it either — the guard is the outcome.
    install_state.reset()
    _claim()
    install_state.record_outcome(RunOutcome.FAILED)
    install_state.record_config_updates(snapshot)
    assert install_state.status().config_updates is None


def test_attach_journal_and_reference(install_env: None) -> None:
    _claim()
    install_state.attach_journal("2026.12.15_00.00.00.000", "12345")
    assert install_state.journal_reference() == ("2026.12.15_00.00.00.000", "12345")
    # Attach with no tracked run is dropped, not fatal.
    install_state.reset()
    install_state.attach_journal("2026.12.15_00.00.00.000", "999")
    assert install_state.journal_reference() is None


def test_elapsed_is_measured_to_now_while_running(install_env: None) -> None:
    _claim()
    run = install_state.status()
    assert run is not None
    assert run.elapsed is not None
    assert 0.0 <= run.elapsed < 5.0
    install_state.record_outcome(RunOutcome.COMPLETED)
    finished = install_state.status()
    assert finished is not None
    assert finished.elapsed is not None
    assert finished.elapsed >= 0.0


def test_work_dirs_accumulate_through_record_progress(install_env: None) -> None:
    _claim()
    install_state.record_progress(work_dir=("app-misc/hello-2.12.3", "/var/tmp/portage/x"))
    install_state.record_progress(work_dir=("dev-libs/foo-1.0", "/var/tmp/portage/y"))
    run = install_state.status()
    assert run is not None
    assert dict(run.work_dirs) == {
        "app-misc/hello-2.12.3": "/var/tmp/portage/x",
        "dev-libs/foo-1.0": "/var/tmp/portage/y",
    }


def test_problem_class_vocabulary_matches_the_spec(install_env: None) -> None:
    expected = {
        "fetch",
        "digest",
        "mask",
        "unstable",
        "live",
        "blocker",
        "use-change",
        "slot-conflict",
        "license",
        "compile",
        "configure",
        "sandbox",
        "test",
        "disk",
        "oom",
        "lock",
        "merge-collision",
        "unknown",
    }
    assert {str(member) for member in ProblemClass} == expected


def test_run_is_a_frozen_snapshot(install_env: None) -> None:
    _claim()
    run = install_state.status()
    assert isinstance(run, InstallRun)
    with pytest.raises(AttributeError):
        run.kind = RunKind.UPDATE  # type: ignore[misc]
    time.sleep(0)  # the module owns no timers; keep the import honest
