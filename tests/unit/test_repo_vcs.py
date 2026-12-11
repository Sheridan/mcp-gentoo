"""Unit tests for the VCS tool check and remote probe (:mod:`mcp_gentoo.repo_vcs`).

The probe's only external touchpoint is :func:`repo_vcs._run`, replaced here so
no test needs git, rsync, or a network; tool presence is checked by replacing
``shutil.which``. Real probing against live URIs lives in ``tests/integration``.
"""

from __future__ import annotations

import subprocess
from typing import Any

import pytest

from mcp_gentoo import repo_vcs
from mcp_gentoo.repo_vcs import ProbeStatus, probe, tool_for, tool_present


def _completed(returncode: int, stderr: bytes = b"") -> subprocess.CompletedProcess[bytes]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=b"", stderr=stderr)


def test_tool_for_maps_every_known_sync_type() -> None:
    assert tool_for("git") == "git"
    assert tool_for("rsync") == "rsync"
    assert tool_for("svn") == "svn"
    assert tool_for("mercurial") == "hg"
    assert tool_for("hg") == "hg"
    assert tool_for("cvs") == "cvs"
    assert tool_for("GIT") == "git"  # case-insensitive
    assert tool_for("webrsync") is None  # no known tool
    assert tool_for(None) is None


def test_tool_present_follows_which(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(repo_vcs.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    assert tool_present("git") is True


def test_tool_present_false_when_tool_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(repo_vcs.shutil, "which", lambda tool: None)
    assert tool_present("git") is False


def test_tool_present_false_for_unmapped_type(monkeypatch: pytest.MonkeyPatch) -> None:
    # Even with every tool "installed", an unmapped sync type has no tool to find.
    monkeypatch.setattr(repo_vcs.shutil, "which", lambda tool: "/usr/bin/x")
    assert tool_present("webrsync") is False


def test_probe_git_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def fake_run(command: list[str], timeout: float) -> Any:
        seen.append(command)
        return _completed(0)

    monkeypatch.setattr(repo_vcs, "_run", fake_run)
    result = probe("git", "https://example.invalid/guru.git")
    assert result.status is ProbeStatus.OK
    assert result.reason is None
    assert seen == [["git", "ls-remote", "--exit-code", "https://example.invalid/guru.git"]]


def test_probe_git_failure_reports_exit_and_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        repo_vcs, "_run", lambda command, timeout: _completed(128, b"fatal: repository not found")
    )
    result = probe("git", "https://example.invalid/missing.git")
    assert result.status is ProbeStatus.FAILED
    assert result.reason is not None
    assert "128" in result.reason
    assert "repository not found" in result.reason


def test_probe_git_timeout_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(command: list[str], timeout: float) -> Any:
        raise subprocess.TimeoutExpired(cmd=command, timeout=timeout)

    monkeypatch.setattr(repo_vcs, "_run", fake_run)
    result = probe("git", "https://example.invalid/slow.git", timeout=5.0)
    assert result.status is ProbeStatus.FAILED
    assert result.reason is not None and "timed out" in result.reason


def test_probe_rsync_appends_contimeout_and_trailing_slash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[str]] = []

    def fake_run(command: list[str], timeout: float) -> Any:
        seen.append(command)
        return _completed(0)

    monkeypatch.setattr(repo_vcs, "_run", fake_run)
    result = probe("rsync", "rsync://rsync.gentoo.org/gentoo-portage/", timeout=10.0)
    assert result.status is ProbeStatus.OK
    assert seen == [["rsync", "--contimeout=10", "rsync://rsync.gentoo.org/gentoo-portage/"]]


def test_probe_unsupported_for_other_sync_types(monkeypatch: pytest.MonkeyPatch) -> None:
    # An unsupported probe must never shell out.
    monkeypatch.setattr(
        repo_vcs, "_run", lambda command, timeout: pytest.fail("must not run a probe command")
    )
    for sync_type in ("svn", "mercurial", "cvs", "webrsync", None):
        result = probe(sync_type, "whatever")
        assert result.status is ProbeStatus.UNSUPPORTED
        assert result.reason is not None
