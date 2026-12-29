"""Unit tests for the install runner (:mod:`mcp_gentoo.install_runner`).

``_spawn`` is replaced with a fake process whose stdout is a feed of real
captured emerge lines (the fixtures under
``tests/integration/fixtures/emerge-output/`` — traps 48–56), so no test
needs emerge, a network, or Portage. ``_count_news`` is stubbed; the kill
seams are recorded. The journal-finalization tests run inside the
``journal_session`` fixture so the deferred record is real.
"""

from __future__ import annotations

import io
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from mcp_gentoo import install_runner, install_state, session_journal
from mcp_gentoo.config_updates import ConfigUpdateSnapshot, ConfigUpdateSnapshotStatus
from mcp_gentoo.install_runner import RunRequest, build_command, classify, strip_ansi
from mcp_gentoo.install_state import (
    ProblemClass,
    RunKind,
    RunOutcome,
)
from mcp_gentoo.sync_state import NewsSnapshot, NewsSnapshotStatus

_NO_NEWS = NewsSnapshot(status=NewsSnapshotStatus.NO_UNREAD_NEWS)
_NO_CONFIGS = ConfigUpdateSnapshot(status=ConfigUpdateSnapshotStatus.NO_UPDATES_PENDING)

# --- captured output fragments (fixtures/emerge-output, ANSI stripped) -------------

SUCCESS_LINES = [
    ">>> Verifying ebuild manifests",
    '[ebuild  N     ] app-misc/hello-2.12.3  USE="nls"',
    ">>> Emerging (1 of 1) app-misc/hello-2.12.3::gentoo",
    ">>> Unpacking source...",
    ">>> Source prepared.",
    ">>> Configuring source in /var/tmp/portage/app-misc/hello-2.12.3/work/hello-2.12.3 ...",
    ">>> Source configured.",
    ">>> Compiling source in /var/tmp/portage/app-misc/hello-2.12.3/work/hello-2.12.3 ...",
    ">>> Install app-misc/hello-2.12.3 into /var/tmp/portage/app-misc/hello-2.12.3/image",
    ">>> Installing (1 of 1) app-misc/hello-2.12.3::gentoo",
    '>>> Recording app-misc/hello in "world" favorites file...',
    ">>> Completed (1 of 1) app-misc/hello-2.12.3::gentoo",
]

COMPILE_FAIL_LINES = [
    ">>> Emerging (1 of 1) mcgtest/mcgtest-fail-1.0::mcgtest",
    "\x1b[31;01m*\x1b[0m \x1b[39;49;00mERROR: mcgtest/mcgtest-fail-1.0::mcgtest failed (compile phase):",
    " *   simulated compile failure (mcgtest)",
    " * The complete build log is located at "
    "'/var/tmp/portage/mcgtest/mcgtest-fail-1.0/temp/build.log'.",
    " * The ebuild environment file is located at "
    "'/var/tmp/portage/mcgtest/mcgtest-fail-1.0/temp/environment'.",
    " * Working directory: '/var/tmp/portage/mcgtest/mcgtest-fail-1.0'",
]

MASK_LINES = [
    '!!! All ebuilds that could satisfy "mcgtest/mcgtest-mask" have been masked.',
    "!!! One of the following masked packages is required to complete your request:",
    "- mcgtest/mcgtest-mask-1.0::mcgtest (masked by: package.mask)",
]

KEYWORD_LINES = [
    '!!! All ebuilds that could satisfy "mcgtest/mcgtest-keyword" have been masked.',
    "- mcgtest/mcgtest-keyword-1.0::mcgtest (masked by: missing keyword)",
]

CORRUPTION_LINES = [
    '!!! All ebuilds that could satisfy "mcgtest/mcgtest-fail" have been masked.',
    "- mcgtest/mcgtest-fail-1.0::mcgtest (masked by: corruption)",
]

BLOCKER_LINES = [
    '[blocks B      ] app-misc/hello ("app-misc/hello" is hard blocking '
    "mcgtest/mcgtest-blocker-1.0)",
    " * Error: The above package list contains packages which cannot be",
    " * installed at the same time on the same system.",
]

