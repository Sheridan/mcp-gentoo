"""Unit tests for the masking adapter (:mod:`mcp_gentoo.portage_masks`).

The engine is pure filesystem logic over the scanned records — the atom
validator is injected and the paths are explicit, so every test here runs
against ``tmp_path`` fixtures with no Portage import; the boundary audit in
``test_portage_boundary.py`` enforces the same rule for the whole unit
suite. The entry-point tests redirect the config root with
``MCP_GENTOO_PORTAGE_CONFIG_ROOT`` and swap the validator for a fake.
Real-Portage behaviour — the loader's own view of a written configuration,
the ``_getMaskAtom`` override semantics — lives in ``tests/integration``.
"""

from __future__ import annotations

import sys
import types
from collections.abc import Callable
from pathlib import Path

import pytest

from mcp_gentoo import portage_masks
from mcp_gentoo.portage_masks import (
    ListStatus,
    Rejection,
    WriteStatus,
    apply_mask_write,
    call_level_refusal,
    default_mask_path,
    default_unmask_path,
    judge_mask_atom,
    list_configured_masks,
    mask_package,
    unmask_package,
)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _accept_all(atom: str) -> bool:
    """A permissive stand-in for the loader-grammar validator (no Portage in unit tests)."""
    return "/" in atom


def _rejecting(*bad: str) -> Callable[[str], bool]:
    def validate(atom: str) -> bool:
        return atom not in bad and "/" in atom

    return validate


def _setup(
    tmp_path: Path,
    mask_files: dict[str, str] | None = None,
    unmask_files: dict[str, str] | None = None,
) -> tuple[str, str]:
    """Directory-form configurations for both families; returns ``(mask, unmask)`` paths."""
    mask = tmp_path / "package.mask"
    mask.mkdir()
    for name, content in (mask_files or {}).items():
        (mask / name).write_text(content, encoding="utf-8")
    unmask = tmp_path / "package.unmask"
    unmask.mkdir()
    for name, content in (unmask_files or {}).items():
        (unmask / name).write_text(content, encoding="utf-8")
    return str(mask), str(unmask)


def _apply(
    tmp_path: Path,
    packages: list[str],
    *,
    reason: str = "testing reason",
    adding: bool = True,
    mask_files: dict[str, str] | None = None,
    unmask_files: dict[str, str] | None = None,
    validate: Callable[[str], bool] = _accept_all,
):
    """One engine invocation over a fresh directory-form setup."""
    mask_path, unmask_path = _setup(tmp_path, mask_files, unmask_files)
    return apply_mask_write(
        packages,
        reason=reason,
        adding=adding,
        validate=validate,
        mask_path=mask_path,
        unmask_path=unmask_path,
    )


def _provenance(records) -> list[tuple[str, int, str, tuple[str, ...]]]:
    """(file, line, atom, tokens) tuples for comparing consolidated sources."""
    return [(r.file, r.line_number, r.atom, r.tokens) for r in records]


def _removed(records) -> list[tuple[str, int, str, str]]:
    """(file, line, atom, reason) tuples for comparing cleaned-up records."""
    return [(r.file, r.line_number, r.atom, r.reason) for r in records]


@pytest.fixture
def config_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An isolated config root with a fake validator — the entry points' test bed."""
    root = tmp_path / "config"
    (root / "etc" / "portage").mkdir(parents=True)
    monkeypatch.setenv("MCP_GENTOO_PORTAGE_CONFIG_ROOT", str(root))
    # The factory returns the validator — patch the factory, not the validator.
    monkeypatch.setattr(portage_masks, "build_mask_atom_validator", lambda: _accept_all)
    return root


