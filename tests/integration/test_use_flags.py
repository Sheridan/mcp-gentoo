"""Integration tests for the USE-flag tools (add-use-flags tasks 2.3, 4.1).

Everything here runs against the real server subprocess and the real
Portage tree: the tools' contract is what the tree says, and a mock would
only reproduce assumptions. Where a test needs a concrete flag or
package, it **derives** it from the tree through the test process's own
Portage handles rather than pinning absolute values — tree drift breaks
the derivation loudly instead of silently rotting the assertion.

The scanning tools scan the whole tree per call (~8 s warm, ~157 s cold on
the reference host — ADR 0008), so this file is the integration suite's
slowest; the number of full-scan calls is kept minimal and the cheap
calls (validation failures, the bounded expand listing) are asserted
alongside where they cost nothing.

``portage`` is imported lazily inside the fixtures and tests: a machine
without it must still be able to collect and run the base server suite in
this directory.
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

# --- harness ------------------------------------------------------------------


def _call(
    server: LiveServer,
    tool: str,
    arguments: dict[str, Any],
    progress_callback: Any = None,
) -> Any:
    """One authenticated tool call through a real session; the raw result.

    The client timeout is generous on purpose: the scanning tools take a
    full tree scan per call (seconds warm, minutes cold — ADR 0008), and
    httpx's 5 s default would cut the stream mid-scan. A real client
    faces the same choice: wait it out, or carry a progress token, whose
    notifications keep a read timeout alive between ticks.
    """

    async def run() -> Any:
        async with httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {server.token}"}, timeout=600
        ) as http:
            async with streamable_http_client(server.mcp_url, http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return await session.call_tool(
                        tool, arguments, progress_callback=progress_callback
                    )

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
    pinning absolute values.
    """
    from portage import config as portage_config
    from portage.dbapi.porttree import portdbapi
    from portage.dbapi.vartree import vardbapi

    settings = portage_config(config_root="/", env=dict(os.environ))
    return settings, portdbapi(settings), vardbapi(settings)


def _documented_flags(portdb: Any) -> set[str]:
    """The flags the repositories' ``use.desc`` files describe."""
    documented: set[str] = set()
    for repo in portdb.porttrees:
        path = Path(repo) / "profiles" / "use.desc"
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            if line.startswith("#"):
                continue
            fields = line.split(" - ", 1)
            if len(fields) == 2:
                documented.add(fields[0].strip())
    return documented


def _iuse_per_cpv(portdb: Any, atom: str) -> dict[str, set[str]]:
    """cpv → declared flags for one curated package."""
    per_cpv: dict[str, set[str]] = {}
    for cpv in portdb.cp_list(atom):
        (iuse,) = portdb.aux_get(cpv, ("IUSE",))
        per_cpv[cpv] = {flag.lstrip("+") for flag in iuse.split()}
    return per_cpv


def _bare_version(atom: str, cpv: str) -> str:
    return cpv[len(atom) + 1 :]


def _all_versions_case(portdb: Any, package_list: tuple[str, ...]) -> tuple[str, str]:
    """A curated atom with a flag every one of its versions declares."""
    for atom in package_list:
        per_cpv = _iuse_per_cpv(portdb, atom)
        if not per_cpv:
            continue
        common = set.intersection(*per_cpv.values())
        if common:
            return atom, sorted(common)[0]
    raise AssertionError(f"no curated package declares a flag in every version: {package_list}")


def _some_versions_case(portdb: Any, package_list: tuple[str, ...]) -> tuple[str, str, list[str]]:
    """A curated atom with a flag only some of its versions declare."""
    for atom in package_list:
        per_cpv = _iuse_per_cpv(portdb, atom)
        if not per_cpv:
            continue
        for flag in sorted(set().union(*per_cpv.values())):
            declaring = sorted(cpv for cpv, flags in per_cpv.items() if flag in flags)
            if declaring and len(declaring) < len(per_cpv):
                return atom, flag, [_bare_version(atom, cpv) for cpv in declaring]
    raise AssertionError(
        f"no curated package declares a flag in only some versions: {package_list}"
    )


