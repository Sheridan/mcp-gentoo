"""Unit tests for ``mcp_gentoo.file_search`` (add-filesystem-tools 5.1–5.3).

The contract under test: the background-job machinery — launch returns an id
immediately, several jobs run concurrently, status reports phase, progress,
paginated results, per-file skips with reasons, and honest truncation — plus
the worker's walk semantics (no symlinked-directory following, name and
content patterns with AND semantics, missing roots surfaced) and the
launch-time sync guard. Searches are tiny trees under ``tmp_path``; the
worker thread is polled to completion with a deadline so tests never hang.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any

import pytest

from mcp_gentoo import file_search, fs_io, repos_conf, sync_state


def launch(roots: list[str], name: str = "", content: str = "") -> dict[str, Any]:
    return file_search.handle_search_files(roots, name=name, content=content)


def status(search_id: str, offset: int = 0, limit: int = 512) -> dict[str, Any]:
    return file_search.handle_search_status(search_id, offset=offset, limit=limit)


_ISO_WITH_OFFSET = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$")


def _assert_convention_timestamp(value: Any) -> None:
    """A reported timestamp renders through the project's convention:
    host-local ISO-8601 with its UTC offset (ADR 0031)."""
    assert isinstance(value, str), f"timestamp not a string: {value!r}"
    assert _ISO_WITH_OFFSET.match(value), f"timestamp not ISO-8601 with offset: {value!r}"


def wait_for(search_id: str, timeout: float = 10.0) -> dict[str, Any]:
    """Poll the job until it leaves ``running``; fail the test if it never does."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = status(search_id)
        if result["phase"] != "running":
            return result
        time.sleep(0.005)
    raise AssertionError(f"search {search_id} never left the running phase")


def paths_of(result: dict[str, Any]) -> list[str]:
    return [match["path"] for match in result["matches"]]


# --- 5.1 the job tracker -------------------------------------------------------


def test_launch_returns_an_id_immediately(tmp_path: Path) -> None:
    result = launch([str(tmp_path)])
    assert result["status"] == "ok"
    assert result["search_id"]
    assert len(result["search_id"]) == 12
    assert result["reason"] is None


def test_unknown_id_reports_not_found() -> None:
    result = status("doesnotexist")
    assert result["status"] == "not_found"
    assert "memory" in result["reason"]
    # The not_found branch carries the observation moment like every other
    # state; the job's timestamps never happened and pass through as None.
    _assert_convention_timestamp(result["observed_at"])
    assert result["started_at"] is None
    assert result["finished_at"] is None


def test_status_timestamps_follow_the_convention(tmp_path: Path) -> None:
    """``started_at``/``finished_at`` render through the shared helper —
    host-local ISO-8601 with offset — instead of raw epoch floats
    (the normalization completing ADR 0031 for this tool)."""
    search_id = launch([str(tmp_path)])["search_id"]
    first = status(search_id)
    _assert_convention_timestamp(first["observed_at"])
    _assert_convention_timestamp(first["started_at"])
    if first["phase"] == "running":
        assert first["finished_at"] is None  # the moment has not happened yet
    done = wait_for(search_id)
    assert done["phase"] == "completed"
    _assert_convention_timestamp(done["observed_at"])
    _assert_convention_timestamp(done["started_at"])
    _assert_convention_timestamp(done["finished_at"])


def test_two_jobs_run_independently(tmp_path: Path) -> None:
    first = tmp_path / "one"
    second = tmp_path / "two"
    first.mkdir()
    second.mkdir()
    (first / "a.txt").write_text("a", encoding="utf-8")
    (second / "b.txt").write_text("b", encoding="utf-8")
    job_a = launch([str(first)])
    job_b = launch([str(second)])
    assert job_a["search_id"] != job_b["search_id"]
    result_a = wait_for(job_a["search_id"])
    result_b = wait_for(job_b["search_id"])
    assert paths_of(result_a) == [str(first / "a.txt")]
    assert paths_of(result_b) == [str(second / "b.txt")]


def test_completed_job_is_evicted_past_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(file_search, "MAX_TRACKED_JOBS", 2)
    directory = tmp_path
    directory.mkdir(exist_ok=True)
    first = launch([str(directory)])
    wait_for(first["search_id"])
    second = launch([str(directory)])
    wait_for(second["search_id"])
    third = launch([str(directory)])
    wait_for(third["search_id"])
    # The oldest completed job was evicted; the newest two remain.
    assert status(first["search_id"])["status"] == "not_found"
    assert status(second["search_id"])["status"] == "ok"
    assert status(third["search_id"])["status"] == "ok"


# --- 5.2 the worker -------------------------------------------------------------