class TestJudgeMaskAtom:
    def test_wildcard_is_policy_refused_before_grammar(self) -> None:
        # A grammar that accepts everything must still not let cat/* through.
        assert judge_mask_atom("dev-libs/openssl", _accept_all) is None
        assert judge_mask_atom("dev-libs/*", _accept_all) is Rejection.CATEGORY_WILDCARD_UNSUPPORTED
        assert judge_mask_atom("*/*", _accept_all) is Rejection.CATEGORY_WILDCARD_UNSUPPORTED

    def test_suffixed_wildcards_are_caught_too(self) -> None:
        assert (
            judge_mask_atom("dev-libs/*:3", _accept_all) is Rejection.CATEGORY_WILDCARD_UNSUPPORTED
        )
        assert (
            judge_mask_atom("*/*::gentoo", _accept_all) is Rejection.CATEGORY_WILDCARD_UNSUPPORTED
        )

    def test_negative_atom_is_refused_whatever_the_grammar(self) -> None:
        # The negative check precedes the grammar: the dedicated status is
        # deterministic even if the loader's Atom would accept the form.
        assert (
            judge_mask_atom("-dev-libs/openssl", _accept_all) is Rejection.NEGATIVE_ATOM_UNSUPPORTED
        )
        assert (
            judge_mask_atom("-dev-libs/*", _accept_all) is Rejection.CATEGORY_WILDCARD_UNSUPPORTED
        )

    def test_grammar_refusal_is_invalid_atom(self) -> None:
        validate = _rejecting("dev-libs/openssl")
        assert judge_mask_atom("dev-libs/openssl", validate) is Rejection.INVALID_ATOM
        assert judge_mask_atom("dev-libs/other", _accept_all) is None


class TestCallLevelChecks:
    def test_empty_packages_are_refused(self) -> None:
        refusal = call_level_refusal([], reason="r", adding=True)
        assert refusal is not None
        assert refusal.status is WriteStatus.EMPTY_PARAMETER
        assert "packages" in (refusal.reason or "")

    def test_empty_reason_is_refused_for_mask_only(self) -> None:
        for reason in ("", "   "):
            refusal = call_level_refusal(["dev-libs/openssl"], reason=reason, adding=True)
            assert refusal is not None
            assert refusal.status is WriteStatus.EMPTY_PARAMETER
            assert "reason" in (refusal.reason or "")
        # The unmask entry is a bare atom — no reason is ever refused there.
        assert call_level_refusal(["dev-libs/openssl"], reason="", adding=False) is None


