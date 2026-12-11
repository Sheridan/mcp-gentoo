"""Unit tests for the package-set adapter (:mod:`mcp_gentoo.portage_sets`).

The adapter splits the same way ``portage_read`` does: a pure, injected
core (classification, the name grammar, the file-edit surgery) and thin
wiring that touches Portage. Every test here exercises the pure core
directly, or the wiring with ``_build_set_registry``, ``_usersets_dir``, and
``_build_atom_validator`` monkeypatched — so the suite imports no Portage
and runs on any machine (the boundary audit in ``test_portage_boundary.py``
enforces this). Real-Portage behaviour — the registry contents, a created
set appearing in ``list_sets`` — lives in ``tests/integration``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from mcp_gentoo import portage_read, portage_sets
from mcp_gentoo.portage_read import SearchMatch, SearchResult, SearchStatus
from mcp_gentoo.portage_sets import (
    GetSetStatus,
    RejectionReason,
    SetEntry,
    SetKind,
    SetMember,
    SetMutationResult,
    SetSearchStatus,
    SetStatus,
    _apply_atoms,
    _assemble_set_entries,
    _create_set_file,
    _delete_set_file,
    _is_membership_set,
    _is_portage_module,
    _member_cps,
    _member_lines,
    _paginate,
    _read_set_lines,
    _set_name_error,
    _SetRegistry,
    _sets_containing,
    _write_set_file,
    list_sets_containing,
)

#: A stand-in validator: only these exact strings are valid atoms. Comments,
#: ``@``-references, repo atoms, and garbage are all "invalid" to it, which is
#: exactly the member/non-member split the edit core must honour.
VALID_ATOMS = frozenset({"cat/pkg", "dev-lang/python", "app-misc/hello"})


def fake_validate(atom: str) -> bool:
    return atom in VALID_ATOMS


class FakeSet:
    """Stands in for a Portage set object: only ``creator`` and ``_filename``
    are ever read off the registry's values."""

    def __init__(self, creator: str, filename: str | None = None) -> None:
        self.creator = creator
        if filename is not None:
            self._filename = filename


