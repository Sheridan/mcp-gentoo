"""Unit tests for the masking handler module (:mod:`mcp_gentoo.package_masks`).

The handler is thin — shaping — so these tests drive the real write path
end to end: the loader-grammar validator is monkeypatched (the family's
only Portage touchpoint) and the config root points at a tmp directory, so
the real engine, migration, and file writes execute with no Portage import —
the boundary audit in ``test_portage_boundary.py`` enforces the same rule
for the whole unit suite. Real-Portage behaviour — the loader's view of
what was written, ``_getMaskAtom``'s override semantics — lives in
``tests/integration``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from conftest import read_journal_entries

from mcp_gentoo import package_masks

# Every test in this module calls the gated mutation handlers: the shared
# journal_session fixture opens the session the gate admits, and the
# mutations land in the temporary journal (add-session-history).
pytestmark = pytest.mark.usefixtures("journal_session")


def _accept_all(atom: str) -> bool:
    """A permissive stand-in for the loader-grammar validator."""
    return "/" in atom


@pytest.fixture()
def portage_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Point the masking tools at a tmp config root with a faked validator."""
    monkeypatch.setenv("MCP_GENTOO_PORTAGE_CONFIG_ROOT", str(tmp_path))
    monkeypatch.setattr(
        package_masks.portage_masks,
        "build_mask_atom_validator",
        lambda: _accept_all,
    )
    return tmp_path / "etc" / "portage"


def _seed(portage: Path, family: str, name: str, text: str) -> None:
    """Seed one file of one family's directory-form configuration."""
    path = portage / family / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class TestMaskPackageHandler:
    def test_a_new_record_is_created(self, portage_dir: Path) -> None:
        payload = package_masks.handle_mask_package(["dev-libs/openssl"], "broken build")
        assert payload["status"] == "ok"
        assert payload["reason"] is None
        assert payload["rejected"] == []
        (applied,) = payload["applied"]
        assert applied == {
            "atom": "dev-libs/openssl",
            "added": True,
            "already_masked": False,
            "existing_reason": "",
            "removed_unmask": [],
            "consolidated_from": [],
        }
        assert (portage_dir / "package.mask" / "dev-libs").read_text() == (
            "dev-libs/openssl # broken build\n"
        )

    def test_the_cleanup_names_the_removed_unmask_record(self, portage_dir: Path) -> None:
        _seed(portage_dir, "package.unmask", "dev-libs", "dev-libs/openssl\n")
        payload = package_masks.handle_mask_package(["dev-libs/openssl"], "broken build")
        (applied,) = payload["applied"]
        assert applied["removed_unmask"] == [
            {
                "file": str(portage_dir / "package.unmask" / "dev-libs"),
                "line_number": 1,
                "atom": "dev-libs/openssl",
                "reason": "",
            }
        ]
        assert (portage_dir / "package.unmask" / "dev-libs").read_text() == ""
        assert (portage_dir / "package.mask" / "dev-libs").read_text() == (
            "dev-libs/openssl # broken build\n"
        )

    def test_an_existing_mask_is_reported_not_duplicated(self, portage_dir: Path) -> None:
        _seed(portage_dir, "package.mask", "dev-libs", "dev-libs/openssl # old reason\n")
        payload = package_masks.handle_mask_package(["dev-libs/openssl"], "new reason")
        (applied,) = payload["applied"]
        assert applied["added"] is False
        assert applied["already_masked"] is True
        assert applied["existing_reason"] == "old reason"
        assert (portage_dir / "package.mask" / "dev-libs").read_text() == (
            "dev-libs/openssl # old reason\n"
        )

    def test_a_wildcard_gate_shapes_the_rejection(self, portage_dir: Path) -> None:
        _seed(portage_dir, "package.mask", "dev-libs", "dev-libs/* # whole category\n")
        payload = package_masks.handle_mask_package(["dev-libs/openssl"], "broken build")
        assert payload["applied"] == []
        (rejected,) = payload["rejected"]
        assert rejected["reason"] == "covered_by_wildcard"
        assert rejected["covering"] == [
            {
                "file": str(portage_dir / "package.mask" / "dev-libs"),
                "line_number": 1,
                "atom": "dev-libs/*",
                "tokens": [],
            }
        ]
        assert "Ask the operator" in rejected["detail"]

    def test_a_negative_atom_is_refused_per_package(self, portage_dir: Path) -> None:
        payload = package_masks.handle_mask_package(
            ["-dev-libs/openssl", "sys-libs/zlib"], "broken build"
        )
        (rejected,) = payload["rejected"]
        assert rejected["reason"] == "negative_atom_unsupported"
        assert "mask_package" in rejected["detail"]
        assert "unmask_package" in rejected["detail"]
        (applied,) = payload["applied"]
        assert applied["atom"] == "sys-libs/zlib"

    def test_an_invalid_atom_applies_partially(self, portage_dir: Path) -> None:
        payload = package_masks.handle_mask_package(["dev-libs", "sys-libs/zlib"], "r")
        (rejected,) = payload["rejected"]
        assert rejected["reason"] == "invalid_atom"
        assert "category/package" in rejected["detail"]
        (applied,) = payload["applied"]
        assert applied["atom"] == "sys-libs/zlib"

    def test_an_empty_reason_is_a_call_level_refusal(self, portage_dir: Path) -> None:
        payload = package_masks.handle_mask_package(["dev-libs/openssl"], "   ")
        assert payload["status"] == "empty_parameter"
        assert "reason" in (payload["reason"] or "")
        assert payload["applied"] == []
        assert payload["rejected"] == []
        assert not (portage_dir / "package.mask").exists()

    def test_an_empty_packages_list_is_a_call_level_refusal(self, portage_dir: Path) -> None:
        payload = package_masks.handle_mask_package([], "r")
        assert payload["status"] == "empty_parameter"
        assert "packages" in (payload["reason"] or "")


