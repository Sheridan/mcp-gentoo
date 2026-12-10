"""Integration tests for the package search tool (add-package-search task 4.1).

Everything here runs against the real server subprocess and the real
Portage tree: the tool's contract is what the tree says, and a mock would
only reproduce assumptions. Where a test needs a concrete package or
description word, it **derives** it from the tree through the test
process's own Portage handles rather than pinning absolute values — tree
drift breaks the derivation loudly instead of silently rotting the
assertion.

The tool scans the whole tree per call (~8 s warm, minutes cold on the
reference host — ADR 0008), so this file keeps the number of full-scan
calls minimal and the cheap call (the validation failure, which never
reaches the scan) asserted alongside where it costs nothing.

``portage`` is imported lazily inside the fixtures and tests: a machine
without it must still be able to collect and run the base server suite in
this directory.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import re
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2
import pytest
from conftest import LiveServer
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

# --- harness ------------------------------------------------------------------


def _call(server: LiveServer, arguments: dict[str, Any]) -> Any:
    """One authenticated ``search_packages`` call; the raw result.

    The client timeout is generous on purpose: the tool takes a full tree
    scan per call (seconds warm, minutes cold — ADR 0008), and httpx's 5 s
    default would cut the stream mid-scan.
    """

    async def run() -> Any:
        async with httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {server.token}"}, timeout=600
        ) as http:
            async with streamable_http_client(server.mcp_url, http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return await session.call_tool("search_packages", arguments)

    return asyncio.run(run())


def _payload(result: Any) -> dict[str, Any]:
    """Parse a successful call's JSON payload."""
    assert not result.is_error
    return json.loads(result.content[0].text)


@pytest.fixture(scope="session")
def tree() -> tuple[Any, Any, Any]:
    """The test process's own Portage handles: ``(settings, portdb, vardb)``.

    The server answers from the same tree in its own process; these handles
    are how the tests derive expectations from the tree rather than
    trusting the tool's word for it.
    """
    from portage import config as portage_config
    from portage.dbapi.porttree import portdbapi
    from portage.dbapi.vartree import vardbapi

    settings = portage_config(config_root="/", env=dict(os.environ))
    return settings, portdbapi(settings), vardbapi(settings)


# --- derivations from the tree ---------------------------------------------------


def _atom_case(package_list: tuple[str, ...], portdb: Any) -> str:
    """A curated atom the tree carries — the atom-query target.

    The full atom is the pattern: precise enough that the match is the
    atom itself, so the assertions below stay tree-independent.
    """
    for atom in package_list:
        if portdb.cp_list(atom):
            return atom
    raise AssertionError(f"no curated package exists in the tree: {package_list}")


def _description_case(package_list: tuple[str, ...], portdb: Any) -> tuple[str, str]:
    """A curated atom and an alphabetic word of six or more characters from
    one of its versions' ``DESCRIPTION``, exactly as the tree records it.

    The word is derived from the winning repository's copy (``aux_get``
    without ``mytree``); the per-repository scan reads that same copy, so
    the derivation and the tool agree on what the description says.
    """
    for atom in package_list:
        for cpv in portdb.cp_list(atom):
            (description,) = portdb.aux_get(cpv, ("DESCRIPTION",))
            for word in re.findall(r"[A-Za-z]{6,}", description):
                return atom, word
    raise AssertionError(f"no curated package carries a describable version: {package_list}")


# --- task 4.1: the atom query ------------------------------------------------------


def test_the_atom_query_reports_repository_and_package_entries(
    start_server: Callable[..., LiveServer],
    tree: tuple[Any, Any, Any],
    package_list: tuple[str, ...],
) -> None:
    """Spec: entries carry ``repository`` and the ``category/package`` atom,
    without a version; every entry names a configured repository."""
    server = start_server()
    _, portdb, _ = tree
    atom = _atom_case(package_list, portdb)
    repo_names = {str(portdb.getRepositoryName(path)) for path in portdb.porttrees}

    payload = _payload(_call(server, {"pattern": atom}))

    assert payload["status"] == "found"
    assert payload["pattern"] == atom
    assert payload["reason"] is None
    entries = [entry for entry in payload["packages"] if entry["package"] == atom]
    assert entries, f"the curated atom {atom} is absent from the results"
    for entry in entries:
        # The documented entry shape — exactly these two keys, no version.
        assert set(entry) == {"repository", "package"}
        assert entry["repository"] in repo_names
    # A narrow pattern fits one page: the total counts every entry.
    assert payload["total"] == len(payload["packages"])