@pytest.fixture
def patch_registry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Patch the three Portage touchpoints to a tmp usersets directory and a
    fake validator; return the directory. Tests install their own registry."""
    directory = tmp_path / "sets"
    monkeypatch.setattr(portage_sets, "_usersets_dir", lambda _settings: str(directory))
    monkeypatch.setattr(portage_sets, "_build_atom_validator", lambda: fake_validate)
    return directory


def install_registry(monkeypatch: pytest.MonkeyPatch, sets: dict[str, Any]) -> None:
    """Make ``_build_set_registry`` return *sets* over a dummy settings."""
    monkeypatch.setattr(
        portage_sets,
        "_build_set_registry",
        lambda: _SetRegistry(sets=sets, settings={"PORTAGE_CONFIGROOT": "/"}, errors=()),
    )


class FakeAtom:
    """Stands in for ``portage.dep.Atom``: stringifies but does **not** order
    (no ``__lt__``), so a ``get_set`` that sorted the raw objects would raise
    ``TypeError`` — the adapter stringifies first (design decision 10).
    ``cp`` stands in for the Atom's bare ``category/package`` property — the
    set-scoped search normalizes members through it (design decision 4 of
    ``extend-package-search-to-sets``)."""

    def __init__(self, text: str, cp: str | None = None) -> None:
        self._text = text
        self.cp = cp

    def __str__(self) -> str:
        return self._text

    def __repr__(self) -> str:
        return f"FakeAtom({self._text!r})"


class FakeConfig:
    """Stands in for ``SetConfig``: ``getSetAtoms`` returns fixed members."""

    def __init__(self, members: list[Any]) -> None:
        self._members = members

    def getSetAtoms(self, name: str) -> list[Any]:
        return self._members


def install_membership_registry(
    monkeypatch: pytest.MonkeyPatch, sets: dict[str, Any], members: list[Any]
) -> None:
    """A registry whose fake config returns *members* from ``getSetAtoms``."""
    monkeypatch.setattr(
        portage_sets,
        "_build_set_registry",
        lambda: _SetRegistry(
            sets=sets,
            settings={"PORTAGE_CONFIGROOT": "/"},
            errors=(),
            config=FakeConfig(members),
        ),
    )


# --- task 1.3: classification and assembly (pure) ------------------------------


def test_a_usersets_creator_classifies_as_user() -> None:
    entries = _assemble_set_entries([("myset", "usersets")])
    assert entries == (SetEntry(name="myset", kind=SetKind.USER),)


def test_every_other_creator_classifies_as_system() -> None:
    rows = [("world", "world"), ("system", "system"), ("openresty", "mva sets"), ("ghost", None)]
    entries = _assemble_set_entries(rows)
    assert all(entry.kind is SetKind.SYSTEM for entry in entries)
    assert [entry.name for entry in entries] == ["ghost", "openresty", "system", "world"]


def test_entries_are_sorted_by_name() -> None:
    entries = _assemble_set_entries([("zeta", "world"), ("alpha", "usersets"), ("mid", "world")])
    assert [entry.name for entry in entries] == ["alpha", "mid", "zeta"]
    assert entries[0].kind is SetKind.USER


# --- task 2.1: the name grammar (pure) -----------------------------------------


@pytest.mark.parametrize(
    ("name", "fragment"),
    [
        ("", "empty"),
        ("a/b", "path separator"),
        ("@world", "'@'"),
        (".hidden", "dotfiles"),
        ("..", "dotfiles"),
        ("backup~", "'~'"),
        ("foo.metadata", "'.metadata'"),
    ],
)
def test_a_rejected_name_names_its_rule(name: str, fragment: str) -> None:
    error = _set_name_error(name)
    assert error is not None
    assert fragment in error


@pytest.mark.parametrize("name", ["myset", "foo.bar", "foo_bar", "foo-bar", "set1", "Ünïcødé"])
def test_an_acceptable_name_has_no_error(name: str) -> None:
    assert _set_name_error(name) is None


# --- task 2.2: member-line detection and the edit core (pure) ------------------


def test_only_valid_atom_lines_are_members() -> None:
    lines = ["cat/pkg", "# a comment", "", "@world", "dev-lang/python", "cat/pkg::repo", "garbage"]
    assert _member_lines(lines, fake_validate) == {"cat/pkg", "dev-lang/python"}


def test_read_missing_file_is_empty(tmp_path: Path) -> None:
    assert _read_set_lines(str(tmp_path / "nope")) == []


def test_write_is_atomic_and_leaves_no_temp(tmp_path: Path) -> None:
    path = tmp_path / "set"
    _write_set_file(str(path), ["cat/pkg", "dev-lang/python"])
    assert path.read_text(encoding="utf-8") == "cat/pkg\ndev-lang/python\n"
    assert list(tmp_path.iterdir()) == [path]  # no leftover tempfile


def test_write_creates_a_missing_parent(tmp_path: Path) -> None:
    path = tmp_path / "deep" / "dir" / "set"
    _write_set_file(str(path), ["cat/pkg"])
    assert path.read_text(encoding="utf-8") == "cat/pkg\n"


def test_create_set_file_is_empty_and_exclusive(tmp_path: Path) -> None:
    path = tmp_path / "set"
    _create_set_file(str(path))
    assert path.read_text(encoding="utf-8") == ""
    with pytest.raises(FileExistsError):
        _create_set_file(str(path))


def test_delete_set_file_reports_absence(tmp_path: Path) -> None:
    path = tmp_path / "set"
    _create_set_file(str(path))
    assert _delete_set_file(str(path)) is True
    assert _delete_set_file(str(path)) is False


def test_add_applies_valid_and_rejects_invalid_and_duplicate(tmp_path: Path) -> None:
    path = tmp_path / "set"
    path.write_text("dev-lang/python\n", encoding="utf-8")  # already a member
    applied, rejected = _apply_atoms(
        str(path),
        ["cat/pkg", "dev-lang/python", "bad atom", "cat/pkg"],  # dup + invalid
        fake_validate,
        adding=True,
    )
    assert applied == ("cat/pkg",)
    assert [(r.atom, r.reason) for r in rejected] == [
        ("dev-lang/python", RejectionReason.ALREADY_IN_SET),
        ("bad atom", RejectionReason.INVALID_ATOM),
    ]
    assert path.read_text(encoding="utf-8") == "dev-lang/python\ncat/pkg\n"


def test_add_preserves_non_member_lines_verbatim(tmp_path: Path) -> None:
    path = tmp_path / "set"
    original = "# my comment\ncat/pkg\n@world\ngarbage line\n"
    path.write_text(original, encoding="utf-8")
    _apply_atoms(str(path), ["app-misc/hello"], fake_validate, adding=True)
    text = path.read_text(encoding="utf-8")
    assert "# my comment\n" in text
    assert "@world\n" in text
    assert "garbage line\n" in text
    assert text.endswith("app-misc/hello\n")


def test_add_nothing_applied_leaves_the_file_untouched(tmp_path: Path) -> None:
    path = tmp_path / "set"
    original = "cat/pkg\n"
    path.write_text(original, encoding="utf-8")
    before = path.stat().st_mtime_ns
    applied, rejected = _apply_atoms(str(path), ["cat/pkg", "bad atom"], fake_validate, adding=True)
    assert applied == ()
    assert {r.reason for r in rejected} == {
        RejectionReason.ALREADY_IN_SET,
        RejectionReason.INVALID_ATOM,
    }
    assert path.read_text(encoding="utf-8") == original
    assert path.stat().st_mtime_ns == before  # not rewritten


def test_add_creates_a_missing_file(tmp_path: Path) -> None:
    path = tmp_path / "set"
    applied, _rejected = _apply_atoms(str(path), ["cat/pkg"], fake_validate, adding=True)
    assert applied == ("cat/pkg",)
    assert path.read_text(encoding="utf-8") == "cat/pkg\n"


def test_remove_applies_members_and_reports_absent_and_invalid(tmp_path: Path) -> None:
    path = tmp_path / "set"
    path.write_text("cat/pkg\ndev-lang/python\n", encoding="utf-8")
    applied, rejected = _apply_atoms(
        str(path), ["cat/pkg", "app-misc/hello", "bad atom"], fake_validate, adding=False
    )
    assert applied == ("cat/pkg",)
    assert [(r.atom, r.reason) for r in rejected] == [
        ("app-misc/hello", RejectionReason.NOT_IN_SET),
        ("bad atom", RejectionReason.INVALID_ATOM),
    ]
    assert path.read_text(encoding="utf-8") == "dev-lang/python\n"


def test_remove_drops_every_duplicate_line(tmp_path: Path) -> None:
    path = tmp_path / "set"
    path.write_text("cat/pkg\ncat/pkg\n# keep\ncat/pkg\n", encoding="utf-8")
    applied, _rejected = _apply_atoms(str(path), ["cat/pkg"], fake_validate, adding=False)
    assert applied == ("cat/pkg",)
    assert path.read_text(encoding="utf-8") == "# keep\n"


def test_remove_nothing_applied_leaves_the_file_untouched(tmp_path: Path) -> None:
    path = tmp_path / "set"
    original = "cat/pkg\n"
    path.write_text(original, encoding="utf-8")
    before = path.stat().st_mtime_ns
    applied, rejected = _apply_atoms(str(path), ["app-misc/hello"], fake_validate, adding=False)
    assert applied == ()
    assert [r.reason for r in rejected] == [RejectionReason.NOT_IN_SET]
    assert path.read_text(encoding="utf-8") == original
    assert path.stat().st_mtime_ns == before


# --- task 2.3: the entry points (wiring, Portage patched out) ------------------


def test_create_set_writes_an_empty_file_and_reports_ok(
    monkeypatch: pytest.MonkeyPatch, patch_registry: Path
) -> None:
    install_registry(monkeypatch, {})
    result = portage_sets.create_set("myset")
    assert result.status is SetStatus.OK
    assert result.reason is None
    created = patch_registry / "myset"
    assert created.exists()
    assert created.read_text(encoding="utf-8") == ""


def test_create_set_rejects_a_bad_name_without_touching_the_filesystem(
    monkeypatch: pytest.MonkeyPatch, patch_registry: Path
) -> None:
    install_registry(monkeypatch, {})
    result = portage_sets.create_set("@world")
    assert result.status is SetStatus.INVALID_SET_NAME
    assert "@" in (result.reason or "")
    assert not patch_registry.exists() or list(patch_registry.iterdir()) == []


def test_create_set_collides_with_a_registry_set(
    monkeypatch: pytest.MonkeyPatch, patch_registry: Path
) -> None:
    install_registry(monkeypatch, {"world": FakeSet("world")})
    result = portage_sets.create_set("world")
    assert result.status is SetStatus.SET_EXISTS
    assert "shadow" in (result.reason or "")


def test_create_set_collides_with_a_filesystem_entry(
    monkeypatch: pytest.MonkeyPatch, patch_registry: Path
) -> None:
    install_registry(monkeypatch, {})
    patch_registry.mkdir(parents=True)
    (patch_registry / "stale").write_text("x", encoding="utf-8")
    result = portage_sets.create_set("stale")
    assert result.status is SetStatus.SET_EXISTS
    assert "filesystem entry" in (result.reason or "")


def test_delete_set_removes_a_user_set_file(
    monkeypatch: pytest.MonkeyPatch, patch_registry: Path
) -> None:
    directory = patch_registry
    directory.mkdir(parents=True)
    (directory / "myset").write_text("cat/pkg\n", encoding="utf-8")
    install_registry(monkeypatch, {"myset": FakeSet("usersets", str(directory / "myset"))})
    result = portage_sets.delete_set("myset")
    assert result.status is SetStatus.OK
    assert not (directory / "myset").exists()


def test_delete_set_refuses_a_system_set(
    monkeypatch: pytest.MonkeyPatch, patch_registry: Path
) -> None:
    install_registry(monkeypatch, {"world": FakeSet("world")})
    result = portage_sets.delete_set("world")
    assert result.status is SetStatus.SYSTEM_SET
    assert "read-only" in (result.reason or "")


def test_delete_set_reports_a_missing_name(
    monkeypatch: pytest.MonkeyPatch, patch_registry: Path
) -> None:
    install_registry(monkeypatch, {})
    result = portage_sets.delete_set("ghost")
    assert result.status is SetStatus.SET_NOT_FOUND


def test_add_to_set_partial_application(
    monkeypatch: pytest.MonkeyPatch, patch_registry: Path
) -> None:
    directory = patch_registry
    directory.mkdir(parents=True)
    (directory / "myset").write_text("dev-lang/python\n", encoding="utf-8")
    install_registry(monkeypatch, {"myset": FakeSet("usersets", str(directory / "myset"))})
    result = portage_sets.add_to_set("myset", ["cat/pkg", "dev-lang/python", "bad atom"])
    assert result.status is SetStatus.OK
    assert result.applied == ("cat/pkg",)
    assert [(r.atom, r.reason) for r in result.rejected] == [
        ("dev-lang/python", RejectionReason.ALREADY_IN_SET),
        ("bad atom", RejectionReason.INVALID_ATOM),
    ]
    assert (directory / "myset").read_text(encoding="utf-8") == "dev-lang/python\ncat/pkg\n"


def test_add_to_set_refuses_a_system_set(
    monkeypatch: pytest.MonkeyPatch, patch_registry: Path
) -> None:
    install_registry(monkeypatch, {"world": FakeSet("world")})
    result = portage_sets.add_to_set("world", ["cat/pkg"])
    assert result.status is SetStatus.SYSTEM_SET
    assert result.applied == ()


def test_remove_from_set_refuses_a_system_set(
    monkeypatch: pytest.MonkeyPatch, patch_registry: Path
) -> None:
    install_registry(monkeypatch, {"system": FakeSet("system")})
    result = portage_sets.remove_from_set("system", ["cat/pkg"])
    assert result.status is SetStatus.SYSTEM_SET


def test_edit_reports_a_missing_name(monkeypatch: pytest.MonkeyPatch, patch_registry: Path) -> None:
    install_registry(monkeypatch, {})
    result = portage_sets.add_to_set("ghost", ["cat/pkg"])
    assert result.status is SetStatus.SET_NOT_FOUND


def test_each_mutation_builds_the_registry_exactly_once(
    monkeypatch: pytest.MonkeyPatch, patch_registry: Path
) -> None:
    """The wiring builds the registry once per call — not per atom, not twice
    (task 2.3 verification). A counter stand-in pins the count."""
    directory = patch_registry
    directory.mkdir(parents=True)
    (directory / "myset").write_text("cat/pkg\n", encoding="utf-8")
    calls = {"n": 0}

    def counting_registry() -> _SetRegistry:
        calls["n"] += 1
        return _SetRegistry(
            sets={"myset": FakeSet("usersets", str(directory / "myset"))},
            settings={"PORTAGE_CONFIGROOT": "/"},
            errors=(),
        )

    monkeypatch.setattr(portage_sets, "_build_set_registry", counting_registry)

    portage_sets.create_set("other")
    assert calls["n"] == 1
    calls["n"] = 0
    portage_sets.add_to_set("myset", ["dev-lang/python", "app-misc/hello", "cat/pkg"])
    assert calls["n"] == 1
    calls["n"] = 0
    portage_sets.remove_from_set("myset", ["cat/pkg", "app-misc/hello"])
    assert calls["n"] == 1
    calls["n"] = 0
    portage_sets.delete_set("myset")
    assert calls["n"] == 1


def test_the_mutation_result_is_json_shaped() -> None:
    """The handler shapes this into JSON; every field is a plain type."""
    import json

    result = SetMutationResult(
        status=SetStatus.OK,
        applied=("cat/pkg",),
        rejected=(portage_sets.RejectedAtom("bad", RejectionReason.INVALID_ATOM),),
    )
    shaped = {
        "status": str(result.status),
        "reason": result.reason,
        "applied": list(result.applied),
        "rejected": [{"atom": r.atom, "reason": str(r.reason)} for r in result.rejected],
    }
    assert json.loads(json.dumps(shaped)) == shaped


# --- task 5.1: get_set membership (pure pagination + wiring) --------------------


def test_paginate_slices_a_sorted_list_and_counts_total() -> None:
    members = ["a", "b", "c", "d", "e"]
    assert _paginate(members, 0, 2) == (("a", "b"), 5)
    assert _paginate(members, 2, 2) == (("c", "d"), 5)
    assert _paginate(members, 4, 2) == (("e",), 5)
    assert _paginate(members, 10, 2) == ((), 5)  # past the end -> empty page
    assert _paginate([], 0, 512) == ((), 0)


def test_get_set_stringifies_sorts_and_paginates(monkeypatch: pytest.MonkeyPatch) -> None:
    # Unsorted, non-orderable members: the adapter must stringify, sort, page.
    members = [FakeAtom("cat/pkg"), FakeAtom("app-foo/bar-1.0"), FakeAtom("dev-lang/python")]
    install_membership_registry(monkeypatch, {"myset": FakeSet("usersets")}, members)

    first = portage_sets.get_set("myset", 0, 2)
    assert first.status is GetSetStatus.FOUND
    assert first.kind is SetKind.USER
    assert first.atoms == ("app-foo/bar-1.0", "cat/pkg")  # sorted, first two
    assert first.total == 3

    second = portage_sets.get_set("myset", 2, 2)
    assert second.atoms == ("dev-lang/python",)
    assert second.total == 3

    past = portage_sets.get_set("myset", 10, 2)
    assert past.atoms == ()
    assert past.total == 3


def test_get_set_classifies_a_system_set(monkeypatch: pytest.MonkeyPatch) -> None:
    install_membership_registry(monkeypatch, {"world": FakeSet("world")}, [FakeAtom("cat/pkg")])
    result = portage_sets.get_set("world")
    assert result.kind is SetKind.SYSTEM
    assert result.atoms == ("cat/pkg",)


def test_get_set_reports_a_missing_set(monkeypatch: pytest.MonkeyPatch) -> None:
    install_membership_registry(monkeypatch, {}, [])
    result = portage_sets.get_set("ghost")
    assert result.status is GetSetStatus.SET_NOT_FOUND
    assert result.set == "ghost"
    assert result.kind is None
    assert "ghost" in (result.reason or "")


# --- extend-package-search-to-sets: member resolution and the set-scoped search -----


def test_resolve_set_members_normalizes_operator_forms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Operator-form members normalize through ``Atom.cp`` to their bare
    ``category/package`` (design decision 4): the atom stays as written,
    the CP is bare, and the order is deterministic by ``(cp, atom)``."""
    install_membership_registry(
        monkeypatch,
        {"world": FakeSet("world")},
        [
            FakeAtom(">=sys-apps/baselayout-2", cp="sys-apps/baselayout"),
            FakeAtom("app-editors/mg", cp="app-editors/mg"),
            FakeAtom(">=app-editors/mg-1.0", cp="app-editors/mg"),
        ],
    )
    members = portage_sets.resolve_set_members("world")
    # Sorted by (cp, atom); ASCII puts '>' (62) before letters, so the
    # operator form of a CP precedes its plain atom.
    assert members == (
        SetMember(atom=">=app-editors/mg-1.0", cp="app-editors/mg"),
        SetMember(atom="app-editors/mg", cp="app-editors/mg"),
        SetMember(atom=">=sys-apps/baselayout-2", cp="sys-apps/baselayout"),
    )


