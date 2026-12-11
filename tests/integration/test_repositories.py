"""Integration tests for the repository tools (add-repositories task 9.1).

Everything here runs against the real server subprocess and the real Portage
configuration inside the container: the container is the isolation boundary
(ADR 0011), runs as root, and is disposable, so the add/remove tests write the
real ``/etc/portage/repos.conf`` and create/remove real trees. The container
ships the gentoo tree (webrsync'd) and git, and reaches ``api.gentoo.org`` and
``github.com``, so the catalog, probe, and sync paths are exercised for real.

Repository names added by a test are uuid-unique and removed in teardown, so
tests never collide with each other or pre-existing state. ``portage`` is not
imported here; the tests assert through the tools' own HTTP contract.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

import httpx2
from conftest import LiveServer
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

#: The container's main repository (global repos.conf: main-repo = gentoo).
MAIN_REPO = "gentoo"

#: Cap on how long the real-sync test waits for ``emerge --sync`` to finish.
#: A genuine rsync of the gentoo tree takes minutes; the cap is a safety net
#: against a hung mirror, not an expectation.
SYNC_TIMEOUT_S = 900.0


# --- harness ------------------------------------------------------------------


def _call(server: LiveServer, tool: str, arguments: dict[str, Any]) -> Any:
    """One authenticated tool call through a real session; the raw result."""

    async def run() -> Any:
        async with httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {server.token}"}, timeout=120
        ) as http:
            async with streamable_http_client(server.mcp_url, http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return await session.call_tool(tool, arguments)

    return asyncio.run(run())


def _payload(result: Any) -> dict[str, Any]:
    """Parse a successful call's JSON payload."""
    assert not result.is_error
    return json.loads(result.content[0].text)


def _unique_name() -> str:
    """A repository name no existing repository can collide with."""
    return f"mcp-gentoo-test-{uuid.uuid4().hex[:12]}"


# --- list_repositories --------------------------------------------------------


def test_list_repositories_reports_the_main_repo(start_server: Any) -> None:
    """``list_repositories`` lists the container's configured repositories,
    sorted, with the main repository flagged and its config facts present."""
    server = start_server()
    payload = _payload(_call(server, "list_repositories", {}))
    repos = payload["repositories"]
    assert repos, "the container carries at least the gentoo repository"

    names = [entry["name"] for entry in repos]
    assert names == sorted(names), "entries are sorted by name"

    by_name = {entry["name"]: entry for entry in repos}
    main = by_name[MAIN_REPO]
    assert main["is_main"] is True
    assert main["sync_type"] == "rsync"
    assert main["location"]
    assert any(entry["is_main"] for entry in repos)


# --- get_repository_info ------------------------------------------------------


def test_get_repository_info_reads_the_real_tree(start_server: Any) -> None:
    """``get_repository_info`` reports the main repository's real meta: a tree
    that exists, its self-reported name, and non-zero package counts."""
    server = start_server()
    payload = _payload(_call(server, "get_repository_info", {"name": MAIN_REPO}))
    assert payload["status"] == "found"
    assert payload["repository"] == MAIN_REPO
    assert payload["repo_name"] == MAIN_REPO
    assert payload["is_main"] is True
    assert payload["tree_state"] in ("synced", "initialized")
    assert payload["categories"] > 0
    assert payload["packages"] > 0
    assert payload["versions"] > 0


def test_get_repository_info_unknown_is_not_found(start_server: Any) -> None:
    server = start_server()
    payload = _payload(_call(server, "get_repository_info", {"name": _unique_name()}))
    assert payload["status"] == "repository_not_found"


# --- remove_repository guards -------------------------------------------------


def test_remove_repository_refuses_the_main_repo(start_server: Any) -> None:
    """Removing the main repository is refused and deletes nothing."""
    server = start_server()
    before = _payload(_call(server, "list_repositories", {}))
    assert any(entry["name"] == MAIN_REPO for entry in before["repositories"])

    payload = _payload(_call(server, "remove_repository", {"name": MAIN_REPO}))
    assert payload["status"] == "main_repository"

    after = _payload(_call(server, "list_repositories", {}))
    assert any(entry["name"] == MAIN_REPO for entry in after["repositories"])


def test_remove_repository_unknown_is_not_found(start_server: Any) -> None:
    server = start_server()
    payload = _payload(_call(server, "remove_repository", {"name": _unique_name()}))
    assert payload["status"] == "not_found"


# --- list_available_repositories (the real catalog) ---------------------------


def test_list_available_repositories_paginates_the_catalog(start_server: Any) -> None:
    """``list_available_repositories`` fetches the real catalog and paginates
    it — a page of entries plus the catalog ``total``."""
    server = start_server()
    payload = _payload(_call(server, "list_available_repositories", {"offset": 0, "limit": 5}))
    assert payload["status"] == "ok"
    assert payload["offset"] == 0 and payload["limit"] == 5
    assert payload["total"] >= 5
    assert len(payload["repositories"]) == 5
    first = payload["repositories"][0]
    assert first["name"]
    assert first["source_type"] in ("git", "rsync", "svn", "hg", "cvs")