class TestMaskWrite:
    def test_mask_writes_the_canonical_record(self, tmp_path: Path) -> None:
        result = _apply(tmp_path, ["dev-libs/openssl"])
        assert result.status is WriteStatus.OK
        (applied,) = result.applied
        assert applied.added is True
        assert applied.already_present is False
        assert (tmp_path / "package.mask" / "dev-libs").read_text() == (
            "dev-libs/openssl # testing reason\n"
        )

    def test_mask_removes_the_unmask_record(self, tmp_path: Path) -> None:
        result = _apply(
            tmp_path,
            ["dev-libs/openssl"],
            unmask_files={"dev-libs": "dev-libs/openssl\n"},
        )
        (applied,) = result.applied
        assert applied.added is True
        assert _removed(applied.removed) == [
            (str(tmp_path / "package.unmask" / "dev-libs"), 1, "dev-libs/openssl", "")
        ]
        assert (tmp_path / "package.unmask" / "dev-libs").read_text() == ""
        assert (tmp_path / "package.mask" / "dev-libs").read_text() == (
            "dev-libs/openssl # testing reason\n"
        )

    def test_already_masked_preserves_the_existing_reason(self, tmp_path: Path) -> None:
        result = _apply(
            tmp_path,
            ["dev-libs/openssl"],
            mask_files={"dev-libs": "dev-libs/openssl # old reason\n"},
        )
        (applied,) = result.applied
        assert applied.added is False
        assert applied.already_present is True
        assert applied.existing_reason == "old reason"
        assert (tmp_path / "package.mask" / "dev-libs").read_text() == (
            "dev-libs/openssl # old reason\n"
        )

    def test_already_masked_gets_the_cleanup_too(self, tmp_path: Path) -> None:
        result = _apply(
            tmp_path,
            ["dev-libs/openssl"],
            mask_files={"dev-libs": "dev-libs/openssl # old reason\n"},
            unmask_files={"dev-libs": "dev-libs/openssl\n"},
        )
        (applied,) = result.applied
        assert applied.already_present is True
        assert len(applied.removed) == 1
        assert (tmp_path / "package.unmask" / "dev-libs").read_text() == ""
        assert (tmp_path / "package.mask" / "dev-libs").read_text() == (
            "dev-libs/openssl # old reason\n"
        )

    def test_the_reason_is_shared_by_the_batch(self, tmp_path: Path) -> None:
        result = _apply(tmp_path, ["dev-libs/openssl", "sys-libs/zlib"], reason="broken build")
        assert [(a.atom, a.added) for a in result.applied] == [
            ("dev-libs/openssl", True),
            ("sys-libs/zlib", True),
        ]
        assert (tmp_path / "package.mask" / "dev-libs").read_text() == (
            "dev-libs/openssl # broken build\n"
        )
        assert (tmp_path / "package.mask" / "sys-libs").read_text() == (
            "sys-libs/zlib # broken build\n"
        )

    def test_the_reason_is_written_as_one_line(self, tmp_path: Path) -> None:
        result = _apply(tmp_path, ["dev-libs/openssl"], reason="broken\n   build   with\ttabs")
        assert result.status is WriteStatus.OK
        assert (tmp_path / "package.mask" / "dev-libs").read_text() == (
            "dev-libs/openssl # broken build with tabs\n"
        )

    def test_scattered_records_consolidate_the_first_survives(self, tmp_path: Path) -> None:
        result = _apply(
            tmp_path,
            ["dev-libs/openssl"],
            mask_files={
                "dev-libs": "dev-libs/openssl # first reason\n",
                "misc": "dev-libs/openssl # second reason\n",
            },
        )
        (applied,) = result.applied
        assert applied.already_present is True
        assert applied.existing_reason == "first reason"
        assert _provenance(applied.consolidated_from) == [
            (str(tmp_path / "package.mask" / "misc"), 1, "dev-libs/openssl", ())
        ]
        assert (tmp_path / "package.mask" / "misc").read_text() == ""
        assert (tmp_path / "package.mask" / "dev-libs").read_text() == (
            "dev-libs/openssl # first reason\n"
        )

    def test_a_scattered_survivor_moves_verbatim_with_its_comment(self, tmp_path: Path) -> None:
        result = _apply(
            tmp_path,
            ["dev-libs/openssl"],
            mask_files={"aaa": "dev-libs/openssl # moved reason\n"},
        )
        (applied,) = result.applied
        assert applied.already_present is True
        assert applied.existing_reason == "moved reason"
        assert len(applied.consolidated_from) == 1
        assert (tmp_path / "package.mask" / "dev-libs").read_text() == (
            "dev-libs/openssl # moved reason\n"
        )
        assert (tmp_path / "package.mask" / "aaa").read_text() == ""

    def test_an_idempotent_call_touches_no_file(self, tmp_path: Path) -> None:
        before = "dev-libs/openssl # old reason\n"
        result = _apply(tmp_path, ["dev-libs/openssl"], mask_files={"dev-libs": before})
        (applied,) = result.applied
        assert applied.already_present is True
        assert applied.removed == ()
        assert applied.consolidated_from == ()
        assert (tmp_path / "package.mask" / "dev-libs").read_text() == before

    def test_untouched_lines_survive_byte_for_byte(self, tmp_path: Path) -> None:
        original = "# header\ndev-libs/other keep\n\n"
        _apply(tmp_path, ["dev-libs/new"], mask_files={"dev-libs": original})
        assert (tmp_path / "package.mask" / "dev-libs").read_text() == (
            "# header\ndev-libs/other keep\n\ndev-libs/new # testing reason\n"
        )

    def test_a_trailing_text_line_is_invisible(self, tmp_path: Path) -> None:
        # Free text after the atom makes the line an invalid atom the loader
        # ignores — the tools neither count it as a record nor touch it
        # (design decision 4). The valid record lands beside it.
        result = _apply(
            tmp_path, ["dev-libs/openssl"], mask_files={"dev-libs": "dev-libs/openssl hand\n"}
        )
        (applied,) = result.applied
        assert applied.added is True
        assert (tmp_path / "package.mask" / "dev-libs").read_text() == (
            "dev-libs/openssl hand\ndev-libs/openssl # testing reason\n"
        )


