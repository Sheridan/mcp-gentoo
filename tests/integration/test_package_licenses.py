"""Integration tests for the license tools (add-package-license tasks 5.1, 5.2).

Everything here runs against the real server subprocess and the real Portage
library: the tools' contract is what ``LicenseManager`` reads back, and a mock
would only reproduce assumptions. The mutation scenarios run against an
**isolated config root** — every server these tests start carries
``MCP_GENTOO_PORTAGE_CONFIG_ROOT`` pointed at a tmp directory, the seam the
keyword, masking, set, and repository adapters share — so the real migration,
consolidation, and file-edit paths are exercised without touching the host's
``/etc/portage`` and without root. A session fixture proves the real
configuration is byte-identical after the run.

The license inventory and the group definitions come from the configured
repositories (the main repository under the isolated root), so the tests
discover a real license and a real group rather than hardcoding names — the
write tools validate against that inventory, and a scratch name would be
refused ``license_not_found``. The status-evaluation check (task 5.2)
cross-references ``list_licenses`` against ``LicenseManager``'s own
``getMissingLicenses`` on the host.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from conftest import LiveServer
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

REAL_LICENSE_CONFIG = Path("/etc/portage/package.license")
ORPHAN_NAME = ".package.license.mcp-gentoo-migrating"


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


def _config_records(config_dir: Path) -> dict[str, list[str]]:
    """The directory-form configuration as ``{filename: [lines]}``."""
    out: dict[str, list[str]] = {}
    for entry in sorted(config_dir.iterdir()):
        if entry.is_file():
            out[entry.name] = entry.read_text(encoding="utf-8").splitlines()
    return out


# --- fixtures -----------------------------------------------------------------


@pytest.fixture
def isolated_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The server's config root, isolated in a tmp directory.

    The variable is set before any server starts, so the subprocess inherits
    it and every path the tools resolve lands under *tmp_path*.
    """
    root = tmp_path / "portage-root"
    (root / "etc" / "portage").mkdir(parents=True)
    monkeypatch.setenv("MCP_GENTOO_PORTAGE_CONFIG_ROOT", str(root))
    return root


@pytest.fixture
def config_dir(isolated_root: Path) -> Path:
    """The ``package.license`` path under the isolated root (absent by default)."""
    return isolated_root / "etc" / "portage" / "package.license"


@pytest.fixture(scope="session", autouse=True)
def real_config_untouched() -> Iterator[None]:
    """The isolation seam holds: the host's real license configuration is
    byte-identical after the module's tests — the servers never see ``/``."""

    def snapshot() -> dict[str, str]:
        out: dict[str, str] = {}
        path = REAL_LICENSE_CONFIG
        if path.is_dir():
            for entry in sorted(path.rglob("*")):
                if entry.is_file():
                    out[str(entry)] = entry.read_bytes().hex()
        elif path.is_file():
            out[str(path)] = path.read_bytes().hex()
        return out

    before = snapshot()
    yield
    assert snapshot() == before, "the real /etc/portage/package.license changed"


@pytest.fixture
def license_name(start_server: Any) -> str:
    """A real license the host's inventory carries — discovered, not hardcoded."""
    server = start_server()
    payload = _payload(_call(server, "list_licenses", {}))
    licenses = payload["licenses"]
    assert licenses, "the host carries no licenses at all"
    return str(licenses[0]["name"])


@pytest.fixture
def group_name(start_server: Any) -> str:
    """A real license group the host defines — discovered, not hardcoded."""
    server = start_server()
    payload = _payload(_call(server, "list_license_groups", {}))
    groups = payload["groups"]
    assert groups, "the host carries no license groups at all"
    # Prefer a group with a nested reference (the expansion has work to do).
    for group in groups:
        if any(str(member).startswith("@") for member in group["members"]):
            return str(group["name"])
    return str(groups[0]["name"])


# --- the write round-trip: accept, decline, the definite two-state ----------------