FETCH_FAIL_LINES = [
    ">>> Emerging (1 of 1) mcgtest/mcgtest-fetch-1.0::mcgtest",
    "Connecting to 127.0.0.1:1... failed: Connection refused.",
    "!!! Couldn't download 'mcgtest-nothing.tar.gz'. Aborting.",
    ">>> Failed to emerge mcgtest/mcgtest-fetch-1.0, Log file:",
    ">>>  '/var/tmp/portage/mcgtest/mcgtest-fetch-1.0/temp/build.log'",
]

DIGEST_LINES = [
    ">>> Emerging (1 of 1) mcgtest/mcgtest-digest-1.0::mcgtest",
    "Refetching... File renamed to "
    "'/var/cache/distfiles/mcgtest-nothing.tar.gz._checksum_failure_.fylr2e9t'",
    "2026-12-14 23:17:11 ERROR 404: Not Found.",
    "!!! Couldn't download 'mcgtest-nothing.tar.gz'. Aborting.",
]

SANDBOX_LINES = [
    ">>> Emerging (1 of 1) mcgtest/mcgtest-sandbox-1.0::mcgtest",
    "\x1b[31;01m*\x1b[0m \x1b[31;01mACCESS DENIED\x1b[0m:  open_wr_creat:      "
    "/usr/local/mcgtest-forbidden",
    "* ERROR: mcgtest/mcgtest-sandbox-1.0::mcgtest failed (install phase):",
]


class FakeProcess:
    """Stands in for ``subprocess.Popen``: pid, return code, fed stdout."""

    def __init__(self, pid: int, returncode: int, lines: list[str] | None = None) -> None:
        self.pid = pid
        self.returncode = returncode
        self.stdout = io.BytesIO(b"".join(line.encode("utf-8") + b"\n" for line in lines or []))

    def wait(self) -> int:
        return self.returncode


@pytest.fixture
def install_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """PID-file redirect, tracker reset, and the news/config stubs for every test."""
    monkeypatch.setenv(install_state.PID_FILE_ENV_VAR, str(tmp_path / "install.pid"))
    install_state.reset()
    monkeypatch.setattr(install_runner, "_count_news", lambda: _NO_NEWS)
    monkeypatch.setattr(install_runner, "_scan_config_updates", lambda: _NO_CONFIGS)
    yield
    install_state.reset()


def _install_request(**overrides: Any) -> RunRequest:
    defaults: dict[str, Any] = {"kind": RunKind.INSTALL, "targets": ("app-misc/hello",)}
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


# --- build_command: the contract-fixed argv -----------------------------------------


def test_build_command_install_defaults() -> None:
    assert build_command(_install_request()) == [
        "emerge",
        "--color=n",
        "--keep-going=n",
        "--noreplace",
        "app-misc/hello",
    ]


def test_build_command_never_carries_jobs_or_default_opts_overrides() -> None:
    for request in (
        _install_request(),
        _install_request(noreplace=False, add_to_world=False),
        _install_request(pretend=True),
        RunRequest(kind=RunKind.UPDATE, targets=("@world",), pretend=False),
        RunRequest(
            kind=RunKind.UPDATE,
            targets=("@world",),
            pretend=True,
            deep=True,
            changed_use=True,
            with_bdeps=True,
            emptytree=True,
        ),
        RunRequest(kind=RunKind.UNINSTALL, targets=("app-text/html2text-2.2.3-r1",)),
    ):
        command = build_command(request)
        assert not any(token.startswith("--jobs") or token == "-j" for token in command)
        assert "--ignore-default-opts" not in command
        assert "--keep-going=n" in command  # the fail-fast invariant, always


def test_build_command_unmerge_maps_the_concrete_targets() -> None:
    """The uninstall argv is `--unmerge` plus the verbatim concrete atoms —
    the slot-qualified forms the check resolved, so the run acts on exactly
    what the operator approved (ADR 0025)."""
    request = RunRequest(
        kind=RunKind.UNINSTALL,
        targets=("app-text/html2text-2.2.3-r1", "dev-java/openjdk-bin:25"),
        pretend=False,
    )
    assert build_command(request) == [
        "emerge",
        "--color=n",
        "--keep-going=n",
        "--unmerge",
        "app-text/html2text-2.2.3-r1",
        "dev-java/openjdk-bin:25",
    ]