def test_resolve_set_members_reports_a_missing_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """A name the registry does not carry resolves to ``None`` — the handler
    shapes ``set_not_found`` from it (design decision 6)."""
    install_membership_registry(monkeypatch, {"world": FakeSet("world")}, [])
    assert portage_sets.resolve_set_members("nosuchset") is None


def test_select_absent_members_honours_the_pattern() -> None:
    """The pure selection rules (design decision 5): absent = member CP not
    in the tree's enumeration; with a pattern only the matching absent
    members are selected; without one every absent member is; the order is
    ``(cp, atom)`` and two atoms sharing a CP are both kept — the entries
    are honest about the set's content."""
    members = (
        SetMember(atom="zzz/none", cp="zzz/none"),
        SetMember(atom="cat/pkg", cp="cat/pkg"),
        SetMember(atom=">=aaa/miss-2.0", cp="aaa/miss"),
        SetMember(atom="aaa/miss", cp="aaa/miss"),
    )
    tree_cps = frozenset({"cat/pkg"})

    # No pattern (list-all): every absent member, both atoms of aaa/miss.
    assert portage_sets._select_absent_members(members, tree_cps, None) == (
        SetMember(atom=">=aaa/miss-2.0", cp="aaa/miss"),
        SetMember(atom="aaa/miss", cp="aaa/miss"),
        SetMember(atom="zzz/none", cp="zzz/none"),
    )
    # With a pattern: only the absent members whose CP matches.
    assert portage_sets._select_absent_members(members, tree_cps, re.compile("zzz")) == (
        SetMember(atom="zzz/none", cp="zzz/none"),
    )
    # A pattern matching no absent CP selects nothing.
    assert portage_sets._select_absent_members(members, tree_cps, re.compile("nope")) == ()