class TestUnmaskWrite:
    def test_unmask_writes_the_bare_entry(self, tmp_path: Path) -> None:
        result = _apply(tmp_path, ["gui-wm/hyprland"], adding=False)
        (applied,) = result.applied
        assert applied.added is True
        assert (tmp_path / "package.unmask" / "gui-wm").read_text() == "gui-wm/hyprland\n"

    def test_unmask_removes_the_mask_records_with_provenance(self, tmp_path: Path) -> None:
        result = _apply(
            tmp_path,
            ["dev-libs/openssl"],
            adding=False,
            mask_files={"dev-libs": "dev-libs/openssl # broken thing\n"},
        )
        (applied,) = result.applied
        assert applied.added is True
        assert _removed(applied.removed) == [
            (str(tmp_path / "package.mask" / "dev-libs"), 1, "dev-libs/openssl", "broken thing")
        ]
        assert (tmp_path / "package.mask" / "dev-libs").read_text() == ""
        assert (tmp_path / "package.unmask" / "dev-libs").read_text() == "dev-libs/openssl\n"

    def test_already_present_gets_the_cleanup_too(self, tmp_path: Path) -> None:
        result = _apply(
            tmp_path,
            ["dev-libs/openssl"],
            adding=False,
            mask_files={"dev-libs": "dev-libs/openssl # old\n"},
            unmask_files={"dev-libs": "dev-libs/openssl\n"},
        )
        (applied,) = result.applied
        assert applied.already_present is True
        assert applied.added is False
        assert len(applied.removed) == 1
        assert (tmp_path / "package.mask" / "dev-libs").read_text() == ""
        assert (tmp_path / "package.unmask" / "dev-libs").read_text() == "dev-libs/openssl\n"

    def test_scattered_entries_consolidate_the_first_survives(self, tmp_path: Path) -> None:
        result = _apply(
            tmp_path,
            ["dev-libs/openssl"],
            adding=False,
            unmask_files={
                "dev-libs": "dev-libs/openssl\n",
                "misc": "dev-libs/openssl\n",
            },
        )
        (applied,) = result.applied
        assert applied.already_present is True
        assert _provenance(applied.consolidated_from) == [
            (str(tmp_path / "package.unmask" / "misc"), 1, "dev-libs/openssl", ())
        ]
        assert (tmp_path / "package.unmask" / "misc").read_text() == ""

    def test_an_idempotent_call_touches_no_file(self, tmp_path: Path) -> None:
        result = _apply(
            tmp_path,
            ["gui-wm/hyprland"],
            adding=False,
            unmask_files={"gui-wm": "gui-wm/hyprland\n"},
        )
        (applied,) = result.applied
        assert applied.already_present is True
        assert applied.removed == ()
        assert (tmp_path / "package.unmask" / "gui-wm").read_text() == "gui-wm/hyprland\n"