class TestUnmaskPackageHandler:
    def test_the_entry_is_recorded_and_the_mask_removed(self, portage_dir: Path) -> None:
        _seed(portage_dir, "package.mask", "dev-libs", "dev-libs/openssl # broken thing\n")
        payload = package_masks.handle_unmask_package(["dev-libs/openssl"])
        assert payload["status"] == "ok"
        assert payload["rejected"] == []
        (applied,) = payload["applied"]
        assert applied == {
            "atom": "dev-libs/openssl",
            "added": True,
            "already_present": False,
            "removed_mask": [
                {
                    "file": str(portage_dir / "package.mask" / "dev-libs"),
                    "line_number": 1,
                    "atom": "dev-libs/openssl",
                    "reason": "broken thing",
                }
            ],
            "overridden_wildcards": [],
            "consolidated_from": [],
        }
        assert (portage_dir / "package.mask" / "dev-libs").read_text() == ""
        assert (portage_dir / "package.unmask" / "dev-libs").read_text() == ("dev-libs/openssl\n")

    def test_a_wildcard_mask_is_named_as_overridden(self, portage_dir: Path) -> None:
        _seed(portage_dir, "package.mask", "dev-libs", "dev-libs/* # catmasked\n")
        payload = package_masks.handle_unmask_package(["dev-libs/openssl"])
        (applied,) = payload["applied"]
        assert applied["overridden_wildcards"] == [
            {
                "file": str(portage_dir / "package.mask" / "dev-libs"),
                "line_number": 1,
                "atom": "dev-libs/*",
                "tokens": [],
            }
        ]
        assert (portage_dir / "package.mask" / "dev-libs").read_text() == "dev-libs/* # catmasked\n"

    def test_an_existing_entry_is_reported_and_cleanup_runs(self, portage_dir: Path) -> None:
        _seed(portage_dir, "package.unmask", "dev-libs", "dev-libs/openssl\n")
        _seed(portage_dir, "package.mask", "dev-libs", "dev-libs/openssl # old\n")
        payload = package_masks.handle_unmask_package(["dev-libs/openssl"])
        (applied,) = payload["applied"]
        assert applied["added"] is False
        assert applied["already_present"] is True
        assert len(applied["removed_mask"]) == 1
        assert (portage_dir / "package.mask" / "dev-libs").read_text() == ""

    def test_a_wildcard_unmask_gates_the_call(self, portage_dir: Path) -> None:
        _seed(portage_dir, "package.unmask", "dev-libs", "dev-libs/*\n")
        payload = package_masks.handle_unmask_package(["dev-libs/openssl"])
        assert payload["applied"] == []
        (rejected,) = payload["rejected"]
        assert rejected["reason"] == "covered_by_wildcard"
        assert "already unmasked" in rejected["detail"]

    def test_an_empty_packages_list_is_a_call_level_refusal(self, portage_dir: Path) -> None:
        payload = package_masks.handle_unmask_package([])
        assert payload["status"] == "empty_parameter"
        assert "packages" in (payload["reason"] or "")