def test_search_packages_in_set_composes_resolution_and_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The composition (design decisions 2 and 3): resolve the members, run
    the membership-filtered tree scan with the members' bare CPs, compute
    the absent members, and pass the scan's matches through. The pattern is
    omitted so the absent selection is unpinned by pattern-narrowing — the
    pure selection rules live in their own test."""
    install_membership_registry(
        monkeypatch,
        {"world": FakeSet("world")},
        [
            FakeAtom("app-editors/mg", cp="app-editors/mg"),
            FakeAtom("dev-portage/ghost", cp="dev-portage/ghost"),
        ],
    )
    captured: dict[str, Any] = {}

    def fake_search(pattern: Any, **kwargs: Any) -> SearchResult:
        captured["pattern"] = pattern
        captured["member_filter"] = kwargs["member_filter"]
        return SearchResult(
            status=SearchStatus.FOUND,
            matches=(SearchMatch(repository="gentoo", package="app-editors/mg"),),
            unreadable=(),
            reason=None,
            tree_cps=frozenset({"app-editors/mg", "net-misc/ipcalc-ng"}),
        )

    monkeypatch.setattr(portage_read, "search_packages", fake_search)
    result = portage_sets.search_packages_in_set(None, "world")

    assert captured["pattern"] is None
    assert captured["member_filter"] == frozenset({"app-editors/mg", "dev-portage/ghost"})
    assert result.status is SetSearchStatus.FOUND
    assert result.matches == (SearchMatch(repository="gentoo", package="app-editors/mg"),)
    assert result.absent == (SetMember(atom="dev-portage/ghost", cp="dev-portage/ghost"),)
    assert result.reason is None


def test_search_packages_in_set_reports_a_vanished_set(monkeypatch: pytest.MonkeyPatch) -> None:
    """The defensive path (design decision 6): a set deleted after the
    handler's existence check comes back ``set_not_found`` and the scan
    never runs."""
    install_membership_registry(monkeypatch, {}, [])

    def never_scan(_pattern: Any, **_kwargs: Any) -> Any:
        raise AssertionError("the scan must not run for a missing set")

    monkeypatch.setattr(portage_read, "search_packages", never_scan)
    result = portage_sets.search_packages_in_set(None, "world")
    assert result.status is SetSearchStatus.SET_NOT_FOUND
    assert result.matches == ()
    assert result.absent == ()
    assert result.reason is None


def test_search_packages_in_set_replaces_the_no_match_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tree scan's generic no-match reason is replaced with set-aware
    wording: the reason must answer the query that was asked."""
    install_membership_registry(
        monkeypatch,
        {"world": FakeSet("world")},
        [FakeAtom("app-editors/mg", cp="app-editors/mg")],
    )

    def fake_search(_pattern: Any, **_kwargs: Any) -> SearchResult:
        return SearchResult(
            status=SearchStatus.FOUND,
            matches=(),
            unreadable=(),
            reason="generic tree wording",
            tree_cps=frozenset({"app-editors/mg"}),
        )

    monkeypatch.setattr(portage_read, "search_packages", fake_search)
    result = portage_sets.search_packages_in_set(re.compile("zzz"), "world")
    assert result.reason is not None
    assert "@world" in result.reason
    assert "zzz" in result.reason
    assert "generic" not in result.reason


