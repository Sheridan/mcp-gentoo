"""Integration tests for the profile tools (add-profile-management tasks
2.3, 3.2, 4.2).

Everything here runs against the real server subprocess, the real Portage
library, and the real ``eselect``: the contract is what the host's own tooling
reads back, and a mock would only reproduce assumptions. Every scenario runs
against an **isolated config root** — the server these tests start carries
``MCP_GENTOO_PORTAGE_CONFIG_ROOT`` pointed at a tmp directory, the seam the
keyword, set, repository, and masking adapters share — over **scratch
repositories** the test creates, so the suite is deterministic on any host or
guest and never depends on, or mutates, the real tree or the real
``/etc/portage``. A session fixture proves the real profile link is
byte-identical after the run.

The scratch world mirrors the shapes verified on the target host: a declaring
repository with a ``profiles.desc`` (the gentoo/bentoo shape), a repository
without one (the wayland-desktop shape), and profile directories carrying
``parent`` references — including the ``repo:profile`` colon form the
spikyatlinux overlay uses, gated by its ``layout.conf`` ``profile-formats``.

``portage`` is imported lazily inside the tests that read Portage's own view:
a machine without it can still collect the base server suite here.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from conftest import LiveServer
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

REAL_LINK = Path("/etc/portage/make.profile")
REAL_LEGACY_LINK = Path("/etc/make.profile")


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


def _list_profiles(server: LiveServer, **arguments: Any) -> dict[str, Any]:
    return _payload(_call(server, "list_profiles", arguments))


# --- the isolated world ---------------------------------------------------------


@pytest.fixture(scope="session", autouse=True)
def real_link_untouched() -> Iterator[None]:
    """The isolation seam holds: the real profile links are byte-identical
    after the module's tests — the servers never see ``/``."""

    def snapshot() -> dict[str, str | None]:
        out: dict[str, str | None] = {}
        for path in (REAL_LINK, REAL_LEGACY_LINK):
            out[str(path)] = os.readlink(path) if path.is_symlink() else None
        return out

    before = snapshot()
    yield
    assert snapshot() == before, "the real profile link changed"


@pytest.fixture
def profile_world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """An isolated config root over three scratch repositories: one declaring
    profiles for amd64 and arm64 with profile content (the gentoo/bentoo
    shape), one without a ``profiles.desc`` (the wayland-desktop shape), and
    one overlay whose profile's parent references the declaring repository by
    ``repo:profile`` colon form (the spikyatlinux shape, gated by its
    ``layout.conf`` ``profile-formats``). The config root carries an ``ARCH``
    make.conf line — the same seam value every facade read and the eselect
    subprocess see."""
    root = tmp_path / "portage-root"
    (root / "etc" / "portage").mkdir(parents=True)
    monkeypatch.setenv("MCP_GENTOO_PORTAGE_CONFIG_ROOT", str(root))

    declaring = tmp_path / "mcp-profiles-declaring"
    profiles = declaring / "profiles"
    profiles.mkdir(parents=True)
    (profiles / "repo_name").write_text("mcp-profiles-declaring\n")
    (profiles / "profiles.desc").write_text(
        "# scratch descriptor\namd64\tbase\tstable\namd64\tdesktop\texp\narm64\tbase\tstable\n"
    )
    base = profiles / "base"
    base.mkdir()
    (base / "eapi").write_text("5\n")
    (base / "make.defaults").write_text('USE="base-scratch"\n')
    desktop = profiles / "desktop"
    desktop.mkdir()
    (desktop / "eapi").write_text("6\n")
    (desktop / "parent").write_text("../base\n")
    (desktop / "make.defaults").write_text('USE="${USE} desktop-scratch"\n')
    (desktop / "deprecated").write_text("mcp-profiles-declaring/some-replacement\n")
    (desktop / "package.mask").write_text("# a scratch mask\n=cat/pkg-1.0\n")
    (desktop / "README").write_text("prose\n")
    (profiles / "undeclared").mkdir()
    broken_parent = profiles / "broken-parent"
    broken_parent.mkdir()
    (broken_parent / "parent").write_text("../nowhere-here\n")
    (declaring / "metadata").mkdir()
    (declaring / "metadata" / "layout.conf").write_text("profile-formats = portage-2\n")

    overlay = tmp_path / "mcp-profiles-overlay"
    overlay_profiles = overlay / "profiles"
    overlay_profiles.mkdir(parents=True)
    (overlay_profiles / "profiles.desc").write_text("amd64\toverlay-leaf\tstable\n")
    overlay_leaf = overlay_profiles / "overlay-leaf"
    overlay_leaf.mkdir()
    (overlay_leaf / "eapi").write_text("8\n")
    (overlay_leaf / "parent").write_text("mcp-profiles-declaring:base\n")
    (overlay / "metadata").mkdir()
    (overlay / "metadata" / "layout.conf").write_text("profile-formats = portage-2\n")

    silent = tmp_path / "mcp-profiles-silent"
    (silent / "profiles").mkdir(parents=True)
    (silent / "metadata").mkdir()

    (root / "etc" / "portage" / "repos.conf").write_text(
        f"[mcp-profiles-declaring]\nlocation = {declaring}\n"
        f"[mcp-profiles-silent]\nlocation = {silent}\n"
        f"[mcp-profiles-overlay]\nlocation = {overlay}\n"
    )
    (root / "etc" / "portage" / "make.conf").write_text('ARCH="amd64"\n')
    # Full isolation: ``PORTAGE_REPOSITORIES`` in the environment preempts
    # every repos.conf file read (the loader's first branch), so neither the
    # host's nor portage's own bundled global config leaks into the scratch
    # world — and the eselect subprocess, inheriting the environment, sees
    # exactly the same repositories.
    monkeypatch.setenv(
        "PORTAGE_REPOSITORIES",
        "[DEFAULT]\nmain-repo = mcp-profiles-declaring\n\n"
        f"[mcp-profiles-declaring]\nlocation = {declaring}\nmasters =\n\n"
        f"[mcp-profiles-silent]\nlocation = {silent}\nmasters =\n\n"
        f"[mcp-profiles-overlay]\nlocation = {overlay}\nmasters =\n",
    )
    return SimpleNamespace(
        root=root,
        declaring=declaring,
        silent=silent,
        overlay=overlay,
        profiles=profiles,
        base=base,
        desktop=desktop,
        overlay_leaf=overlay_leaf,
        broken_parent=broken_parent,
        link=root / "etc" / "portage" / "make.profile",
    )