# --- task 2.3: progress notifications ------------------------------------------


def test_scanning_tool_emits_progress_when_the_client_asks_for_it(
    start_server: Callable[..., LiveServer],
) -> None:
    """A scanning tool called with a progress callback delivers at least
    one progress notification before the result (spec: long-running tools
    signal progress to clients that ask for it)."""
    server = start_server()
    events: list[tuple[float, float | None, str | None]] = []

    async def on_progress(progress: float, total: float | None, message: str | None) -> None:
        events.append((progress, total, message))

    result = _call(
        server,
        "find_packages_using_use_flag",
        {"flag": "ssl", "package": "dev-libs/libbsd", "limit": 5},
        progress_callback=on_progress,
    )

    assert not result.is_error
    assert events, "at least one progress notification must arrive before the result"
    assert all(message for _progress, _total, message in events)


def test_scanning_tool_without_a_token_succeeds_normally(
    start_server: Callable[..., LiveServer],
) -> None:
    """The same call without a progress callback returns the ordinary
    result — the reporting is a no-op without a token (spec: the
    two-client behaviour)."""
    server = start_server()

    result = _call(
        server,
        "find_packages_using_use_flag",
        {"flag": "ssl", "package": "dev-libs/libbsd", "limit": 5},
    )

    assert not result.is_error


# --- task 4.1: get_use_flag_info ------------------------------------------------


def test_use_flag_info_reports_a_described_flag(
    start_server: Callable[..., LiveServer], tree: tuple[Any, Any, Any]
) -> None:
    """A flag the repositories describe comes back ``found`` with at least
    one description tier and the full host state — derived from the tree's
    own ``use.desc``, never pinned."""
    server = start_server()
    _, portdb, _ = tree
    documented = _documented_flags(portdb)
    assert documented, "no repository carries a use.desc — the derivation has no input"
    flag = sorted(documented)[0]

    payload = _payload(_call(server, "get_use_flag_info", {"flag": flag}))

    assert payload["status"] == "found"
    assert payload["flag"] == flag
    # At least one tier carries text: the global description, or the
    # per-repository entries when the repositories disagree.
    assert payload["description"] is not None or payload["repository_descriptions"]
    if payload["description"] is not None:
        assert payload["repository_descriptions"] == []
        assert payload["reason"] is None
    for field in ("enabled_on_host", "forced", "masked"):
        assert isinstance(payload[field], bool)
    assert payload["expand"] is None or isinstance(payload["expand"], str)
    assert isinstance(payload["package_descriptions"], list)


def test_use_flag_info_rejects_an_invalid_flag_name(
    start_server: Callable[..., LiveServer],
) -> None:
    """The grammar gate answers before any scan — cheap and loud."""
    server = start_server()

    payload = _payload(_call(server, "get_use_flag_info", {"flag": "not a flag!"}))

    assert payload["status"] == "invalid_flag"
    assert "grammar" in payload["reason"]


def test_use_flag_info_reports_a_flag_mentioned_nowhere(
    start_server: Callable[..., LiveServer],
) -> None:
    """A nonsense flag is ``flag_not_found`` — the honest verdict the
    tree-wide existence check exists for (spec: unresolvable cases report
    a concrete status and a reason)."""
    server = start_server()

    payload = _payload(_call(server, "get_use_flag_info", {"flag": "zzq-nonexistent-flag-xw"}))

    assert payload["status"] == "flag_not_found"
    assert payload["reason"]
    assert payload["description"] is None
    assert payload["package_descriptions"] == []
    assert payload["enabled_on_host"] is False


# --- task 4.1: find_packages_using_use_flag --------------------------------------