def test_the_description_query_matches_a_version_description(
    start_server: Callable[..., LiveServer],
    tree: tuple[Any, Any, Any],
    package_list: tuple[str, ...],
) -> None:
    """Spec: the DESCRIPTION of any version matches → the pair is reported."""
    server = start_server()
    _, portdb, _ = tree
    atom, word = _description_case(package_list, portdb)

    payload = _payload(_call(server, {"pattern": word}))

    assert payload["status"] == "found"
    assert payload["total"] >= 1
    assert any(entry["package"] == atom for entry in payload["packages"])


# --- task 4.1: the validation failure (no scan) -------------------------------------


def test_an_invalid_pattern_is_reported_without_scanning(
    start_server: Callable[..., LiveServer],
) -> None:
    """Spec: a pattern that cannot compile is ``invalid_pattern`` with a
    reason — and the call returns immediately: the scan never runs."""
    server = start_server()

    payload = _payload(_call(server, {"pattern": "["}))

    assert payload["status"] == "invalid_pattern"
    assert "regular expression" in payload["reason"]
    assert payload["packages"] == []
    assert payload["unreadable"] == []
    assert payload["total"] == 0


# --- task 4.1: pagination ------------------------------------------------------------


def test_pagination_slices_and_reports_the_total(
    start_server: Callable[..., LiveServer],
    tree: tuple[Any, Any, Any],
    package_list: tuple[str, ...],
) -> None:
    """Spec: ``limit`` selects the page, ``total`` counts every matching
    pair, and an offset beyond the total yields an empty page and the same
    total. The tree is the controlled integration host, so the two calls
    see the same tree (the tool promises no snapshot guarantee — ADR 0008).
    """
    server = start_server()
    _, portdb, _ = tree
    atom = _atom_case(package_list, portdb)

    first = _payload(_call(server, {"pattern": atom, "limit": 1}))
    assert first["limit"] == 1
    assert first["total"] >= 1
    assert len(first["packages"]) == 1
    assert set(first["packages"][0]) == {"repository", "package"}

    beyond = _payload(_call(server, {"pattern": atom, "offset": first["total"] + 5}))
    assert beyond["packages"] == []
    assert beyond["total"] == first["total"]


# --- task 4.1: read only ---------------------------------------------------------------


def test_search_changes_nothing_and_holds_no_lock(
    start_server: Callable[..., LiveServer],
    tree: tuple[Any, Any, Any],
    package_list: tuple[str, ...],
) -> None:
    """Spec: no package state changes and no lock is held after the call —
    mirroring the inspection suite's guarantee. The installed database is
    snapshotted before and after the search, and the vdb write-path lock
    target takes an exclusive non-blocking acquisition afterwards.

    On a host where an unrelated merge runs concurrently the lock check
    could fail for that reason alone; the integration host is the
    controlled test machine.
    """
    server = start_server()
    _, portdb, _ = tree
    from portage import const

    def vdb_snapshot() -> set[str]:
        root = Path("/") / const.VDB_PATH
        return {str(path.relative_to(root)) for path in root.glob("*/*/*") if path.is_dir()}

    atom = _atom_case(package_list, portdb)

    before = vdb_snapshot()
    _call(server, {"pattern": atom})
    after = vdb_snapshot()
    assert after == before, "the tool changed the installed database"

    confmem = Path("/") / const.CONFIG_MEMORY_FILE
    with confmem.open("r") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises if held
        fcntl.flock(handle, fcntl.LOCK_UN)


# --- extend-package-search-to-installed task 5.1: the installed/orphans scopes ---------
#
# The curated list is not installed (its curation rules require it), so the
# installed/orphans targets are derived from the test process's own vardb and
# portdb handles — the same tree and installed database the server reads in
# its own process. Derivations fail loudly rather than rot silently.


def _installed_case(vardb: Any) -> tuple[str, str]:
    """An installed package atom and one of its installed CPVs.

    Derived from the live installed database, so the assertion stays
    host-independent: whatever is installed, the tool must report it.
    """
    atoms = [str(atom) for atom in vardb.cp_all()]
    if not atoms:
        raise AssertionError("the installed database is empty")
    atom = atoms[0]
    cpvs = [str(cpv) for cpv in vardb.cp_list(atom)]
    if not cpvs:
        raise AssertionError(f"installed package {atom} lists no versions")
    return atom, cpvs[0]


