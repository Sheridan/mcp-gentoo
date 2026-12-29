"""Unit tests for the repository read tools (:mod:`mcp_gentoo.repositories`).

The tree-state walk is exercised over fixture directory trees in ``tmp_path``;
the handlers are driven with the config adapter and the catalog reader replaced,
so no Portage and no network are needed. Real-Portage and live-catalog coverage
lives in ``tests/integration``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from conftest import read_journal_entries

from mcp_gentoo import (
    interrupted_runs,
    portage_repositories,
    repo_catalog,
    repo_sync,
    repo_vcs,
    repos_conf,
    repositories,
    session_journal,
    sync_state,
)
from mcp_gentoo.portage_repositories import RepositoryEntry
from mcp_gentoo.repo_catalog import CatalogEntry, CatalogResult, CatalogStatus
from mcp_gentoo.repo_vcs import ProbeResult, ProbeStatus
from mcp_gentoo.repositories import (
    TreeSyncState,
    _count_tree,
    _parse_timestamp_chk,
    _parse_timestamp_x,
    _read_tree_state,
    handle_add_repository,
    handle_add_repository_from_url,
    handle_get_repository_info,
    handle_list_available_repositories,
    handle_list_repositories,
    handle_remove_repository,
    handle_sync_repository,
    handle_sync_status,
)
from mcp_gentoo.sync_state import (
    NewsSnapshot,
    NewsSnapshotRow,
    NewsSnapshotStatus,
    RepoSyncResult,
    SyncPhase,
    SyncStatus,
)

# Every test in this module calls the gated mutation handlers: the shared
# journal_session fixture opens the session the gate admits, and the
# mutations land in the temporary journal (add-session-history).
pytestmark = pytest.mark.usefixtures("journal_session")


@pytest.fixture
def sync_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Redirect the PID file to tmp and reset the tracker around each test."""
    monkeypatch.setenv(sync_state.PID_FILE_ENV_VAR, str(tmp_path / "sync.pid"))
    _reset_sync()
    yield
    _reset_sync()


def _reset_sync() -> None:
    with sync_state._lock:
        sync_state._status = sync_state._IDLE


_ISO_WITH_OFFSET = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$")


def _assert_observed_at(result: dict[str, Any]) -> None:
    """Every status response carries the server's clock at the response
    moment — ISO-8601 with its UTC offset, the query-conventions
    convention — so a history window can anchor on it without conversion."""
    observed = result.get("observed_at")
    assert isinstance(observed, str), f"observed_at missing or not a string: {observed!r}"
    assert _ISO_WITH_OFFSET.match(observed), f"observed_at not ISO-8601 with offset: {observed!r}"


def _assert_iso_offset(value: Any, field: str) -> None:
    """A run time bound renders as host-local ISO-8601 with its UTC offset
    (the query-conventions time-bounds convention), so a client can order and
    window on it without conversion."""
    assert isinstance(value, str), f"{field} not a string: {value!r}"
    assert _ISO_WITH_OFFSET.match(value), f"{field} not ISO-8601 with offset: {value!r}"


def _entry(
    name: str = "testrepo", location: str | None = "/var/db/repos/testrepo"
) -> RepositoryEntry:
    return RepositoryEntry(
        name=name,
        location=location,
        sync_type="git",
        sync_uri="https://example.invalid/repo.git",
        auto_sync="yes",
        priority=None,
        is_main=False,
        masters=("gentoo",),
        aliases=(),
        volatile=None,
    )


def _build_tree(
    base: Path,
    *,
    repo_name: str | None = "testrepo",
    ebuilds: tuple[tuple[str, str, tuple[str, ...]], ...] = (),
    timestamp_chk: str | None = None,
    timestamp_x: str | None = None,
    git: bool = False,
) -> Path:
    """Materialize a fixture repository tree under *base*."""
    if repo_name is not None:
        (base / "profiles").mkdir(parents=True, exist_ok=True)
        (base / "profiles" / "repo_name").write_text(repo_name, encoding="utf-8")
    if git:
        (base / ".git").mkdir(parents=True, exist_ok=True)
    if timestamp_chk is not None or timestamp_x is not None:
        (base / "metadata").mkdir(parents=True, exist_ok=True)
        if timestamp_chk is not None:
            (base / "metadata" / "timestamp.chk").write_text(timestamp_chk, encoding="utf-8")
        if timestamp_x is not None:
            (base / "metadata" / "timestamp.x").write_text(timestamp_x, encoding="utf-8")
    for category, package, versions in ebuilds:
        package_dir = base / category / package
        package_dir.mkdir(parents=True, exist_ok=True)
        for version in versions:
            (package_dir / f"{package}-{version}.ebuild").write_text("", encoding="utf-8")
    return base


