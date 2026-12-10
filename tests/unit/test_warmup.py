"""Unit tests for ``mcp_gentoo.warmup`` (add-use-flags task 2.4).

The warm-up is plain file I/O, exercised here on fake repository trees
under ``tmp_path`` — no Portage, no Gentoo (openspec rule). Its one
Portage-adjacent dependency, the repository-path resolution, is a facade
call and is faked; the real resolution is verified in integration.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from mcp_gentoo import portage_read, warmup


def make_repo(tmp_path: Path, name: str) -> str:
    """A fake repository: one md5-cache entry, one package with a
    metadata.xml, and one ebuild that is not a warm-up target."""
    repo = tmp_path / name
    cache = repo / "metadata" / "md5-cache" / "dev-libs"
    cache.mkdir(parents=True)
    (cache / "aml-1.0").write_text("IUSE=ssl\n", encoding="utf-8")
    pkg = repo / "dev-libs" / "aml"
    pkg.mkdir(parents=True)
    (pkg / "metadata.xml").write_text("<pkgmetadata/>", encoding="utf-8")
    (pkg / "aml-1.0.ebuild").write_text("# ebuild — never read by warm-up", encoding="utf-8")
    return str(repo)


def test_warm_repository_reads_cache_and_metadata_only(tmp_path: Path) -> None:
    """The md5-cache entry and the metadata.xml are read; the ebuild is
    not a warm-up target."""
    repo = make_repo(tmp_path, "main")
    read, skipped = warmup._warm_repository(repo)
    assert (read, skipped) == (2, 0)


def test_warm_repository_counts_unreadable_files_as_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file that cannot be read is counted and skipped — warm-up never
    raises on individual files."""
    repo = make_repo(tmp_path, "main")
    real_read = warmup._read_file

    def failing(path: str) -> bool:
        if path.endswith("metadata.xml"):
            return False
        return real_read(path)

    monkeypatch.setattr(warmup, "_read_file", failing)
    read, skipped = warmup._warm_repository(repo)
    assert (read, skipped) == (1, 1)


def test_warm_page_cache_logs_and_survives_a_broken_repository(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A repository that raises is logged and skipped; the summary still
    comes back (task 2.4: failures never propagate)."""

    def boom(repo: str) -> tuple[int, int]:
        raise RuntimeError("walk exploded")

    monkeypatch.setattr(warmup, "_warm_repository", boom)
    with caplog.at_level(logging.ERROR, logger="mcp_gentoo.warmup"):
        result = warmup.warm_page_cache(["/nonexistent-repo"])
    assert result == (0, 0)
    assert "warm-up failed" in caplog.text


def test_start_warmup_thread_completes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The started thread runs to completion on fake repository paths."""
    repo = make_repo(tmp_path, "main")
    monkeypatch.setattr(portage_read, "repository_paths", lambda: (repo,))

    thread = warmup.start_warmup()
    thread.join(timeout=5)

    assert not thread.is_alive()
    assert thread.name == warmup.WARMUP_THREAD_NAME
    assert thread.daemon


def test_start_warmup_swallows_path_resolution_failure(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Even a failing facade call is logged, never propagated (task 2.4)."""

    def boom() -> tuple[str, ...]:
        raise RuntimeError("portage is down")

    monkeypatch.setattr(portage_read, "repository_paths", boom)
    with caplog.at_level(logging.ERROR, logger="mcp_gentoo.warmup"):
        thread = warmup.start_warmup()
        thread.join(timeout=5)

    assert not thread.is_alive()
    assert "could not resolve repository paths" in caplog.text