def _derive_orphans(vardb: Any, portdb: Any) -> dict[str, set[str]]:
    """The orphan packages → their orphan CPVs, derived independently.

    The installed CPVs minus the union of every repository's CPVs, grouped
    by package atom — the orphans scope's contract, recomputed here from the
    test process's own handles so the tool is checked against the data, not
    against its own word.
    """
    from portage.versions import catpkgsplit

    tree_cpvs: set[str] = set()
    for repo in portdb.porttrees:
        for cp in portdb.cp_all(trees=[repo]):
            for cpv in portdb.cp_list(cp, mytree=repo):
                tree_cpvs.add(str(cpv))
    installed_cpvs = {str(cpv) for cpv in vardb.cpv_all()}
    expected: dict[str, set[str]] = {}
    for cpv in installed_cpvs - tree_cpvs:
        category, package, _version, _revision = catpkgsplit(cpv)
        expected.setdefault(f"{category}/{package}", set()).add(cpv)
    return expected


def test_the_installed_scope_reports_the_package_with_its_versions(
    start_server: Callable[..., LiveServer],
    tree: tuple[Any, Any, Any],
) -> None:
    """Spec: scope=installed reports a ``{package, versions}`` entry whose
    versions contain the installed CPV, and echoes the scope."""
    server = start_server()
    _, _, vardb = tree
    atom, cpv = _installed_case(vardb)

    payload = _payload(_call(server, {"pattern": re.escape(atom), "scope": "installed"}))

    assert payload["status"] == "found"
    assert payload["scope"] == "installed"
    entries = [entry for entry in payload["packages"] if entry["package"] == atom]
    assert entries, f"the installed package {atom} is absent from the results"
    (entry,) = entries
    # The documented entry shape — exactly these two keys, no repository.
    assert set(entry) == {"package", "versions"}
    assert cpv in entry["versions"]


def test_the_installed_scope_list_all_has_a_non_empty_total(
    start_server: Callable[..., LiveServer],
) -> None:
    """Spec: an omitted pattern lists every installed package — a non-empty
    total and ``{package, versions}`` entries (design decision 4)."""
    server = start_server()

    payload = _payload(_call(server, {"scope": "installed", "limit": 1}))

    assert payload["status"] == "found"
    assert payload["scope"] == "installed"
    assert payload["pattern"] is None
    assert payload["total"] >= 1
    (entry,) = payload["packages"]
    assert set(entry) == {"package", "versions"}
    assert entry["versions"]


def test_the_orphans_scope_total_matches_the_derived_orphans(
    start_server: Callable[..., LiveServer],
    tree: tuple[Any, Any, Any],
) -> None:
    """Spec: the orphans scope's total equals the independently derived
    orphan package count — whatever that is on this host."""
    server = start_server()
    _, portdb, vardb = tree
    expected = _derive_orphans(vardb, portdb)

    payload = _payload(_call(server, {"scope": "orphans", "limit": 1}))

    assert payload["status"] == "found"
    assert payload["scope"] == "orphans"
    assert payload["total"] == len(expected)


def test_the_orphans_scope_reports_an_orphan_package_with_its_versions(
    start_server: Callable[..., LiveServer],
    tree: tuple[Any, Any, Any],
) -> None:
    """Spec: an orphan package is reported with exactly its orphan versions;
    a host with no orphans must report an empty result."""
    server = start_server()
    _, portdb, vardb = tree
    expected = _derive_orphans(vardb, portdb)

    if not expected:
        payload = _payload(_call(server, {"scope": "orphans", "limit": 1}))
        assert payload["total"] == 0
        assert payload["packages"] == []
        return

    atom, orphan_versions = next(iter(expected.items()))
    payload = _payload(_call(server, {"pattern": re.escape(atom), "scope": "orphans"}))

    entries = [entry for entry in payload["packages"] if entry["package"] == atom]
    assert entries, f"the orphan package {atom} is absent from the orphans results"
    (entry,) = entries
    assert set(entry) == {"package", "versions"}
    assert set(entry["versions"]) == orphan_versions


def test_an_invalid_scope_is_reported_with_the_valid_scopes(
    start_server: Callable[..., LiveServer],
) -> None:
    """Spec: an unrecognized scope is ``invalid_scope`` carrying the
    ``valid_scopes`` list — and the call returns without scanning."""
    server = start_server()

    payload = _payload(_call(server, {"pattern": "mg", "scope": "bogus"}))

    assert payload["status"] == "invalid_scope"
    assert payload["valid_scopes"] == ["tree", "installed", "orphans"]
    assert payload["packages"] == []
    assert payload["unreadable"] == []
    assert payload["total"] == 0
    # The reason teaches the set-reference convention and names the
    # discovery tool (design decision 8 of extend-package-search-to-sets).
    assert "@" in payload["reason"]
    assert "list_sets" in payload["reason"]


