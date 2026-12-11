"""Unit tests for the repository read adapter (:mod:`mcp_gentoo.portage_repositories`).

The adapter's single Portage touchpoint is ``_build_settings``; these tests
monkeypatch it to return a fake settings whose ``.repositories`` is a fake
loader over fake ``RepoConfig`` objects, so the suite imports no Portage and
runs on any machine (the boundary audit in ``test_portage_boundary.py``
enforces this). Real-Portage behaviour — the live ``settings.repositories``
contents — lives in ``tests/integration``.
"""

from __future__ import annotations

from typing import Any

import pytest

from mcp_gentoo import portage_repositories
from mcp_gentoo.portage_repositories import (
    RepositoryEntry,
    _aliases,
    _entry,
    _main_name,
    get_repository,
    list_repositories,
    master_dependents,
)


class FakeRepo:
    """Stands in for a Portage ``RepoConfig``: only the read attributes are set."""

    def __init__(
        self,
        name: str,
        *,
        location: str | None = None,
        sync_type: str | None = None,
        sync_uri: str | None = None,
        auto_sync: str | None = None,
        priority: int | None = None,
        masters: tuple[Any, ...] = (),
        aliases: Any = None,
        volatile: bool | None = None,
    ) -> None:
        self.name = name
        self.location = location
        self.sync_type = sync_type
        self.sync_uri = sync_uri
        self.auto_sync = auto_sync
        self.priority = priority
        self.masters = masters
        self.aliases = aliases
        self.volatile = volatile


class FakeLoader:
    """Stands in for ``RepoConfigLoader``: iterable, with ``mainRepo()``."""

    def __init__(self, repos: list[FakeRepo], main_name: str | None = None) -> None:
        self._repos = repos
        self._main_name = main_name

    def __iter__(self):
        return iter(self._repos)

    def mainRepo(self) -> FakeRepo | None:
        if self._main_name is None:
            return None
        return next((r for r in self._repos if r.name == self._main_name), None)


class FakeSettings:
    def __init__(self, loader: FakeLoader) -> None:
        self.repositories = loader


def _patch_settings(monkeypatch: pytest.MonkeyPatch, loader: FakeLoader) -> None:
    monkeypatch.setattr(portage_repositories, "_build_settings", lambda: FakeSettings(loader))


def test_aliases_normalizes_none_string_and_sequence() -> None:
    assert _aliases(None) == ()
    assert _aliases("alpha beta") == ("alpha", "beta")
    assert _aliases("") == ()
    assert _aliases(["gamma", "delta"]) == ("gamma", "delta")


def test_entry_copies_facts_and_computes_is_main() -> None:
    master = FakeRepo("gentoo")
    repo = FakeRepo(
        "guru",
        location="/var/db/repos/guru",
        sync_type="git",
        sync_uri="https://example.invalid/guru.git",
        auto_sync="yes",
        priority=None,
        masters=(master,),
        aliases="guru-overlay",
        volatile=False,
    )
    entry = _entry(repo, "gentoo")
    assert entry == RepositoryEntry(
        name="guru",
        location="/var/db/repos/guru",
        sync_type="git",
        sync_uri="https://example.invalid/guru.git",
        auto_sync="yes",
        priority=None,
        is_main=False,
        masters=("gentoo",),
        aliases=("guru-overlay",),
        volatile=False,
    )


def test_entry_is_main_matches_main_name() -> None:
    gentoo = FakeRepo("gentoo")
    assert _entry(gentoo, "gentoo").is_main is True
    assert _entry(FakeRepo("guru"), "gentoo").is_main is False
    # No main repository resolvable: nothing is main.
    assert _entry(gentoo, None).is_main is False


def test_list_repositories_is_sorted_and_flags_main(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_settings(
        monkeypatch,
        FakeLoader(
            [FakeRepo("guru"), FakeRepo("gentoo"), FakeRepo("bentoo")],
            main_name="gentoo",
        ),
    )
    entries = list_repositories()
    assert [e.name for e in entries] == ["bentoo", "gentoo", "guru"]
    assert [e.is_main for e in entries] == [False, True, False]


def test_main_name_reads_the_loader() -> None:
    loader = FakeLoader([FakeRepo("gentoo")], main_name="gentoo")
    assert _main_name(loader) == "gentoo"
    assert _main_name(FakeLoader([FakeRepo("x")], main_name=None)) is None


def test_get_repository_found_and_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_settings(monkeypatch, FakeLoader([FakeRepo("guru"), FakeRepo("gentoo")], "gentoo"))
    found = get_repository("guru")
    assert found is not None and found.name == "guru" and found.is_main is False
    assert get_repository("nope") is None


def test_master_dependents_lists_repos_naming_the_master() -> None:
    entries = (
        _entry(FakeRepo("gentoo"), "gentoo"),
        _entry(FakeRepo("guru", masters=(FakeRepo("gentoo"),)), "gentoo"),
        _entry(FakeRepo("bentoo", masters=(FakeRepo("gentoo"),)), "gentoo"),
    )
    assert master_dependents(entries, "gentoo") == ("bentoo", "guru")
    assert master_dependents(entries, "guru") == ()
