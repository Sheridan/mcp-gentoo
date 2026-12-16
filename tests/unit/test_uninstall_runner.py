"""Unit smoke tests for the unmerge output contract (add-package-removal task 1.2).

The inline fragments derive from the captured fixtures under
``tests/integration/fixtures/emerge-output/`` (``u1-unmerge-success.log``,
``u2-lock-contention.log``, ``u3-no-match.log`` — real Portage 3.0.83
captures taken 2026-12-15 while verifying the removal run model against the
curated package ``app-text/html2text``), following the unit suite's
convention of inlining captured marker lines. The runner's unmerge parser
(task 2.4) extends this module; these tests pin the captured formats the
parser will encode.
"""

from __future__ import annotations

import io
import os
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from conftest import read_journal_entries

from mcp_gentoo import install_runner, install_state, session_journal
from mcp_gentoo.config_updates import ConfigUpdateSnapshot, ConfigUpdateSnapshotStatus
from mcp_gentoo.install_runner import RunRequest
from mcp_gentoo.install_state import ProblemClass, RunKind, RunOutcome
from mcp_gentoo.sync_state import NewsSnapshot, NewsSnapshotStatus

_NO_NEWS = NewsSnapshot(status=NewsSnapshotStatus.NO_UNREAD_NEWS)

# --- u1-unmerge-success.log: a real `emerge --unmerge` of one package -----------
# Trailing spaces on the selected/protected/omitted lines are stripped — the
# fragments are derived copies, the fixture file is the byte-exact capture.

U1_UNMERGE_SUCCESS = """\
 * This action can remove important packages! In order to be safer, use
 * `emerge -pv --depclean <atom>` to check for reverse dependencies before
 * removing packages.

 app-text/html2text
    selected: 2.2.3-r1
   protected: none
     omitted: none

All selected packages: =app-text/html2text-2.2.3-r1

>>> 'Selected' packages are slated for removal.
>>> 'Protected' and 'omitted' packages will not be removed.

>>> Waiting 5 seconds before starting...
>>> (Control-C to abort)...
>>> Unmerging in: 5 4 3 2 1
>>> Unmerging (1 of 1) app-text/html2text-2.2.3-r1...

 * GNU info directory index is up-to-date.

 * IMPORTANT: 26 news items need reading for repository 'gentoo'.
 * Use eselect news read to view new items.
"""

# --- u2-lock-contention.log: the wait text, captured with Portage's own mechanism

U2_LOCK_CONTENTION = """\
 * waiting for lock on /var/db/.pkg.portage_lockfile ...                 [ ok ]

Calculating dependencies ... done!
  app-text/asciidoc-10.2.1 pulled in by:
    sys-kernel/genkernel-4.3.17-r4 requires app-text/asciidoc

>>> No packages selected for removal by depclean
Packages installed:   751
Packages in world:    27
Packages in system:   50
Required packages:    751
Number to remove:     0
"""

# --- u3-no-match.log: an unmerge atom that matches nothing installed ------------

U3_NO_MATCH = """\
 * This action can remove important packages! In order to be safer, use
 * `emerge -pv --depclean <atom>` to check for reverse dependencies before
 * removing packages.

--- Couldn't find 'app-text/nonexistent-probe-xyz' to unmerge.

>>> No packages selected for removal by unmerge
"""

_FIXTURE_DIR = Path(__file__).resolve().parent.parent / "integration" / "fixtures" / "emerge-output"

_UNMERGING_RE = re.compile(r">>> Unmerging \((\d+) of (\d+)\) (\S+)\.\.\.")


def test_success_capture_yields_the_unmerged_cpv() -> None:
    """The per-package marker carries position and cpv, like `Emerging` does."""
    match = _UNMERGING_RE.search(U1_UNMERGE_SUCCESS)
    assert match is not None
    assert match.group(1) == match.group(2) == "1"
    assert match.group(3) == "app-text/html2text-2.2.3-r1"


def test_success_capture_carries_the_target_list() -> None:
    """`All selected packages:` names every unmerge target of the run."""
    assert "All selected packages: =app-text/html2text-2.2.3-r1" in U1_UNMERGE_SUCCESS