def test_name_only_search_reads_no_content(tmp_path: Path) -> None:
    binary = tmp_path / "binary.bin"
    binary.write_bytes(b"\x00\x01\x02needle")
    other = tmp_path / "text.txt"
    other.write_text("needle in text", encoding="utf-8")
    # The name pattern matches the paths; the binary's NUL bytes would raise
    # an is_binary error if the search read content — name-only mode never does.
    result = wait_for(launch([str(tmp_path)], name=r"bin|txt")["search_id"])
    assert result["phase"] == "completed"
    assert {Path(p).name for p in paths_of(result)} == {"binary.bin", "text.txt"}
    assert result["total_errors"] == 0


def test_content_search_returns_matching_lines(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
    result = wait_for(launch([str(tmp_path)], content="bet")["search_id"])
    assert result["phase"] == "completed"
    assert paths_of(result) == [str(target)]
    match = result["matches"][0]
    assert match["lines"] == [{"line": 2, "text": "beta"}]
    assert match["lines_total"] == 1
    assert match["type"] == "file"
    assert match["size"] == target.stat().st_size


def test_name_and_content_patterns_are_anded(tmp_path: Path) -> None:
    target = tmp_path / "alpha.txt"
    target.write_text("gamma line\n", encoding="utf-8")
    both = wait_for(launch([str(tmp_path)], name="alpha", content="gamma")["search_id"])
    assert paths_of(both) == [str(target)]
    name_only = wait_for(launch([str(tmp_path)], name="beta", content="gamma")["search_id"])
    assert name_only["total_matches"] == 0  # the name does not match the path


def test_file_root_is_searched(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("needle\n", encoding="utf-8")
    result = wait_for(launch([str(target)], content="needle")["search_id"])
    assert paths_of(result) == [str(target)]


def test_walk_does_not_follow_symlinked_directories(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / "secret.txt").write_text("needle\n", encoding="utf-8")
    (tmp_path / "linked").symlink_to(real, target_is_directory=True)
    result = wait_for(launch([str(tmp_path)], content="needle")["search_id"])
    # The linked directory's content is not searched; only the real tree is.
    assert paths_of(result) == [str(real / "secret.txt")]


def test_missing_root_is_surfaced_and_others_searched(tmp_path: Path) -> None:
    exists = tmp_path / "exists"
    exists.mkdir()
    (exists / "file").write_text("needle\n", encoding="utf-8")
    result = wait_for(
        launch([str(tmp_path / "missing"), str(exists)], content="needle")["search_id"]
    )
    assert paths_of(result) == [str(exists / "file")]
    assert result["total_errors"] == 1
    error = result["errors"][0]
    assert error["path"] == str(tmp_path / "missing")
    assert error["status"] == "not_found"


def test_special_file_is_surfaced_in_content_mode(tmp_path: Path) -> None:
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    result = wait_for(launch([str(tmp_path)], content="needle")["search_id"])
    assert result["total_matches"] == 0
    error = next(skip for skip in result["errors"] if skip["path"] == str(fifo))
    assert error["status"] == "special_file"


def test_binary_and_encoding_and_timeout_skips(tmp_path: Path) -> None:
    binary = tmp_path / "bin"
    binary.write_bytes(b"\x00needle")
    latin = tmp_path / "latin"
    latin.write_bytes(b"caf\xe9 needle")
    result = wait_for(launch([str(tmp_path)], content="needle")["search_id"])
    statuses = {skip["path"]: skip["status"] for skip in result["errors"]}
    assert statuses[str(binary)] == "is_binary"
    assert statuses[str(latin)] == "invalid_encoding"


def test_blocking_read_surfaces_read_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "file"
    target.write_text("needle\n", encoding="utf-8")

    def fake_read_bounded(path: str, **kwargs: Any) -> tuple[bytes, bool]:
        return b"", True

    monkeypatch.setattr(file_search, "read_bounded", fake_read_bounded)
    result = wait_for(launch([str(tmp_path)], content="needle")["search_id"])
    assert result["total_matches"] == 0
    assert result["errors"][0]["status"] == "read_timeout"


def test_too_large_file_is_surfaced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fs_io, "FULL_READ_MAX_BYTES", 8)
    target = tmp_path / "big"
    target.write_text("x" * 20 + "needle", encoding="utf-8")
    result = wait_for(launch([str(tmp_path)], content="needle")["search_id"])
    assert result["errors"][0]["status"] == "file_too_large"


def test_match_cap_truncates_honestly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(file_search, "MAX_STORED_MATCHES", 3)
    for index in range(10):
        (tmp_path / f"f{index}").write_text("x", encoding="utf-8")
    result = wait_for(launch([str(tmp_path)], name="f")["search_id"])
    assert result["total_matches"] == 10
    assert result["matches_truncated"] is True
    assert len(result["matches"]) == 3


def test_configured_match_cap_bounds_the_served_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bridge test (explicit-config-defaults task 7.1): a configured
    ``max_stored_matches`` bounds the served result where the anchor used
    to — the resolver reads the bridge global the startup bridge installed,
    and the globals start unset (ADR 0033)."""
    monkeypatch.setattr(file_search, "MAX_STORED_MATCHES", 10_000)
    monkeypatch.setattr(file_search, "MAX_STORED_ERRORS", 100)
    monkeypatch.setattr(file_search, "MAX_MATCH_LINES_PER_FILE", 50)
    monkeypatch.setattr(file_search, "MAX_TRACKED_JOBS", 256)
    file_search.configure_search_caps(
        max_stored_matches=3,
        max_stored_errors=100,
        max_match_lines_per_file=50,
        max_tracked_jobs=256,
    )
    for index in range(10):
        (tmp_path / f"f{index}").write_text("x", encoding="utf-8")
    result = wait_for(launch([str(tmp_path)], name="f")["search_id"])
    assert result["total_matches"] == 10
    assert result["matches_truncated"] is True
    assert len(result["matches"]) == 3


def test_error_cap_truncates_honestly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(file_search, "MAX_STORED_ERRORS", 2)
    for index in range(5):
        fifo = tmp_path / f"fifo{index}"
        os.mkfifo(fifo)
    result = wait_for(launch([str(tmp_path)], content="needle")["search_id"])
    assert result["total_errors"] == 5
    assert result["errors_truncated"] is True
    assert len(result["errors"]) == 2


def test_per_file_line_cap_reports_the_true_total(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(file_search, "MAX_MATCH_LINES_PER_FILE", 2)
    target = tmp_path / "file"
    target.write_text("needle\nneedle\nneedle\nneedle\n", encoding="utf-8")
    result = wait_for(launch([str(tmp_path)], content="needle")["search_id"])
    match = result["matches"][0]
    assert len(match["lines"]) == 2
    assert match["lines_total"] == 4


def test_results_paginate(tmp_path: Path) -> None:
    for index in range(10):
        (tmp_path / f"f{index}").write_text("x", encoding="utf-8")
    search_id = launch([str(tmp_path)], name="f")["search_id"]
    wait_for(search_id)
    page = status(search_id, offset=2, limit=3)
    assert len(page["matches"]) == 3
    assert page["total_matches"] == 10
    beyond = status(search_id, offset=99)
    assert beyond["matches"] == []
    assert beyond["total_matches"] == 10


def test_bad_page_arguments_rejected(tmp_path: Path) -> None:
    search_id = launch([str(tmp_path)])["search_id"]
    wait_for(search_id)
    negative = status(search_id, offset=-1)
    assert negative["status"] == "invalid_page"
    assert "offset must be at least 0, got -1" in negative["reason"]
    zero = status(search_id, limit=0)
    assert zero["status"] == "invalid_page"
    assert "limit must be at least 1, got 0" in zero["reason"]


# --- launch validation ----------------------------------------------------------


def test_empty_roots_list_is_invalid() -> None:
    result = launch([])
    assert result["status"] == "invalid_path"


def test_relative_root_is_invalid(tmp_path: Path) -> None:
    result = launch(["relative/path"])
    assert result["status"] == "invalid_path"


def test_invalid_name_pattern_is_refused(tmp_path: Path) -> None:
    result = launch([str(tmp_path)], name="[unclosed")
    assert result["status"] == "invalid_pattern"
    assert result["reason"]


def test_invalid_content_pattern_is_refused(tmp_path: Path) -> None:
    result = launch([str(tmp_path)], content="(unclosed")
    assert result["status"] == "invalid_pattern"


# --- 5.3 the sync guard ---------------------------------------------------------


@pytest.fixture()
def fake_syncing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Pretend a sync runs, with the repository base under *tmp_path*."""
    base = tmp_path / "repos"
    base.mkdir()
    monkeypatch.setattr(sync_state, "is_syncing", lambda: True)
    monkeypatch.setenv(repos_conf.REPOS_BASE_ENV_VAR, str(base))
    return base


def test_search_under_the_repository_base_refuses_during_sync(
    fake_syncing: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    result = launch([str(fake_syncing / "gentoo")])
    assert result["status"] == "sync_in_progress"
    assert "synchronization" in result["reason"]
    # A root outside the base proceeds.
    launched = launch([str(outside)])
    assert launched["status"] == "ok"


def test_running_search_is_not_aborted_by_a_later_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "tree"
    directory.mkdir()
    (directory / "file").write_text("needle\n", encoding="utf-8")
    monkeypatch.setattr(sync_state, "is_syncing", lambda: False)
    launched = launch([str(directory)], content="needle")
    assert launched["status"] == "ok"
    # The sync starts after launch: the guard only applies at launch, and
    # the running search completes.
    monkeypatch.setattr(sync_state, "is_syncing", lambda: True)
    result = wait_for(launched["search_id"])
    assert result["phase"] == "completed"
    assert paths_of(result) == [str(directory / "file")]


def test_guard_inert_when_no_sync_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sync_state, "is_syncing", lambda: False)
    result = launch([str(tmp_path)])
    assert result["status"] == "ok"