def test_build_command_install_flag_matrix() -> None:
    assert "--noreplace" not in build_command(_install_request(noreplace=False))
    assert "--oneshot" in build_command(_install_request(add_to_world=False))
    assert "--oneshot" not in build_command(_install_request(add_to_world=True))
    assert build_command(_install_request(pretend=True))[3] == "--pretend"


def test_build_command_update_maps_typed_flags() -> None:
    base = RunRequest(kind=RunKind.UPDATE, targets=("@world",), pretend=False)
    assert build_command(base) == ["emerge", "--color=n", "--keep-going=n", "--update", "@world"]
    full = RunRequest(
        kind=RunKind.UPDATE,
        targets=("@world",),
        pretend=True,
        update=True,
        deep=True,
        newuse=True,
        changed_use=True,
        with_bdeps=True,
        emptytree=True,
    )
    # The pretend command carries --verbose: verbosity 3 is the only level
    # that prints the merge list with the slots, sizes, and markers the
    # planning report carries (design decision 17).
    assert build_command(full) == [
        "emerge",
        "--color=n",
        "--keep-going=n",
        "--pretend",
        "--verbose",
        "--update",
        "--deep",
        "--newuse",
        "--changed-use",
        "--with-bdeps=y",
        "--emptytree",
        "@world",
    ]
    plain = RunRequest(kind=RunKind.INSTALL, targets=("app-misc/hello",), pretend=True)
    assert build_command(plain) == [
        "emerge",
        "--color=n",
        "--keep-going=n",
        "--pretend",
        "--verbose",
        "--noreplace",
        "app-misc/hello",
    ]
    real = RunRequest(kind=RunKind.INSTALL, targets=("app-misc/hello",), pretend=False)
    assert "--verbose" not in build_command(real)


def test_build_command_update_under_install_drops_noreplace() -> None:
    """``--update`` implies ``--selective``: ``--noreplace`` is moot and
    omitted; the scope flags ride the same assembly on either kind."""
    command = build_command(
        RunRequest(
            kind=RunKind.INSTALL,
            targets=("app-misc/hello",),
            update=True,
            deep=True,
            newuse=True,
        )
    )
    assert command == [
        "emerge",
        "--color=n",
        "--keep-going=n",
        "--update",
        "--deep",
        "--newuse",
        "app-misc/hello",
    ]


def test_build_command_scope_flags_map_on_the_install_path() -> None:
    command = build_command(
        RunRequest(kind=RunKind.INSTALL, targets=("app-misc/hello",), changed_use=True)
    )
    assert "--changed-use" in command
    assert "--update" not in command
    assert "--noreplace" in command  # no update: the install default stands


def test_build_command_oneshot_applies_to_both_merge_kinds() -> None:
    assert "--oneshot" in build_command(
        RunRequest(kind=RunKind.UPDATE, targets=("@world",), update=True, add_to_world=False)
    )
    assert "--oneshot" not in build_command(
        RunRequest(kind=RunKind.UPDATE, targets=("@world",), update=True)
    )


def test_build_command_targets_pass_through_verbatim() -> None:
    """The handler normalizes: sets keep their ``@`` prefix, atoms stay
    bare; the builder never prefixes ``@`` itself (design decision 5)."""
    command = build_command(
        RunRequest(kind=RunKind.UPDATE, targets=("@world", "app-misc/hello"), update=True)
    )
    assert command[-2:] == ["@world", "app-misc/hello"]


# --- the run body: success ----------------------------------------------------------


def test_run_completed_records_merged_plan_and_news(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _feed(monkeypatch, 0, SUCCESS_LINES)
    install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False)
    install_runner._run(_install_request())
    run = install_state.status()
    assert run is not None
    assert run.outcome is RunOutcome.COMPLETED
    assert run.merged == ("app-misc/hello-2.12.3",)
    # The merge-list line parses into the enriched plan shape.
    assert len(run.plan) == 1
    entry = run.plan[0]
    assert entry["source"] == "ebuild"
    assert entry["new"] is True
    assert entry["cpv"] == "app-misc/hello-2.12.3"
    assert entry["variables"]["USE"] == "nls"
    assert run.news is _NO_NEWS
    assert run.config_updates is _NO_CONFIGS
    assert not Path(install_state.pid_file_path()).exists()