# --- extend-package-inspection task 3.2: the membership whitelist ---------------


def _row(
    name: str, creator: str | None = None, file_based: bool = False, portage: bool = True
) -> tuple[str, str | None, bool, bool]:
    """A whitelist input row, Portage-implemented by default."""
    return (name, creator, file_based, portage)


class MembershipProbe:
    """A members resolver that records which sets it was asked about."""

    def __init__(self, members: dict[str, list[str]]) -> None:
        self._members = members
        self.asked: list[str] = []

    def __call__(self, name: str) -> list[str]:
        self.asked.append(name)
        return self._members.get(name, [])


def test_portage_module_detection() -> None:
    """The provenance guard's module test: the portage package and its
    submodules are native; third-party, near-miss, and empty names are not."""
    assert _is_portage_module("portage")
    assert _is_portage_module("portage._sets.dbapi")
    assert not _is_portage_module("smartliverebuild.sets")
    assert not _is_portage_module("portageX")
    assert not _is_portage_module("")


def test_the_whitelist_pins_exactly_the_designed_sets() -> None:
    """The rule against the target host's registry shape: the designed
    inclusions and exclusions, the third-party set, and the latency
    exclusion."""
    cases = [
        # (name, creator, file_based, resolved?)
        ("world", "world", False, True),
        ("system", "system", False, True),
        ("security", "security", False, True),
        ("psiplus", "rion sets", True, True),  # repository, file-based
        ("mcp-test", "usersets", True, True),  # user set by the creator signal
        ("live-rebuild", "live-rebuild", False, True),
        ("x11-module-rebuild", "x11-module-rebuild", False, True),
        ("preserved-rebuild", "preserved-rebuild", False, True),
        ("module-rebuild", "module-rebuild", False, False),  # 22.6 s — latency
        ("rebuilt-binaries", "rebuilt-binaries", False, False),  # not the pattern
        ("installed", "installed", False, False),  # redundant with the bool field
        # derivable — and _filename is not an input the rule reads at all
        ("selected-packages", "selected-packages", False, False),
        ("changed-deps", "changed-deps", False, False),  # graph-built
        ("profile", "profile", False, False),  # unclear semantics
    ]
    for name, creator, file_based, expected in cases:
        assert (
            _is_membership_set(name, creator, file_based=file_based, portage_implemented=True)
            is expected
        ), name


