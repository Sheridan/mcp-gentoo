"""Unit tests for the license handler module (:mod:`mcp_gentoo.package_licenses`).

The handler is thin — session gate, shaping, journal — so these tests drive
the handlers against a faked adapter: the adapter's own logic (the two-state
engine, the name validation, the repository discovery, the accept algebra) is
covered in ``test_portage_licenses.py`` and against real Portage in
``tests/integration``. What is pinned here is the handler's contract: the
``no_active_session`` gate, the JSON shape of every tool, and the journal
record of every successful mutation.
"""

from __future__ import annotations

from typing import Any

import pytest
from conftest import read_journal_entries

from mcp_gentoo import package_licenses, portage_licenses, session_journal
from mcp_gentoo.config_files import ConfigRecord, ConsolidatedRecord
from mcp_gentoo.portage_licenses import (
    AcceptanceStatus,
    ConfiguredLicense,
    ConfiguredListResult,
    GroupInfo,
    GroupInventory,
    LicenseInventory,
    LicenseStatus,
    LicenseWriteResult,
    ListStatus,
    ShowGroupResult,
    ShowLicenseResult,
    ShowStatus,
    WriteStatus,
)

# Every test in this module calls the gated mutation handlers: the shared
# journal_session fixture opens the session the gate admits, and the
# mutations land in the temporary journal (add-session-history).
pytestmark = pytest.mark.usefixtures("journal_session")


def _record(file: str, line: int, atom: str, tokens: tuple[str, ...]) -> ConfigRecord:
    """A scanned record for the provenance assertions."""
    return ConfigRecord(file=file, line_number=line, atom=atom, tokens=tokens, raw="")


def _consolidated(file: str, line: int, atom: str, tokens: tuple[str, ...]) -> ConsolidatedRecord:
    """A consolidation source for the provenance assertions."""
    return ConsolidatedRecord(file=file, line_number=line, atom=atom, tokens=tokens)


# --- The session gate -----------------------------------------------------------------