class TestWildcardGates:
    def test_a_wildcard_mask_gates_mask_package_as_redundant(self, tmp_path: Path) -> None:
        before = "dev-libs/* # whole category\n"
        result = _apply(tmp_path, ["dev-libs/openssl"], mask_files={"dev-libs": before})
        (rejected,) = result.rejected
        assert result.applied == ()
        assert rejected.reason is Rejection.COVERED_BY_WILDCARD
        assert "already masked" in rejected.detail
        assert "Ask the operator" in rejected.detail
        assert rejected.covering[0].atom == "dev-libs/*"
        assert (tmp_path / "package.mask" / "dev-libs").read_text() == before

    def test_a_wildcard_unmask_gates_mask_package_as_cancelling(self, tmp_path: Path) -> None:
        result = _apply(tmp_path, ["dev-libs/openssl"], unmask_files={"dev-libs": "dev-libs/*\n"})
        (rejected,) = result.rejected
        assert rejected.reason is Rejection.COVERED_BY_WILDCARD
        assert "would cancel an exact mask" in rejected.detail
        assert "never removed" in rejected.detail

    def test_a_wildcard_unmask_gates_unmask_package_as_redundant(self, tmp_path: Path) -> None:
        result = _apply(
            tmp_path, ["dev-libs/openssl"], adding=False, unmask_files={"dev-libs": "dev-libs/*\n"}
        )
        (rejected,) = result.rejected
        assert rejected.reason is Rejection.COVERED_BY_WILDCARD
        assert "already unmasked" in rejected.detail

    def test_a_wildcard_mask_does_not_gate_unmask_package(self, tmp_path: Path) -> None:
        result = _apply(
            tmp_path,
            ["dev-libs/openssl"],
            adding=False,
            mask_files={"dev-libs": "dev-libs/* # catmasked\n"},
        )
        (applied,) = result.applied
        assert result.rejected == ()
        assert applied.added is True
        assert [r.atom for r in applied.overridden_wildcards] == ["dev-libs/*"]
        assert (tmp_path / "package.unmask" / "dev-libs").read_text() == "dev-libs/openssl\n"
        # The wildcard itself is untouched — it keeps masking the rest.
        assert (tmp_path / "package.mask" / "dev-libs").read_text() == "dev-libs/* # catmasked\n"

    def test_the_cleanup_never_removes_a_wildcard(self, tmp_path: Path) -> None:
        before = "dev-libs/*\nsys-libs/zlib\n"
        result = _apply(
            tmp_path,
            ["sys-libs/zlib"],
            unmask_files={"extra": before},
        )
        (applied,) = result.applied
        assert applied.added is True
        assert len(applied.removed) == 1
        assert (tmp_path / "package.unmask" / "extra").read_text() == "dev-libs/*\n"
        assert (tmp_path / "package.mask" / "sys-libs").read_text() == (
            "sys-libs/zlib # testing reason\n"
        )

    def test_a_gate_does_not_block_the_rest_of_the_batch(self, tmp_path: Path) -> None:
        result = _apply(
            tmp_path,
            ["dev-libs/*", "dev-libs/openssl"],
            mask_files={"dev-libs": "dev-libs/* # whole category\n"},
        )
        assert [(r.atom, r.reason) for r in result.rejected] == [
            ("dev-libs/*", Rejection.CATEGORY_WILDCARD_UNSUPPORTED),
            ("dev-libs/openssl", Rejection.COVERED_BY_WILDCARD),
        ]


class TestInputRefusals:
    def test_a_negative_atom_names_the_supported_tools(self, tmp_path: Path) -> None:
        result = _apply(tmp_path, ["-dev-libs/openssl", "sys-libs/zlib"])
        (rejected,) = result.rejected
        assert rejected.reason is Rejection.NEGATIVE_ATOM_UNSUPPORTED
        assert "mask_package" in rejected.detail
        assert "unmask_package" in rejected.detail
        (applied,) = result.applied
        assert applied.atom == "sys-libs/zlib"

    def test_an_invalid_atom_applies_partially(self, tmp_path: Path) -> None:
        result = _apply(tmp_path, ["dev-libs", "sys-libs/zlib"], validate=_rejecting("dev-libs"))
        (rejected,) = result.rejected
        assert rejected.reason is Rejection.INVALID_ATOM
        assert "category/package" in rejected.detail
        (applied,) = result.applied
        assert applied.atom == "sys-libs/zlib"