# --- add: from the catalog, and from a URL ------------------------------------


def _make_git_fixture(tmp_path: Path) -> str:
    """Create a minimal git repository with one commit; return its ``file://`` URI.

    ``git ls-remote --exit-code`` succeeds on it (it carries a ref), so the
    add-by-URL probe passes with no network and no external repository.
    """
    repo = tmp_path / "overlay.git"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "mcp-gentoo-test")
    (repo / "README").write_text("fixture\n", encoding="utf-8")
    git("add", "README")
    git("commit", "-qm", "initial")
    return f"file://{repo}"


def test_add_repository_from_catalog_roundtrip(start_server: Any) -> None:
    """``add_repository`` configures a catalog overlay by name; it then lists,
    and ``remove_repository`` takes it back down."""
    server = start_server()
    catalog = _payload(_call(server, "list_available_repositories", {"limit": 50}))
    assert catalog["status"] == "ok"
    configured = {
        entry["name"] for entry in _payload(_call(server, "list_repositories", {}))["repositories"]
    }
    candidate = next(
        (
            entry
            for entry in catalog["repositories"]
            if entry["source_type"] == "git" and entry["name"] not in configured
        ),
        None,
    )
    assert candidate is not None, "the catalog offers a git overlay to add"
    name = candidate["name"]
    try:
        added = _payload(_call(server, "add_repository", {"name": name}))
        assert added["status"] == "ok", added
        assert added["sync_type"] == "git"
        listed = _payload(_call(server, "list_repositories", {}))
        assert any(entry["name"] == name for entry in listed["repositories"])
    finally:
        _call(server, "remove_repository", {"name": name})


def test_add_repository_from_url_probes_and_configures(start_server: Any, tmp_path: Path) -> None:
    """``add_repository_from_url`` probes the URI (a local git fixture), writes
    the config, and reports the repository unsynced until a sync fills it."""
    server = start_server()
    uri = _make_git_fixture(tmp_path)
    name = _unique_name()
    try:
        added = _payload(
            _call(
                server,
                "add_repository_from_url",
                {"name": name, "url": uri, "sync_type": "git"},
            )
        )
        assert added["status"] == "ok", added
        listed = _payload(_call(server, "list_repositories", {}))
        assert any(entry["name"] == name for entry in listed["repositories"])
        info = _payload(_call(server, "get_repository_info", {"name": name}))
        assert info["status"] == "found"
        assert info["tree_state"] == "unsynced"
    finally:
        _call(server, "remove_repository", {"name": name})


def test_add_repository_from_url_http_without_type_is_unsupported(
    start_server: Any,
) -> None:
    """An http(s) URI with no explicit sync type is refused, not guessed."""
    server = start_server()
    payload = _payload(
        _call(
            server,
            "add_repository_from_url",
            {"name": _unique_name(), "url": "https://example.invalid/overlay.git"},
        )
    )
    assert payload["status"] == "unsupported"
    assert "git" in payload["reason"]


# --- sync: a real emerge --sync, status polling, and the guard ----------------


def test_sync_repository_runs_a_real_sync_and_guards_tree_reads(start_server: Any) -> None:
    """``sync_repository`` starts a real ``emerge --sync`` in the background.

    A tree-reading tool refuses with ``sync_in_progress`` while it runs, and
    ``sync_status`` polls through to a completed result. This is the genuine
    path the design commits to — a real rsync of the gentoo tree, not a mock —
    so it takes minutes.

    **Network-dependent by design.** ``emerge --sync`` of a large tree can fail
    transiently on a mirror or network blip, and this test asserts a completed
    sync strictly (no retry), so ``make test-integration`` can occasionally go
    red with no code cause. That prod-fidelity — the real rsync path, exactly as
    production runs it — was chosen deliberately: completeness over a guaranteed
    green suite. A failure here is worth re-running before suspecting the code.
    """
    server = start_server()

    started = _payload(_call(server, "sync_repository", {}))
    assert started["status"] == "started", started

    # While the sync runs, a tree-reading tool is refused rather than reading a
    # tree that is being modified.
    guarded = _payload(_call(server, "inspect_package", {"package": "app-editors/mg"}))
    assert guarded["status"] == "sync_in_progress"
    assert guarded["reason"]

    # Poll sync_status until the real sync finishes (minutes: a genuine rsync).
    deadline = time.monotonic() + SYNC_TIMEOUT_S
    status = _payload(_call(server, "sync_status", {}))
    while status["running"]:
        assert time.monotonic() < deadline, "the real sync did not finish within the cap"
        time.sleep(5)
        status = _payload(_call(server, "sync_status", {}))

    assert status["phase"] == "completed"
    assert status["repositories"] == []  # auto-sync: no specific repository named
    assert status["results"], "a completed sync reports a result"
    assert all(result["ok"] for result in status["results"])
