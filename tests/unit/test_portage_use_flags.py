"""Unit tests for the USE-flag write capability: the adapter
(:mod:`mcp_gentoo.portage_use_flags`), the make.conf writer
(:mod:`mcp_gentoo.portage_make_conf`), and the handler
(:mod:`mcp_gentoo.package_use_flags`).

The scanner and the make.conf planner are pure filesystem logic mirroring
what Portage's own ``getconfig`` can parse (traps 29–30, 36, 39 in
``docs/portage-api-traps.md``), so every test here runs against ``tmp_path``
fixtures with no Portage import — the boundary audit in
``test_portage_boundary.py`` enforces the same rule for the whole unit
suite. Real-Portage behaviour — the loader's own view of a written
configuration, the settings snapshot behind the consolidation equivalence,
the MCP tool calls — lives in ``tests/integration``.
"""

from __future__ import annotations

import os
import sys
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import read_journal_entries

from mcp_gentoo import package_use_flags, portage_make_conf, portage_use_flags
from mcp_gentoo.config_files import ConfigKind, scan_config
from mcp_gentoo.portage_use_flags import (
    AppliedUseFlags,
    FlagOperation,
    GlobalWriteResult,
    Rejection,
    TokenOutcome,
    WriteResult,
    WriteStatus,
    apply_package_use_write,
    call_level_refusal,
    check_empty_parameters,
    classify_use_expand,
    dedupe_flags,
    default_package_use_path,
    ensure_package_use_directory,
    first_invalid_flag,
    is_valid_flag,
    judge_atom,
    judge_use_expand,
    write_flags,
)

# Every test in this module calls the gated mutation handlers: the shared
# journal_session fixture opens the session the gate admits, and the
# mutations land in the temporary journal (add-session-history).
pytestmark = pytest.mark.usefixtures("journal_session")