def test_success_capture_has_no_completion_marker() -> None:
    """Unmerge prints no per-package completion marker — the exit code is the
    outcome (contract the task 2.4 parser encodes; the countdown is a built-in
    5-second safety pause that the run simply takes)."""
    assert ">>> Completed" not in U1_UNMERGE_SUCCESS
    assert ">>> Waiting 5 seconds before starting..." in U1_UNMERGE_SUCCESS
    assert ">>> Unmerging in: 5 4 3 2 1" in U1_UNMERGE_SUCCESS


def test_no_match_capture_carries_the_refusal() -> None:
    """An atom matching nothing installed fails the run with these two lines."""
    assert "--- Couldn't find 'app-text/nonexistent-probe-xyz' to unmerge." in U3_NO_MATCH
    assert ">>> No packages selected for removal by unmerge" in U3_NO_MATCH


def test_lock_contention_waits_and_continues() -> None:
    """The lock wait is informational: emerge prints the waiting line, then
    proceeds and exits 0 — the `lock` problem class is for a run that fails
    on the lock, not for one that waits for it."""
    assert "waiting for lock on /var/db/.pkg.portage_lockfile" in U2_LOCK_CONTENTION
    assert "Calculating dependencies ... done!" in U2_LOCK_CONTENTION


def test_captured_fixtures_match_the_inline_fragments() -> None:
    """Provenance guard: each characteristic line exists in the raw capture
    the inline fragment derives from, so the two cannot drift apart."""
    characteristic = {
        "u1-unmerge-success.log": ">>> Unmerging (1 of 1) app-text/html2text-2.2.3-r1...",
        "u2-lock-contention.log": "waiting for lock on /var/db/.pkg.portage_lockfile",
        "u3-no-match.log": ">>> No packages selected for removal by unmerge",
    }
    for name, line in characteristic.items():
        capture = _FIXTURE_DIR / name
        assert capture.is_file(), f"missing fixture {capture}"
        assert line in capture.read_text(encoding="utf-8"), name


# --- the run body: the unmerge parser (task 2.4) ------------------------------------


class FakeProcess:
    """Stands in for ``subprocess.Popen``: pid, return code, fed stdout."""

    def __init__(self, pid: int, returncode: int, lines: list[str] | None = None) -> None:
        self.pid = pid
        self.returncode = returncode
        self.stdout = io.BytesIO(b"".join(line.encode("utf-8") + b"\n" for line in lines or []))

    def wait(self) -> int:
        return self.returncode


@pytest.fixture
def run_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[list[int]]:
    """PID-file redirect, tracker reset, and the counting stubs — the
    counters are what prove an uninstall run takes no news and no
    config-updates snapshot."""
    monkeypatch.setenv(install_state.PID_FILE_ENV_VAR, str(tmp_path / "install.pid"))
    install_state.reset()
    calls: list[int] = []

    def counting_news() -> NewsSnapshot:
        calls.append(1)
        return _NO_NEWS

    def counting_config_scan() -> ConfigUpdateSnapshot:
        calls.append(1)
        return ConfigUpdateSnapshot(status=ConfigUpdateSnapshotStatus.NO_UPDATES_PENDING)

    monkeypatch.setattr(install_runner, "_count_news", counting_news)
    monkeypatch.setattr(install_runner, "_scan_config_updates", counting_config_scan)
    yield calls
    install_state.reset()


def _feed(monkeypatch: pytest.MonkeyPatch, returncode: int, lines: list[str]) -> None:
    """Replace ``_spawn`` with a fake feeding *lines*."""

    def fake_spawn(command: list[str], env: dict[str, str]) -> FakeProcess:
        assert env.get("LC_ALL") == "C"
        return FakeProcess(os.getpid(), returncode, lines)

    monkeypatch.setattr(install_runner, "_spawn", fake_spawn)


def _uninstall_request() -> RunRequest:
    return RunRequest(kind=RunKind.UNINSTALL, targets=("app-text/html2text-2.2.3-r1",))


