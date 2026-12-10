"""Integration tests for the package-set tools (add-package-sets tasks 1.4,
4.2).

Everything here runs against the real server subprocess and the real Portage
registry: the tools' contract is what the host's set configuration says, and
a mock would only reproduce assumptions. ``portage`` is imported lazily
inside tests where a tree handle is needed, so a machine without it can
still collect the base server suite in this directory.

The read-side tests (1.4) run against the real host registry. The mutation
tests (4.2) point the set tools at an **isolated config root** through
``MCP_GENTOO_PORTAGE_CONFIG_ROOT`` (design decision 4, risk 2): the server
subprocess inherits the variable, so it builds the registry from — and
writes user sets to — a tmp directory, never the real ``/etc/portage/sets``
(which a non-root test run cannot write anyway). pytest removes the tmp
directory afterwards, so no host state is touched.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2
import pytest
from conftest import LiveServer
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

USERSETS_DIR = Path("/etc/portage/sets")
#: The set names the host's global sets.conf always defines as system.
ALWAYS_SYSTEM = ("world", "system", "security")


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
    """A set name no existing set or file can collide with."""
    return f"mcp-gentoo-test-{uuid.uuid4().hex}"


# --- task 1.4: the read side against the real registry ------------------------


def test_list_sets_reports_kinds_and_sorting(start_server: Any) -> None:
    """``list_sets`` names every set with a valid kind, sorted, and reports
    the always-system sets as ``system``."""
    server = start_server()
    payload = _payload(_call(server, "list_sets", {}))
    sets = payload["sets"]
    assert sets, "the host carries at least the global system sets"

    names = [entry["name"] for entry in sets]
    assert names == sorted(names), "entries are sorted by name"
    assert all(entry["kind"] in ("system", "user") for entry in sets)

    by_name = {entry["name"]: entry["kind"] for entry in sets}
    for name in ALWAYS_SYSTEM:
        assert by_name.get(name) == "system", f"{name} must be a system set"


def test_list_sets_user_entries_match_the_filesystem(start_server: Any) -> None:
    """Every ``user`` entry corresponds to a file under the usersets
    directory, and vice versa — derived from the host, not pinned."""
    server = start_server()
    payload = _payload(_call(server, "list_sets", {}))
    reported_users = {entry["name"] for entry in payload["sets"] if entry["kind"] == "user"}
    assert reported_users == _usersets_on_disk()


def _usersets_on_disk() -> set[str]:
    """The user-set names the real usersets directory currently holds.

    Mirrors the loader's skip rules (dotfiles, ``~`` backups, ``.metadata``)
    so the expectation tracks what Portage itself would build.
    """
    if not USERSETS_DIR.is_dir():
        return set()
    names: set[str] = set()
    for path in USERSETS_DIR.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(USERSETS_DIR).as_posix()
        base = rel.rsplit("/", 1)[-1]
        if base.startswith(".") or base.endswith("~") or base.endswith(".metadata"):
            continue
        names.add(rel)
    return names


# --- task 4.2: mutation end-to-end (isolated config root) ----------------------


@dataclass(frozen=True)
class _Isolated:
    """An isolated Portage config root: where the mutation tests point the
    set tools so they never touch the real ``/etc/portage/sets`` (design
    decision 4, risk 2)."""

    root: Path
    usersets: Path


@pytest.fixture
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Isolated:
    """Set ``MCP_GENTOO_PORTAGE_CONFIG_ROOT`` to a tmp config root for one
    test. The server subprocess inherits the variable, so its set tools build
    the registry from — and write user sets to — the tmp root. pytest removes
    ``tmp_path`` afterwards, so no host state is touched."""
    root = tmp_path / "portage-root"
    root.mkdir()
    monkeypatch.setenv("MCP_GENTOO_PORTAGE_CONFIG_ROOT", str(root))
    return _Isolated(root=root, usersets=root / "etc" / "portage" / "sets")


def _read_set_lines(usersets: Path, name: str) -> set[str]:
    """The trimmed non-empty lines of a set file under the isolated root."""
    path = usersets / name
    if not path.exists():
        return set()
    return {line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()}


def test_create_then_list_then_delete(start_server: Any, isolated: _Isolated) -> None:
    """The full user-set lifecycle: create → listed as user → delete → gone."""
    server = start_server()
    name = _unique_name()

    created = _payload(_call(server, "create_set", {"name": name}))
    assert created == {"status": "ok", "reason": None}
    assert (isolated.usersets / name).exists()

    listed = _payload(_call(server, "list_sets", {}))
    kinds = {entry["name"]: entry["kind"] for entry in listed["sets"]}
    assert kinds.get(name) == "user"

    deleted = _payload(_call(server, "delete_set", {"name": name}))
    assert deleted["status"] == "ok"
    assert not (isolated.usersets / name).exists()

    listed_after = _payload(_call(server, "list_sets", {}))
    assert name not in {entry["name"] for entry in listed_after["sets"]}


def test_add_and_remove_applies_partially(
    start_server: Any, isolated: _Isolated, package_list: tuple[str, ...]
) -> None:
    """add/remove apply the valid atoms, reject the rest with reasons, and
    the file reflects exactly the valid atoms."""
    server = start_server()
    name = _unique_name()
    _call(server, "create_set", {"name": name})

    valid = list(package_list[:2])
    invalid = "not an atom"
    added = _payload(_call(server, "add_to_set", {"name": name, "atoms": [*valid, invalid]}))
    assert added["status"] == "ok"
    assert added["applied"] == valid
    assert added["rejected"] == [{"atom": invalid, "reason": "invalid_atom"}]
    assert _read_set_lines(isolated.usersets, name) == set(valid)

    # Adding an atom the set already carries is reported, not re-applied.
    again = _payload(_call(server, "add_to_set", {"name": name, "atoms": [valid[0]]}))
    assert again["applied"] == []
    assert again["rejected"] == [{"atom": valid[0], "reason": "already_in_set"}]

    # Remove a member, an absent atom, and an invalid one.
    absent = "app-misc/definitely-not-in-the-set"
    removed = _payload(
        _call(server, "remove_from_set", {"name": name, "atoms": [valid[0], absent, invalid]})
    )
    assert removed["status"] == "ok"
    assert removed["applied"] == [valid[0]]
    assert {"atom": absent, "reason": "not_in_set"} in removed["rejected"]
    assert {"atom": invalid, "reason": "invalid_atom"} in removed["rejected"]
    assert _read_set_lines(isolated.usersets, name) == {valid[1]}


def test_system_sets_are_read_only(
    start_server: Any, isolated: _Isolated, package_list: tuple[str, ...]
) -> None:
    """delete/add/remove on a system set are refused with ``system_set``."""
    server = start_server()
    for tool, args in (
        ("delete_set", {"name": "world"}),
        ("add_to_set", {"name": "system", "atoms": list(package_list[:1])}),
        ("remove_from_set", {"name": "security", "atoms": list(package_list[:1])}),
    ):
        payload = _payload(_call(server, tool, args))
        assert payload["status"] == "system_set", f"{tool} on a system set must be refused"
        assert payload.get("reason")


def test_create_set_rejects_collisions_and_bad_names(
    start_server: Any, isolated: _Isolated
) -> None:
    """A name that collides with a system set, or breaks the grammar, is
    refused; an existing user set is not shadowed."""
    server = start_server()

    collide = _payload(_call(server, "create_set", {"name": "world"}))
    assert collide["status"] == "set_exists"

    for bad in ("@world", ".hidden", "trailing~", "a/b", ""):
        refused = _payload(_call(server, "create_set", {"name": bad}))
        assert refused["status"] == "invalid_set_name", f"{bad!r} must be refused"
        assert refused.get("reason")

    # A created user set cannot be created again under the same name.
    name = _unique_name()
    assert _payload(_call(server, "create_set", {"name": name}))["status"] == "ok"
    assert _payload(_call(server, "create_set", {"name": name}))["status"] == "set_exists"


def test_edit_reports_a_missing_set(
    start_server: Any, isolated: _Isolated, package_list: tuple[str, ...]
) -> None:
    """add/remove on a name no set carries is ``set_not_found``."""
    server = start_server()
    missing = _unique_name()
    for tool in ("add_to_set", "remove_from_set"):
        payload = _payload(_call(server, tool, {"name": missing, "atoms": list(package_list[:1])}))
        assert payload["status"] == "set_not_found"


# --- task 5.3: get_set membership against real Portage -------------------------


def test_get_set_resolves_a_reference_defined_set(start_server: Any) -> None:
    """``world``'s definition is a reference body (``@profile @selected
    @system``); get_set reports its resolved members, not the empty literal
    body its raw atoms would give (design decision 10)."""
    server = start_server()
    payload = _payload(_call(server, "get_set", {"name": "world"}))
    assert payload["status"] == "found"
    assert payload["kind"] == "system"
    assert payload["total"] > 0, "a reference-defined world must resolve to real members"
    assert 0 < len(payload["atoms"]) <= payload["limit"]


def test_get_set_reports_a_system_set_kind(start_server: Any) -> None:
    server = start_server()
    payload = _payload(_call(server, "get_set", {"name": "system"}))
    assert payload["status"] == "found"
    assert payload["kind"] == "system"
    assert payload["total"] >= 0


def test_get_set_reports_an_unknown_name(start_server: Any) -> None:
    server = start_server()
    payload = _payload(_call(server, "get_set", {"name": _unique_name()}))
    assert payload["status"] == "set_not_found"
    assert payload["kind"] is None
    assert payload["atoms"] == []
    assert payload["reason"]


def test_get_set_user_set_membership_and_pagination(
    start_server: Any, isolated: _Isolated, package_list: tuple[str, ...]
) -> None:
    """An isolated user set: get_set reports its members sorted, with a
    correct total, and pages advance through them."""
    server = start_server()
    name = _unique_name()
    _call(server, "create_set", {"name": name})
    atoms = sorted(package_list[:3])
    _call(server, "add_to_set", {"name": name, "atoms": list(atoms)})

    first = _payload(_call(server, "get_set", {"name": name, "limit": 2}))
    assert first["status"] == "found"
    assert first["kind"] == "user"
    assert first["total"] == 3
    assert first["atoms"] == atoms[:2]

    second = _payload(_call(server, "get_set", {"name": name, "offset": 2, "limit": 2}))
    assert second["atoms"] == atoms[2:]
    assert second["total"] == 3