class TestListConfiguredMasksHandler:
    def test_entries_carry_the_atom_and_reason_only(self, portage_dir: Path) -> None:
        _seed(portage_dir, "package.mask", "dev-libs", "dev-libs/openssl # broken thing\n")
        _seed(portage_dir, "package.unmask", "gui-wm", "gui-wm/hyprland\n")
        payload = package_masks.handle_list_configured_masks()
        assert payload["status"] == "ok"
        assert payload["reason"] is None
        assert payload["masks"] == [{"atom": "dev-libs/openssl", "reason": "broken thing"}]
        assert payload["unmasks"] == [{"atom": "gui-wm/hyprland"}]

    def test_a_mask_without_a_reason_lists_empty(self, portage_dir: Path) -> None:
        _seed(portage_dir, "package.mask", "dev-libs", "dev-libs/openssl\n")
        payload = package_masks.handle_list_configured_masks()
        assert payload["masks"] == [{"atom": "dev-libs/openssl", "reason": ""}]

    def test_a_category_filter_narrows_both_families(self, portage_dir: Path) -> None:
        _seed(portage_dir, "package.mask", "dev-libs", "dev-libs/openssl # a\n")
        _seed(portage_dir, "package.mask", "gui-wm", "gui-wm/hyprland # b\n")
        _seed(portage_dir, "package.unmask", "gui-wm", "gui-wm/hyprland\n")
        payload = package_masks.handle_list_configured_masks("gui-wm/*")
        assert payload["masks"] == [{"atom": "gui-wm/hyprland", "reason": "b"}]
        assert payload["unmasks"] == [{"atom": "gui-wm/hyprland"}]

    def test_an_invalid_filter_is_refused(self, portage_dir: Path) -> None:
        payload = package_masks.handle_list_configured_masks("not-an-atom")
        assert payload["status"] == "invalid_atom"
        assert "category/package" in (payload["reason"] or "")
        assert payload["masks"] == []
        assert payload["unmasks"] == []

    def test_an_absent_configuration_is_an_empty_success(self, portage_dir: Path) -> None:
        payload = package_masks.handle_list_configured_masks()
        assert payload["status"] == "ok"
        assert payload["masks"] == []
        assert payload["unmasks"] == []
        assert not (portage_dir / "package.mask").exists()

    def test_the_single_file_form_is_listed_and_left_untouched(self, portage_dir: Path) -> None:
        mask_file = portage_dir / "package.mask"
        mask_file.parent.mkdir(parents=True, exist_ok=True)
        mask_file.write_text("dev-libs/openssl # reason\n", encoding="utf-8")
        payload = package_masks.handle_list_configured_masks()
        assert payload["masks"] == [{"atom": "dev-libs/openssl", "reason": "reason"}]
        assert mask_file.is_file()  # not migrated by a read

    def test_a_trailing_text_line_is_not_listed(self, portage_dir: Path) -> None:
        """The loader ignores free text after the atom, so the listing does
        not either — the line is not a record (design decision 4)."""
        _seed(portage_dir, "package.mask", "dev-libs", "dev-libs/openssl broken by hand\n")
        payload = package_masks.handle_list_configured_masks()
        assert payload["status"] == "ok"
        assert payload["masks"] == []


class TestRegistration:
    def test_the_three_tool_names_follow_the_handle_convention(self) -> None:
        assert package_masks.TOOL_NAMES == (
            "mask_package",
            "unmask_package",
            "list_configured_masks",
        )
        assert all(
            name == handler.__name__.removeprefix("handle_")
            for name, handler in package_masks._TOOL_HANDLERS
        )

    def test_register_adds_every_tool_with_a_docstring(self) -> None:
        registered: list[tuple[Any, str]] = []

        class FakeServer:
            def add_tool(self, handler: Any, name: str) -> None:
                registered.append((handler, name))

        package_masks.register(FakeServer())  # type: ignore[arg-type]
        assert [name for _, name in registered] == list(package_masks.TOOL_NAMES)
        for handler, _ in registered:
            assert handler.__doc__, "every handler must document itself for MCP clients"


def test_mask_package_records_the_mutation_in_the_journal(portage_dir: Path) -> None:
    """The successful write lands in the session journal (add-session-history)."""
    payload = package_masks.handle_mask_package(["dev-libs/openssl"], "broken build")
    assert payload["status"] == "ok"
    (entry,) = read_journal_entries().values()
    assert entry["tool"] == "mask_package"
    assert entry["parameters"] == {"packages": ["dev-libs/openssl"], "reason": "broken build"}
    assert entry["finished"] is True