class TestMigration:
    def test_a_single_file_mask_config_migrates_on_write(self, config_root: Path) -> None:
        mask_file = config_root / "etc" / "portage" / "package.mask"
        _write(mask_file, "# note\ndev-libs/openssl # old\nsys-libs/glibc # keep\n")
        result = mask_package(["dev-libs/glibc"], "broken build")
        assert result.status is WriteStatus.OK
        assert mask_file.is_dir()
        assert (mask_file / "dev-libs").read_text() == (
            "# note\ndev-libs/openssl # old\ndev-libs/glibc # broken build\n"
        )
        assert (mask_file / "sys-libs").read_text() == "sys-libs/glibc # keep\n"

    def test_the_families_migrate_independently(self, config_root: Path) -> None:
        mask_file = config_root / "etc" / "portage" / "package.mask"
        unmask_file = config_root / "etc" / "portage" / "package.unmask"
        _write(mask_file, "dev-libs/openssl # old\n")
        _write(unmask_file, "gui-wm/hyprland\n")
        result = unmask_package(["gui-wm/hyprland"])
        assert result.status is WriteStatus.OK
        assert unmask_file.is_dir()
        assert (unmask_file / "gui-wm").read_text() == "gui-wm/hyprland\n"
        assert mask_file.is_file()  # untouched — only the written family migrates
        assert mask_file.read_text() == "dev-libs/openssl # old\n"

    def test_a_wildcard_line_blocks_the_migration(self, config_root: Path) -> None:
        mask_file = config_root / "etc" / "portage" / "package.mask"
        original = "dev-libs/openssl ok\ndev-ruby/* whole category\n"
        _write(mask_file, original)
        result = mask_package(["dev-libs/openssl"], "r")
        assert result.status is WriteStatus.MIGRATION_BLOCKED_BY_WILDCARDS
        assert "line 2" in (result.reason or "")
        assert "dev-ruby/* whole category" in (result.reason or "")
        assert mask_file.is_file()  # untouched
        assert mask_file.read_text() == original

    def test_the_unmask_family_blocks_in_its_own_voice(self, config_root: Path) -> None:
        unmask_file = config_root / "etc" / "portage" / "package.unmask"
        _write(unmask_file, "gui-wm/*\n")
        result = unmask_package(["gui-wm/hyprland"])
        assert result.status is WriteStatus.MIGRATION_BLOCKED_BY_WILDCARDS
        assert "The unmask configuration" in (result.reason or "")
        assert unmask_file.is_file()

    def test_a_refused_call_migrates_nothing(self, config_root: Path) -> None:
        result = mask_package(["dev-libs/openssl"], "   ")
        assert result.status is WriteStatus.EMPTY_PARAMETER
        assert not (config_root / "etc" / "portage" / "package.mask").exists()


class TestEntryPoints:
    def test_mask_package_writes_under_the_config_root(self, config_root: Path) -> None:
        result = mask_package(["dev-libs/openssl"], "testing")
        assert result.status is WriteStatus.OK
        assert (config_root / "etc" / "portage" / "package.mask" / "dev-libs").read_text() == (
            "dev-libs/openssl # testing\n"
        )

    def test_unmask_package_writes_under_the_config_root(self, config_root: Path) -> None:
        result = unmask_package(["gui-wm/hyprland"])
        assert result.status is WriteStatus.OK
        assert (config_root / "etc" / "portage" / "package.unmask" / "gui-wm").read_text() == (
            "gui-wm/hyprland\n"
        )

    def test_the_entry_performs_the_cross_family_cleanup(self, config_root: Path) -> None:
        _write(
            config_root / "etc" / "portage" / "package.unmask" / "dev-libs", "dev-libs/openssl\n"
        )
        result = mask_package(["dev-libs/openssl"], "testing")
        (applied,) = result.applied
        assert len(applied.removed) == 1
        assert (config_root / "etc" / "portage" / "package.unmask" / "dev-libs").read_text() == ""

    def test_the_default_paths_follow_the_config_root(self, config_root: Path) -> None:
        assert default_mask_path() == str(config_root / "etc" / "portage" / "package.mask")
        assert default_unmask_path() == str(config_root / "etc" / "portage" / "package.unmask")