class TestSessionGate:
    def test_a_write_without_a_session_is_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(session_journal, "current_session", lambda: None)
        payload = package_licenses.handle_accept_license("GPL-2")
        assert payload["status"] == "no_active_session"
        assert "start_session" in payload["reason"]

    def test_a_decline_without_a_session_is_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(session_journal, "current_session", lambda: None)
        payload = package_licenses.handle_decline_license_group("FREE")
        assert payload["status"] == "no_active_session"

    def test_a_refused_write_touches_no_adapter(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # The gate runs before any adapter call: a refused mutation must not
        # reach the filesystem or Portage at all.
        calls: list[str] = []
        monkeypatch.setattr(session_journal, "current_session", lambda: None)
        monkeypatch.setattr(
            portage_licenses,
            "accept_license",
            lambda *a, **k: calls.append("accept") or LicenseWriteResult(WriteStatus.OK),
        )
        package_licenses.handle_accept_license("GPL-2")
        assert calls == []


# --- The write tools: shaping and journal ---------------------------------------------


class TestWriteToolShaping:
    def test_accept_shapes_the_result(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            portage_licenses,
            "accept_license",
            lambda name, atom="*/*": LicenseWriteResult(
                WriteStatus.OK,
                atom=atom,
                token="GPL-2",
                added=True,
                already_present=False,
                removed_opposite=(
                    _record("/etc/portage/package.license/misc", 3, "*/*", ("-GPL-2",)),
                ),
                consolidated_from=(
                    _consolidated("/etc/portage/package.license/other", 1, "*/*", ("MIT",)),
                ),
            ),
            raising=False,
        )
        payload = package_licenses.handle_accept_license("GPL-2")
        assert payload["status"] == "ok"
        assert payload["reason"] is None
        assert payload["license"] == "GPL-2"
        assert payload["atom"] == "*/*"
        assert payload["token"] == "GPL-2"
        assert payload["added"] is True
        assert payload["already_present"] is False
        assert payload["removed_opposite"] == [
            {
                "file": "/etc/portage/package.license/misc",
                "line": 3,
                "atom": "*/*",
                "tokens": ["-GPL-2"],
            }
        ]
        assert payload["consolidated_from"] == [
            {
                "file": "/etc/portage/package.license/other",
                "line": 1,
                "atom": "*/*",
                "tokens": ["MIT"],
            }
        ]

    def test_decline_echoes_the_license(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen: dict[str, Any] = {}

        def fake_decline(name: str, atom: str = "*/*") -> LicenseWriteResult:
            seen["name"] = name
            seen["atom"] = atom
            return LicenseWriteResult(WriteStatus.OK, atom=atom, token="-GPL-2", added=True)

        monkeypatch.setattr(portage_licenses, "decline_license", fake_decline)
        payload = package_licenses.handle_decline_license("GPL-2", "dev-libs/openssl")
        assert seen == {"name": "GPL-2", "atom": "dev-libs/openssl"}
        assert payload["license"] == "GPL-2"
        assert payload["atom"] == "dev-libs/openssl"
        assert payload["token"] == "-GPL-2"

    def test_group_tools_echo_the_group_field(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            portage_licenses,
            "accept_license_group",
            lambda name, atom="*/*": LicenseWriteResult(
                WriteStatus.OK, atom=atom, token="@FREE", added=True
            ),
            raising=False,
        )
        monkeypatch.setattr(
            portage_licenses,
            "decline_license_group",
            lambda name, atom="*/*": LicenseWriteResult(
                WriteStatus.OK, atom=atom, token="-@FREE", added=True
            ),
            raising=False,
        )
        accept = package_licenses.handle_accept_license_group("FREE")
        decline = package_licenses.handle_decline_license_group("FREE")
        assert "group" in accept and accept["group"] == "FREE"
        assert "license" not in accept
        assert decline["group"] == "FREE"
        assert decline["token"] == "-@FREE"

    def test_a_not_found_licence_shapes_the_refusal(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            portage_licenses,
            "accept_license",
            lambda name, atom="*/*": LicenseWriteResult(
                WriteStatus.LICENSE_NOT_FOUND,
                reason="The license 'NOPE' is not carried...",
                atom=atom,
                token="NOPE",
            ),
            raising=False,
        )
        payload = package_licenses.handle_accept_license("NOPE")
        assert payload["status"] == "license_not_found"
        assert "not carried" in payload["reason"]
        assert payload["license"] == "NOPE"

    def test_an_invalid_atom_shapes_the_refusal(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            portage_licenses,
            "accept_license",
            lambda name, atom="*/*": LicenseWriteResult(
                WriteStatus.INVALID_ATOM, reason="not a valid atom", atom=atom, token="GPL-2"
            ),
            raising=False,
        )
        payload = package_licenses.handle_accept_license("GPL-2", atom="bad")
        assert payload["status"] == "invalid_atom"


class TestWriteJournal:
    def test_a_successful_write_is_journalled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            portage_licenses,
            "accept_license",
            lambda name, atom="*/*": LicenseWriteResult(
                WriteStatus.OK, atom=atom, token="GPL-2", added=True
            ),
            raising=False,
        )
        package_licenses.handle_accept_license("GPL-2")
        entries = read_journal_entries()
        records = [e for e in entries.values() if e["tool"] == "accept_license"]
        assert len(records) == 1
        assert records[0]["parameters"] == {"license": "GPL-2", "atom": "*/*"}
        assert records[0]["result"]["status"] == "ok"

    def test_a_refused_write_is_not_journalled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            portage_licenses,
            "accept_license",
            lambda name, atom="*/*": LicenseWriteResult(
                WriteStatus.LICENSE_NOT_FOUND, reason="nope", atom=atom, token="X"
            ),
            raising=False,
        )
        package_licenses.handle_accept_license("X")
        entries = read_journal_entries()
        assert [e for e in entries.values() if e["tool"] == "accept_license"] == []


# --- The read tools: shaping ----------------------------------------------------------


