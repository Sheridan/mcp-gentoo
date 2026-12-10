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
from collections.abc import Callable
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