def test_provenance_precedes_every_name_rule() -> None:
    """The smart-live-rebuild case (trap 20): its name matches the rebuild
    pattern, but a third-party class is never resolved — whatever the
    creator or file-based rules would say about it."""
    assert not _is_membership_set(
        "smart-live-rebuild",
        "smart-live-rebuild",
        file_based=False,
        portage_implemented=False,
    )
    assert not _is_membership_set("world", "world", file_based=False, portage_implemented=False)
    assert not _is_membership_set(
        "mcp-test", "usersets", file_based=True, portage_implemented=False
    )


def test_membership_is_judged_at_package_level_and_sorted() -> None:
    rows = [
        _row("world", "world"),
        _row("psiplus", "rion sets", file_based=True),
        _row("installed", "installed"),
    ]
    probe = MembershipProbe(
        {
            "world": ["dev-libs/libev"],
            "psiplus": ["dev-libs/libev", "dev-libs/zlib"],
            "installed": ["dev-libs/libev"],
        }
    )
    assert _sets_containing("dev-libs/libev", rows, probe) == ("psiplus", "world")


def test_a_non_whitelisted_set_is_never_asked_for_members() -> None:
    """Resolution is the expensive, side-effect-bearing half (trap 21): the
    short-circuit keeps the members resolver away from every excluded set."""
    rows = [
        _row("installed", "installed"),
        _row("module-rebuild", "module-rebuild"),
        _row("world", "world"),
    ]
    probe = MembershipProbe({"world": [], "installed": ["cat/pkg"], "module-rebuild": ["cat/pkg"]})
    assert _sets_containing("cat/pkg", rows, probe) == ()
    assert probe.asked == ["world"]