# --- the tree-state walk -------------------------------------------------------


def test_tree_state_missing_location_is_unsynced(tmp_path: Path) -> None:
    state = _read_tree_state(str(tmp_path / "nowhere"))
    assert state.sync_state is TreeSyncState.UNSYNCED
    assert state.categories == 0 and state.packages == 0 and state.versions == 0
    assert state.last_sync is None and state.repo_name is None and state.is_git is False


def test_tree_state_none_location_is_unsynced() -> None:
    assert _read_tree_state(None).sync_state is TreeSyncState.UNSYNCED


def test_tree_state_empty_directory_is_unsynced(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    assert _read_tree_state(str(empty)).sync_state is TreeSyncState.UNSYNCED


def test_tree_state_synced_with_counts_and_name(tmp_path: Path) -> None:
    tree = _build_tree(
        tmp_path / "repo",
        repo_name="guru",
        ebuilds=(("dev-lang", "python", ("3.12", "3.13")), ("sys-apps", "bash", ("5",))),
        timestamp_chk="Thu, 26 Nov 2026 13:00:20 +0000",
        git=True,
    )
    state = _read_tree_state(str(tree))
    assert state.sync_state is TreeSyncState.SYNCED
    assert state.repo_name == "guru"
    assert state.categories == 2 and state.packages == 2 and state.versions == 3
    assert datetime.fromisoformat(state.last_sync) == datetime(2026, 11, 26, 13, 0, 20, tzinfo=UTC)
    assert state.is_git is True


def test_tree_state_content_without_timestamp_is_initialized(tmp_path: Path) -> None:
    tree = _build_tree(tmp_path / "repo", repo_name="x", ebuilds=(("cat", "pkg", ("1",)),))
    state = _read_tree_state(str(tree))
    assert state.sync_state is TreeSyncState.INITIALIZED
    assert state.last_sync is None


def test_count_tree_excludes_metadata_and_profiles(tmp_path: Path) -> None:
    tree = _build_tree(
        tmp_path / "repo",
        repo_name="x",
        ebuilds=(("a", "p1", ("1", "2")), ("b", "p2", ("3",))),
        timestamp_chk=None,
    )
    (tree / "metadata").mkdir()
    assert _count_tree(str(tree)) == (2, 2, 3)


def test_parse_timestamp_x_uses_the_epoch_field(tmp_path: Path) -> None:
    path = tmp_path / "timestamp.x"
    epoch = 1_800_000_000
    path.write_text(f"{epoch} Sat 28 Nov 2026 07:35:00 AM UTC", encoding="utf-8")
    assert datetime.fromisoformat(_parse_timestamp_x(str(path))) == datetime.fromtimestamp(
        epoch, UTC
    )


def test_parse_timestamp_helpers_return_none_on_garbage(tmp_path: Path) -> None:
    chk = tmp_path / "timestamp.chk"
    chk.write_text("not a date", encoding="utf-8")
    assert _parse_timestamp_chk(str(chk)) is None
    assert _parse_timestamp_x(str(tmp_path / "missing.x")) is None


# --- list_repositories ---------------------------------------------------------


def test_list_repositories_shapes_entries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        portage_repositories,
        "list_repositories",
        lambda: (_entry("gentoo"), _entry("guru", "/var/db/repos/guru")),
    )
    result = handle_list_repositories()
    assert [repo["name"] for repo in result["repositories"]] == ["gentoo", "guru"]
    assert result["repositories"][0]["is_main"] is False
    assert result["repositories"][0]["masters"] == ["gentoo"]


# --- list_available_repositories ----------------------------------------------


def test_list_available_ok_paginates(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = tuple(
        CatalogEntry(name=f"r{i}", description=f"d{i}", source_type="git", source_uri=f"u{i}")
        for i in range(5)
    )
    monkeypatch.setattr(
        repo_catalog, "fetch_catalog", lambda: CatalogResult(CatalogStatus.OK, entries, None)
    )
    result = handle_list_available_repositories(offset=1, limit=2)
    assert result["status"] == "ok"
    assert result["total"] == 5
    assert [repo["name"] for repo in result["repositories"]] == ["r1", "r2"]
    assert result["reason"] is None


def test_list_available_fetch_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        repo_catalog,
        "fetch_catalog",
        lambda: CatalogResult(CatalogStatus.FETCH_FAILED, (), "network down; try again later"),
    )
    result = handle_list_available_repositories()
    assert result["status"] == "fetch_failed"
    assert result["repositories"] == []
    assert result["total"] == 0
    assert "try again later" in result["reason"]