class TestListConfigured:
    def test_lists_both_families(self, config_root: Path) -> None:
        portage = config_root / "etc" / "portage"
        _write(portage / "package.mask" / "dev-libs", "dev-libs/openssl # reason words\n")
        _write(portage / "package.unmask" / "gui-wm", "gui-wm/hyprland\n")
        result = list_configured_masks()
        assert result.status is ListStatus.OK
        assert [(e.atom, e.reason) for e in result.masks] == [("dev-libs/openssl", "reason words")]
        assert [e.atom for e in result.unmasks] == ["gui-wm/hyprland"]

    def test_the_single_file_form_is_listed_untouched(self, config_root: Path) -> None:
        mask_file = config_root / "etc" / "portage" / "package.mask"
        _write(mask_file, "dev-libs/openssl # reason\n")
        result = list_configured_masks()
        assert result.status is ListStatus.OK
        assert [e.atom for e in result.masks] == ["dev-libs/openssl"]
        assert mask_file.is_file()

    def test_an_absent_configuration_is_an_empty_success(self, config_root: Path) -> None:
        result = list_configured_masks()
        assert result.status is ListStatus.OK
        assert result.masks == ()
        assert result.unmasks == ()

    def test_a_trailing_text_line_is_not_listed(self, config_root: Path) -> None:
        # The loader ignores free text after the atom, so the tools do not
        # either — the line is not a record (design decision 4).
        _write(
            config_root / "etc" / "portage" / "package.mask" / "dev-libs",
            "dev-libs/openssl broken by hand\n",
        )
        result = list_configured_masks()
        assert result.status is ListStatus.OK
        assert result.masks == ()
        assert result.unmasks == ()

    def test_a_category_filter_narrows_both_families(self, config_root: Path) -> None:
        portage = config_root / "etc" / "portage"
        _write(portage / "package.mask" / "dev-libs", "dev-libs/openssl # a\n")
        _write(portage / "package.mask" / "gui-wm", "gui-wm/hyprland # b\n")
        _write(portage / "package.unmask" / "gui-wm", "gui-wm/hyprland\n")
        result = list_configured_masks("gui-wm/*")
        assert [e.atom for e in result.masks] == ["gui-wm/hyprland"]
        assert [e.atom for e in result.unmasks] == ["gui-wm/hyprland"]

    def test_an_exact_atom_filter_narrows(self, config_root: Path) -> None:
        portage = config_root / "etc" / "portage"
        _write(portage / "package.mask" / "dev-libs", "dev-libs/openssl # a\ndev-libs/other # b\n")
        result = list_configured_masks("dev-libs/openssl")
        assert [e.atom for e in result.masks] == ["dev-libs/openssl"]

    def test_the_global_wildcard_lists_everything(self, config_root: Path) -> None:
        portage = config_root / "etc" / "portage"
        _write(portage / "package.mask" / "dev-libs", "dev-libs/openssl # a\n")
        _write(portage / "package.unmask" / "gui-wm", "gui-wm/hyprland\n")
        result = list_configured_masks("*/*")
        assert [e.atom for e in result.masks] == ["dev-libs/openssl"]
        assert [e.atom for e in result.unmasks] == ["gui-wm/hyprland"]

    def test_an_invalid_filter_is_rejected(self, config_root: Path) -> None:
        result = list_configured_masks("not-an-atom")
        assert result.status is ListStatus.INVALID_ATOM
        assert "category/package" in (result.reason or "")


# --- layer 2: API-drift visibility at the swallowing site -----------------------
# (add-portage-compat-gate, design decision 5)


def _install_fake_atom(monkeypatch: pytest.MonkeyPatch, atom: object) -> None:
    """Point ``portage.dep.Atom`` at *atom* through a minimal fake tree."""
    portage_pkg = types.ModuleType("portage")
    dep = types.ModuleType("portage.dep")
    dep.Atom = atom
    portage_pkg.dep = dep
    monkeypatch.setitem(sys.modules, "portage", portage_pkg)
    monkeypatch.setitem(sys.modules, "portage.dep", dep)


def test_build_mask_atom_validator_warns_on_drift(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _atom(that: str, **kwargs: object) -> None:
        raise TypeError("Atom signature changed")

    _install_fake_atom(monkeypatch, _atom)
    validate = portage_masks.build_mask_atom_validator()

    with caplog.at_level("WARNING", logger="mcp_gentoo.portage_masks"):
        assert validate("dev-libs/libbsd") is False

    assert "portage API drift suspected" in caplog.text
    assert "TypeError" in caplog.text
    assert "portage_masks.build_mask_atom_validator/Atom" in caplog.text


def test_build_mask_atom_validator_stays_quiet_on_refusals(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _atom(that: str, **kwargs: object) -> None:
        raise ValueError("invalid atom")

    _install_fake_atom(monkeypatch, _atom)
    validate = portage_masks.build_mask_atom_validator()

    with caplog.at_level("WARNING", logger="mcp_gentoo.portage_masks"):
        assert validate("dev-libs/*") is False

    assert caplog.text == ""