# --- the listing ------------------------------------------------------------------


def test_listing_reports_the_scratch_world_with_attribution(
    profile_world: SimpleNamespace, start_server: Any
) -> None:
    """The declared amd64 targets of the declaring repository, each with its
    repository and recorded status; the repository without a descriptor
    contributes nothing; the arm64 declaration never reaches the host."""
    server = start_server()
    payload = _list_profiles(server)
    assert payload["status"] == "ok"
    assert payload["profiles"] == [
        {
            "profile": "base",
            "repository": "mcp-profiles-declaring",
            "status": "stable",
            "selected": False,
        },
        {
            "profile": "desktop",
            "repository": "mcp-profiles-declaring",
            "status": "exp",
            "selected": False,
        },
        {
            "profile": "overlay-leaf",
            "repository": "mcp-profiles-overlay",
            "status": "stable",
            "selected": False,
        },
    ]
    assert payload["total"] == 3
    assert payload["active"] is None
    assert payload["reason"] is None


def test_listing_marks_the_selected_profile(
    profile_world: SimpleNamespace, start_server: Any
) -> None:
    """The link's resolution marks exactly one listed entry, and ``active``
    carries the name relative to the owning repository."""
    profile_world.link.symlink_to(str(profile_world.profiles / "desktop"))
    server = start_server()
    payload = _list_profiles(server)
    selected = [entry for entry in payload["profiles"] if entry["selected"]]
    assert [entry["profile"] for entry in selected] == ["desktop"]
    assert payload["active"] == {
        "path": str((profile_world.profiles / "desktop").resolve()),
        "profile": "desktop",
        "repository": "mcp-profiles-declaring",
    }


def test_listing_reports_an_unlisted_selection(
    profile_world: SimpleNamespace, start_server: Any
) -> None:
    """A selection that is no declared entry is still reported with its
    attribution instead of disappearing."""
    profile_world.link.symlink_to(str(profile_world.profiles / "undeclared"))
    server = start_server()
    payload = _list_profiles(server)
    assert all(not entry["selected"] for entry in payload["profiles"])
    assert payload["active"] == {
        "path": str((profile_world.profiles / "undeclared").resolve()),
        "profile": "undeclared",
        "repository": "mcp-profiles-declaring",
    }