def test_list_available_rejects_bad_pagination(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        repo_catalog, "fetch_catalog", lambda: CatalogResult(CatalogStatus.OK, (), None)
    )
    negative = handle_list_available_repositories(offset=-1)
    assert negative["status"] == "invalid_page"
    assert "offset must be at least 0, got -1" in negative["reason"]
    zero = handle_list_available_repositories(limit=0)
    assert zero["status"] == "invalid_page"
    assert "limit must be at least 1, got 0" in zero["reason"]


# --- get_repository_info -------------------------------------------------------


def test_get_repository_info_found(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    tree = _build_tree(
        tmp_path / "guru",
        repo_name="guru",
        ebuilds=(("dev-lang", "python", ("3.12",)),),
        timestamp_chk="Thu, 26 Nov 2026 13:00:20 +0000",
        git=True,
    )
    monkeypatch.setattr(
        portage_repositories, "get_repository", lambda name: _entry("guru", str(tree))
    )
    result = handle_get_repository_info("guru")
    assert result["status"] == "found"
    assert result["repository"] == "guru"
    assert result["sync_type"] == "git"
    assert result["tree_state"] == "synced"
    assert result["categories"] == 1 and result["packages"] == 1 and result["versions"] == 1
    assert result["is_git"] is True
    assert result["reason"] is None


def test_get_repository_info_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(portage_repositories, "get_repository", lambda name: None)
    result = handle_get_repository_info("nope")
    assert result["status"] == "repository_not_found"
    assert result["repository"] == "nope"


def test_get_repository_info_unsynced_notes_a_sync(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    empty = tmp_path / "fresh"
    empty.mkdir()
    monkeypatch.setattr(
        portage_repositories, "get_repository", lambda name: _entry("fresh", str(empty))
    )
    result = handle_get_repository_info("fresh")
    assert result["status"] == "found"
    assert result["tree_state"] == "unsynced"
    assert result["packages"] == 0
    assert result["reason"] is not None and "synchronize" in result["reason"]


def test_get_repository_info_refuses_during_sync(sync_env: None) -> None:
    assert sync_state.try_begin(("fake",)) is None
    result = handle_get_repository_info("guru")
    assert result["status"] == "sync_in_progress"


# --- add_repository ------------------------------------------------------------

GURU = CatalogEntry("guru", "Guru overlay", "git", "https://github.com/gentoo-mirror/guru.git")


def _patch_add(
    monkeypatch: pytest.MonkeyPatch,
    *,
    installed: RepositoryEntry | None = None,
    catalog: CatalogResult,
    tool_present: bool = True,
) -> dict[str, Any]:
    """Replace the add path's collaborators; return the dict ``add_section`` received."""
    monkeypatch.setattr(portage_repositories, "get_repository", lambda name: installed)
    monkeypatch.setattr(repo_catalog, "fetch_catalog", lambda: catalog)
    monkeypatch.setattr(repo_vcs, "tool_present", lambda sync_type: tool_present)
    monkeypatch.setattr(repos_conf, "new_repo_location", lambda name: f"/var/db/repos/{name}")
    monkeypatch.setattr(repos_conf, "materialize_tree", lambda location: None)
    monkeypatch.setattr(repos_conf, "default_repos_conf_path", lambda: "/tmp/repos.conf")
    written: dict[str, Any] = {}

    def fake_add_section(conf: str, name: str, fields: dict[str, str]) -> str:
        written.update({"conf": conf, "name": name, "fields": fields})
        return f"/tmp/repos.conf/{name}"

    monkeypatch.setattr(repos_conf, "add_section", fake_add_section)
    return written


def test_add_repository_ok_writes_the_section(monkeypatch: pytest.MonkeyPatch) -> None:
    written = _patch_add(monkeypatch, catalog=CatalogResult(CatalogStatus.OK, (GURU,), None))
    result = handle_add_repository("guru")
    assert result["status"] == "ok"
    assert result["location"] == "/var/db/repos/guru"
    assert written["name"] == "guru"
    assert written["fields"] == {
        "location": "/var/db/repos/guru",
        "sync-type": "git",
        "sync-uri": GURU.source_uri,
    }
    assert "not synchronized" in result["reason"]


def test_add_repository_already_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_add(
        monkeypatch,
        installed=_entry("guru"),
        catalog=CatalogResult(CatalogStatus.OK, (GURU,), None),
    )
    assert handle_add_repository("guru")["status"] == "already_configured"


def test_add_repository_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_add(monkeypatch, catalog=CatalogResult(CatalogStatus.OK, (GURU,), None))
    assert handle_add_repository("nope")["status"] == "not_found"


def test_add_repository_no_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_add(
        monkeypatch,
        catalog=CatalogResult(CatalogStatus.OK, (GURU,), None),
        tool_present=False,
    )
    result = handle_add_repository("guru")
    assert result["status"] == "no_tool"
    assert "git" in result["reason"]


def test_add_repository_fetch_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_add(
        monkeypatch,
        catalog=CatalogResult(CatalogStatus.FETCH_FAILED, (), "down; try again later"),
    )
    result = handle_add_repository("guru")
    assert result["status"] == "fetch_failed"
    assert "try again later" in result["reason"]


def test_add_repository_proceeds_during_sync(
    monkeypatch: pytest.MonkeyPatch, sync_env: None
) -> None:
    # add writes configuration, not the tree: unguarded, it proceeds mid-sync.
    assert sync_state.try_begin(("fake",)) is None
    _patch_add(
        monkeypatch,
        installed=_entry("guru"),
        catalog=CatalogResult(CatalogStatus.OK, (GURU,), None),
    )
    assert handle_add_repository("guru")["status"] == "already_configured"


# --- add_repository_from_url ---------------------------------------------------


def _patch_add_url(
    monkeypatch: pytest.MonkeyPatch,
    *,
    installed: RepositoryEntry | None = None,
    tool_present: bool = True,
    probe_status: ProbeStatus = ProbeStatus.OK,
) -> dict[str, Any]:
    """Replace the by-URL add path's collaborators; return the written section."""
    monkeypatch.setattr(portage_repositories, "get_repository", lambda name: installed)
    monkeypatch.setattr(repo_vcs, "tool_present", lambda sync_type: tool_present)
    monkeypatch.setattr(
        repo_vcs,
        "probe",
        lambda sync_type, url: ProbeResult(
            probe_status, None if probe_status is ProbeStatus.OK else "not a repository"
        ),
    )
    monkeypatch.setattr(repos_conf, "new_repo_location", lambda name: f"/var/db/repos/{name}")
    monkeypatch.setattr(repos_conf, "materialize_tree", lambda location: None)
    monkeypatch.setattr(repos_conf, "default_repos_conf_path", lambda: "/tmp/repos.conf")
    written: dict[str, Any] = {}

    def fake_add_section(conf: str, name: str, fields: dict[str, str]) -> str:
        written.update({"conf": conf, "name": name, "fields": fields})
        return "/tmp/repos.conf"

    monkeypatch.setattr(repos_conf, "add_section", fake_add_section)
    return written


def test_add_by_url_infers_git_from_scheme(monkeypatch: pytest.MonkeyPatch) -> None:
    written = _patch_add_url(monkeypatch)
    result = handle_add_repository_from_url("myrepo", "git://example.invalid/myrepo.git")
    assert result["status"] == "ok"
    assert result["sync_type"] == "git"
    assert result["sync_uri"] == "git://example.invalid/myrepo.git"
    assert written["fields"]["sync-type"] == "git"


def test_add_by_url_accepts_an_explicit_sync_type(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_add_url(monkeypatch)
    result = handle_add_repository_from_url(
        "myrepo", "https://example.invalid/myrepo.git", sync_type="git"
    )
    assert result["status"] == "ok"
    assert result["sync_type"] == "git"


def test_add_by_url_infers_rsync_from_scheme(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_add_url(monkeypatch)
    result = handle_add_repository_from_url("mirror", "rsync://rsync.gentoo.org/gentoo-portage")
    assert result["status"] == "ok"
    assert result["sync_type"] == "rsync"


def test_add_by_url_http_without_type_is_unsupported(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_add_url(monkeypatch)
    result = handle_add_repository_from_url("myrepo", "https://example.invalid/myrepo.git")
    assert result["status"] == "unsupported"
    assert "git" in result["reason"]  # recommends clarifying, possibly git


def test_add_by_url_unknown_scheme_is_unsupported(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_add_url(monkeypatch)
    result = handle_add_repository_from_url("myrepo", "ftp://example.invalid/x")
    assert result["status"] == "unsupported"


def test_add_by_url_no_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_add_url(monkeypatch, tool_present=False)
    result = handle_add_repository_from_url("myrepo", "git://example.invalid/x.git")
    assert result["status"] == "no_tool"


def test_add_by_url_probe_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_add_url(monkeypatch, probe_status=ProbeStatus.FAILED)
    result = handle_add_repository_from_url("myrepo", "git://example.invalid/x.git")
    assert result["status"] == "probe_failed"


def test_add_by_url_already_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_add_url(monkeypatch, installed=_entry("myrepo"))
    result = handle_add_repository_from_url("myrepo", "git://example.invalid/x.git")
    assert result["status"] == "already_configured"


# --- remove_repository ---------------------------------------------------------


def _repo_entry(
    name: str,
    *,
    location: str | None = None,
    is_main: bool = False,
    masters: tuple[str, ...] = (),
) -> RepositoryEntry:
    return RepositoryEntry(
        name=name,
        location=location,
        sync_type="git",
        sync_uri=None,
        auto_sync=None,
        priority=None,
        is_main=is_main,
        masters=masters,
        aliases=(),
        volatile=None,
    )


def _patch_remove(
    monkeypatch: pytest.MonkeyPatch,
    entries: tuple[RepositoryEntry, ...],
    *,
    syncing: bool = False,
) -> dict[str, Any]:
    monkeypatch.setattr(portage_repositories, "list_repositories", lambda: entries)
    monkeypatch.setattr(sync_state, "is_syncing_repository", lambda name: syncing)
    monkeypatch.setattr(repos_conf, "default_repos_conf_path", lambda: "/tmp/repos.conf")
    removed: dict[str, Any] = {}

    def fake_remove_section(conf: str, name: str) -> bool:
        removed.update({"conf": conf, "name": name})
        return True

    monkeypatch.setattr(repos_conf, "remove_section", fake_remove_section)
    return removed


def test_remove_repository_ok_deletes_section_and_tree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tree = tmp_path / "guru-tree"
    (tree / "dev-lang").mkdir(parents=True)
    removed = _patch_remove(monkeypatch, (_repo_entry("guru", location=str(tree)),))
    result = handle_remove_repository("guru")
    assert result["status"] == "ok"
    assert result["tree_removed"] is True
    assert not tree.exists()
    assert removed["name"] == "guru"
    assert "orphaned" in result["reason"]


def test_remove_repository_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_remove(monkeypatch, ())
    assert handle_remove_repository("nope")["status"] == "not_found"


def test_remove_repository_refuses_main(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    tree = tmp_path / "gentoo"
    tree.mkdir()
    removed = _patch_remove(monkeypatch, (_repo_entry("gentoo", location=str(tree), is_main=True),))
    result = handle_remove_repository("gentoo")
    assert result["status"] == "main_repository"
    assert tree.exists()
    assert "name" not in removed


def test_remove_repository_refuses_master(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = (_repo_entry("base"), _repo_entry("child", masters=("base",)))
    removed = _patch_remove(monkeypatch, entries)
    result = handle_remove_repository("base")
    assert result["status"] == "is_master"
    assert "child" in result["reason"]
    assert "name" not in removed


def test_remove_repository_refuses_syncing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    tree = tmp_path / "guru"
    tree.mkdir()
    removed = _patch_remove(monkeypatch, (_repo_entry("guru", location=str(tree)),), syncing=True)
    result = handle_remove_repository("guru")
    assert result["status"] == "syncing"
    assert tree.exists()
    assert "name" not in removed


def test_remove_repository_refuses_an_orphaned_sync(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The real guard state, not a mock: the in-memory phase is idle but the
    # PID file names a live process — a sync orphaned by a previous daemon
    # instance. Its tree must not be deleted while that process writes it.
    monkeypatch.setenv(sync_state.PID_FILE_ENV_VAR, str(tmp_path / "sync.pid"))
    with sync_state._lock:
        sync_state._status = sync_state._IDLE
    Path(sync_state.pid_file_path()).write_text(f"{os.getpid()}\n", encoding="utf-8")
    tree = tmp_path / "guru"
    tree.mkdir()
    monkeypatch.setattr(
        portage_repositories,
        "list_repositories",
        lambda: (_repo_entry("guru", location=str(tree)),),
    )
    monkeypatch.setattr(repos_conf, "default_repos_conf_path", lambda: "/tmp/repos.conf")
    removed: dict[str, Any] = {}
    monkeypatch.setattr(
        repos_conf,
        "remove_section",
        lambda conf, name: bool(removed.update({"name": name})),
    )
    result = handle_remove_repository("guru")
    assert result["status"] == "syncing"
    assert tree.exists()
    assert "name" not in removed


def test_remove_repository_tree_absent_still_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_remove(monkeypatch, (_repo_entry("fresh", location="/nonexistent/xyz"),))
    result = handle_remove_repository("fresh")
    assert result["status"] == "ok"
    assert result["tree_removed"] is False


# --- sync_repository / sync_status ---------------------------------------------


def test_sync_repository_starts_auto_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(repo_sync, "start_sync", lambda repos: seen.update({"repos": repos}))
    result = handle_sync_repository()
    assert result["status"] == "started"
    assert seen["repos"] == ()  # no names: the auto-sync set
    assert result["repositories"] == []


def test_sync_repository_starts_named_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(repo_sync, "start_sync", lambda repos: seen.update({"repos": repos}))
    result = handle_sync_repository(["guru", "bentoo"])
    assert result["status"] == "started"
    assert seen["repos"] == ("guru", "bentoo")


def test_sync_repository_reports_already_running(monkeypatch: pytest.MonkeyPatch) -> None:
    running = SyncStatus(
        phase=SyncPhase.RUNNING,
        repositories=("guru",),
        started_at=None,
        finished_at=None,
        results=(),
        pid=None,
    )
    monkeypatch.setattr(repo_sync, "start_sync", lambda repos: running)
    result = handle_sync_repository()
    assert result["status"] == "already_running"
    assert result["syncing"] == ["guru"]


def test_sync_status_idle(sync_env: None) -> None:
    result = handle_sync_status()
    assert result["status"] == "idle"
    assert "phase" not in result  # D6: the redundant lifecycle phase field is gone
    assert result["running"] is False
    assert result["repositories"] == []
    assert result["started_at"] is None
    assert result["finished_at"] is None
    assert result["results"] == []
    assert "news" not in result
    _assert_observed_at(result)


def test_sync_status_running(sync_env: None) -> None:
    assert sync_state.try_begin(("guru",)) is None
    result = handle_sync_status()
    assert result["status"] == "running"
    assert "phase" not in result
    assert result["running"] is True
    assert result["repositories"] == ["guru"]
    assert result["started_at"] is not None  # the run names its start...
    assert result["finished_at"] is None  # ...and not its finish while it runs
    _assert_iso_offset(result["started_at"], "started_at")
    assert "news" not in result
    _assert_observed_at(result)


def _completed(result_code: int = 0) -> None:
    """Drive the tracker to its finished state for the shaping tests."""
    sync_state.try_begin(("guru",))
    sync_state.record_finish((RepoSyncResult("guru", result_code),))


def test_sync_status_completed_reports_results(sync_env: None) -> None:
    _completed(0)
    result = handle_sync_status()
    assert result["status"] == "completed"
    assert "phase" not in result
    assert result["running"] is False
    assert result["started_at"] is not None
    assert result["finished_at"] is not None
    _assert_iso_offset(result["started_at"], "started_at")
    _assert_iso_offset(result["finished_at"], "finished_at")
    assert result["results"] == [{"repository": "guru", "returncode": 0, "ok": True}]
    _assert_observed_at(result)


def test_sync_status_failed_reports_results(sync_env: None) -> None:
    _completed(1)
    result = handle_sync_status()
    assert result["status"] == "failed"
    assert "phase" not in result
    assert result["results"] == [{"repository": "guru", "returncode": 1, "ok": False}]
    assert result["reason"]  # the failed status carries a reason (query-conventions)
    assert "news" not in result
    _assert_observed_at(result)


# --- interrupted syncs (interrupt-runs-on-shutdown, task 2.3) ------------------------------


def test_sync_status_reports_interrupted_after_the_restart(sync_env: None) -> None:
    """The idle path consults the pointer: the interrupted sync is reported
    with the targeted repositories and the recovery line."""
    interrupted_runs.save(
        {
            interrupted_runs.SYNC_KEY: interrupted_runs.PointerEntry(
                kind="sync",
                targets=("guru", "bentoo"),
                session=None,
                record_id=None,
                interrupted_at=1767000300.0,
            )
        }
    )
    result = handle_sync_status()
    assert result["status"] == "interrupted"
    assert result["running"] is False
    assert result["repositories"] == ["guru", "bentoo"]
    assert result["finished_at"] is None
    assert result["results"] == []
    assert result["reason"] == interrupted_runs.INTERRUPTED_REASON
    assert result["recovery"] == interrupted_runs.SYNC_RECOVERY
    assert result["interrupted_at"] is not None
    _assert_observed_at(result)


def test_sync_status_interrupted_is_superseded_by_a_new_sync(sync_env: None) -> None:
    interrupted_runs.save(
        {
            interrupted_runs.SYNC_KEY: interrupted_runs.PointerEntry(
                kind="sync",
                targets=("guru",),
                session=None,
                record_id=None,
                interrupted_at=1767000300.0,
            )
        }
    )
    assert sync_state.try_begin(("guru",)) is None
    result = handle_sync_status()
    assert result["status"] == "running"
    assert interrupted_runs.read_sync() is None


def test_sync_status_reports_an_in_memory_interruption(sync_env: None) -> None:
    """During the drain, a poll sees the interrupt before the process exits."""
    assert sync_state.try_begin(("guru",)) is None
    sync_state.record_interrupted()
    result = handle_sync_status()
    assert result["status"] == "interrupted"
    assert result["running"] is False
    assert result["repositories"] == ["guru"]
    assert result["finished_at"] is not None
    assert result["reason"] == interrupted_runs.INTERRUPTED_REASON
    assert result["recovery"] == interrupted_runs.SYNC_RECOVERY


def test_sync_status_completed_without_snapshot_reports_unavailable(sync_env: None) -> None:
    # The finish→snapshot gap: a successful sync polled before the runner
    # recorded the snapshot hides nothing — it reports unavailable (design 1).
    _completed(0)
    result = handle_sync_status()
    assert result["status"] == "completed"
    assert result["news"]["status"] == "unavailable"
    assert result["news"]["reason"]


def test_sync_status_reports_unread_news(sync_env: None) -> None:
    _completed(0)
    sync_state.record_news(
        NewsSnapshot(
            status=NewsSnapshotStatus.UNREAD_NEWS,
            unread_total=3,
            rows=(
                NewsSnapshotRow(repository="gentoo", unread=2),
                NewsSnapshotRow(repository="guru", unread=1),
            ),
        )
    )
    news = handle_sync_status()["news"]
    assert news["status"] == "unread_news"
    assert news["unread_total"] == 3
    assert news["by_repository"] == [
        {"repository": "gentoo", "unread": 2},
        {"repository": "guru", "unread": 1},
    ]
    # The reason is phrased to draw the LLM's attention and name the tools.
    assert "list_news" in news["reason"]
    assert "read_news" in news["reason"]
    assert "mark_news_read" in news["reason"]


def test_sync_status_reports_no_unread_news(sync_env: None) -> None:
    _completed(0)
    sync_state.record_news(NewsSnapshot(status=NewsSnapshotStatus.NO_UNREAD_NEWS))
    news = handle_sync_status()["news"]
    assert news["status"] == "no_unread_news"
    assert news["unread_total"] == 0
    assert news["by_repository"] == []


def test_sync_status_reports_unavailable_count(sync_env: None) -> None:
    _completed(0)
    sync_state.record_news(
        NewsSnapshot(
            status=NewsSnapshotStatus.UNAVAILABLE,
            reason="the unread-news count failed: boom",
        )
    )
    news = handle_sync_status()["news"]
    assert news["status"] == "unavailable"
    assert news["reason"] == "the unread-news count failed: boom"


# --- registration --------------------------------------------------------------


def test_register_adds_every_tool_with_a_docstring() -> None:
    registered: list[tuple[Any, str]] = []

    class FakeServer:
        def add_tool(self, handler: Any, name: str) -> None:
            registered.append((handler, name))

    repositories.register(FakeServer())  # type: ignore[arg-type]
    assert [name for _, name in registered] == list(repositories.TOOL_NAMES)
    assert set(repositories.TOOL_NAMES) == {
        "list_repositories",
        "list_available_repositories",
        "get_repository_info",
        "add_repository",
        "add_repository_from_url",
        "remove_repository",
        "sync_repository",
        "sync_status",
    }
    for handler, _ in registered:
        assert handler.__doc__


def test_add_repository_records_the_mutation(monkeypatch: pytest.MonkeyPatch) -> None:
    """The successful add lands in the session journal (add-session-history)."""
    _patch_add(monkeypatch, catalog=CatalogResult(CatalogStatus.OK, (GURU,), None))
    result = handle_add_repository("guru")
    assert result["status"] == "ok"
    (entry,) = read_journal_entries().values()
    assert entry["tool"] == "add_repository"
    assert entry["parameters"] == {"name": "guru"}
    assert entry["finished"] is True


# --- journal finalization (add-session-history 6.1) ---------------------------------


def _completed_status(journal: tuple[str, str] | None) -> SyncStatus:
    """A finished-sync status carrying *journal* — the finalization input."""
    return SyncStatus(
        phase=SyncPhase.COMPLETED,
        repositories=("gentoo",),
        started_at=1.0,
        finished_at=2.0,
        results=(RepoSyncResult(repository="gentoo", returncode=0),),
        pid=4242,
        journal=journal,
    )


def test_attach_journal_survives_the_tracker_transitions(sync_env: None) -> None:
    """The journal reference rides the status through spawn and finish."""
    assert sync_state.try_begin(("gentoo",)) is None
    sync_state.attach_journal("session-x", "42")
    sync_state.record_spawned(4242)
    sync_state.record_finish((RepoSyncResult(repository="gentoo", returncode=0),))
    status = sync_state.status()
    assert status.phase is SyncPhase.COMPLETED
    assert status.pid == 4242
    assert status.journal == ("session-x", "42")


def test_a_new_sync_starts_without_a_journal(sync_env: None) -> None:
    """``try_begin`` builds a fresh status — the previous sync's journal is gone."""
    assert sync_state.try_begin(("gentoo",)) is None
    sync_state.attach_journal("session-x", "42")
    sync_state.record_finish((RepoSyncResult(repository="gentoo", returncode=0),))
    assert sync_state.try_begin(("guru",)) is None
    assert sync_state.status().journal is None


def test_sync_repository_attaches_the_record_to_the_tracker(
    journal_session: str, sync_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The deferred record's id travels through the tracker to the poller."""
    monkeypatch.setattr(repo_sync, "start_sync", lambda repos: None)
    payload = handle_sync_repository(["gentoo"])
    assert payload["status"] == "started"
    status = sync_state.status()
    assert status.journal is not None
    session, record_id = status.journal
    assert session == journal_session
    assert read_journal_entries()[record_id]["finished"] is False


def test_sync_status_finalizes_the_deferred_record_once(
    journal_session: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first observation of a finished sync finalizes in place — exactly once.

    The hook attempts finalization on every poll of a finished sync; the
    journal's own ``finished`` flag is the dedup guard (design decision 7),
    so the second poll changes nothing.
    """
    record_id = session_journal.record_call(
        journal_session,
        "sync_repository",
        {"repositories": ["gentoo"]},
        {"status": "started"},
        finished=False,
    )
    monkeypatch.setattr(
        sync_state, "status", lambda: _completed_status((journal_session, record_id))
    )
    calls: list[str] = []
    original = session_journal.finalize_record

    def spy(session: str, rid: str, result: Any) -> bool:
        calls.append(rid)
        return original(session, rid, result)

    monkeypatch.setattr(session_journal, "finalize_record", spy)
    payload = handle_sync_status()
    assert payload["status"] == "completed"
    entry = read_journal_entries()[record_id]
    assert entry["finished"] is True
    assert entry["result"] == {
        "status": "completed",
        "repositories": ["gentoo"],
        "results": [{"repository": "gentoo", "returncode": 0, "ok": True}],
    }
    handle_sync_status()
    assert calls == [record_id, record_id]
    assert read_journal_entries()[record_id]["result"] == entry["result"]


def test_a_running_sync_finalizes_nothing(
    journal_session: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    record_id = session_journal.record_call(
        journal_session, "sync_repository", {}, {"status": "started"}, finished=False
    )
    running = SyncStatus(
        phase=SyncPhase.RUNNING,
        repositories=("gentoo",),
        started_at=1.0,
        finished_at=None,
        results=(),
        pid=4242,
        journal=(journal_session, record_id),
    )
    monkeypatch.setattr(sync_state, "status", lambda: running)
    payload = handle_sync_status()
    assert payload["status"] == "running"
    assert read_journal_entries()[record_id]["finished"] is False


def test_a_failed_sync_finalizes_with_the_failure(
    journal_session: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finished means concluded: a failed sync finalizes too, the result says failed.

    And the failure ``reason`` rides into the journal record (design decision 7
    of ``standardize-status-tools``): the pipe is the sync's only diagnostic, so
    the audit trail keeps it beyond the ephemeral response.
    """
    record_id = session_journal.record_call(
        journal_session, "sync_repository", {}, {"status": "started"}, finished=False
    )
    failed = SyncStatus(
        phase=SyncPhase.FAILED,
        repositories=("gentoo",),
        started_at=1.0,
        finished_at=2.0,
        results=(RepoSyncResult(repository="gentoo", returncode=1),),
        pid=4242,
        journal=(journal_session, record_id),
        failure_tail="!!! repository 'gentoo' failed to sync: mirror unreachable",
    )
    monkeypatch.setattr(sync_state, "status", lambda: failed)
    payload = handle_sync_status()
    assert payload["status"] == "failed"
    assert "mirror unreachable" in payload["reason"]
    entry = read_journal_entries()[record_id]
    assert entry["finished"] is True
    assert entry["result"]["status"] == "failed"
    assert entry["result"]["results"] == [{"repository": "gentoo", "returncode": 1, "ok": False}]
    assert "mirror unreachable" in entry["result"]["reason"]


def test_a_closed_session_still_receives_finalization(
    journal_session: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finalization targets a closed session's journal without reactivating it."""
    record_id = session_journal.record_call(
        journal_session, "sync_repository", {}, {"status": "started"}, finished=False
    )
    session_journal.close_session(journal_session)
    monkeypatch.setattr(
        sync_state, "status", lambda: _completed_status((journal_session, record_id))
    )
    payload = handle_sync_status()
    assert payload["status"] == "completed"
    raw = (session_journal.journal_root() / journal_session / session_journal.CALLS_FILE).read_text(
        encoding="utf-8"
    )
    assert json.loads(raw)[record_id]["finished"] is True
    assert session_journal.current_session() is None


def test_a_vanished_session_does_not_break_the_status_report(
    journal_session: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The status tool stays callable: a vanished journal warns, never raises."""
    record_id = session_journal.record_call(
        journal_session, "sync_repository", {}, {"status": "started"}, finished=False
    )
    shutil.rmtree(session_journal.journal_root() / journal_session)
    monkeypatch.setattr(
        sync_state, "status", lambda: _completed_status((journal_session, record_id))
    )
    payload = handle_sync_status()
    assert payload["status"] == "completed"
