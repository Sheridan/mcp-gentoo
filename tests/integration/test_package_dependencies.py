"""Integration tests for the dependency tools (add-package-dependencies
task 4.1).

Everything here runs against the real server subprocess and the real
Portage tree: the tools' contract is what the tree and the host
configuration say, and a mock would only reproduce assumptions. The test
process reads the tree itself — through Portage directly, since the
integration suite is where real-Portage coverage lives — so assertions
compare the tools' answers against the tree rather than pinning absolute
masking or version values (design decision: the risk section).

The curated list in ``tests/packages_for_tests`` is what exercises the
dependency shapes: ``net-misc/ipcalc-ng`` carries a USE conditional gated
by a flag the host does not carry (``geoip``) and a blocker
(``!net-misc/ipcalc``); ``app-text/html2text`` carries a USE conditional
gated by a flag the host does carry (``curl``); ``app-editors/mg``
carries version operators and slots.

``portage`` is imported lazily inside the fixtures and tests: a machine
without it must still be able to collect and run the base server suite
in this directory.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from conftest import LiveServer
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

#: The five dependency tools and the ebuild variable each reads.
TOOL_DEP_KEYS: tuple[tuple[str, str], ...] = (
    ("get_build_dependencies", "BDEPEND"),
    ("get_target_build_dependencies", "DEPEND"),
    ("get_runtime_dependencies", "RDEPEND"),
    ("get_post_dependencies", "PDEPEND"),
    ("get_install_phase_dependencies", "IDEPEND"),
)


@pytest.fixture(scope="session")
def tree() -> tuple[Any, Any, Any]:
    """The test process's own Portage handles: ``(settings, portdb, vardb)``.

    The server answers from the same tree in its own process; these
    handles are how the tests check that answer against the tree without
    trusting the tool's word for it.
    """
    from portage import config as portage_config
    from portage.dbapi.porttree import portdbapi
    from portage.dbapi.vartree import vardbapi

    settings = portage_config(config_root="/", env=dict(os.environ))
    return settings, portdbapi(settings), vardbapi(settings)


def call_tool(server: LiveServer, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Call *tool* on the live server; parse the JSON payload."""

    async def run() -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {server.token}"}
        async with httpx2.AsyncClient(headers=headers) as http:
            async with streamable_http_client(server.mcp_url, http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool(tool, arguments)
        assert not result.is_error
        return json.loads(result.content[0].text)

    return asyncio.run(run())


def _cpvs_newest_first(cpvs: list[str]) -> list[str]:
    """The tree's CPVs ordered by Gentoo version semantics, newest first."""
    from portage.versions import cpv_sort_key

    return sorted(cpvs, key=cpv_sort_key(), reverse=True)


def _version_of(cpv: str) -> str:
    """The version part of a CPV."""
    return cpv.rsplit("-", 1)[1]


def _newest_unmasked(cpvs: list[str], settings: Any, portdb: Any) -> str | None:
    """The version the tool must resolve: descend newest-first, first unmasked.

    The same selection the adapter makes (design decision 3), computed
    here against the real tree so the assertion compares two independent
    reads of the same host configuration.
    """
    from portage import getmaskingstatus

    for cpv in _cpvs_newest_first(cpvs):
        if not getmaskingstatus(cpv, settings=settings, portdb=portdb):
            return cpv
    return None


def _expected_entries(raw: str, settings: Any, portdb: Any, cpv: str) -> list[dict[str, Any]]:
    """The dependency entries the tool must report for one raw dep string.

    Computed in-process with the same evaluator the adapter calls —
    ``use_reduce(..., flat=False)`` against the host's effective USE —
    then collapsed the same way (design decision 4). If the adapter read
    the wrong key, passed the wrong USE, or asked for a flat reduction,
    the two answers diverge here.
    """
    from portage.dep import use_reduce

    eapi = portdb.aux_get(cpv, ("EAPI",))[0]
    tokens = use_reduce(raw, uselist=settings["USE"].split(), eapi=eapi or None, flat=False)

    def collapse(tokens: list[Any]) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        index = 0
        while index < len(tokens):
            token = tokens[index]
            if token == "||":
                entries.append({"or": collapse(tokens[index + 1])})
                index += 2
            elif isinstance(token, str) and token.startswith("!"):
                entries.append({"blocker": token})
                index += 1
            else:
                entries.append({"atom": token})
                index += 1
        return entries

    return collapse(tokens)


def _curated_atom_with_one_version(package_list: tuple[str, ...], portdb: Any) -> str:
    """A curated atom carrying exactly one version — the single-version case."""
    for atom in package_list:
        if len(portdb.cp_list(atom)) == 1:
            return atom
    raise AssertionError(f"no single-version package in {package_list}")


# --- task 4.1: version resolution against the real tree -------------------------


def test_version_resolution_agrees_with_the_tree_for_every_curated_package(
    start_server: Callable[..., LiveServer],
    package_list: tuple[str, ...],
    tree: tuple[Any, Any, Any],
) -> None:
    """Spec: no version named — the newest unmasked version, descending
    from the highest; when none is unmasked, a concrete failure status
    with a reason. The expected answer is computed in-process against
    the real tree, never pinned."""
    server = start_server()
    settings, portdb, _ = tree

    for atom in package_list:
        expected = _newest_unmasked(portdb.cp_list(atom), settings, portdb)
        payload = call_tool(server, "get_runtime_dependencies", {"package": atom})
        if expected is None:
            assert payload["status"] in {
                "all_versions_masked",
                "no_version_for_architecture",
            }, f"{atom}: every version is masked, the tool must say so"
            assert payload["reason"], f"{atom}: the failure must carry a reason"
            assert payload["version"] is None
        else:
            assert payload["status"] == "found", f"{atom}: {payload.get('reason')}"
            assert payload["version"] == expected


def test_a_masked_newest_version_is_skipped_for_a_lower_unmasked_one(
    start_server: Callable[..., LiveServer],
    package_list: tuple[str, ...],
    tree: tuple[Any, Any, Any],
) -> None:
    """Spec: the highest version is masked — the tool selects the newest
    lower version that is unmasked and does not report the masked one.
    The curated list carries the shape (app-text/html2text: the newest
    version is masked ~amd64 on this host)."""
    server = start_server()
    settings, portdb, _ = tree

    for atom in package_list:
        newest_first = _cpvs_newest_first(portdb.cp_list(atom))
        expected = _newest_unmasked(newest_first, settings, portdb)
        if expected is None or expected == newest_first[0]:
            continue  # nothing masked above the resolution, or nothing resolves
        payload = call_tool(server, "get_runtime_dependencies", {"package": atom})
        assert payload["status"] == "found"
        assert payload["version"] == expected
        assert payload["version"] != newest_first[0]
        return
    raise AssertionError("the curated list no longer covers the masked-newest case")


def test_a_named_version_is_reported_as_named(
    start_server: Callable[..., LiveServer],
    package_list: tuple[str, ...],
    tree: tuple[Any, Any, Any],
) -> None:
    """Spec: a named version that exists is reported — including a masked
    one; masking does not filter an explicit request."""
    server = start_server()
    _, portdb, _ = tree
    atom = _curated_atom_with_one_version(package_list, portdb)
    version = _version_of(portdb.cp_list(atom)[0])

    payload = call_tool(server, "get_runtime_dependencies", {"package": atom, "version": version})

    assert payload["status"] == "found"
    assert payload["version"] == f"{atom}-{version}"


def test_unknown_package_and_version_are_reported_on_the_real_tree(
    start_server: Callable[..., LiveServer],
    package_list: tuple[str, ...],
    tree: tuple[Any, Any, Any],
) -> None:
    """The failure statuses against the real tree, each with a reason."""
    server = start_server()
    _, portdb, _ = tree
    atom = package_list[0]

    payload = call_tool(
        server, "get_runtime_dependencies", {"package": "cat/no-such-package-xyzzy"}
    )
    assert payload["status"] == "package_not_found"
    assert payload["reason"]

    payload = call_tool(
        server, "get_runtime_dependencies", {"package": atom, "version": "99999999"}
    )
    assert payload["status"] == "version_not_found"
    assert payload["reason"]
    assert payload["version"] is None


# --- task 4.1: dependency representation ----------------------------------------


def test_dependency_entries_match_the_tree_s_own_reduction(
    start_server: Callable[..., LiveServer],
    package_list: tuple[str, ...],
    tree: tuple[Any, Any, Any],
) -> None:
    """Every tool, every curated package: the reported entries equal the
    tree's own ``use_reduce`` reduction of the same variable — operators,
    slots, OR groups, and USE conditionals included (the curated list is
    what exercises the shapes)."""
    server = start_server()
    settings, portdb, _ = tree

    for atom in package_list:
        cpv = _cpvs_newest_first(portdb.cp_list(atom))[0]  # named: reported even when masked
        version = _version_of(cpv)
        for tool, dep_key in TOOL_DEP_KEYS:
            raw = portdb.aux_get(cpv, (dep_key,))[0]
            expected = _expected_entries(raw, settings, portdb, cpv)
            payload = call_tool(server, tool, {"package": atom, "version": version})
            assert payload["status"] == "found", f"{atom} {tool}: {payload.get('reason')}"
            assert payload["version"] == cpv
            assert payload["dep_type"] == dep_key
            assert payload["dependencies"] == expected, f"{atom} {tool} diverged from the tree"


def test_a_blocker_is_reported_as_a_blocker(
    start_server: Callable[..., LiveServer],
    package_list: tuple[str, ...],
    tree: tuple[Any, Any, Any],
) -> None:
    """Spec scenario: ``!net-misc/ipcalc`` — the curated net-misc/ipcalc-ng
    carries the blocker shape in its RDEPEND."""
    assert "net-misc/ipcalc-ng" in package_list, "the curated list must carry the blocker shape"
    server = start_server()
    _, portdb, _ = tree
    atom = "net-misc/ipcalc-ng"
    version = _version_of(_cpvs_newest_first(portdb.cp_list(atom))[0])

    payload = call_tool(server, "get_runtime_dependencies", {"package": atom, "version": version})

    assert payload["status"] == "found"
    assert {"blocker": "!net-misc/ipcalc"} in payload["dependencies"]


def test_use_conditionals_follow_the_host_effective_use(
    start_server: Callable[..., LiveServer],
    package_list: tuple[str, ...],
    tree: tuple[Any, Any, Any],
) -> None:
    """Spec scenarios: a dependency gated by a flag the host carries is
    included; one gated by a flag the host does not carry is excluded.
    The curated list carries both shapes: app-text/html2text gates
    net-misc/curl behind ``curl``, net-misc/ipcalc-ng gates
    dev-libs/libmaxminddb behind ``geoip``. Membership is computed from
    the host's own USE, never pinned."""
    server = start_server()
    settings, portdb, _ = tree
    use = set(settings["USE"].split())

    # curl? ( net-misc/curl ) — in html2text's newest version.
    html2text = "app-text/html2text"
    assert html2text in package_list, "the curated list must carry the included-conditional shape"
    cpv = _cpvs_newest_first(portdb.cp_list(html2text))[0]
    payload = call_tool(
        server,
        "get_target_build_dependencies",
        {"package": html2text, "version": _version_of(cpv)},
    )
    assert payload["status"] == "found"
    if "curl" in use:
        assert {"atom": "net-misc/curl"} in payload["dependencies"]
    else:
        assert all("net-misc/curl" not in str(entry) for entry in payload["dependencies"])

    # geoip? ( dev-libs/libmaxminddb ) — in ipcalc-ng's only version.
    ipcalc = "net-misc/ipcalc-ng"
    assert ipcalc in package_list, "the curated list must carry the excluded-conditional shape"
    cpv = _cpvs_newest_first(portdb.cp_list(ipcalc))[0]
    payload = call_tool(
        server, "get_runtime_dependencies", {"package": ipcalc, "version": _version_of(cpv)}
    )
    assert payload["status"] == "found"
    if "geoip" in use:
        assert {"atom": "dev-libs/libmaxminddb"} in payload["dependencies"]
    else:
        assert all("libmaxminddb" not in str(entry) for entry in payload["dependencies"])


# --- task 4.1: read only ---------------------------------------------------------


def test_dependency_reporting_changes_nothing_and_holds_no_lock(
    start_server: Callable[..., LiveServer],
    package_list: tuple[str, ...],
    tree: tuple[Any, Any, Any],
) -> None:
    """Spec: no package state changes and no lock is held after the call.

    Mirrors ``test_package_inspection.py``: the whole installed database
    is snapshotted before and after calls for every curated package and
    every tool, and the vdb write-path lock target — the config memory
    file — takes an exclusive non-blocking acquisition afterwards. On a
    host where an unrelated merge runs concurrently the lock check could
    fail for that reason alone; the integration host is the controlled
    test machine.
    """
    server = start_server()
    from portage import const

    _, portdb, _ = tree

    def vdb_snapshot() -> set[str]:
        root = Path("/") / const.VDB_PATH
        return {str(path.relative_to(root)) for path in root.glob("*/*/*") if path.is_dir()}

    before = vdb_snapshot()
    for atom in package_list:
        version = _version_of(_cpvs_newest_first(portdb.cp_list(atom))[0])
        for tool, _ in TOOL_DEP_KEYS:
            payload = call_tool(server, tool, {"package": atom, "version": version})
            assert payload["status"] == "found", f"{atom} {tool}: {payload.get('reason')}"
    after = vdb_snapshot()
    assert after == before, "the tools changed the installed database"

    confmem = Path("/") / const.CONFIG_MEMORY_FILE
    with confmem.open("r") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises if held
        fcntl.flock(handle, fcntl.LOCK_UN)