def test_listing_paginates_over_the_declared_targets(
    profile_world: SimpleNamespace, start_server: Any
) -> None:
    """``total`` counts every entry; the pages slice deterministically and
    together reach all of them."""
    server = start_server()
    first = _list_profiles(server, offset=0, limit=1)
    assert first["total"] == 3
    assert [entry["profile"] for entry in first["profiles"]] == ["base"]
    second = _list_profiles(server, offset=2, limit=1)
    assert [entry["profile"] for entry in second["profiles"]] == ["overlay-leaf"]


# --- the description ------------------------------------------------------------------


def _describe(server: LiveServer, **arguments: Any) -> dict[str, Any]:
    return _payload(_call(server, "describe_profile", arguments))


def test_describe_reports_the_selected_profile_with_its_facts(
    profile_world: SimpleNamespace, start_server: Any
) -> None:
    """The default target is the selection; the declared facts come from the
    descriptor, the ``eapi`` and ``deprecated`` files."""
    profile_world.link.symlink_to(str(profile_world.desktop))
    payload = _describe(start_server())
    assert payload["status"] == "ok"
    assert payload["profile"] == "desktop"
    assert payload["repository"] == "mcp-profiles-declaring"
    assert payload["selected"] is True
    assert payload["declared_status"] == "exp"
    assert payload["eapi"] == "6"
    assert payload["deprecated"] == {
        "recommended_upgrade": "mcp-profiles-declaring/some-replacement"
    }
    assert payload["reason"] is None


def test_describe_resolves_the_hierarchy_and_reports_variables_as_written(
    profile_world: SimpleNamespace, start_server: Any
) -> None:
    """The parent chain resolves through the real Portage, and a
    ``make.defaults`` reference stays a reference — never expanded, never
    emptied (ADR 0020)."""
    profile_world.link.symlink_to(str(profile_world.desktop))
    payload = _describe(start_server())
    assert payload["hierarchy_error"] is None
    assert [entry["path"] for entry in payload["hierarchy"]] == [
        str(profile_world.base),
        str(profile_world.desktop),
    ]
    assert [entry["repository"] for entry in payload["hierarchy"]] == [
        "mcp-profiles-declaring",
        "mcp-profiles-declaring",
    ]
    by_path = {entry["path"]: entry for entry in payload["variables"]}
    desktop_vars = by_path[str(profile_world.desktop / "make.defaults")]
    assert desktop_vars["status"] == "ok"
    assert desktop_vars["variables"] == {"USE": "${USE} desktop-scratch"}
    assert by_path[str(profile_world.base / "make.defaults")]["variables"] == {
        "USE": "base-scratch"
    }


def test_describe_reports_family_lines_and_names_other_files(
    profile_world: SimpleNamespace, start_server: Any
) -> None:
    """The family file's lines are reported as written; the unknown file is
    named; the fact files appear nowhere."""
    profile_world.link.symlink_to(str(profile_world.desktop))
    payload = _describe(start_server())
    assert payload["masks"] == [
        {
            "name": "package.mask",
            "path": str(profile_world.desktop / "package.mask"),
            "lines": ["# a scratch mask", "=cat/pkg-1.0"],
            "error": None,
        }
    ]
    assert payload["other_files"] == ["README"]


def test_describe_resolves_an_overlay_profile_across_repositories(
    profile_world: SimpleNamespace, start_server: Any
) -> None:
    """The spikyatlinux case: an overlay profile whose parent references
    another repository by ``repo:profile`` colon form resolves through the
    gate into the referenced repository's profile."""
    payload = _describe(start_server(), profile="overlay-leaf", repository="mcp-profiles-overlay")
    assert payload["status"] == "ok"
    assert payload["selected"] is False
    assert payload["hierarchy_error"] is None
    assert [entry["path"] for entry in payload["hierarchy"]] == [
        str(profile_world.base),
        str(profile_world.overlay_leaf),
    ]
    assert payload["hierarchy"][0]["repository"] == "mcp-profiles-declaring"
    assert payload["hierarchy"][1]["repository"] == "mcp-profiles-overlay"
    by_path = {entry["path"]: entry for entry in payload["variables"]}
    assert by_path[str(profile_world.base / "make.defaults")]["repository"] == (
        "mcp-profiles-declaring"
    )


def test_describe_degrades_a_broken_parent_chain_with_a_reason(
    profile_world: SimpleNamespace, start_server: Any
) -> None:
    """A dangling parent reference degrades the hierarchy section — the real
    Portage swallows the ParseError, the facade turns it into a reason —
    while the rest of the report stands."""
    payload = _describe(start_server(), profile="broken-parent")
    assert payload["status"] == "ok"
    assert payload["hierarchy"] == []
    assert "could not be resolved" in payload["hierarchy_error"]
    assert payload["reason"] is None


