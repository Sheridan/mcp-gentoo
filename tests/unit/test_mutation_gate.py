"""Unit tests for the mutation gate and the session recording.

The contract under test (add-session-history 4.2, 4.3): every gated
mutation tool refuses ``no_active_session`` before any side effect when no
session is active, and the mutations that succeed inside a session record
their full payload — parameters and result as returned.

The sweep calls all 29 gated tools. The refusal direction is safe without
fakes only because the gate is the first act of every handler — the
``session_gated`` wrapper runs it before the handler body — so every facade
the tools call sits behind a tripwire here: a gate-ordering regression
fails the sweep loudly instead of writing configuration. The recording
direction runs on the tools that need no host state (the filesystem under
``tmp_path``) plus ``sync_repository`` behind a fake ``start_sync``; the
configuration writers' recording coverage lives in their own adapted
suites, which run under the shared ``journal_session`` fixture.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import anyio
import pytest

from mcp_gentoo import (
    config_updates,
    file_tools,
    package_keywords,
    package_licenses,
    package_masks,
    package_sets,
    package_use_flags,
    portage_config_updates,
    portage_keywords,
    portage_licenses,
    portage_masks,
    portage_repositories,
    portage_sets,
    profiles,
    repo_sync,
    repositories,
    session_journal,
    toolchains,
)
from mcp_gentoo.session_journal import NO_ACTIVE_SESSION

#: The 28 gated mutation tools, in the order the tasks list them.
GATED_TOOLS: tuple[str, ...] = (
    "create_path",
    "edit_file",
    "delete_path",
    "rename_path",
    "copy_path",
    "chown_path",
    "chmod_path",
    "flag_on",
    "flag_off",
    "flag_rm",
    "create_set",
    "delete_set",
    "add_to_set",
    "remove_from_set",
    "add_keywords",
    "remove_keywords",
    "mask_package",
    "unmask_package",
    "accept_license",
    "decline_license",
    "accept_license_group",
    "decline_license_group",
    "set_profile",
    "set_toolchain_version",
    "add_repository",
    "add_repository_from_url",
    "remove_repository",
    "sync_repository",
    "update_package_configuration",
)

#: The filesystem tools among them — the ones the sweep can drive for real.
FS_TOOLS = frozenset(GATED_TOOLS[:7])


def _run(coroutine_factory: Callable[[], Any]) -> dict[str, Any]:
    return anyio.run(coroutine_factory)


def _cases(tmp_path: Path) -> dict[str, Callable[[], dict[str, Any]]]:
    """One plausible call per gated tool, keyed by tool name.

    The arguments never execute while the gate holds — they exist so the
    sweep exercises every handler's real signature.
    """
    t = tmp_path
    return {
        "create_path": lambda: _run(lambda: file_tools.handle_create_path(str(t / "sweep-create"))),
        "edit_file": lambda: _run(
            lambda: file_tools.handle_edit_file(str(t / "sweep-edit"), content="new")
        ),
        "delete_path": lambda: _run(lambda: file_tools.handle_delete_path(str(t / "sweep-create"))),
        "rename_path": lambda: _run(
            lambda: file_tools.handle_rename_path(str(t / "sweep-a"), str(t / "sweep-b"))
        ),
        "copy_path": lambda: _run(
            lambda: file_tools.handle_copy_path(str(t / "sweep-a"), str(t / "sweep-b"))
        ),
        "chown_path": lambda: _run(
            lambda: file_tools.handle_chown_path(str(t / "sweep-create"), owner="root")
        ),
        "chmod_path": lambda: _run(
            lambda: file_tools.handle_chmod_path(str(t / "sweep-create"), mode=0o600)
        ),
        "flag_on": lambda: package_use_flags.handle_flag_on(["ssl"]),
        "flag_off": lambda: package_use_flags.handle_flag_off(["ssl"]),
        "flag_rm": lambda: package_use_flags.handle_flag_rm(["ssl"]),
        "create_set": lambda: package_sets.handle_create_set("sweepset"),
        "delete_set": lambda: package_sets.handle_delete_set("sweepset"),
        "add_to_set": lambda: package_sets.handle_add_to_set("sweepset", ["dev-libs/openssl"]),
        "remove_from_set": lambda: package_sets.handle_remove_from_set(
            "sweepset", ["dev-libs/openssl"]
        ),
        "add_keywords": lambda: package_keywords.handle_add_keywords(
            ["dev-libs/openssl"], ["amd64"]
        ),
        "remove_keywords": lambda: package_keywords.handle_remove_keywords(
            ["dev-libs/openssl"], ["amd64"]
        ),
        "mask_package": lambda: package_masks.handle_mask_package(["dev-libs/openssl"], "sweep"),
        "unmask_package": lambda: package_masks.handle_unmask_package(["dev-libs/openssl"]),
        "accept_license": lambda: package_licenses.handle_accept_license("GPL-2"),
        "decline_license": lambda: package_licenses.handle_decline_license("GPL-2"),
        "accept_license_group": lambda: package_licenses.handle_accept_license_group("FREE"),
        "decline_license_group": lambda: package_licenses.handle_decline_license_group("FREE"),
        "set_profile": lambda: profiles.handle_set_profile("sweep-profile"),
        "set_toolchain_version": lambda: toolchains.handle_set_toolchain_version("gcc", "15"),
        "add_repository": lambda: repositories.handle_add_repository("sweep-repo"),
        "add_repository_from_url": lambda: repositories.handle_add_repository_from_url(
            "sweep-repo", "git://example.invalid/sweep.git"
        ),
        "remove_repository": lambda: repositories.handle_remove_repository("sweep-repo"),
        "sync_repository": lambda: repositories.handle_sync_repository(["sweep"]),
        "update_package_configuration": lambda: config_updates.handle_update_package_configuration(
            str(t / "sweep-x.conf"), action="keep_existing"
        ),
    }


@pytest.fixture
def tripwires(monkeypatch: pytest.MonkeyPatch) -> None:
    """Trip every facade the gated tools call: reaching one is a gate failure.

    The refusal sweep depends on the gate being the first act of every call —
    the ``session_gated`` wrapper runs it before the handler body. If that
    ordering ever breaks, these raise instead of writing host configuration —
    the sweep fails loudly on a unit machine that may run as root (the QEMU
    VM does).
    """

    def trip(name: str) -> Callable[..., Any]:
        def boom(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError(f"{name} was reached without a session — the gate ordering broke")

        return boom

    monkeypatch.setattr(package_use_flags, "write_flags", trip("write_flags"))
    for fn in ("create_set", "delete_set", "add_to_set", "remove_from_set"):
        monkeypatch.setattr(portage_sets, fn, trip(f"portage_sets.{fn}"))
    for fn in ("add_keywords", "remove_keywords"):
        monkeypatch.setattr(portage_keywords, fn, trip(f"portage_keywords.{fn}"))
    for fn in ("mask_package", "unmask_package"):
        monkeypatch.setattr(portage_masks, fn, trip(f"portage_masks.{fn}"))
    for fn in (
        "accept_license",
        "decline_license",
        "accept_license_group",
        "decline_license_group",
    ):
        monkeypatch.setattr(portage_licenses, fn, trip(f"portage_licenses.{fn}"))
    monkeypatch.setattr(profiles, "_switch", trip("profiles._switch"))
    monkeypatch.setattr(toolchains, "set_toolchain_version", trip("set_toolchain_version"))
    monkeypatch.setattr(
        repositories, "_already_configured", trip("repositories._already_configured")
    )
    monkeypatch.setattr(
        portage_repositories, "list_repositories", trip("portage_repositories.list_repositories")
    )
    monkeypatch.setattr(repo_sync, "start_sync", trip("repo_sync.start_sync"))
    monkeypatch.setattr(
        portage_config_updates,
        "config_protect_snapshot",
        trip("portage_config_updates.config_protect_snapshot"),
    )
    monkeypatch.setattr(config_updates, "check_mutation", trip("config_updates.check_mutation"))


@pytest.fixture(autouse=True)
def isolated_journal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the journal at a temporary data directory; no session open.

    The recording tests open their own session; nothing here writes under
    ``/var/lib``.
    """
    data = tmp_path / "journal-data"
    monkeypatch.setenv(session_journal.DATA_DIR_ENV_VAR, str(data))
    session_journal.configure(str(data))


