"""Unit tests for the package-set tool handlers (:mod:`mcp_gentoo.package_sets`).

The handlers are thin: each delegates to a :mod:`mcp_gentoo.portage_sets`
function and shapes the documented response. A fake adapter — a stand-in
injected over the module attribute the handlers call — pins the response
shape clients see. The real-Portage behaviour (the registry, the files) lives
in ``tests/integration``; the boundary audit in ``test_portage_boundary.py``
keeps this module free of ``portage`` imports.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from conftest import read_journal_entries

from mcp_gentoo import package_sets, portage_sets
from mcp_gentoo.portage_sets import (
    GetSetStatus,
    RejectedAtom,
    RejectionReason,
    SetEntry,
    SetKind,
    SetMembershipResult,
    SetMutationResult,
    SetStatus,
)

# Every test in this module calls the gated mutation handlers: the shared
# journal_session fixture opens the session the gate admits, and the
# mutations land in the temporary journal (add-session-history).
pytestmark = pytest.mark.usefixtures("journal_session")


@pytest.fixture
def fake_list(monkeypatch: pytest.MonkeyPatch) -> Any:
    calls: list[int] = []

    def _list_sets() -> tuple[SetEntry, ...]:
        calls.append(1)
        return (
            SetEntry(name="myset", kind=SetKind.USER),
            SetEntry(name="world", kind=SetKind.SYSTEM),
        )

    monkeypatch.setattr(portage_sets, "list_sets", _list_sets)
    return calls


def test_list_sets_shapes_each_entry_with_name_and_kind(fake_list: list[int]) -> None:
    payload = package_sets.handle_list_sets()
    assert payload == {
        "sets": [
            {"name": "myset", "kind": "user"},
            {"name": "world", "kind": "system"},
        ]
    }
    assert len(fake_list) == 1


def test_list_sets_payload_is_json_compatible(fake_list: list[int]) -> None:
    payload = package_sets.handle_list_sets()
    assert json.loads(json.dumps(payload)) == payload


def test_get_set_shapes_a_found_membership(monkeypatch: pytest.MonkeyPatch) -> None:
    result = SetMembershipResult(
        status=GetSetStatus.FOUND,
        set="world",
        kind=SetKind.SYSTEM,
        atoms=("app-foo/bar-1.0", "cat/pkg"),
        total=633,
        offset=0,
        limit=512,
    )
    monkeypatch.setattr(portage_sets, "get_set", lambda name, offset, limit: result)
    payload = package_sets.handle_get_set("world")
    assert payload == {
        "status": "found",
        "set": "world",
        "kind": "system",
        "atoms": ["app-foo/bar-1.0", "cat/pkg"],
        "total": 633,
        "offset": 0,
        "limit": 512,
        "reason": None,
    }
    assert json.loads(json.dumps(payload)) == payload


def test_get_set_shapes_not_found_with_null_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    result = SetMembershipResult(
        status=GetSetStatus.SET_NOT_FOUND,
        set="ghost",
        reason="no set named 'ghost' exists on this host",
    )
    monkeypatch.setattr(portage_sets, "get_set", lambda name, offset, limit: result)
    payload = package_sets.handle_get_set("ghost")
    assert payload["status"] == "set_not_found"
    assert payload["kind"] is None
    assert payload["atoms"] == []
    assert payload["total"] == 0
    assert payload["reason"] == "no set named 'ghost' exists on this host"


def test_get_set_passes_pagination_to_the_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def _get(name: str, offset: int, limit: int) -> SetMembershipResult:
        seen.update(name=name, offset=offset, limit=limit)
        return SetMembershipResult(
            status=GetSetStatus.FOUND, set=name, kind=SetKind.USER, offset=offset, limit=limit
        )

    monkeypatch.setattr(portage_sets, "get_set", _get)
    package_sets.handle_get_set("myset", 10, 25)
    assert seen == {"name": "myset", "offset": 10, "limit": 25}


@pytest.mark.parametrize(
    ("offset", "limit", "expected"),
    [(-1, 512, "offset must be at least 0, got -1"), (0, 0, "limit must be at least 1, got 0")],
)
def test_get_set_rejects_bad_pagination(offset: int, limit: int, expected: str) -> None:
    payload = package_sets.handle_get_set("myset", offset, limit)
    assert payload["status"] == "invalid_page"
    assert payload["reason"] == expected


@pytest.mark.parametrize(
    "result",
    [
        SetMutationResult(SetStatus.OK),
        SetMutationResult(SetStatus.SET_EXISTS, reason="a set named 'world' already exists"),
        SetMutationResult(SetStatus.INVALID_SET_NAME, reason="the set name is empty"),
    ],
)
def test_create_set_shapes_status_and_reason(
    monkeypatch: pytest.MonkeyPatch, result: SetMutationResult
) -> None:
    monkeypatch.setattr(portage_sets, "create_set", lambda name: result)
    payload = package_sets.handle_create_set("world")
    assert payload == {"status": str(result.status), "reason": result.reason}
    # create/delete carry no per-atom lists
    assert "applied" not in payload
    assert "rejected" not in payload


def test_delete_set_shapes_status_and_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        portage_sets,
        "delete_set",
        lambda name: SetMutationResult(SetStatus.SYSTEM_SET, reason="read-only"),
    )
    payload = package_sets.handle_delete_set("world")
    assert payload == {"status": "system_set", "reason": "read-only"}
    assert "applied" not in payload


@pytest.mark.parametrize("tool", ["add_to_set", "remove_from_set"])
def test_edit_tools_shape_applied_and_rejected(monkeypatch: pytest.MonkeyPatch, tool: str) -> None:
    result = SetMutationResult(
        status=SetStatus.OK,
        applied=("cat/pkg",),
        rejected=(RejectedAtom("bad atom", RejectionReason.INVALID_ATOM),),
    )
    monkeypatch.setattr(portage_sets, tool, lambda name, atoms: result)
    handler = getattr(package_sets, f"handle_{tool}")
    payload = handler("myset", ["cat/pkg", "bad atom"])
    assert payload == {
        "status": "ok",
        "reason": None,
        "applied": ["cat/pkg"],
        "rejected": [{"atom": "bad atom", "reason": "invalid_atom"}],
    }
    assert json.loads(json.dumps(payload)) == payload


def test_an_edit_tool_passes_name_and_atoms_to_the_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def _add(name: str, atoms: list[str]) -> SetMutationResult:
        seen["name"] = name
        seen["atoms"] = atoms
        return SetMutationResult(SetStatus.OK)

    monkeypatch.setattr(portage_sets, "add_to_set", _add)
    package_sets.handle_add_to_set("myset", ["cat/pkg", "dev-lang/python"])
    assert seen == {"name": "myset", "atoms": ["cat/pkg", "dev-lang/python"]}


def test_the_six_tool_names_follow_the_handle_convention() -> None:
    assert package_sets.TOOL_NAMES == (
        "list_sets",
        "get_set",
        "create_set",
        "delete_set",
        "add_to_set",
        "remove_from_set",
    )
    assert all(
        name == handler.__name__.removeprefix("handle_")
        for name, handler in package_sets._TOOL_HANDLERS
    )


def test_register_adds_every_tool_with_a_docstring() -> None:
    registered: list[tuple[Any, str]] = []

    class FakeServer:
        def add_tool(self, handler: Any, name: str) -> None:
            registered.append((handler, name))

    package_sets.register(FakeServer())  # type: ignore[arg-type]
    assert [name for _, name in registered] == list(package_sets.TOOL_NAMES)
    for handler, _ in registered:
        assert handler.__doc__, "every handler must document itself for MCP clients"


def test_create_set_records_the_mutation_in_the_journal(monkeypatch: pytest.MonkeyPatch) -> None:
    """The successful write lands in the session journal (add-session-history)."""
    monkeypatch.setattr(portage_sets, "create_set", lambda name: SetMutationResult(SetStatus.OK))
    payload = package_sets.handle_create_set("world")
    assert payload["status"] == str(SetStatus.OK)
    (entry,) = read_journal_entries().values()
    assert entry["tool"] == "create_set"
    assert entry["parameters"] == {"name": "world"}
    assert entry["finished"] is True