def test_describe_refuses_an_unknown_profile_with_its_path(
    profile_world: SimpleNamespace, start_server: Any
) -> None:
    payload = _describe(start_server(), profile="nope")
    assert payload["status"] == "profile_not_found"
    assert "nope" in payload["reason"]
    assert payload["hierarchy"] == []
    assert payload["variables"] == []


# --- the switch ------------------------------------------------------------------------------


def _set_profile(server: LiveServer, **arguments: Any) -> dict[str, Any]:
    return _payload(_call(server, "set_profile", arguments))


def test_set_switches_idempotently_and_carries_the_server_warnings(
    profile_world: SimpleNamespace, start_server: Any
) -> None:
    """The happy path follows the toolchains precedent: switch to the
    target the host already reports — safe on any machine — and the real
    ``eselect`` runs end to end. The experimental status and the deprecated
    file warn from the server's own data; the listing then marks the
    selection."""
    world = profile_world
    world.link.symlink_to(str(world.desktop))
    server = start_server()

    payload = _set_profile(server, profile="desktop")

    assert payload["status"] == "switched"
    assert payload["reason"] is None
    assert payload["selected"] == str(world.desktop)
    assert world.link.is_symlink()
    assert os.path.realpath(str(world.link)) == str(world.desktop)
    assert len(payload["warnings"]) == 2
    assert any("experimental" in warning for warning in payload["warnings"])
    assert any(
        "deprecated" in warning and "some-replacement" in warning for warning in payload["warnings"]
    )

    listing = _list_profiles(server)
    selected = [entry for entry in listing["profiles"] if entry["selected"]]
    assert [entry["profile"] for entry in selected] == ["desktop"]


def test_set_switches_to_an_overlay_target(
    profile_world: SimpleNamespace, start_server: Any
) -> None:
    """A target declared by an overlay repository switches with its explicit
    qualification — the bentoo/spikyatlinux shape."""
    world = profile_world
    world.link.symlink_to(str(world.base))
    server = start_server()

    payload = _set_profile(server, profile="overlay-leaf", repository="mcp-profiles-overlay")

    assert payload["status"] == "switched"
    assert payload["repository"] == "mcp-profiles-overlay"
    assert payload["selected"] == str(world.overlay_leaf)
    assert os.path.realpath(str(world.link)) == str(world.overlay_leaf)


def test_set_refuses_an_undeclared_target_and_changes_nothing(
    profile_world: SimpleNamespace, start_server: Any
) -> None:
    """A directory no descriptor declares for the host architecture is
    refused before the run; the selection stays."""
    world = profile_world
    world.link.symlink_to(str(world.base))
    server = start_server()

    payload = _set_profile(server, profile="undeclared")

    assert payload["status"] == "invalid_target"
    assert "profiles.desc" in payload["reason"]
    assert payload["selected"] == str(world.base)
    assert os.path.realpath(str(world.link)) == str(world.base)


def test_set_refuses_an_unknown_repository(
    profile_world: SimpleNamespace, start_server: Any
) -> None:
    server = start_server()
    payload = _set_profile(server, profile="base", repository="cobol")
    assert payload["status"] == "repository_not_found"
    assert "cobol" in payload["reason"]


def test_set_refuses_when_the_link_is_not_a_symlink(
    profile_world: SimpleNamespace, start_server: Any
) -> None:
    """The shape eselect refuses — the server refuses it before the run and
    the file is untouched."""
    world = profile_world
    world.link.write_text("not a symlink\n")
    server = start_server()

    payload = _set_profile(server, profile="base")

    assert payload["status"] == "link_not_a_symlink"
    assert world.link.read_text() == "not a symlink\n"


def test_set_refuses_a_protected_link_path(
    profile_world: SimpleNamespace, start_server: Any
) -> None:
    """The daemon's configured protection rules reach the switch: a pattern
    matching the link path refuses with ``protected_path`` and the selection
    stays."""
    from conftest import TEST_TOKEN, free_port

    world = profile_world
    world.link.symlink_to(str(world.base))
    port = free_port()
    config = (
        f'[server]\nhost = "127.0.0.1"\nport = {port}\ntoken = "{TEST_TOKEN}"\n\n'
        f"[protected_paths]\npatterns = ['{re.escape(str(world.link))}']\n"
    )
    server = start_server(port=port, config_text=config)

    payload = _set_profile(server, profile="base")

    assert payload["status"] == "protected_path"
    assert "protected path" in payload["reason"]
    assert os.path.realpath(str(world.link)) == str(world.base)