def _entries() -> dict[str, Any]:
    """The active session's recorded calls, in write order."""
    session = session_journal.current_session()
    assert session is not None
    raw = (session_journal.journal_root() / session / session_journal.CALLS_FILE).read_text(
        encoding="utf-8"
    )
    entries: dict[str, Any] = json.loads(raw)
    return entries


# --- the refusal sweep ----------------------------------------------------------------


@pytest.mark.parametrize("tool", GATED_TOOLS)
def test_gate_refuses_without_a_session(tool: str, tmp_path: Path, tripwires: None) -> None:
    """Every gated tool refuses ``no_active_session`` — before any side effect.

    The tripwires make "before any side effect" a fact the test enforces:
    a handler that reaches its facade fails here instead of mutating.
    """
    payload = _cases(tmp_path)[tool]()
    assert payload["status"] == NO_ACTIVE_SESSION
    assert "start_session" in payload["reason"]


def test_the_sweep_covers_all_gated_tools() -> None:
    """The case table and the gated-tool list are the same 29 names."""
    assert set(_cases(Path("/tmp"))) == set(GATED_TOOLS)
    assert len(GATED_TOOLS) == 29


def test_refused_fs_mutations_touch_nothing(tmp_path: Path, tripwires: None) -> None:
    """After the whole fs sweep runs with no session, no target exists."""
    cases = _cases(tmp_path)
    for tool in sorted(FS_TOOLS):
        cases[tool]()
    for name in ("sweep-create", "sweep-a", "sweep-b", "sweep-edit"):
        assert not (tmp_path / name).exists(), f"{name} was created without a session"