def test_accept_writes_the_record_and_the_loader_sees_it(
    isolated_root: Path, config_dir: Path, start_server: Any, license_name: str
) -> None:
    server = start_server()
    payload = _payload(_call(server, "accept_license", {"license": license_name}))
    assert payload["status"] == "ok"
    assert payload["reason"] is None
    assert payload["license"] == license_name
    assert payload["atom"] == "*/*"
    assert payload["token"] == license_name
    assert payload["added"] is True
    assert payload["already_present"] is False
    assert _config_records(config_dir) == {"*": [f"*/* {license_name}"]}


def test_decline_writes_the_negated_record(
    config_dir: Path, start_server: Any, license_name: str
) -> None:
    server = start_server()
    payload = _payload(_call(server, "decline_license", {"license": license_name}))
    assert payload["status"] == "ok"
    assert payload["token"] == f"-{license_name}"
    assert payload["added"] is True
    assert _config_records(config_dir) == {"*": [f"*/* -{license_name}"]}


def test_the_definite_state_round_trip_converges(
    config_dir: Path, start_server: Any, license_name: str
) -> None:
    server = start_server()
    # accept -> the bare token
    payload = _payload(_call(server, "accept_license", {"license": license_name}))
    assert payload["added"] is True
    assert _config_records(config_dir) == {"*": [f"*/* {license_name}"]}
    # decline -> the negated token replaces it, the bare form is gone
    payload = _payload(_call(server, "decline_license", {"license": license_name}))
    assert payload["added"] is True
    assert _config_records(config_dir) == {"*": [f"*/* -{license_name}"]}
    # accept again -> the bare token returns, the negated form is gone
    payload = _payload(_call(server, "accept_license", {"license": license_name}))
    assert payload["added"] is True
    assert _config_records(config_dir) == {"*": [f"*/* {license_name}"]}
    # accepting once more is already_present and changes nothing
    before = _config_records(config_dir)
    payload = _payload(_call(server, "accept_license", {"license": license_name}))
    assert payload["already_present"] is True
    assert payload["added"] is False
    assert _config_records(config_dir) == before


def test_a_per_package_atom_targets_one_package(
    config_dir: Path, start_server: Any, license_name: str
) -> None:
    server = start_server()
    atom = "mcp-gentoo-test/pkgz"
    payload = _payload(_call(server, "accept_license", {"license": license_name, "atom": atom}))
    assert payload["status"] == "ok"
    assert payload["atom"] == atom
    # The record lands in the category file named after the atom's category.
    assert _config_records(config_dir) == {"mcp-gentoo-test": [f"{atom} {license_name}"]}


def test_group_tools_write_the_at_token(
    config_dir: Path, start_server: Any, group_name: str
) -> None:
    server = start_server()
    payload = _payload(_call(server, "accept_license_group", {"group": group_name}))
    assert payload["status"] == "ok"
    assert payload["group"] == group_name
    assert payload["token"] == f"@{group_name}"
    assert _config_records(config_dir) == {"*": [f"*/* @{group_name}"]}

    payload = _payload(_call(server, "decline_license_group", {"group": group_name}))
    assert payload["status"] == "ok"
    assert payload["token"] == f"-@{group_name}"
    assert _config_records(config_dir) == {"*": [f"*/* -@{group_name}"]}


# --- the listing ----------------------------------------------------------------


def test_list_configured_reports_records_and_honours_the_filters(
    config_dir: Path, start_server: Any, license_name: str
) -> None:
    config_dir.mkdir()
    (config_dir / "*").write_text(f"*/* {license_name}\n", encoding="utf-8")
    (config_dir / "dev-libs").write_text(
        f"dev-libs/openssl -{license_name}\ndev-libs/zlib BSD\n", encoding="utf-8"
    )
    server = start_server()

    payload = _payload(_call(server, "list_configured_licenses", {}))
    assert payload["status"] == "ok"
    assert payload["entries"] == [
        {"atom": "*/*", "tokens": [license_name]},
        {"atom": "dev-libs/openssl", "tokens": [f"-{license_name}"]},
        {"atom": "dev-libs/zlib", "tokens": ["BSD"]},
    ]

    payload = _payload(_call(server, "list_configured_licenses", {"atom": "dev-libs/*"}))
    assert payload["entries"] == [
        {"atom": "dev-libs/openssl", "tokens": [f"-{license_name}"]},
        {"atom": "dev-libs/zlib", "tokens": ["BSD"]},
    ]

    payload = _payload(_call(server, "list_configured_licenses", {"atom": "dev-libs/openssl"}))
    assert payload["entries"] == [{"atom": "dev-libs/openssl", "tokens": [f"-{license_name}"]}]

    payload = _payload(_call(server, "list_configured_licenses", {"atom": "garbage"}))
    assert payload["status"] == "invalid_atom"
    assert "cat/*" in payload["reason"]


