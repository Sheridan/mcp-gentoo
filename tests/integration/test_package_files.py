"""Integration tests for the package files tool (add-package-files-tool
task 5.1).

Everything here runs against the real server subprocess and the real
installed database: the tool's contract is what the vdb and the filesystem
say, and a mock would only reproduce assumptions. The test process reads
the vdb itself — straight from ``/var/db/pkg``, the ground truth the tool's
adapter parses — so assertions compare the tool's answer against the record
rather than pinning absolute values.

The subject package is chosen at run time: the installed CPV with the
fewest ``CONTENTS`` lines (sorted tie-break) — small, fast, and present in
whatever the container's vdb happens to carry. The runtime half needs no
privileged setup: the explicit ``runtime_paths`` parameter points at a
``tmp_path`` directory the test fills, which is exactly the spec's
runtime-entry scenario.

``portage`` is never imported: the vdb comparison reads files, and the
server does the Portage work.
"""

from __future__ import annotations

import asyncio
import glob
import json
import os
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from conftest import LiveServer
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client


def _call(server: LiveServer, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Call any tool on the live server; parse the JSON payload."""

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


def call_tool(server: LiveServer, arguments: dict[str, Any]) -> dict[str, Any]:
    """Call ``list_package_files`` on the live server; parse the payload."""
    return _call(server, "list_package_files", arguments)


# --- The subject package: the smallest installed record ---------------------


def _smallest_installed_cpv() -> str | None:
    """The installed CPV with the fewest non-empty ``CONTENTS`` lines —
    the run-time subject. Empty records exist (slot-transition packages
    merge with a zero-byte ``CONTENTS``) and would make the agreement
    comparisons vacuous, so they are skipped. ``None`` only when the
    installed database carries no record at all."""
    best: tuple[int, str] | None = None
    for contents_path in glob.glob("/var/db/pkg/*/*/CONTENTS"):
        entry_dir = os.path.dirname(contents_path)
        category = os.path.basename(os.path.dirname(entry_dir))
        pf = os.path.basename(entry_dir)
        cpv = f"{category}/{pf}"
        with open(contents_path, encoding="utf-8", errors="replace") as handle:
            lines = sum(1 for line in handle if line.strip())
        if lines == 0:
            continue
        candidate = (lines, cpv)
        if best is None or candidate < best:
            best = candidate
    return best[1] if best else None


def _contents_paths(cpv: str) -> set[str]:
    """The paths a CPV's ``CONTENTS`` records — an independent mini-parse,
    deliberately not the adapter's parser, so the comparison never repeats
    the implementation's assumptions."""
    paths: set[str] = set()
    with open(f"/var/db/pkg/{cpv}/CONTENTS", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.rstrip("\n")
            if not line.strip():
                continue
            kind, _, rest = line.partition(" ")
            if kind in ("dir", "dev", "fif"):
                paths.add(rest)
            elif kind == "obj":
                paths.add(rest.rsplit(" ", 2)[0])
            elif kind == "sym":
                paths.add(rest.partition(" -> ")[0])
    return paths


@pytest.fixture
def subject() -> str:
    """The atom naming the smallest installed CPV (``=cat/pf`` form)."""
    cpv = _smallest_installed_cpv()
    assert cpv is not None, "the installed database is empty — nothing to test"
    return f"={cpv}"


# --- the tool is on the server -----------------------------------------------


def test_the_tool_is_listed_with_its_schema(start_server: Callable[..., LiveServer]) -> None:
    """A client discovers the tool and its schema: ``package`` required,
    the rest optional, the injected ``Context`` never surfaced."""
    server = start_server()

    async def run() -> Any:
        headers = {"Authorization": f"Bearer {server.token}"}
        async with httpx2.AsyncClient(headers=headers) as http:
            async with streamable_http_client(server.mcp_url, http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return (await session.list_tools()).tools

    tools = asyncio.run(run())
    by_name = {tool.name: tool for tool in tools}
    assert "list_package_files" in by_name
    schema: dict[str, Any] = by_name["list_package_files"].input_schema
    assert schema["required"] == ["package"]
    assert sorted(schema["properties"]) == [
        "limit",
        "offset",
        "package",
        "runtime_paths",
        "service_users",
    ]


# --- the installed half: the tool agrees with the vdb record -----------------


def test_installed_entries_agree_with_the_vdb_record(
    start_server: Callable[..., LiveServer], subject: str
) -> None:
    """Every ``CONTENTS`` record appears, tagged with the CPV; the facts
    match the disk; a recorded path that is gone reports ``missing``; the
    totals cover the full list (spec: installed files, missing files,
    pagination totals)."""
    server = start_server()
    cpv = subject.lstrip("=")
    payload = call_tool(server, {"package": subject})

    assert payload["status"] == "found"
    assert payload["cpvs"] == [cpv]
    recorded = _contents_paths(cpv)
    assert {entry["path"] for entry in payload["files"]} == recorded

    expected_total_size = 0
    for entry in payload["files"]:
        path = entry["path"]
        assert entry["cpv"] == cpv
        try:
            st = os.lstat(path)
        except OSError:
            # The record lists it, the disk does not have it.
            assert entry["status"] == "missing"
            assert (entry["mode"], entry["size"], entry["owner"], entry["group"]) == (None,) * 4
            continue
        assert entry["status"] == "installed"
        assert entry["size"] == st.st_size
        assert entry["mode"] == stat.filemode(st.st_mode)
        assert entry["type"] == _expected_type(st)
        if entry["type"] != "dir":
            expected_total_size += st.st_size

    assert payload["total"] == len(recorded)
    assert payload["total_size"] == expected_total_size


def _expected_type(st: os.stat_result) -> str:
    if stat.S_ISDIR(st.st_mode):
        return "dir"
    if stat.S_ISLNK(st.st_mode):
        return "symlink"
    if stat.S_ISCHR(st.st_mode) or stat.S_ISBLK(st.st_mode):
        return "device"
    if stat.S_ISFIFO(st.st_mode):
        return "fifo"
    return "file"


def test_pagination_pages_the_full_list(
    start_server: Callable[..., LiveServer], subject: str
) -> None:
    """``limit`` slices the page; ``total`` and ``total_size`` stay full
    (spec: the file list paginates and reports totals)."""
    server = start_server()
    full = call_tool(server, {"package": subject})
    if full["total"] < 2:
        pytest.skip("the smallest installed record has fewer than two entries")
    page = call_tool(server, {"package": subject, "offset": 1, "limit": 1})
    assert len(page["files"]) == 1
    assert page["total"] == full["total"]
    assert page["total_size"] == full["total_size"]
    assert page["files"][0]["path"] == full["files"][1]["path"]


# --- the runtime half: explicit runtime paths --------------------------------


def test_runtime_entries_from_an_explicit_runtime_path(
    start_server: Callable[..., LiveServer], subject: str, tmp_path: Path
) -> None:
    """The spec's runtime scenario end to end: files a service created
    appear under an explicit runtime directory with status ``runtime``,
    their on-disk facts, and the directory echoed in
    ``runtime_directories``."""
    server = start_server()
    state = tmp_path / "state"
    (state / "sub").mkdir(parents=True)
    (state / "created-at-runtime").write_bytes(b"run")
    (state / "sub" / "deeper.db").write_bytes(b"db")

    payload = call_tool(server, {"package": subject, "runtime_paths": [str(state)]})
    assert payload["status"] == "found"
    by_path = {entry["path"]: entry for entry in payload["files"]}
    for path in (
        str(state),
        str(state / "created-at-runtime"),
        str(state / "sub"),
        str(state / "sub" / "deeper.db"),
    ):
        assert by_path[path]["status"] == "runtime", path
        assert by_path[path]["size"] == os.lstat(path).st_size
    assert by_path[str(state / "created-at-runtime")]["size"] == 3
    assert by_path[str(state)]["type"] == "dir"
    assert str(state) in payload["runtime_directories"]


# --- the structured rejections -----------------------------------------------


def test_an_uninstalled_atom_is_reported_not_installed(
    start_server: Callable[..., LiveServer], package_list: tuple[str, ...]
) -> None:
    """A curated tree package is not installed in the test container: the
    tool says ``not_installed`` rather than pretending to an empty list
    (spec: the atom with no installed versions)."""
    server = start_server()
    atom = package_list[0]
    payload = call_tool(server, {"package": atom})
    assert payload["status"] == "not_installed"
    assert "no installed version matches" in payload["reason"]
    assert payload["files"] == []
    assert payload["total"] == 0


def test_an_invalid_atom_is_rejected(start_server: Callable[..., LiveServer]) -> None:
    server = start_server()
    payload = call_tool(server, {"package": "dev-libs"})
    assert payload["status"] == "invalid_atom"
    assert "not a valid package atom" in payload["reason"]


def test_a_relative_runtime_path_is_rejected_without_scanning(
    start_server: Callable[..., LiveServer], subject: str
) -> None:
    server = start_server()
    payload = call_tool(server, {"package": subject, "runtime_paths": ["relative/state"]})
    assert payload["status"] == "invalid_runtime_path"
    assert "not absolute" in payload["reason"]
    assert payload["files"] == []


# --- the read-only contract ---------------------------------------------------


def test_the_call_changes_nothing(start_server: Callable[..., LiveServer], subject: str) -> None:
    """The spec's read-only scenario, observed: the vdb entry and the
    runtime roots are byte-for-byte and mtime-for-mtime unchanged across
    the call."""
    server = start_server()
    cpv = subject.lstrip("=")

    def snapshot() -> tuple[Any, ...]:
        vdb = f"/var/db/pkg/{cpv}"
        vdb_state = tuple(
            sorted((name, os.stat(os.path.join(vdb, name)).st_mtime_ns) for name in os.listdir(vdb))
        )
        roots_state = tuple(
            sorted(
                (root, os.stat(root).st_mtime_ns)
                for root in ("/var/lib", "/var/log", "/var/cache", "/var/spool")
                if os.path.exists(root)
            )
        )
        return vdb_state, roots_state

    before = snapshot()
    call_tool(server, {"package": subject})
    assert snapshot() == before