def test_run_pretend_feeds_the_plan_capture(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = [
        "Dependency resolution took 6.24 s (backtrack: 0/20).",
        '[ebuild     U  ] sys-libs/glibc-2.43-r8:2.2::gentoo [2.43-r7:2.2::gentoo] USE="cet -doc" 20021 KiB',
        '[blocks b      ] <dev-qt/qtsvg-6.12.1:6 ("<dev-qt/qtsvg-6.12.1:6" is soft blocking dev-qt/qtbase-6.12.1-r2)',
        "Total: 1 package (1 upgrade), Size of downloads: 20 MiB",
    ]
    _feed(monkeypatch, 0, lines)
    install_state.try_begin(RunKind.UPDATE, ("world",), True)
    install_runner._run(_install_request(kind=RunKind.UPDATE, targets=("world",), pretend=True))
    run = install_state.status()
    assert run is not None
    assert run.outcome is RunOutcome.COMPLETED
    assert run.resolution == {"seconds": 6.24, "backtrack": 0, "max_backtrack": 20}
    assert len(run.plan) == 1
    entry = run.plan[0]
    assert entry["cpv"] == "sys-libs/glibc-2.43-r8"
    assert entry["slot"] == "2.2"
    assert entry["repository"] == "gentoo"
    assert entry["update"] is True
    assert entry["size_kib"] == 20021
    assert entry["old"][0]["cpv"] == "sys-libs/glibc-2.43-r7"
    assert len(run.blocks) == 1
    assert run.totals is not None
    assert run.totals["packages"] == 1
    assert run.totals["size_of_downloads"] == "20 MiB"


def test_a_new_package_does_not_inherit_the_previous_phase(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = [
        ">>> Emerging (1 of 2) a/a-1.0::gentoo",
        ">>> Compiling source in /var/tmp/portage/a/a-1.0/work/a-1.0 ...",
        ">>> Completed (1 of 2) a/a-1.0::gentoo",
        ">>> Emerging (2 of 2) b/b-1.0::gentoo",
        ">>> Completed (2 of 2) b/b-1.0::gentoo",
    ]
    _feed(monkeypatch, 0, lines)
    install_state.try_begin(RunKind.INSTALL, ("a/a", "b/b"), False)
    install_runner._run(_install_request(targets=("a/a", "b/b")))
    run = install_state.status()
    assert run is not None
    assert run.outcome is RunOutcome.COMPLETED
    assert run.merged == ("a/a-1.0", "b/b-1.0")
    assert run.current_package == "b/b-1.0"
    assert run.phase is None  # the second Emerging cleared the first's phase


def test_run_pretend_completed_carries_no_news(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _feed(monkeypatch, 0, SUCCESS_LINES)
    install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), True)
    install_runner._run(_install_request(pretend=True))
    run = install_state.status()
    assert run is not None
    assert run.outcome is RunOutcome.COMPLETED
    assert run.news is None  # pretend never counts news
    assert run.config_updates is None  # pretend never scans config updates


# --- the run body: classified failures ----------------------------------------------


def _failed_run(monkeypatch: pytest.MonkeyPatch, lines: list[str], **req: Any):
    _feed(monkeypatch, 1, lines)
    install_state.try_begin(
        req.pop("kind", RunKind.INSTALL), ("app-misc/hello",), req.pop("pretend", False)
    )
    install_runner._run(_install_request(**req))
    run = install_state.status()
    assert run is not None
    assert run.outcome is RunOutcome.FAILED
    return run


def test_run_compile_failure_classifies_from_the_ansi_marker(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _failed_run(monkeypatch, COMPILE_FAIL_LINES)
    assert run.problem_class is ProblemClass.COMPILE
    assert run.failed_package == "mcgtest/mcgtest-fail-1.0"
    assert run.reason is not None
    assert "failed (compile phase)" in run.reason
    assert "\x1b" not in run.reason  # the ANSI was stripped
    # The crash-summary lines fed the work-directory map.
    assert dict(run.work_dirs) == {
        "mcgtest/mcgtest-fail-1.0": "/var/tmp/portage/mcgtest/mcgtest-fail-1.0"
    }


def test_run_mask_failure_is_resolution_phase_without_a_package(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _failed_run(monkeypatch, MASK_LINES)
    assert run.problem_class is ProblemClass.MASK
    assert run.failed_package is None
    assert run.reason is not None
    assert "masked by: package.mask" in run.reason


def test_run_keyword_mask_classifies_unstable(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _failed_run(monkeypatch, KEYWORD_LINES)
    assert run.problem_class is ProblemClass.UNSTABLE
    assert run.failed_package is None


def test_run_corruption_mask_classifies_digest(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _failed_run(monkeypatch, CORRUPTION_LINES)
    assert run.problem_class is ProblemClass.DIGEST


def test_run_blocker_classifies_without_a_package(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _failed_run(monkeypatch, BLOCKER_LINES)
    assert run.problem_class is ProblemClass.BLOCKER
    assert run.failed_package is None


def test_run_fetch_failure_names_the_failed_package(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _failed_run(monkeypatch, FETCH_FAIL_LINES)
    assert run.problem_class is ProblemClass.FETCH
    assert run.failed_package == "mcgtest/mcgtest-fetch-1.0"


def test_digest_markers_beat_the_fetch_errors_they_produce(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _failed_run(monkeypatch, DIGEST_LINES)
    assert run.problem_class is ProblemClass.DIGEST  # trap 52: not FETCH


def test_run_sandbox_failure_classifies_sandbox(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _failed_run(monkeypatch, SANDBOX_LINES)
    assert run.problem_class is ProblemClass.SANDBOX


def test_unrecognized_failure_degrades_to_unknown_with_the_tail(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _failed_run(monkeypatch, ["total nonsense", "another meaningless line"])
    assert run.problem_class is ProblemClass.UNKNOWN
    assert run.reason is not None
    assert "emerge exited 1" in run.reason
    assert "another meaningless line" in run.reason


def test_live_version_fetch_failure_classifies_live(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = [
        line.replace("mcgtest/mcgtest-fetch-1.0", "dev-vcs/repo-9999") for line in FETCH_FAIL_LINES
    ]
    run = _failed_run(monkeypatch, lines)
    assert run.problem_class is ProblemClass.LIVE


def test_spawn_failure_is_recorded_not_raised(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(command: list[str], env: dict[str, str]) -> FakeProcess:
        raise OSError("emerge not found")

    monkeypatch.setattr(install_runner, "_spawn", boom)
    install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False)
    install_runner._run(_install_request())
    run = install_state.status()
    assert run is not None
    assert run.outcome is RunOutcome.FAILED
    assert run.problem_class is ProblemClass.UNKNOWN
    assert run.reason is not None
    assert "could not be started" in run.reason


# --- cancellation -------------------------------------------------------------------


def test_cancel_with_no_run_reports_not_active(install_env: None) -> None:
    assert install_runner.cancel_active() == (False, None)


def test_cancel_moves_the_state_synchronously_and_kills(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    killed: list[int] = []
    released = threading.Event()

    def fake_kill(pid: int) -> None:
        killed.append(pid)
        released.set()

    monkeypatch.setattr(install_runner, "_kill_sequence", fake_kill)
    install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False)
    install_state.record_spawned(4242)
    assert install_runner.cancel_active() == (True, 4242)
    run = install_state.status()
    assert run is not None
    assert run.outcome is RunOutcome.CANCELLED  # synchronous half
    assert released.wait(timeout=2.0)  # asynchronous half
    assert killed == [4242]


def test_cancel_without_a_pid_still_cancels(install_env: None) -> None:
    install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False)
    assert install_runner.cancel_active() == (True, None)
    run = install_state.status()
    assert run is not None
    assert run.outcome is RunOutcome.CANCELLED


def test_cancel_landing_during_the_spawn_kills_the_child(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    killed: list[int] = []
    monkeypatch.setattr(install_runner, "_kill_sequence", lambda pid: killed.append(pid))
    _feed(monkeypatch, 0, SUCCESS_LINES)
    install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False)
    install_state.record_cancelled()  # the cancel beat the runner to it
    install_runner._run(_install_request())
    assert killed == [os.getpid()]  # the spawned fake got the kill
    run = install_state.status()
    assert run is not None
    assert run.outcome is RunOutcome.CANCELLED  # the first terminal transition wins


def test_kill_sequence_escalates_after_the_grace(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    signals: list[Any] = []
    alive = {"value": True}
    monkeypatch.setattr(install_runner, "_signal_group", lambda pid, sig: signals.append(sig))
    monkeypatch.setattr(
        install_runner,
        "_pid_alive",
        lambda pid: alive["value"],
    )
    monkeypatch.setattr(install_runner, "_KILL_GRACE_SECONDS", 0.2)

    def die_soon() -> None:
        time.sleep(0.05)
        alive["value"] = False

    threading.Thread(target=die_soon, daemon=True).start()
    install_runner._kill_sequence(4242)
    assert signal.SIGTERM in signals
    assert signal.SIGKILL not in signals  # it exited within the grace

    signals.clear()
    alive["value"] = True  # the second victim never exits
    install_runner._kill_sequence(4243)
    assert signals == [signal.SIGTERM, signal.SIGKILL]  # never exits: escalate


# --- the shutdown kill (interrupt-runs-on-shutdown, task 1.3) --------------------------


def _spawn_real(command: list[str]) -> subprocess.Popen[bytes]:
    """A real process through the runner's own spawn seam — its own group."""
    return install_runner._spawn(command, {**os.environ, "LC_ALL": "C"})  # type: ignore[arg-type]


def _reaper(process: subprocess.Popen[bytes]) -> threading.Thread:
    """A daemon thread that reaps *process* as soon as it dies.

    The runner thread owns this job in production (``process.wait()``); the
    test stands in for it so the pid leaves the process table and the
    confirmation loop can see the death.
    """
    thread = threading.Thread(target=process.wait, daemon=True)
    thread.start()
    return thread


def test_kill_group_kills_a_real_sleep_process_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The kill returns with the group dead, bounded by grace plus confirmation."""
    monkeypatch.setattr(install_runner, "_KILL_GRACE_SECONDS", 0.5)
    monkeypatch.setattr(install_runner, "_KILL_CONFIRM_SECONDS", 0.5)
    process = _spawn_real([sys.executable, "-c", "import time; time.sleep(60)"])
    reaper = _reaper(process)
    started = time.monotonic()
    install_runner.kill_group(process.pid)
    elapsed = time.monotonic() - started
    reaper.join(timeout=2.0)
    assert process.returncode is not None  # dead and reaped
    assert elapsed < 1.5  # SIGTERM landed at once: no grace, no confirmation wait


def test_kill_group_escalates_to_sigkill_for_a_term_ignoring_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A group that ignores SIGTERM is SIGKILLed after the grace — and dies."""
    monkeypatch.setattr(install_runner, "_KILL_GRACE_SECONDS", 0.3)
    monkeypatch.setattr(install_runner, "_KILL_CONFIRM_SECONDS", 1.0)
    process = _spawn_real(
        [
            sys.executable,
            "-c",
            "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)",
        ]
    )
    time.sleep(0.2)  # let the child install its handler before the SIGTERM
    reaper = _reaper(process)
    started = time.monotonic()
    install_runner.kill_group(process.pid)
    elapsed = time.monotonic() - started
    reaper.join(timeout=2.0)
    assert process.returncode == -signal.SIGKILL  # the escalation landed
    assert elapsed >= 0.3  # the grace was waited, not skipped


def test_kill_group_of_an_already_dead_pid_is_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pid that is already gone: the signals no-op and the kill returns at once."""
    monkeypatch.setattr(install_runner, "_KILL_CONFIRM_SECONDS", 0.5)
    process = _spawn_real([sys.executable, "-c", "pass"])
    reaper = _reaper(process)
    reaper.join(timeout=5.0)
    assert process.returncode == 0
    started = time.monotonic()
    install_runner.kill_group(process.pid)  # the pid is dead and reaped
    assert time.monotonic() - started < 1.0


# --- journal finalization (runner-side, design decision 6) --------------------------


@pytest.mark.usefixtures("journal_session")
def test_runner_finalizes_the_deferred_record_on_completion(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = session_journal.current_session()
    assert session is not None
    record_id = session_journal.record_call(
        session,
        "install_packages",
        {"atoms": ["app-misc/hello"]},
        {"status": "started"},
        finished=False,
    )
    _feed(monkeypatch, 0, SUCCESS_LINES)
    install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False)
    install_state.attach_journal(session, record_id)
    install_runner._run(_install_request())
    entry = _journal_entries()[record_id]
    assert entry["finished"] is True
    assert entry["result"]["status"] == "completed"
    assert entry["result"]["merged"] == ["app-misc/hello-2.12.3"]


@pytest.mark.usefixtures("journal_session")
def test_runner_finalizes_a_failed_run_with_its_classification(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = session_journal.current_session()
    assert session is not None
    record_id = session_journal.record_call(
        session,
        "install_packages",
        {"atoms": ["mcgtest/mcgtest-fail"]},
        {"status": "started"},
        finished=False,
    )
    _feed(monkeypatch, 1, COMPILE_FAIL_LINES)
    install_state.try_begin(RunKind.INSTALL, ("mcgtest/mcgtest-fail",), False)
    install_state.attach_journal(session, record_id)
    install_runner._run(_install_request(targets=("mcgtest/mcgtest-fail",)))
    entry = _journal_entries()[record_id]
    assert entry["finished"] is True
    result = entry["result"]
    assert result["status"] == "failed"
    assert result["problem_class"] == "compile"
    assert result["failed_package"] == "mcgtest/mcgtest-fail-1.0"


@pytest.mark.usefixtures("journal_session")
def test_a_gone_journal_session_never_breaks_the_run(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = session_journal.current_session()
    assert session is not None
    record_id = session_journal.record_call(
        session,
        "install_packages",
        {"atoms": ["app-misc/hello"]},
        {"status": "started"},
        finished=False,
    )

    def gone(*args: Any, **kwargs: Any) -> bool:
        raise session_journal.SessionNotFound("session is gone")

    monkeypatch.setattr(session_journal, "finalize_record", gone)
    _feed(monkeypatch, 0, SUCCESS_LINES)
    install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False)
    install_state.attach_journal(session, record_id)
    install_runner._run(_install_request())  # must not raise
    run = install_state.status()
    assert run is not None
    assert run.outcome is RunOutcome.COMPLETED
    assert record_id  # the reference existed; the finalization merely failed


def _journal_entries() -> dict[str, Any]:
    session = session_journal.current_session()
    assert session is not None
    raw = (session_journal.journal_root() / session / session_journal.CALLS_FILE).read_text(
        encoding="utf-8"
    )
    import json

    entries: dict[str, Any] = json.loads(raw)
    return entries


# --- classify(): the pure table ------------------------------------------------------


def test_classify_scans_the_whole_table_in_priority_order() -> None:
    result = classify(
        SANDBOX_LINES + MASK_LINES,
        current_package="mcgtest/mcgtest-sandbox-1.0",
        failed_to_emerge=None,
        exit_code=1,
        tail=[],
    )
    assert result.problem_class is ProblemClass.SANDBOX  # beats the later mask lines


def test_classify_strips_ansi_for_matching() -> None:
    assert strip_ansi("\x1b[31;01m*\x1b[0m boom") == "* boom"
    result = classify(
        ["\x1b[31;01m*\x1b[0m ACCESS DENIED:  open_wr_creat: /x"],
        current_package=None,
        failed_to_emerge=None,
        exit_code=1,
        tail=[],
    )
    assert result.problem_class is ProblemClass.SANDBOX


def test_start_run_spawns_a_daemon_thread(
    install_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _feed(monkeypatch, 0, SUCCESS_LINES)
    install_state.try_begin(RunKind.INSTALL, ("app-misc/hello",), False)
    install_runner.start_run(_install_request())
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        run = install_state.status()
        if run is not None and run.outcome is not None:
            break
        time.sleep(0.005)
    run = install_state.status()
    assert run is not None
    assert run.outcome is RunOutcome.COMPLETED