def test_list_licenses_reports_the_inventory_with_status(
    start_server: Any, license_name: str
) -> None:
    server = start_server()
    payload = _payload(_call(server, "list_licenses", {}))
    licenses = payload["licenses"]
    assert licenses, "the inventory is empty"
    # Sorted by name, each with a binary status.
    names = [entry["name"] for entry in licenses]
    assert names == sorted(names)
    assert license_name in names
    for entry in licenses:
        assert entry["status"] in ("accepted", "declined")


def test_list_license_groups_reports_the_merged_groups(start_server: Any) -> None:
    server = start_server()
    payload = _payload(_call(server, "list_license_groups", {}))
    groups = payload["groups"]
    assert groups, "the group inventory is empty"
    names = [group["name"] for group in groups]
    assert names == sorted(names)
    for group in groups:
        assert isinstance(group["members"], list)


# --- the show tools ----------------------------------------------------------------


def test_show_license_returns_the_text_and_its_repository(
    start_server: Any, license_name: str
) -> None:
    server = start_server()
    payload = _payload(_call(server, "show_license", {"license": license_name}))
    assert payload["status"] == "ok"
    assert payload["license"] == license_name
    assert payload["text"], "the license text is empty"
    assert payload["repository"], "the source repository is unnamed"


def test_show_license_group_returns_members_and_expansion(
    start_server: Any, group_name: str
) -> None:
    server = start_server()
    payload = _payload(_call(server, "show_license_group", {"group": group_name}))
    assert payload["status"] == "ok"
    assert payload["group"] == group_name
    assert payload["members"], "the group has no members"
    assert payload["licenses"], "the group expands to no licenses"
    # The expansion is at least the non-group members.
    direct = [member for member in payload["members"] if not str(member).startswith("@")]
    assert set(direct).issubset(set(payload["licenses"]))


# --- migration and consolidation -------------------------------------------------


def test_a_single_file_migrates_on_write_and_reads_never_migrate(
    isolated_root: Path, config_dir: Path, start_server: Any, license_name: str
) -> None:
    atom_a = "mcp-gentoo-test-a/pkg-one"
    atom_b = "mcp-gentoo-test-b/pkg-two"
    config_dir.write_text(
        f"# note\n{atom_a} BSD\n{atom_b} MIT\n\n# orphan\n",
        encoding="utf-8",
    )
    server = start_server()

    # A read sees the file form and leaves it exactly as it is.
    payload = _payload(_call(server, "list_configured_licenses", {}))
    assert len(payload["entries"]) == 2
    assert config_dir.is_file()

    payload = _payload(_call(server, "accept_license", {"license": license_name, "atom": atom_a}))
    assert payload["status"] == "ok"
    assert config_dir.is_dir()
    # Each atom's record lands in the file named after its category; the
    # orphan comment goes to _unclassified_; the backup is removed.
    assert (config_dir / "mcp-gentoo-test-a").read_text() == (
        f"# note\n{atom_a} BSD {license_name}\n"
    )
    assert (config_dir / "mcp-gentoo-test-b").read_text() == f"{atom_b} MIT\n"
    assert (config_dir / "_unclassified_").read_text() == "# orphan\n"
    assert not (config_dir.parent / ORPHAN_NAME).exists()