CONFIG_ROOT_ENV_VAR = "MCP_GENTOO_PORTAGE_CONFIG_ROOT"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class TestConfigRootResolution:
    def test_defaults_to_slash(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv(CONFIG_ROOT_ENV_VAR, raising=False)
        assert default_package_use_path() == "/etc/portage/package.use"

    def test_env_var_redirects(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv(CONFIG_ROOT_ENV_VAR, str(tmp_path))
        assert default_package_use_path() == str(tmp_path / "etc" / "portage" / "package.use")


class TestVocabulary:
    def test_write_statuses(self) -> None:
        assert [s.value for s in WriteStatus] == [
            "ok",
            "empty_parameter",
            "invalid_flag",
            "use_expand_unsupported",
            "make_conf_ambiguous",
            "migration_blocked_by_wildcards",
        ]

    def test_rejections(self) -> None:
        assert [r.value for r in Rejection] == [
            "invalid_atom",
            "category_wildcard_unsupported",
            "covered_by_wildcard",
            "not_found",
        ]

    def test_flag_operations(self) -> None:
        assert [o.value for o in FlagOperation] == ["on", "off", "rm"]

    def test_token_outcomes(self) -> None:
        assert [o.value for o in TokenOutcome] == [
            "added",
            "replaced",
            "already_present",
            "removed",
            "not_found",
        ]


class TestScanWiring:
    """The shared scanner, reached through the adapter's config-root resolution."""

    def test_absent_path_is_absent_not_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(CONFIG_ROOT_ENV_VAR, str(tmp_path))
        form = scan_config(default_package_use_path())
        assert form.kind is ConfigKind.ABSENT
        assert form.records == ()

    def test_directory_form_with_arbitrary_file_names(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(CONFIG_ROOT_ENV_VAR, str(tmp_path))
        config = tmp_path / "etc" / "portage" / "package.use"
        # The host's own naming carries arbitrary non-category file names
        # (_llvm_slots) — filenames are convention, the loader reads recursively.
        _write(config / "dev-lang", "dev-lang/rust rustfmt\ndev-lang/zig llvm_slot_20\n")
        _write(config / "_llvm_slots", "dev-lang/zig llvm_slot_19\n")
        form = scan_config(default_package_use_path())
        assert form.kind is ConfigKind.DIRECTORY
        assert [(Path(r.file).name, r.line_number, r.atom, r.tokens) for r in form.records] == [
            ("_llvm_slots", 1, "dev-lang/zig", ("llvm_slot_19",)),
            ("dev-lang", 1, "dev-lang/rust", ("rustfmt",)),
            ("dev-lang", 2, "dev-lang/zig", ("llvm_slot_20",)),
        ]

    def test_comments_and_blank_lines_are_not_records(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(CONFIG_ROOT_ENV_VAR, str(tmp_path))
        config = tmp_path / "etc" / "portage" / "package.use"
        _write(config / "dev-libs", "# keep me\n\ndev-libs/openssl ssl  # pinned\n")
        form = scan_config(default_package_use_path())
        (record,) = form.records
        assert record.line_number == 3
        assert record.atom == "dev-libs/openssl"
        assert record.tokens == ("ssl",)
        # ``raw`` is the line verbatim minus the newline (the scanner enumerates
        # ``splitlines()``); the renderer re-terminates lines it writes.
        assert record.raw == "dev-libs/openssl ssl  # pinned"

    def test_single_file_form(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(CONFIG_ROOT_ENV_VAR, str(tmp_path))
        _write(tmp_path / "etc" / "portage" / "package.use", "dev-libs/openssl ssl\n")
        form = scan_config(default_package_use_path())
        assert form.kind is ConfigKind.FILE
        assert [(r.line_number, r.atom) for r in form.records] == [(1, "dev-libs/openssl")]

    def test_provenance_paths_are_absolute(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(CONFIG_ROOT_ENV_VAR, str(tmp_path))
        config = tmp_path / "etc" / "portage" / "package.use"
        _write(config / "dev-lang", "dev-lang/rust rustfmt\n")
        form = scan_config(default_package_use_path())
        (record,) = form.records
        assert record.file == str(config / "dev-lang")


# --- The validation layer (task 2.2) ---------------------------------------------------


def _accept_all(atom: str) -> bool:
    """A permissive stand-in for the loader-grammar validator (no Portage in unit tests)."""
    return "/" in atom


def _rejecting(*bad: str) -> Callable[[str], bool]:
    def validate(atom: str) -> bool:
        return atom not in bad and "/" in atom

    return validate


# The host's USE_EXPAND names as the spike saw them (trap 38): a documented
# variable, a single-target variable, and the cpu-flags variable.
_USE_EXPAND = ("PYTHON_TARGETS", "LUA_SINGLE_TARGET", "CPU_FLAGS_X86")


class TestFlagGrammar:
    @pytest.mark.parametrize(
        "flag",
        [
            "ssl",
            "X",
            "a",
            "test-rust",  # an internal dash is legal
            "lua_single_target_lua5-4",  # the maintainer's example: value form with a dash
            "python_targets_python3_12",
            "cpu_flags_x86_sse2",
            "PYTHON_TARGETS",  # grammar-valid; the expand layer refuses the name
        ],
    )
    def test_accepted_forms(self, flag: str) -> None:
        assert is_valid_flag(flag)

    @pytest.mark.parametrize(
        "flag",
        [
            "-ssl",  # the leading dash: the direction is the tool's choice
            "",
            "ssl ssl",
            "cat/pkg",
            "=cat/pkg-1.2.3",
            "ssl[1]",
            "ssl=1",
            "~amd64",  # a keyword token is not a flag
            "ssl!",
        ],
    )
    def test_refused_forms(self, flag: str) -> None:
        assert not is_valid_flag(flag)

    def test_first_invalid_flag_reports_the_offender(self) -> None:
        assert first_invalid_flag(["ssl", "-test"]) == "-test"
        assert first_invalid_flag(["ssl", "X"]) is None

    def test_dedupe_keeps_request_order(self) -> None:
        assert dedupe_flags(["ssl", "lua_single_target_lua5-4", "ssl"]) == (
            "ssl",
            "lua_single_target_lua5-4",
        )


class TestEmptyParameters:
    def test_empty_flags_is_named(self) -> None:
        assert check_empty_parameters([], None) == "flags"
        assert check_empty_parameters([], []) == "flags"

    def test_empty_packages_is_named_only_when_present(self) -> None:
        assert check_empty_parameters(["ssl"], []) == "packages"
        # An omitted packages is the global mode, never an empty list.
        assert check_empty_parameters(["ssl"], None) is None

    def test_a_full_call_passes(self) -> None:
        assert check_empty_parameters(["ssl"], ["dev-libs/openssl"]) is None


class TestUseExpandClassification:
    @pytest.mark.parametrize(
        ("flag", "expected"),
        [
            ("python_targets_python3_12", "PYTHON_TARGETS"),
            # Undocumented values classify too (trap 38) — the read facade's
            # documented-value-precise _expand_of would miss them.
            ("python_targets_zzundoc999", "PYTHON_TARGETS"),
            # The dash is stripped before matching (a negated form classifies).
            ("-python_targets_python3_11", "PYTHON_TARGETS"),
            # Case-insensitive: the upper-case value form is caught, not
            # mistaken for a plain flag.
            ("PYTHON_TARGETS_python3_12", "PYTHON_TARGETS"),
            ("lua_single_target_lua5-4", "LUA_SINGLE_TARGET"),
            ("cpu_flags_x86_sse2", "CPU_FLAGS_X86"),
            ("ssl", None),
            # A bare stem matches nothing and stays a plain flag.
            ("python_targets", None),
            ("lua5-4", None),
        ],
    )
    def test_prefix_classification(self, flag: str, expected: str | None) -> None:
        assert classify_use_expand(flag, _USE_EXPAND) == expected

    def test_variable_name_is_refused_in_both_modes(self) -> None:
        for global_mode in (True, False):
            reason = judge_use_expand("PYTHON_TARGETS", _USE_EXPAND, global_mode=global_mode)
            assert reason is not None
            assert "PYTHON_TARGETS" in reason

    def test_value_flag_accepted_per_package_refused_globally(self) -> None:
        assert judge_use_expand("python_targets_python3_12", _USE_EXPAND, global_mode=False) is None
        reason = judge_use_expand("python_targets_python3_12", _USE_EXPAND, global_mode=True)
        assert reason is not None
        assert "PYTHON_TARGETS" in reason
        assert "packages" in reason

    def test_plain_flags_pass_in_both_modes(self) -> None:
        for global_mode in (True, False):
            assert judge_use_expand("ssl", _USE_EXPAND, global_mode=global_mode) is None


class TestJudgeAtom:
    def test_wildcard_is_policy_refused_before_grammar(self) -> None:
        # "cat/*" contains "/", so the permissive validator would accept it —
        # the shared judge refuses the wildcard policy first.
        assert judge_atom("cat/*", _accept_all) is Rejection.CATEGORY_WILDCARD_UNSUPPORTED
        assert judge_atom("*/*", _accept_all) is Rejection.CATEGORY_WILDCARD_UNSUPPORTED

    def test_grammar_refusal_is_invalid_atom(self) -> None:
        reject = _rejecting("dev-libs/bad")
        assert judge_atom("dev-libs/bad", reject) is Rejection.INVALID_ATOM
        assert judge_atom("cat", _accept_all) is Rejection.INVALID_ATOM

    def test_a_valid_atom_proceeds(self) -> None:
        assert judge_atom("dev-libs/openssl", _accept_all) is None


# --- The per-package write engine (task 2.3) -------------------------------------------


def _setup(tmp_path: Path, files: dict[str, str]) -> str:
    """A directory-form ``package.use``; returns its path."""
    config = tmp_path / "package.use"
    config.mkdir()
    for name, content in files.items():
        (config / name).write_text(content, encoding="utf-8")
    return str(config)


def _apply(
    config: str,
    packages: list[str],
    flags: list[str],
    operation: FlagOperation,
    *,
    use_expand: tuple[str, ...] = (),
    validate: Callable[[str], bool] = _accept_all,
) -> WriteResult:
    return apply_package_use_write(
        operation,
        flags,
        packages,
        use_expand=use_expand,
        validate=validate,
        config_path=config,
    )


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class TestOnEngine:
    def test_on_creates_the_category_file(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {})
        result = _apply(config, ["dev-lang/rust"], ["ssl"], FlagOperation.ON)
        assert result.status is WriteStatus.OK
        (applied,) = result.applied
        assert applied.added == ("ssl",)
        assert _read(tmp_path / "package.use" / "dev-lang") == "dev-lang/rust ssl\n"

    def test_on_appends_to_an_existing_record(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {"dev-lang": "dev-lang/rust rustfmt\n"})
        result = _apply(config, ["dev-lang/rust"], ["ssl"], FlagOperation.ON)
        (applied,) = result.applied
        assert applied.added == ("ssl",)
        assert _read(tmp_path / "package.use" / "dev-lang") == "dev-lang/rust rustfmt ssl\n"

    def test_on_is_idempotent_when_nothing_changes(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {"dev-lang": "dev-lang/rust ssl\n"})
        result = _apply(config, ["dev-lang/rust"], ["ssl"], FlagOperation.ON)
        (applied,) = result.applied
        assert applied.already_present == ("ssl",)
        assert applied.added == ()
        assert _read(tmp_path / "package.use" / "dev-lang") == "dev-lang/rust ssl\n"

    def test_on_replaces_a_negated_token(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {"dev-lang": "dev-lang/rust -ssl debug\n"})
        result = _apply(config, ["dev-lang/rust"], ["ssl"], FlagOperation.ON)
        (applied,) = result.applied
        assert applied.replaced == ("ssl",)
        # The normalisation invariant: the contradicting literal is gone.
        assert _read(tmp_path / "package.use" / "dev-lang") == "dev-lang/rust debug ssl\n"

    def test_on_resolves_both_forms(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {"dev-lang": "dev-lang/rust ssl -ssl\n"})
        result = _apply(config, ["dev-lang/rust"], ["ssl"], FlagOperation.ON)
        (applied,) = result.applied
        assert applied.replaced == ("ssl",)
        assert _read(tmp_path / "package.use" / "dev-lang") == "dev-lang/rust ssl\n"

    def test_on_accepts_a_use_expand_value_flag_per_package(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {})
        result = _apply(
            config,
            ["dev-lang/python"],
            ["python_targets_python3_12"],
            FlagOperation.ON,
            use_expand=_USE_EXPAND,
        )
        (applied,) = result.applied
        assert applied.added == ("python_targets_python3_12",)
        # The bare form is what the parser's colon-prefix form yields (trap 37).
        assert (
            _read(tmp_path / "package.use" / "dev-lang")
            == "dev-lang/python python_targets_python3_12\n"
        )

    def test_on_consolidates_scattered_records(self, tmp_path: Path) -> None:
        config = _setup(
            tmp_path,
            {
                "misc": "# keep me\ndev-lang/rust rustfmt\nother/thing x1\n",
                "dev-lang": "dev-lang/rust ssl\n",
            },
        )
        result = _apply(config, ["dev-lang/rust"], ["test-rust"], FlagOperation.ON)
        (applied,) = result.applied
        assert applied.added == ("test-rust",)
        assert [(r.file, r.line_number) for r in applied.consolidated_from] == [
            (str(tmp_path / "package.use" / "misc"), 2),
        ]
        # The canonical record is rewritten in place; the misc file keeps
        # everything the call does not own.
        assert _read(tmp_path / "package.use" / "misc") == "# keep me\nother/thing x1\n"
        assert (
            _read(tmp_path / "package.use" / "dev-lang") == "dev-lang/rust ssl rustfmt test-rust\n"
        )

    def test_on_carries_a_source_comment_over(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {"misc": "dev-lang/rust rustfmt # pinned by policy\n"})
        result = _apply(config, ["dev-lang/rust"], ["test-rust"], FlagOperation.ON)
        (applied,) = result.applied
        assert applied.consolidated_from
        assert (
            _read(tmp_path / "package.use" / "dev-lang")
            == "dev-lang/rust rustfmt test-rust # pinned by policy\n"
        )

    def test_on_keeps_the_trailing_comment_on_rewrite(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {"dev-lang": "dev-lang/rust rustfmt # note\n"})
        _apply(config, ["dev-lang/rust"], ["ssl"], FlagOperation.ON)
        assert _read(tmp_path / "package.use" / "dev-lang") == "dev-lang/rust rustfmt ssl # note\n"

    def test_on_makes_a_tokenless_record_explicit(self, tmp_path: Path) -> None:
        # A tokenless record is a no-op for USE (trap 36) — no materialisation
        # like the keyword family's "~arch" default (trap 32).
        config = _setup(tmp_path, {"dev-lang": "dev-lang/rust\n"})
        result = _apply(config, ["dev-lang/rust"], ["ssl"], FlagOperation.ON)
        (applied,) = result.applied
        assert applied.added == ("ssl",)
        assert _read(tmp_path / "package.use" / "dev-lang") == "dev-lang/rust ssl\n"

    def test_on_dedupes_the_request(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {})
        result = _apply(config, ["dev-lang/rust"], ["ssl", "ssl"], FlagOperation.ON)
        (applied,) = result.applied
        assert applied.added == ("ssl",)
        assert _read(tmp_path / "package.use" / "dev-lang") == "dev-lang/rust ssl\n"


class TestOffEngine:
    def test_off_adds_a_negated_token(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {})
        result = _apply(config, ["dev-lang/rust"], ["ssl"], FlagOperation.OFF)
        (applied,) = result.applied
        assert applied.added == ("ssl",)
        assert _read(tmp_path / "package.use" / "dev-lang") == "dev-lang/rust -ssl\n"

    def test_off_replaces_a_positive_token(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {"dev-lang": "dev-lang/rust ssl\n"})
        result = _apply(config, ["dev-lang/rust"], ["ssl"], FlagOperation.OFF)
        (applied,) = result.applied
        assert applied.replaced == ("ssl",)
        assert _read(tmp_path / "package.use" / "dev-lang") == "dev-lang/rust -ssl\n"

    def test_off_is_idempotent_when_nothing_changes(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {"dev-lang": "dev-lang/rust -ssl\n"})
        result = _apply(config, ["dev-lang/rust"], ["ssl"], FlagOperation.OFF)
        (applied,) = result.applied
        assert applied.already_present == ("ssl",)
        assert _read(tmp_path / "package.use" / "dev-lang") == "dev-lang/rust -ssl\n"

    def test_off_resolves_both_forms(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {"dev-lang": "dev-lang/rust ssl -ssl\n"})
        result = _apply(config, ["dev-lang/rust"], ["ssl"], FlagOperation.OFF)
        (applied,) = result.applied
        assert applied.replaced == ("ssl",)
        assert _read(tmp_path / "package.use" / "dev-lang") == "dev-lang/rust -ssl\n"


class TestRmEngine:
    def test_rm_removes_a_positive_token(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {"dev-lang": "dev-lang/rust ssl rustfmt\n"})
        result = _apply(config, ["dev-lang/rust"], ["ssl"], FlagOperation.RM)
        (applied,) = result.applied
        assert applied.removed == ("ssl",)
        assert _read(tmp_path / "package.use" / "dev-lang") == "dev-lang/rust rustfmt\n"

    def test_rm_removes_a_negated_token(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {"dev-lang": "dev-lang/rust -ssl rustfmt\n"})
        result = _apply(config, ["dev-lang/rust"], ["ssl"], FlagOperation.RM)
        (applied,) = result.applied
        assert applied.removed == ("ssl",)
        assert _read(tmp_path / "package.use" / "dev-lang") == "dev-lang/rust rustfmt\n"

    def test_rm_removing_the_last_token_removes_the_record(self, tmp_path: Path) -> None:
        config = _setup(
            tmp_path,
            {"dev-lang": "dev-lang/rust ssl\ndev-lang/zig llvm_slot_20\n"},
        )
        result = _apply(config, ["dev-lang/rust"], ["ssl"], FlagOperation.RM)
        (applied,) = result.applied
        assert applied.removed == ("ssl",)
        assert not applied.consolidated_from  # nothing absorbed, nothing to report
        # The atom's record is gone; the other atom's line survives.
        assert _read(tmp_path / "package.use" / "dev-lang") == "dev-lang/zig llvm_slot_20\n"

    def test_rm_without_a_record_is_not_found(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {})
        result = _apply(config, ["dev-lang/rust"], ["ssl"], FlagOperation.RM)
        assert result.applied == ()
        (rejected,) = result.rejected
        assert rejected.reason is Rejection.NOT_FOUND
        assert "No configured record" in rejected.detail

    def test_rm_without_the_token_is_not_found(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {"dev-lang": "dev-lang/rust rustfmt\n"})
        result = _apply(config, ["dev-lang/rust"], ["ssl"], FlagOperation.RM)
        assert result.applied == ()
        (rejected,) = result.rejected
        assert rejected.reason is Rejection.NOT_FOUND
        assert "rustfmt" in rejected.detail

    def test_rm_reports_partial_findings_per_flag(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {"dev-lang": "dev-lang/rust ssl rustfmt\n"})
        result = _apply(
            config, ["dev-lang/rust"], ["ssl", "lua_single_target_lua5-4"], FlagOperation.RM
        )
        (applied,) = result.applied
        assert isinstance(applied, AppliedUseFlags)
        assert applied.removed == ("ssl",)
        assert applied.not_found == ("lua_single_target_lua5-4",)
        assert _read(tmp_path / "package.use" / "dev-lang") == "dev-lang/rust rustfmt\n"


class TestWildcardGate:
    def test_a_positive_mention_gates_the_package(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {"dev-qt": "dev-qt/* widgets\n"})
        result = _apply(config, ["dev-qt/qtbase"], ["widgets"], FlagOperation.ON)
        assert result.applied == ()
        (rejected,) = result.rejected
        assert rejected.reason is Rejection.COVERED_BY_WILDCARD
        assert [(r.file, r.line_number) for r in rejected.covering] == [
            (str(tmp_path / "package.use" / "dev-qt"), 1),
        ]
        assert _read(tmp_path / "package.use" / "dev-qt") == "dev-qt/* widgets\n"

    def test_a_negative_mention_gates_on(self, tmp_path: Path) -> None:
        # The wildcard forces the flag off; a per-package on cannot cleanly
        # win the operator's attention — the gate fires on either form.
        config = _setup(tmp_path, {"dev-qt": "dev-qt/* -ssl\n"})
        result = _apply(config, ["dev-qt/qtbase"], ["ssl"], FlagOperation.ON)
        (rejected,) = result.rejected
        assert rejected.reason is Rejection.COVERED_BY_WILDCARD

    def test_a_negative_mention_gates_rm(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {"dev-qt": "dev-qt/* -ssl\n"})
        result = _apply(config, ["dev-qt/qtbase"], ["ssl"], FlagOperation.RM)
        (rejected,) = result.rejected
        assert rejected.reason is Rejection.COVERED_BY_WILDCARD

    def test_a_non_mentioning_wildcard_does_not_gate(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {"dev-qt": "dev-qt/* widgets\ndev-qt/qtcore dbus\n"})
        result = _apply(config, ["dev-qt/qtcore"], ["ssl"], FlagOperation.ON)
        (applied,) = result.applied
        assert applied.added == ("ssl",)
        # The wildcard record is never consolidated or moved.
        assert (
            _read(tmp_path / "package.use" / "dev-qt")
            == "dev-qt/* widgets\ndev-qt/qtcore dbus ssl\n"
        )


class TestPartialApplicationAndCallLevel:
    def test_an_invalid_atom_does_not_block_the_batch(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {})
        result = _apply(
            config,
            ["bad/pkg", "dev-lang/rust"],
            ["ssl"],
            FlagOperation.ON,
            validate=_rejecting("bad/pkg"),
        )
        assert result.status is WriteStatus.OK
        (rejected,) = result.rejected
        assert rejected.reason is Rejection.INVALID_ATOM
        (applied,) = result.applied
        assert applied.atom == "dev-lang/rust"

    def test_wildcard_input_gets_its_own_status(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {})
        result = _apply(config, ["dev-qt/*"], ["ssl"], FlagOperation.ON)
        (rejected,) = result.rejected
        assert rejected.reason is Rejection.CATEGORY_WILDCARD_UNSUPPORTED
        assert "once per package" in rejected.detail

    def test_empty_parameters_shape_a_write_result(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {})
        result = _apply(config, ["dev-lang/rust"], [], FlagOperation.ON)
        assert result.status is WriteStatus.EMPTY_PARAMETER
        assert "flags" in (result.reason or "")
        assert result.applied == () and result.rejected == ()

    def test_an_invalid_flag_is_call_level(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {})
        result = _apply(config, ["dev-lang/rust"], ["-ssl"], FlagOperation.ON)
        assert result.status is WriteStatus.INVALID_FLAG
        assert "tool choice" in (result.reason or "")

    def test_a_use_expand_variable_name_is_refused(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {})
        result = _apply(
            config,
            ["dev-lang/python"],
            ["PYTHON_TARGETS"],
            FlagOperation.ON,
            use_expand=_USE_EXPAND,
        )
        assert result.status is WriteStatus.USE_EXPAND_UNSUPPORTED

    def test_the_global_mode_shape_refuses_value_flags(self) -> None:
        refusal = call_level_refusal(["python_targets_python3_12"], None, use_expand=_USE_EXPAND)
        assert isinstance(refusal, GlobalWriteResult)
        assert refusal.status is WriteStatus.USE_EXPAND_UNSUPPORTED
        # Per-package, the same flag proceeds.
        assert (
            call_level_refusal(["python_targets_python3_12"], ["cat/pkg"], use_expand=_USE_EXPAND)
            is None
        )


class TestMigration:
    def test_absent_path_is_a_noop(self, tmp_path: Path) -> None:
        path = str(tmp_path / "package.use")
        assert ensure_package_use_directory(path, _accept_all) is None
        assert not os.path.exists(path)

    def test_directory_is_a_noop(self, tmp_path: Path) -> None:
        config = _setup(tmp_path, {"dev-lang": "dev-lang/rust ssl\n"})
        assert ensure_package_use_directory(config, _accept_all) is None
        assert _read(Path(config) / "dev-lang") == "dev-lang/rust ssl\n"

    def test_single_file_migrates_to_per_category_files(self, tmp_path: Path) -> None:
        path = tmp_path / "package.use"
        path.write_text("dev-lang/rust ssl\ndev-qt/qtbase widgets\n", encoding="utf-8")
        assert ensure_package_use_directory(str(path), _accept_all) is None
        assert path.is_dir()
        assert _read(path / "dev-lang") == "dev-lang/rust ssl\n"
        assert _read(path / "dev-qt") == "dev-qt/qtbase widgets\n"

    def test_wildcards_block_and_touch_nothing(self, tmp_path: Path) -> None:
        path = tmp_path / "package.use"
        path.write_text("dev-qt/* widgets\n", encoding="utf-8")
        result = ensure_package_use_directory(str(path), _accept_all)
        assert result is not None
        assert result.status is WriteStatus.MIGRATION_BLOCKED_BY_WILDCARDS
        assert "dev-qt/*" in (result.reason or "")
        assert path.is_file()
        assert _read(path) == "dev-qt/* widgets\n"


# --- The make.conf writer: scanner and planner (task 3.1) ------------------------------

#: The host's shape, scaled down: an external reference assigned before the
#: first USE line, section comments between the accumulation lines.
_HOST_SHAPED = (
    'CPU_FLAGS_X86="aes avx"\n'
    "\n"
    'USE="rsync-verify ${CPU_FLAGS_X86}"\n'
    "# archivators\n"
    'USE="${USE} bzip2 gzip"\n'
    "# common\n"
    'USE="${USE} ssl"\n'
)


class TestScanner:
    def test_classifies_the_host_shape(self) -> None:
        form = portage_make_conf.parse_make_conf(_HOST_SHAPED, "/make.conf")
        assert [a.line_number for a in form.assignments] == [3, 5, 7]
        assert form.assignments[0].value == "rsync-verify ${CPU_FLAGS_X86}"
        assert form.assignments[0].quote == '"'
        assert form.assignments[1].value == "${USE} bzip2 gzip"
        assert form.other_assignments["CPU_FLAGS_X86"] == (1,)
        assert form.source_line_numbers == ()
        assert form.unparseable_line_numbers == ()
        assert form.unrecognized_line_numbers == ()

    def test_export_and_spaced_heads_are_assignments(self) -> None:
        form = portage_make_conf.parse_make_conf('export USE="a"\nUSE ="b"\n', "/make.conf")
        assert len(form.assignments) == 2
        assert form.assignments[0].head == "export USE="
        assert form.assignments[1].head == "USE ="

    def test_comments_are_not_records_or_lines_of_interest(self) -> None:
        form = portage_make_conf.parse_make_conf(
            "# a comment\n\nUSE=ssl # trailing\n", "/make.conf"
        )
        (assignment,) = form.assignments
        assert assignment.value == "ssl"
        assert assignment.quote == ""
        assert assignment.comment == " # trailing"

    @pytest.mark.parametrize(
        "line",
        [
            'USE="unclosed\n',
            'USE="back\\slash"\n',
            "USE=a b\n",  # a bare multi-word value: Portage errors on it too
            "USE=\n",  # empty: a parse error for getconfig
            'USE="a" trailing text\n',
        ],
    )
    def test_exotic_values_are_unparseable_not_silent(self, line: str) -> None:
        form = portage_make_conf.parse_make_conf(line, "/make.conf")
        assert len(form.unparseable_line_numbers) == 1
        assert form.assignments == ()

    def test_source_statements_are_detected(self) -> None:
        form = portage_make_conf.parse_make_conf(
            "source /etc/portage/make.local\nUSE=ssl\n", "/make.conf"
        )
        assert form.source_line_numbers == (1,)
        assert len(form.assignments) == 1

    def test_unrecognized_lines_are_flagged(self) -> None:
        form = portage_make_conf.parse_make_conf("if [ -f x ]; then USE=y; fi\n", "/make.conf")
        assert form.unrecognized_line_numbers == (1,)


class TestPlanner:
    def _plan(self, text: str, operation: FlagOperation, flags: list[str]):
        form = portage_make_conf.parse_make_conf(text, "/make.conf")
        return form, portage_make_conf.plan_global_write(form, operation, flags)

    def test_zero_assignment_appends_the_profile_form(self) -> None:
        form, plan = self._plan("", FlagOperation.ON, ["ssl"])
        assert isinstance(plan, portage_make_conf.GlobalEdit)
        assert plan.changed
        assert plan.appended == ['USE="${USE} ssl"']
        assert plan.outcomes[0].outcome is TokenOutcome.ADDED

    def test_zero_assignment_rm_writes_nothing(self) -> None:
        _, plan = self._plan("", FlagOperation.RM, ["ssl"])
        assert isinstance(plan, portage_make_conf.GlobalEdit)
        assert not plan.changed
        assert plan.outcomes[0].outcome is TokenOutcome.NOT_FOUND
        assert "profile" in plan.outcomes[0].detail

    def test_single_assignment_edits_in_place(self) -> None:
        form, plan = self._plan('# keep\n\nUSE="ssl bzip2"\n', FlagOperation.ON, ["lzma"])
        assert isinstance(plan, portage_make_conf.GlobalEdit)
        assert plan.actions == {3: 'USE="ssl bzip2 lzma"'}
        assert plan.appended == []
        rendered = plan.render(form.text)
        assert rendered == '# keep\n\nUSE="ssl bzip2 lzma"\n'

    def test_consolidation_merges_in_order_keeping_references(self) -> None:
        form, plan = self._plan(_HOST_SHAPED, FlagOperation.ON, ["lzma"])
        assert isinstance(plan, portage_make_conf.GlobalEdit)
        assert plan.changed
        rendered = plan.render(form.text)
        assert 'USE="rsync-verify ${CPU_FLAGS_X86} bzip2 gzip ssl lzma"' in rendered
        # The later assignments are gone; the comments and the external
        # variable survive verbatim.
        assert rendered.count("USE=") == 1
        assert "# archivators\n" in rendered
        assert "# common\n" in rendered
        assert 'CPU_FLAGS_X86="aes avx"\n' in rendered

    def test_consolidation_keeps_a_first_self_reference(self) -> None:
        _, plan = self._plan('USE="${USE} a"\nUSE="${USE} b"\n', FlagOperation.ON, ["c"])
        assert isinstance(plan, portage_make_conf.GlobalEdit)
        assert plan.actions == {
            1: 'USE="${USE} a b c"',
            2: None,
        }

    def test_no_op_does_not_consolidate(self) -> None:
        form, plan = self._plan(_HOST_SHAPED, FlagOperation.ON, ["ssl"])
        assert isinstance(plan, portage_make_conf.GlobalEdit)
        assert not plan.changed
        assert plan.outcomes[0].outcome is TokenOutcome.ALREADY_PRESENT
        assert plan.use_lines == (
            'USE="rsync-verify ${CPU_FLAGS_X86}"',
            'USE="${USE} bzip2 gzip"',
            'USE="${USE} ssl"',
        )

    def test_position_dependent_reference_is_refused(self) -> None:
        text = 'USE="alpha"\nSPIKE_FOO="gamma"\nUSE="${USE} ${SPIKE_FOO}"\n'
        _, plan = self._plan(text, FlagOperation.ON, ["new"])
        assert isinstance(plan, str)
        assert "SPIKE_FOO" in plan
        assert "Nothing was modified" in plan

    def test_interleaved_use_reference_is_refused(self) -> None:
        text = 'USE="alpha"\nFOO="${USE} x"\nUSE="${USE} b"\n'
        _, plan = self._plan(text, FlagOperation.ON, ["new"])
        assert isinstance(plan, str)
        assert "line 2" in plan

    def test_source_and_exotic_values_are_refused(self) -> None:
        _, plan = self._plan("source /x\nUSE=ssl\n", FlagOperation.ON, ["new"])
        assert isinstance(plan, str)
        assert "source statement" in plan
        _, plan = self._plan('USE="unclosed\n', FlagOperation.ON, ["new"])
        assert isinstance(plan, str)
        assert "conservatively" in plan

    def test_bare_and_empty_values_render_safely(self) -> None:
        _, plan = self._plan("USE=ssl\n", FlagOperation.OFF, ["ssl"])
        assert isinstance(plan, portage_make_conf.GlobalEdit)
        assert plan.actions == {1: "USE=-ssl"}  # a bare single token stays bare
        _, plan = self._plan("USE=ssl\n", FlagOperation.RM, ["ssl"])
        assert isinstance(plan, portage_make_conf.GlobalEdit)
        assert plan.actions == {1: 'USE=""'}  # a bare empty value would be a parse error

    def test_both_quote_characters_in_the_value_refuse(self) -> None:
        # A single-quoted value may carry a double quote; merging it with a
        # double-quoted value carrying an apostrophe yields a value holding
        # both quote characters — no safe re-render.
        text = 'USE=\'say "hi"\'\nUSE="${USE} it\'s"\n'
        _, plan = self._plan(text, FlagOperation.ON, ["new"])
        assert isinstance(plan, str)
        assert "both quote characters" in plan

    def test_outcomes_keep_request_order(self) -> None:
        _, plan = self._plan('USE="ssl"\n', FlagOperation.ON, ["bzip2", "ssl", "gzip"])
        assert isinstance(plan, portage_make_conf.GlobalEdit)
        assert [o.flag for o in plan.outcomes] == ["bzip2", "ssl", "gzip"]
        assert [o.outcome for o in plan.outcomes] == [
            TokenOutcome.ADDED,
            TokenOutcome.ALREADY_PRESENT,
            TokenOutcome.ADDED,
        ]

    def test_rm_reports_not_found_per_flag_with_the_layer_explanation(self) -> None:
        _, plan = self._plan('USE="ssl"\n', FlagOperation.RM, ["ssl", "gzip"])
        assert isinstance(plan, portage_make_conf.GlobalEdit)
        by_flag = {o.flag: o for o in plan.outcomes}
        assert by_flag["ssl"].outcome is TokenOutcome.REMOVED
        assert by_flag["gzip"].outcome is TokenOutcome.NOT_FOUND
        assert "make.globals" in by_flag["gzip"].detail


# --- The wired global path (task 3.2) ----------------------------------------------------


@pytest.fixture
def make_conf_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The canonical make.conf under an isolated config root, no Portage.

    The global path needs no Portage at all — only the host's USE_EXPAND
    names for the policy check, which the fixture fakes; everything else
    (paths, scanner, planner, verified writer) is the real module.
    """
    monkeypatch.setenv(CONFIG_ROOT_ENV_VAR, str(tmp_path))
    monkeypatch.setattr(portage_use_flags, "_host_use_expand", lambda: _USE_EXPAND)
    return tmp_path / "etc" / "portage" / "make.conf"


def _global(operation: FlagOperation, flags: list[str]) -> GlobalWriteResult:
    result = write_flags(operation, flags)
    assert isinstance(result, GlobalWriteResult)
    return result


class TestGlobalWriteWiring:
    def test_appends_when_the_file_is_absent(self, make_conf_path: Path) -> None:
        result = _global(FlagOperation.ON, ["ssl"])
        assert result.status is WriteStatus.OK
        assert result.file == str(make_conf_path)
        assert _read(make_conf_path) == 'USE="${USE} ssl"\n'
        assert make_conf_path.stat().st_mode & 0o777 == 0o644

    def test_off_appends_the_negated_token(self, make_conf_path: Path) -> None:
        _global(FlagOperation.OFF, ["ssl"])
        assert _read(make_conf_path) == 'USE="${USE} -ssl"\n'

    def test_rm_on_an_absent_file_writes_nothing(self, make_conf_path: Path) -> None:
        result = _global(FlagOperation.RM, ["ssl"])
        assert result.status is WriteStatus.OK
        assert result.outcomes[0].outcome is TokenOutcome.NOT_FOUND
        assert "profile" in result.outcomes[0].detail
        assert not make_conf_path.exists()

    def test_the_host_shape_consolidates_on_write(self, make_conf_path: Path) -> None:
        make_conf_path.parent.mkdir(parents=True)
        make_conf_path.write_text(_HOST_SHAPED, encoding="utf-8")
        result = _global(FlagOperation.ON, ["lzma"])
        assert result.status is WriteStatus.OK
        text = _read(make_conf_path)
        assert 'USE="rsync-verify ${CPU_FLAGS_X86} bzip2 gzip ssl lzma"' in text
        assert text.count("USE=") == 1
        assert "# archivators" in text and "# common" in text
        assert 'CPU_FLAGS_X86="aes avx"' in text
        assert result.use_lines == ('USE="rsync-verify ${CPU_FLAGS_X86} bzip2 gzip ssl lzma"',)

    def test_a_no_op_leaves_the_bytes_alone(self, make_conf_path: Path) -> None:
        make_conf_path.parent.mkdir(parents=True)
        make_conf_path.write_text(_HOST_SHAPED, encoding="utf-8")
        result = _global(FlagOperation.ON, ["ssl"])
        assert result.outcomes[0].outcome is TokenOutcome.ALREADY_PRESENT
        assert _read(make_conf_path) == _HOST_SHAPED  # no consolidation on a no-op

    def test_a_source_statement_refuses_and_preserves(self, make_conf_path: Path) -> None:
        make_conf_path.parent.mkdir(parents=True)
        make_conf_path.write_text("source /x\nUSE=ssl\n", encoding="utf-8")
        result = _global(FlagOperation.ON, ["new"])
        assert result.status is WriteStatus.MAKE_CONF_AMBIGUOUS
        assert "source statement" in (result.reason or "")
        assert _read(make_conf_path) == "source /x\nUSE=ssl\n"

    def test_file_refusals_precede_the_settings_read(
        self, make_conf_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The VM's finding: a make.conf Portage itself cannot parse (here a
        # source statement to a missing file) must be refused by the scanner
        # — never crash the settings snapshot — so the file plan runs before
        # any host read.
        def boom() -> tuple[str, ...]:
            raise AssertionError("the settings snapshot must not be read for a refused file")

        monkeypatch.setattr(portage_use_flags, "_host_use_expand", boom)
        make_conf_path.parent.mkdir(parents=True)
        make_conf_path.write_text("source /nonexistent/make.local\nUSE=ssl\n", encoding="utf-8")
        result = _global(FlagOperation.ON, ["new"])
        assert result.status is WriteStatus.MAKE_CONF_AMBIGUOUS
        assert "source statement" in (result.reason or "")

    def test_a_sibling_make_conf_refuses(self, make_conf_path: Path) -> None:
        legacy = make_conf_path.parent.parent.parent / "etc" / "make.conf"
        legacy.parent.mkdir(parents=True)
        legacy.write_text("USE=ssl\n", encoding="utf-8")
        make_conf_path.parent.mkdir(parents=True)
        make_conf_path.write_text("USE=ssl\n", encoding="utf-8")
        result = _global(FlagOperation.ON, ["new"])
        assert result.status is WriteStatus.MAKE_CONF_AMBIGUOUS
        assert "separate files" in (result.reason or "")

    def test_position_dependent_references_refuse(self, make_conf_path: Path) -> None:
        make_conf_path.parent.mkdir(parents=True)
        make_conf_path.write_text(
            'USE="alpha"\nSPIKE_FOO="gamma"\nUSE="${USE} ${SPIKE_FOO}"\n',
            encoding="utf-8",
        )
        result = _global(FlagOperation.ON, ["new"])
        assert result.status is WriteStatus.MAKE_CONF_AMBIGUOUS
        assert "SPIKE_FOO" in (result.reason or "")

    def test_value_flags_are_refused_globally(self, make_conf_path: Path) -> None:
        result = _global(FlagOperation.ON, ["python_targets_python3_12"])
        assert result.status is WriteStatus.USE_EXPAND_UNSUPPORTED
        assert not make_conf_path.exists()

    def test_variable_names_are_refused_globally(self, make_conf_path: Path) -> None:
        result = _global(FlagOperation.ON, ["PYTHON_TARGETS"])
        assert result.status is WriteStatus.USE_EXPAND_UNSUPPORTED

    def test_call_level_shapes_are_global(self, make_conf_path: Path) -> None:
        result = _global(FlagOperation.ON, [])
        assert result.status is WriteStatus.EMPTY_PARAMETER
        assert "flags" in (result.reason or "")
        result = _global(FlagOperation.ON, ["-ssl"])
        assert result.status is WriteStatus.INVALID_FLAG

    def test_an_empty_packages_list_is_a_per_package_call(self, make_conf_path: Path) -> None:
        # write_flags with packages=[] is the per-package mode (empty →
        # empty_parameter), never the global one — the global shape only
        # appears when packages is omitted.
        result = write_flags(FlagOperation.ON, ["ssl"], [])
        assert isinstance(result, WriteResult)
        assert result.status is WriteStatus.EMPTY_PARAMETER
        assert "packages" in (result.reason or "")


# --- The handler surface (tasks 4.1/4.2) -------------------------------------------------


@pytest.fixture
def use_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The USE tools' config root, isolated, with the Portage facts faked."""
    monkeypatch.setenv(CONFIG_ROOT_ENV_VAR, str(tmp_path))
    monkeypatch.setattr(portage_use_flags, "_host_use_expand", lambda: _USE_EXPAND)
    monkeypatch.setattr(portage_use_flags, "build_package_use_validator", lambda: _accept_all)
    return tmp_path / "etc" / "portage"


class TestToolSurface:
    def test_tool_names(self) -> None:
        assert package_use_flags.TOOL_NAMES == ("flag_on", "flag_off", "flag_rm")

    @pytest.mark.parametrize(
        "handler",
        [
            package_use_flags.handle_flag_on,
            package_use_flags.handle_flag_off,
            package_use_flags.handle_flag_rm,
        ],
    )
    def test_docstrings_carry_the_contract(self, handler: Callable[..., Any]) -> None:
        doc = handler.__doc__ or ""
        # The grammar and the direction rule.
        assert "invalid_flag" in doc
        assert "leading" in doc
        # The USE_EXPAND policy.
        assert "use_expand_unsupported" in doc
        # The force/mask boundary — documented, never checked (decision 9).
        assert "use.force" in doc
        assert "get_use_flag_info" in doc
        # Both write targets and the global mechanics.
        assert "package.use" in doc
        assert "make.conf" in doc
        assert "make_conf_ambiguous" in doc
        # The refusal vocabulary.
        for status in (
            "empty_parameter",
            "covered_by_wildcard",
            "migration_blocked_by_wildcards",
        ):
            assert status in doc

    def test_flag_off_explains_the_guarantee(self) -> None:
        doc = package_use_flags.handle_flag_off.__doc__ or ""
        assert "only configuration form that guarantees" in doc

    def test_flag_rm_explains_the_not_found_layer(self) -> None:
        doc = package_use_flags.handle_flag_rm.__doc__ or ""
        assert "not_found" in doc
        assert "profile" in doc


class TestHandlerPayloads:
    def test_the_per_package_payload_shape(self, use_root: Path) -> None:
        payload = package_use_flags.handle_flag_on(["ssl"], ["mcp-gentoo-test-a/pkg-1"])
        assert set(payload) == {"status", "reason", "applied", "rejected"}
        assert payload["status"] == "ok"
        assert payload["reason"] is None
        (applied,) = payload["applied"]
        assert set(applied) == {
            "atom",
            "added",
            "replaced",
            "already_present",
            "removed",
            "not_found",
            "consolidated_from",
        }
        assert applied["added"] == ["ssl"]
        assert payload["rejected"] == []
        record = use_root / "package.use" / "mcp-gentoo-test-a"
        assert record.read_text() == "mcp-gentoo-test-a/pkg-1 ssl\n"

    def test_the_per_package_shape_is_uniform_on_refusal(self, use_root: Path) -> None:
        payload = package_use_flags.handle_flag_on(["-ssl"], ["mcp-gentoo-test-a/pkg-1"])
        assert set(payload) == {"status", "reason", "applied", "rejected"}
        assert payload["status"] == "invalid_flag"
        assert payload["applied"] == []
        assert payload["rejected"] == []

    def test_the_global_payload_shape(self, use_root: Path) -> None:
        payload = package_use_flags.handle_flag_on(["ssl"])
        assert set(payload) == {"status", "reason", "file", "outcomes", "use_lines"}
        assert payload["status"] == "ok"
        (outcome,) = payload["outcomes"]
        assert set(outcome) == {"flag", "outcome", "detail"}
        assert outcome == {"flag": "ssl", "outcome": "added", "detail": ""}
        assert payload["use_lines"] == ['USE="${USE} ssl"']

    def test_the_global_shape_is_uniform_on_refusal(self, use_root: Path) -> None:
        payload = package_use_flags.handle_flag_off([])
        assert set(payload) == {"status", "reason", "file", "outcomes", "use_lines"}
        assert payload["status"] == "empty_parameter"
        assert payload["outcomes"] == []
        assert payload["use_lines"] == []

    def test_off_replaces_through_the_handler(self, use_root: Path) -> None:
        category = use_root / "package.use" / "mcp-gentoo-test-b"
        category.parent.mkdir(parents=True)
        category.write_text("mcp-gentoo-test-b/pkg-1 ssl\n", encoding="utf-8")
        payload = package_use_flags.handle_flag_off(["ssl"], ["mcp-gentoo-test-b/pkg-1"])
        (applied,) = payload["applied"]
        assert applied["replaced"] == ["ssl"]
        assert category.read_text() == "mcp-gentoo-test-b/pkg-1 -ssl\n"

    def test_rm_removes_and_empties_through_the_handler(self, use_root: Path) -> None:
        category = use_root / "package.use" / "mcp-gentoo-test-c"
        category.parent.mkdir(parents=True)
        category.write_text("mcp-gentoo-test-c/pkg-1 ssl\n", encoding="utf-8")
        payload = package_use_flags.handle_flag_rm(["ssl"], ["mcp-gentoo-test-c/pkg-1"])
        (applied,) = payload["applied"]
        assert applied["removed"] == ["ssl"]
        assert category.read_text() == ""  # the record is gone; the file stays


def test_flag_on_records_the_mutation_in_the_journal(use_root: Path) -> None:
    """The successful write lands in the session journal (add-session-history)."""
    payload = package_use_flags.handle_flag_on(["ssl"], ["mcp-gentoo-test-a/pkg-1"])
    assert payload["status"] == "ok"
    (entry,) = read_journal_entries().values()
    assert entry["tool"] == "flag_on"
    assert entry["parameters"] == {
        "flags": ["ssl"],
        "packages": ["mcp-gentoo-test-a/pkg-1"],
    }
    assert entry["finished"] is True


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


def test_package_use_validator_warns_on_drift(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _atom(that: str, **kwargs: object) -> None:
        raise TypeError("Atom signature changed")

    _install_fake_atom(monkeypatch, _atom)
    validate = portage_use_flags.build_package_use_validator()

    with caplog.at_level("WARNING", logger="mcp_gentoo.portage_use_flags"):
        assert validate("dev-libs/libbsd") is False

    assert "portage API drift suspected" in caplog.text
    assert "TypeError" in caplog.text
    assert "portage_use_flags.build_package_use_validator/Atom" in caplog.text


def test_package_use_validator_stays_quiet_on_refusals(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _atom(that: str, **kwargs: object) -> None:
        raise ValueError("invalid atom")

    _install_fake_atom(monkeypatch, _atom)
    validate = portage_use_flags.build_package_use_validator()

    with caplog.at_level("WARNING", logger="mcp_gentoo.portage_use_flags"):
        assert validate("dev-libs/*") is False

    assert caplog.text == ""