def test_member_cps_normalizes_operator_and_slot_atoms() -> None:
    """The wiring's normalization: getSetAtoms' Atom objects yield their
    bare ``cp``, so an operator- or slot-form atom names its package —
    the membership comparison happens at package level (the SetMember.cp
    precedent from the set search scope)."""
    config = FakeConfig(
        [FakeAtom(">=cat/pkg-1", cp="cat/pkg"), FakeAtom("cat/pkg:0", cp="cat/pkg")]
    )
    assert _member_cps(config, "world") == ["cat/pkg", "cat/pkg"]


def test_list_sets_containing_composes_the_wiring(monkeypatch: pytest.MonkeyPatch) -> None:
    """The wiring half end to end: registry → rows → resolved members →
    sorted names; only the whitelisted set reaches getSetAtoms."""
    asked: list[str] = []

    class RecordingConfig:
        def getSetAtoms(self, name: str) -> list[Any]:
            asked.append(name)
            if name == "world":
                return [FakeAtom(">=cat/pkg-1", cp="cat/pkg")]
            return []

    monkeypatch.setattr(
        portage_sets,
        "_build_set_registry",
        lambda: _SetRegistry(
            sets={"world": object(), "installed": object()},
            settings={},
            errors=(),
            config=RecordingConfig(),
        ),
    )
    monkeypatch.setattr(
        portage_sets,
        "_membership_rows",
        lambda _sets: [_row("world", "world"), _row("installed", "installed")],
    )
    assert list_sets_containing("cat/pkg") == ("world",)
    assert asked == ["world"]