def test_scattered_records_consolidate_into_the_canonical(
    config_dir: Path, start_server: Any, license_name: str
) -> None:
    atom = "mcp-gentoo-test/pkgz"
    config_dir.mkdir()
    (config_dir / "mcp-gentoo-test").write_text(f"{atom} BSD\n", encoding="utf-8")
    (config_dir / "misc").write_text(f"{atom} MIT\n", encoding="utf-8")
    server = start_server()

    payload = _payload(_call(server, "accept_license", {"license": license_name, "atom": atom}))
    assert payload["status"] == "ok"
    # The scattered record is absorbed into the canonical category file; the
    # misc file empties but is never deleted.
    records = _config_records(config_dir)
    assert records.get("misc", []) == []
    canonical = records["mcp-gentoo-test"][0]
    tokens = canonical.split()[1:]
    assert "BSD" in tokens
    assert "MIT" in tokens
    assert license_name in tokens


# --- the error statuses ------------------------------------------------------------


def test_the_error_statuses_read_as_instructions(config_dir: Path, start_server: Any) -> None:
    server = start_server()

    # A license no repository carries.
    payload = _payload(_call(server, "accept_license", {"license": "NO-SUCH-LICENSE-XZY"}))
    assert payload["status"] == "license_not_found"
    assert "list_licenses" in payload["reason"]

    # A group no repository defines.
    payload = _payload(_call(server, "accept_license_group", {"group": "NO-SUCH-GROUP-XZY"}))
    assert payload["status"] == "group_not_found"
    assert "list_license_groups" in payload["reason"]

    # A malformed atom.
    payload = _payload(_call(server, "accept_license", {"license": "GPL-2", "atom": "barecpv"}))
    assert payload["status"] == "invalid_atom"

    # show_license and show_license_group refuse an unknown name too.
    payload = _payload(_call(server, "show_license", {"license": "NO-SUCH-LICENSE-XZY"}))
    assert payload["status"] == "license_not_found"
    payload = _payload(_call(server, "show_license_group", {"group": "NO-SUCH-GROUP-XZY"}))
    assert payload["status"] == "group_not_found"

    # Nothing was written by any of the refusals.
    assert not config_dir.exists() or _config_records(config_dir) == {}


def test_a_write_without_a_session_is_refused(isolated_root: Path, start_server: Any) -> None:
    server = start_server(session=False)
    payload = _payload(_call(server, "accept_license", {"license": "GPL-2"}))
    assert payload["status"] == "no_active_session"
    assert "start_session" in payload["reason"]


# --- task 5.2: the status evaluation, cross-checked against LicenseManager --------


def test_list_licenses_status_matches_the_license_manager(
    isolated_root: Path, config_dir: Path, start_server: Any
) -> None:
    """A seeded record surfaces in ``list_licenses`` and in Portage's own view.

    The host's default accept list under the isolated root is the profile
    default (``* -@EULA``): most licenses read accepted, EULA licenses read
    declined. Declining a license the inventory shows accepted must flip it to
    declined in ``list_licenses`` **and** in ``LicenseManager``'s own
    ``getMissingLicenses`` — the two agreeing is the check that the adapter's
    accept algebra (trap 45) matches Portage's.
    """
    from portage import config as portage_config

    server = start_server()
    inventory = _payload(_call(server, "list_licenses", {}))["licenses"]
    accepted = [entry["name"] for entry in inventory if entry["status"] == "accepted"]
    assert accepted, "the host accepts no license at all — cannot test the flip"
    target = accepted[0]

    # Decline it through the tool.
    payload = _payload(_call(server, "decline_license", {"license": target}))
    assert payload["status"] == "ok"
    assert _config_records(config_dir) == {"*": [f"*/* -{target}"]}

    # list_licenses now reports it declined.
    inventory = _payload(_call(server, "list_licenses", {}))["licenses"]
    status = {entry["name"]: entry["status"] for entry in inventory}
    assert status[target] == "declined"

    # Cross-check against Portage's own LicenseManager: a synthetic package
    # carrying only this license now reports it missing.
    settings = portage_config(config_root=str(isolated_root), env=dict(os.environ))
    manager = settings._license_manager
    missing = manager.getMissingLicenses("mcp-gentoo-test/pkg-1.0", "", target, "0", None)
    assert target in missing, (
        f"LicenseManager does not report {target!r} missing after the decline: {missing}"
    )