def test_find_packages_reports_all_version_granularity(
    start_server: Callable[..., LiveServer],
    tree: tuple[Any, Any, Any],
    package_list: tuple[str, ...],
) -> None:
    """A curated package declaring a flag in **every** version comes back
    with ``all_versions`` and the winning repository named — the
    expectation derived from the test process's own tree read."""
    server = start_server()
    _, portdb, _ = tree
    atom, flag = _all_versions_case(portdb, package_list)

    payload = _payload(
        _call(server, "find_packages_using_use_flag", {"flag": flag, "package": atom})
    )

    assert payload["status"] == "found"
    assert len(payload["packages"]) == 1
    entry = payload["packages"][0]
    assert entry["package"] == atom
    assert entry["repository"]  # named, and the tree decides which
    assert entry["declared"] == {"all_versions": True, "versions": []}
    assert isinstance(entry["referenced"]["all_versions"], bool)
    assert isinstance(entry["referenced"]["versions"], list)
    assert isinstance(payload["unreadable"], list)


def test_find_packages_reports_some_version_granularity(
    start_server: Callable[..., LiveServer],
    tree: tuple[Any, Any, Any],
    package_list: tuple[str, ...],
) -> None:
    """A curated package declaring a flag in only **some** versions comes
    back with exactly those versions — derived, never pinned."""
    server = start_server()
    _, portdb, _ = tree
    atom, flag, expected_versions = _some_versions_case(portdb, package_list)

    payload = _payload(
        _call(server, "find_packages_using_use_flag", {"flag": flag, "package": atom})
    )

    assert payload["status"] == "found"
    entry = next(e for e in payload["packages"] if e["package"] == atom)
    assert entry["declared"]["all_versions"] is False
    assert entry["declared"]["versions"] == expected_versions


def test_find_packages_rejects_a_bad_atom_and_a_bad_flag_name(
    start_server: Callable[..., LiveServer],
) -> None:
    """Both grammar gates answer before any scan (query-conventions)."""
    server = start_server()

    bad_atom = _payload(
        _call(server, "find_packages_using_use_flag", {"flag": "ssl", "package": "dev-libs/*"})
    )
    assert bad_atom["status"] == "invalid_atom"
    assert bad_atom["packages"] == []

    bad_flag = _payload(_call(server, "find_packages_using_use_flag", {"flag": "ssl!"}))
    assert bad_flag["status"] == "invalid_flag"


# --- task 4.1: list_use_flags -----------------------------------------------------


def test_list_use_flags_returns_documented_and_tree_flags(
    start_server: Callable[..., LiveServer],
    tree: tuple[Any, Any, Any],
    package_list: tuple[str, ...],
) -> None:
    """One filtered call proves both directions of the union: a flag the
    repositories document and a flag the curated packages declare are both
    in the set — and the exact-match regex behaves (search semantics,
    deterministic order, ``total``)."""
    server = start_server()
    _, portdb, _ = tree
    documented = _documented_flags(portdb)
    described = sorted(documented)[0]

    # A flag the curated packages declare — tree-side membership.
    tree_flag = ""
    for atom in package_list:
        for cpv in portdb.cp_list(atom):
            (iuse,) = portdb.aux_get(cpv, ("IUSE",))
            flags = {f.lstrip("+") for f in iuse.split()}
            if flags:
                tree_flag = sorted(flags)[0]
                break
        if tree_flag:
            break
    assert described and tree_flag

    payload = _payload(_call(server, "list_use_flags", {"pattern": f"^({described}|{tree_flag})$"}))

    assert payload["status"] == "found"
    assert sorted(payload["flags"]) == sorted({described, tree_flag})
    assert payload["total"] == len({described, tree_flag})


def test_list_use_flags_rejects_an_invalid_pattern(
    start_server: Callable[..., LiveServer],
) -> None:
    """The pattern gate answers before any scan (query-conventions)."""
    server = start_server()

    payload = _payload(_call(server, "list_use_flags", {"pattern": "["}))

    assert payload["status"] == "invalid_pattern"
    assert payload["flags"] == []
    assert "regular expression" in payload["reason"]


# --- task 4.1: list_use_expand_flags ----------------------------------------------