def test_the_installed_and_orphans_scopes_change_nothing_and_hold_no_lock(
    start_server: Callable[..., LiveServer],
    tree: tuple[Any, Any, Any],
) -> None:
    """Spec: the installed/orphans scopes are read only — the installed
    database is snapshotted before and after the calls, and the vdb write-path
    lock target takes an exclusive non-blocking acquisition afterwards."""
    server = start_server()
    from portage import const

    def vdb_snapshot() -> set[str]:
        root = Path("/") / const.VDB_PATH
        return {str(path.relative_to(root)) for path in root.glob("*/*/*") if path.is_dir()}

    before = vdb_snapshot()
    _call(server, {"scope": "installed", "limit": 1})
    _call(server, {"scope": "orphans", "limit": 1})
    after = vdb_snapshot()
    assert after == before, "the tool changed the installed database"

    confmem = Path("/") / const.CONFIG_MEMORY_FILE
    with confmem.open("r") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises if held
        fcntl.flock(handle, fcntl.LOCK_UN)


# --- extend-package-search-to-sets tasks 4.1/4.2: the set scope ------------------------
#
# The set registry is isolated per test (MCP_GENTOO_PORTAGE_CONFIG_ROOT, the
# pattern from tests/integration/test_package_sets.py): the server builds the
# set registry from a tmp config root and user sets are seeded as plain
# files under <root>/etc/portage/sets — the real /etc/portage/sets is never
# touched. The tree scan always reads the real tree (portage_read uses
# config_root="/"), so the seeded members are real curated atoms and the
# absent member is genuinely absent from every configured tree. The three
# scanning calls below are the whole set scope's integration cost; the error
# paths never reach the scan.


@dataclass(frozen=True)
class _Isolated:
    """An isolated Portage config root: the server's set tools build their
    registry from — and the tests seed user sets into — this directory,
    never the real ``/etc/portage/sets``."""

    root: Path
    usersets: Path


@pytest.fixture
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Isolated:
    """Set ``MCP_GENTOO_PORTAGE_CONFIG_ROOT`` to a tmp config root for one
    test. The server subprocess inherits the variable, so its set registry
    comes from the tmp root. pytest removes ``tmp_path`` afterwards, so no
    host state is touched."""
    root = tmp_path / "portage-root"
    root.mkdir()
    monkeypatch.setenv("MCP_GENTOO_PORTAGE_CONFIG_ROOT", str(root))
    return _Isolated(root=root, usersets=root / "etc" / "portage" / "sets")


def _unique_name() -> str:
    """A set name no existing set or file can collide with."""
    return f"mcp-gentoo-test-{uuid.uuid4().hex}"


def _seed_set(isolated: _Isolated, name: str, atoms: Sequence[str]) -> str:
    """Write a user set file — one atom per line — and return the
    ``@``-prefixed scope that names it."""
    isolated.usersets.mkdir(parents=True, exist_ok=True)
    (isolated.usersets / name).write_text("\n".join(atoms) + "\n", encoding="utf-8")
    return f"@{name}"


def _two_atom_cases(package_list: tuple[str, ...], portdb: Any) -> tuple[str, str]:
    """Two distinct curated atoms the tree carries — the plain member and
    the operator member's target."""
    carried = [atom for atom in package_list if portdb.cp_list(atom)]
    if len(carried) < 2 or carried[0] == carried[1]:
        raise AssertionError(f"the tree carries fewer than two curated packages: {package_list}")
    return carried[0], carried[1]


def _absent_atom(package_list: tuple[str, ...], portdb: Any) -> str:
    """A grammatically valid atom no configured tree carries: a real
    category from the tree plus a uuid-derived package name, so the name
    cannot exist."""
    atom = _atom_case(package_list, portdb)
    category = atom.split("/", 1)[0]
    return f"{category}/mcp-gentoo-absent-{uuid.uuid4().hex}"


def _tree_entries(atom: str, portdb: Any) -> set[tuple[str, str]]:
    """The (repository name, package) pairs the tree scan reports for an
    atom — derived from the test process's own portdb handles, the same tree
    the server scans in its own process."""
    entries: set[tuple[str, str]] = set()
    for repo in portdb.porttrees:
        if portdb.cp_list(atom, mytree=repo):
            entries.add((str(portdb.getRepositoryName(repo)), atom))
    return entries