# --- the recording direction -------------------------------------------------------------


def test_a_refused_mutation_records_nothing(tmp_path: Path) -> None:
    """The journal answers "what changed", not "what was tried" (design 6)."""
    session_journal.start_session()
    payload = _run(lambda: file_tools.handle_create_path("/boot/sweep-x"))
    assert payload["status"] == "protected_path"
    assert _entries() == {}


@pytest.mark.parametrize(
    "tool",
    ["create_path", "edit_file", "delete_path", "rename_path", "copy_path", "chmod_path"],
)
def test_successful_fs_mutation_records_its_full_payload(tool: str, tmp_path: Path) -> None:
    """Inside a session, a successful mutation records tool, parameters, result."""
    cases = _cases(tmp_path)
    if tool == "edit_file":
        (tmp_path / "sweep-edit").write_text("old", encoding="utf-8")
    if tool == "delete_path":
        (tmp_path / "sweep-create").write_text("gone", encoding="utf-8")
    if tool in ("rename_path", "copy_path"):
        (tmp_path / "sweep-a").write_text("payload", encoding="utf-8")
    if tool == "chmod_path":
        (tmp_path / "sweep-create").write_text("target", encoding="utf-8")
    session_journal.start_session()
    payload = cases[tool]()
    assert payload["status"] == "ok", payload
    entries = _entries()
    assert len(entries) == 1, entries
    entry = next(iter(entries.values()))
    assert entry["tool"] == tool
    assert entry["finished"] is True
    # The recorded result is the tool's own payload, as returned.
    assert entry["result"] == payload
    # The parameters carry the call's arguments.
    assert isinstance(entry["parameters"], dict)
    assert entry["parameters"]


def test_sync_repository_records_deferred_and_unfinished(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The deferred record starts ``finished: false`` with the immediate result."""
    monkeypatch.setattr(repo_sync, "start_sync", lambda repos: None)
    session_journal.start_session()
    payload = repositories.handle_sync_repository(["sweep"])
    assert payload["status"] == "started"
    entries = _entries()
    assert len(entries) == 1
    entry = next(iter(entries.values()))
    assert entry["tool"] == "sync_repository"
    assert entry["finished"] is False
    assert entry["parameters"] == {"repositories": ["sweep"]}
    assert entry["result"] == payload