def test_use_expand_listing_matches_the_host_configuration(
    start_server: Callable[..., LiveServer], tree: tuple[Any, Any, Any]
) -> None:
    """The listing covers exactly the variables the host configuration
    knows; a documented variable's values carry their flag form,
    description, and host-enabled state cross-checked against the test
    process's own settings."""
    server = start_server()
    settings, portdb, _ = tree

    payload = _payload(_call(server, "list_use_expand_flags", {}))

    assert payload["status"] == "found"
    variables = {entry["variable"] for entry in payload["expands"]}
    assert variables == set(str(settings["USE_EXPAND"]).split())

    host_use = set(str(settings["USE"]).split())
    documented_variable = ""
    for repo in portdb.porttrees:
        desc_dir = Path(repo) / "profiles" / "desc"
        if not desc_dir.is_dir():
            continue
        for variable in sorted(variables):
            desc = desc_dir / f"{variable.lower()}.desc"
            if desc.is_file():
                documented_variable = variable
                break
        if documented_variable:
            break
    assert documented_variable, "no repository documents any USE_EXPAND variable"

    entry = next(e for e in payload["expands"] if e["variable"] == documented_variable)
    assert entry["values"], "a documented variable must carry its values"
    stem = documented_variable.lower()
    for value in entry["values"]:
        assert value["flag"] == f"{stem}_{value['value']}"
        assert isinstance(value["description"], str)
        assert value["enabled_on_host"] == (value["flag"] in host_use)


def test_use_expand_listing_filters_and_gates(
    start_server: Callable[..., LiveServer], tree: tuple[Any, Any, Any]
) -> None:
    """The value filter narrows to the matching values, and an invalid
    pattern is rejected before any work (query-conventions)."""
    server = start_server()
    settings, portdb, _ = tree

    # Find a documented value to filter by.
    target = ""
    for repo in portdb.porttrees:
        desc_dir = Path(repo) / "profiles" / "desc"
        if not desc_dir.is_dir():
            continue
        for desc in sorted(desc_dir.glob("*.desc")):
            for line in desc.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("#"):
                    continue
                fields = line.split(" - ", 1)
                if len(fields) == 2:
                    target = fields[0].strip()
                    break
            if target:
                break
        if target:
            break
    assert target, "no documented USE_EXPAND value to filter by"

    payload = _payload(_call(server, "list_use_expand_flags", {"pattern": f"^{target}$"}))

    assert payload["status"] == "found"
    matching = [
        entry for entry in payload["expands"] if any(v["value"] == target for v in entry["values"])
    ]
    assert matching, "the filtered listing must still carry the variable owning the value"
    for entry in matching:
        assert [v["value"] for v in entry["values"]] == [
            v["value"] for v in entry["values"] if v["value"] == target
        ]

    invalid = _payload(_call(server, "list_use_expand_flags", {"pattern": "("}))
    assert invalid["status"] == "invalid_pattern"
    assert invalid["expands"] == []


# --- task 4.1: read only -----------------------------------------------------------


def test_flag_tools_change_nothing_and_hold_no_lock(
    start_server: Callable[..., LiveServer],
    tree: tuple[Any, Any, Any],
    package_list: tuple[str, ...],
) -> None:
    """Spec: no package state changes and no lock is held after the call —
    mirroring the inspection suite's guarantee. The installed database is
    snapshotted before and after one call of every tool, and the vdb
    write-path lock target takes an exclusive non-blocking acquisition
    afterwards.

    On a host where an unrelated merge runs concurrently the lock check
    could fail for that reason alone; the integration host is the
    controlled test machine.
    """
    server = start_server()
    settings, portdb, _ = tree
    from portage import const

    def vdb_snapshot() -> set[str]:
        root = Path("/") / const.VDB_PATH
        return {str(path.relative_to(root)) for path in root.glob("*/*/*") if path.is_dir()}

    described = sorted(_documented_flags(portdb))[0]
    atom, flag = _all_versions_case(portdb, package_list)

    before = vdb_snapshot()
    _call(server, "get_use_flag_info", {"flag": described})
    _call(server, "find_packages_using_use_flag", {"flag": flag, "package": atom})
    _call(server, "list_use_flags", {"pattern": f"^{described}$"})
    _call(server, "list_use_expand_flags", {})
    after = vdb_snapshot()
    assert after == before, "the tools changed the installed database"

    confmem = Path("/") / const.CONFIG_MEMORY_FILE
    with confmem.open("r") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises if held
        fcntl.flock(handle, fcntl.LOCK_UN)