class TestReadToolShaping:
    def test_list_licenses_shapes_the_inventory(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            portage_licenses,
            "list_licenses",
            lambda: LicenseInventory(
                licenses=(
                    LicenseStatus("GPL-2", AcceptanceStatus.ACCEPTED),
                    LicenseStatus("MIT", AcceptanceStatus.DECLINED),
                )
            ),
        )
        payload = package_licenses.handle_list_licenses()
        assert payload["licenses"] == [
            {"name": "GPL-2", "status": "accepted"},
            {"name": "MIT", "status": "declined"},
        ]

    def test_list_license_groups_shapes_the_groups(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            portage_licenses,
            "list_license_groups",
            lambda: GroupInventory(
                groups=(GroupInfo("FREE", ("@FREE-SOFTWARE", "MIT")), GroupInfo("EULA", ("X",)))
            ),
        )
        payload = package_licenses.handle_list_license_groups()
        assert payload["groups"] == [
            {"name": "FREE", "members": ["@FREE-SOFTWARE", "MIT"]},
            {"name": "EULA", "members": ["X"]},
        ]

    def test_list_configured_shapes_the_entries(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            portage_licenses,
            "list_configured",
            lambda atom=None: ConfiguredListResult(
                ListStatus.OK,
                entries=(ConfiguredLicense("*/*", ("GPL-2", "-EULA")),),
            ),
        )
        payload = package_licenses.handle_list_configured_licenses()
        assert payload["status"] == "ok"
        assert payload["entries"] == [{"atom": "*/*", "tokens": ["GPL-2", "-EULA"]}]

    def test_list_configured_passes_the_filter(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen: dict[str, Any] = {}

        def fake_list(atom: str | None = None) -> ConfiguredListResult:
            seen["atom"] = atom
            return ConfiguredListResult(ListStatus.OK)

        monkeypatch.setattr(portage_licenses, "list_configured", fake_list)
        package_licenses.handle_list_configured_licenses("dev-libs/*")
        assert seen["atom"] == "dev-libs/*"

    def test_show_license_shapes_the_text(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            portage_licenses,
            "resolve_license_text",
            lambda name: ShowLicenseResult(
                ShowStatus.OK, name=name, text="the GPL text", repository="gentoo"
            ),
        )
        payload = package_licenses.handle_show_license("GPL-2")
        assert payload["status"] == "ok"
        assert payload["license"] == "GPL-2"
        assert payload["text"] == "the GPL text"
        assert payload["repository"] == "gentoo"

    def test_show_license_shapes_not_found(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            portage_licenses,
            "resolve_license_text",
            lambda name: ShowLicenseResult(
                ShowStatus.LICENSE_NOT_FOUND, reason="not carried", name=name
            ),
        )
        payload = package_licenses.handle_show_license("NOPE")
        assert payload["status"] == "license_not_found"
        assert payload["text"] is None
        assert payload["repository"] is None

    def test_show_license_group_shapes_members_and_expansion(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            portage_licenses,
            "show_license_group",
            lambda name: ShowGroupResult(
                ShowStatus.OK, name=name, members=("@FREE-SOFTWARE",), licenses=("GPL-2", "MIT")
            ),
        )
        payload = package_licenses.handle_show_license_group("FREE")
        assert payload["status"] == "ok"
        assert payload["group"] == "FREE"
        assert payload["members"] == ["@FREE-SOFTWARE"]
        assert payload["licenses"] == ["GPL-2", "MIT"]

    def test_show_license_group_shapes_not_found(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            portage_licenses,
            "show_license_group",
            lambda name: ShowGroupResult(ShowStatus.GROUP_NOT_FOUND, reason="nope", name=name),
        )
        payload = package_licenses.handle_show_license_group("NOPE")
        assert payload["status"] == "group_not_found"
        assert payload["members"] == []
        assert payload["licenses"] == []


# --- The tool registry ----------------------------------------------------------------


class TestRegistry:
    def test_all_nine_tools_are_registered(self) -> None:
        assert package_licenses.TOOL_NAMES == (
            "accept_license",
            "decline_license",
            "accept_license_group",
            "decline_license_group",
            "list_licenses",
            "list_license_groups",
            "list_configured_licenses",
            "show_license",
            "show_license_group",
        )

    def test_every_handler_has_a_docstring(self) -> None:
        # The docstring is the client-facing description (the single source
        # for prompt review) — every tool must carry one.
        for name, handler in package_licenses._TOOL_HANDLERS:
            assert handler.__doc__, f"{name} has no docstring"