def test_run_completed_unmerge_records_the_unmerged_list_and_no_news(
    run_env: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The u1 capture fed to the runner: exit 0 completes the run, the
    Unmerging markers yield the unmerged list, and no news snapshot is taken
    (an uninstall changes no tree — ADR 0025)."""
    _feed(monkeypatch, 0, U1_UNMERGE_SUCCESS.splitlines())
    assert (
        install_state.try_begin(RunKind.UNINSTALL, ("app-text/html2text-2.2.3-r1",), False) is None
    )
    install_runner._run(_uninstall_request())
    run = install_state.status()
    assert run is not None
    assert run.outcome is RunOutcome.COMPLETED
    assert run.merged == ("app-text/html2text-2.2.3-r1",)
    assert run.news is None
    assert run.config_updates is None
    assert run_env == []
    assert not Path(install_state.pid_file_path()).exists()


def test_run_unmerge_lock_failure_classifies_lock(
    run_env: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed unmerge whose closing text names the lock is the ``lock``
    class: the shared marker table catches the capitalized vocabulary, and
    the unmerge-only override catches the lowercase wait wording the u2
    capture verified."""
    lines = [
        ">>> Unmerging (1 of 1) app-text/html2text-2.2.3-r1...",
        " * waiting for lock on /var/db/.pkg.portage_lockfile ...",
        "!!! The unmerge could not complete.",
    ]
    _feed(monkeypatch, 1, lines)
    assert (
        install_state.try_begin(RunKind.UNINSTALL, ("app-text/html2text-2.2.3-r1",), False) is None
    )
    install_runner._run(_uninstall_request())
    run = install_state.status()
    assert run is not None
    assert run.outcome is RunOutcome.FAILED
    assert run.problem_class is ProblemClass.LOCK


def test_run_unmerge_unknown_failure_surfaces_the_raw_tail(
    run_env: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The u3 no-match capture: no recognized marker, so the run fails as
    ``unknown`` and the reason carries emerge's own raw lines — nothing is
    dropped (query-conventions: output hides nothing)."""
    _feed(monkeypatch, 1, U3_NO_MATCH.splitlines())
    assert (
        install_state.try_begin(RunKind.UNINSTALL, ("app-text/nonexistent-probe-xyz",), False)
        is None
    )
    install_runner._run(
        RunRequest(kind=RunKind.UNINSTALL, targets=("app-text/nonexistent-probe-xyz",))
    )
    run = install_state.status()
    assert run is not None
    assert run.outcome is RunOutcome.FAILED
    assert run.problem_class is ProblemClass.UNKNOWN
    assert run.reason is not None
    assert "Couldn't find 'app-text/nonexistent-probe-xyz' to unmerge." in run.reason


# --- the journal wiring (task 2.5) ---------------------------------------------------


def _defer_uninstall_record(monkeypatch: pytest.MonkeyPatch, lines: list[str], rc: int) -> str:
    """The start-side journal record of an uninstall run, fed to the runner:
    ``finished=False`` with the ``started`` payload, attached to the run."""
    session = session_journal.current_session()
    assert session is not None
    record_id = session_journal.record_call(
        session,
        "uninstall_packages",
        {"packages": ["app-text/html2text-2.2.3-r1"]},
        {"status": "started"},
        finished=False,
    )
    _feed(monkeypatch, rc, lines)
    assert (
        install_state.try_begin(RunKind.UNINSTALL, ("app-text/html2text-2.2.3-r1",), False) is None
    )
    install_state.attach_journal(session, record_id)
    install_runner._run(_uninstall_request())
    return record_id


@pytest.mark.usefixtures("journal_session")
def test_runner_finalizes_the_deferred_uninstall_record(
    run_env: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The completed uninstall finalizes its record with the ``unmerged``
    key — the journal never claims an uninstall merged anything."""
    record_id = _defer_uninstall_record(monkeypatch, U1_UNMERGE_SUCCESS.splitlines(), 0)
    entry = read_journal_entries()[record_id]
    assert entry["finished"] is True
    result = entry["result"]
    assert result["status"] == "completed"
    assert result["kind"] == "uninstall"
    assert result["unmerged"] == ["app-text/html2text-2.2.3-r1"]
    assert "merged" not in result


@pytest.mark.usefixtures("journal_session")
def test_the_uninstall_record_finalizes_exactly_once(
    run_env: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second finalization attempt changes nothing — the journal's own
    ``finished`` flag is the dedup guard (session-history)."""
    record_id = _defer_uninstall_record(monkeypatch, U1_UNMERGE_SUCCESS.splitlines(), 0)
    before = read_journal_entries()[record_id]
    session = session_journal.current_session()
    assert session is not None
    assert session_journal.finalize_record(session, record_id, {"status": "tampered"}) is False
    assert read_journal_entries()[record_id] == before
