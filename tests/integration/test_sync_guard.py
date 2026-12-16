"""Integration tests for the extended sync guard (close-sync-guard-gaps).

The eight license tools that read or validate tree data and the profile
switch refuse with ``sync_in_progress`` while a synchronization runs, and
the configuration-only ``list_configured_licenses`` stays callable — the
query-conventions rule extended to the validation reads.

The running sync is established through the ``MCP_GENTOO_SYNC_PID_FILE``
isolation seam — the same liveness probe the daemon uses in production to
detect an orphaned sync after a restart — with a dummy ``sleep`` process's
pid in the PID file, so the test is deterministic and network-free. The
real ``emerge --sync`` path and its guard over tree readers are covered by
``test_repositories.py``; what is new here is the guard's reach.

Everything runs against a real server subprocess and the real Portage
library. The config root is isolated to a temporary directory (the seam the
license, keyword, masking, set, and repository adapters share), so the
probes prove the refused writes left the configuration untouched and
``list_configured_licenses`` reports a deterministic empty listing.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from conftest import LiveServer
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from mcp_gentoo import sync_state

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


# --- fixtures -----------------------------------------------------------------


@pytest.fixture
def isolated_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The server's config root, isolated in a temporary directory.

    Set before any server starts, so the subprocess inherits it and every
    path the tools resolve lands under *tmp_path* — the refused writes have
    somewhere contained to land, and the configuration-only reader reports
    the deterministic empty listing.
    """
    root = tmp_path / "portage-root"
    (root / "etc" / "portage").mkdir(parents=True)
    monkeypatch.setenv("MCP_GENTOO_PORTAGE_CONFIG_ROOT", str(root))
    return root


@pytest.fixture
def fake_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A synchronization as far as the daemon is concerned.

    A dummy ``sleep`` process's pid goes into the PID file the seam names —
    the server's ``is_syncing`` falls through its idle tracker to the PID
    file's liveness probe and reports the sync running, exactly as it does
    for an orphaned sync after a restart. The process is terminated and
    reaped afterwards.
    """
    dummy = subprocess.Popen(["sleep", "120"])
    try:
        pid_file = tmp_path / "sync.pid"
        pid_file.write_text(f"{dummy.pid}\n", encoding="utf-8")
        monkeypatch.setenv(sync_state.PID_FILE_ENV_VAR, str(pid_file))
        yield
    finally:
        dummy.terminate()
        dummy.wait(timeout=10)


# --- the guard's reach ----------------------------------------------------------

#: The probes: every tool whose contract this change extends. The names are
#: placeholders — the guards fire at handler entry, before name validation —
#: and a regression that let a probe through would land it in the isolated
#: root, never on the host.
PROBES: tuple[tuple[str, dict[str, Any]], ...] = (
    ("list_licenses", {}),
    ("list_license_groups", {}),
    ("show_license", {"license": "GPL-2"}),
    ("show_license_group", {"group": "FREE"}),
    ("accept_license", {"license": "GPL-2"}),
    ("decline_license", {"license": "GPL-2"}),
    ("accept_license_group", {"group": "FREE"}),
    ("decline_license_group", {"group": "FREE"}),
    # ``cobol`` resolves nowhere: if the guard ever regressed, the switch
    # would refuse on the target and still change nothing.
    ("set_profile", {"profile": "cobol"}),
)


def test_the_guarded_tools_refuse_mid_sync_and_the_config_reader_proceeds(
    isolated_root: Path, fake_sync: None, start_server: Any
) -> None:
    """The extended guard holds under a running sync; the configuration-only
    reader stays callable; the refused writes change nothing."""
    server = start_server()  # a session is open, so the session gate admits

    for tool, arguments in PROBES:
        payload = _payload(_call(server, tool, arguments))
        assert payload["status"] == "sync_in_progress", (tool, payload)
        assert payload["reason"], tool

    listing = _payload(_call(server, "list_configured_licenses", {}))
    assert listing["status"] == "ok", listing
    assert listing["entries"] == []

    # The refused license writes left the isolated configuration untouched:
    # no package.license was created, migrated, or consolidated.
    assert not (isolated_root / "etc" / "portage" / "package.license").exists()