def test_the_set_scope_filters_the_tree_to_the_sets_members(
    start_server: Callable[..., LiveServer],
    tree: tuple[Any, Any, Any],
    package_list: tuple[str, ...],
    isolated: _Isolated,
) -> None:
    """Spec: the set scope is a tree search restricted to the set's resolved
    members — a member matches by atom, an operator-form member matches by
    its bare CP, a matching non-member is not reported, and the absent
    member lands in ``not_in_tree`` when the pattern matches it. The pattern
    ``.`` matches everything, so every reported pair must be a member and
    every member present in the tree must be reported."""
    server = start_server()
    _, portdb, _ = tree
    atom_a, atom_b = _two_atom_cases(package_list, portdb)
    absent = _absent_atom(package_list, portdb)
    name = _unique_name()
    scope = _seed_set(isolated, name, [atom_a, f">={atom_b}-0", absent])

    payload = _payload(_call(server, {"pattern": ".", "scope": scope}))

    assert payload["status"] == "found"
    assert payload["scope"] == scope
    assert payload["reason"] is None
    expected = _tree_entries(atom_a, portdb) | _tree_entries(atom_b, portdb)
    reported = {(entry["repository"], entry["package"]) for entry in payload["packages"]}
    assert reported == expected
    assert payload["total"] == len(expected)
    # The operator-form member matched by its bare CP: atom_b is reported
    # under its own atom, without the operator or the version.
    assert any(entry["package"] == atom_b for entry in payload["packages"])
    # The absent member, whose CP the pattern matches, is reported under
    # not_in_tree with a reason — never silently dropped.
    assert [entry["atom"] for entry in payload["not_in_tree"]] == [absent]
    assert payload["not_in_tree"][0]["reason"]


def test_the_set_scope_matches_a_members_description(
    start_server: Callable[..., LiveServer],
    tree: tuple[Any, Any, Any],
    package_list: tuple[str, ...],
    isolated: _Isolated,
) -> None:
    """Spec: a set scope matches like the tree scope — the DESCRIPTION of
    any version matches → the pair is reported; an absent member whose CP
    the pattern does not match is not listed."""
    server = start_server()
    _, portdb, _ = tree
    atom, word = _description_case(package_list, portdb)
    absent = _absent_atom(package_list, portdb)
    name = _unique_name()
    scope = _seed_set(isolated, name, [atom, absent])

    payload = _payload(_call(server, {"pattern": word, "scope": scope}))

    assert payload["status"] == "found"
    assert payload["scope"] == scope
    assert any(entry["package"] == atom for entry in payload["packages"])
    # The scenario's premise: the derived word must not occur in the derived
    # absent name — a pathological collision fails loudly here instead of
    # rotting the assertion.
    assert re.search(word, absent) is None, "the derived word collides with the absent name"
    assert payload["not_in_tree"] == []


def test_the_set_scope_lists_every_absent_member_when_the_pattern_is_omitted(
    start_server: Callable[..., LiveServer],
    tree: tuple[Any, Any, Any],
    package_list: tuple[str, ...],
    isolated: _Isolated,
) -> None:
    """Spec: an omitted pattern lists the set's members present in the tree
    (paginated, without matching), and ``not_in_tree`` lists every absent
    member."""
    server = start_server()
    _, portdb, _ = tree
    atom = _atom_case(package_list, portdb)
    absent = _absent_atom(package_list, portdb)
    name = _unique_name()
    scope = _seed_set(isolated, name, [atom, absent])

    payload = _payload(_call(server, {"scope": scope}))

    assert payload["status"] == "found"
    assert payload["scope"] == scope
    assert payload["pattern"] is None
    assert payload["reason"] is None
    reported = {(entry["repository"], entry["package"]) for entry in payload["packages"]}
    assert reported == _tree_entries(atom, portdb)
    assert [entry["atom"] for entry in payload["not_in_tree"]] == [absent]


def test_the_set_not_found_is_reported_without_scanning(
    start_server: Callable[..., LiveServer],
) -> None:
    """Spec: an @-scope naming no set reports ``set_not_found`` with a reason
    naming the set and pointing at ``list_sets`` — and the call returns
    without scanning."""
    server = start_server()
    scope = f"@{_unique_name()}"

    payload = _payload(_call(server, {"pattern": "mg", "scope": scope}))

    assert payload["status"] == "set_not_found"
    assert scope[1:] in payload["reason"]
    assert "list_sets" in payload["reason"]
    assert payload["packages"] == []
    assert payload["not_in_tree"] == []
    assert payload["total"] == 0


def test_set_not_found_precedes_invalid_pattern(
    start_server: Callable[..., LiveServer],
) -> None:
    """The scope phase runs before pattern compilation (design decision 6):
    an unknown set with a pattern that cannot compile reports
    ``set_not_found``, not ``invalid_pattern``."""
    server = start_server()
    scope = f"@{_unique_name()}"

    payload = _payload(_call(server, {"pattern": "[", "scope": scope}))

    assert payload["status"] == "set_not_found"
