"""Unit tests for the keyword-configuration adapter (:mod:`mcp_gentoo.portage_keywords`).

The scanner is pure filesystem logic mirroring Portage's loader grammar and
file selection (traps 29–30 in ``docs/portage-api-traps.md``), so every test
here runs against ``tmp_path`` fixtures with no Portage import — the boundary
audit in ``test_portage_boundary.py`` enforces the same rule for the whole
unit suite. Real-Portage behaviour — the loader's own view of a written
configuration, the acceptance formula — lives in ``tests/integration``.
"""

from __future__ import annotations

import os
import sys
import types
from collections.abc import Callable
from pathlib import Path

import pytest

from mcp_gentoo import portage_keywords
from mcp_gentoo.portage_keywords import (
    _MIGRATION_ORPHAN_SUFFIX,
    ConfigForm,
    ConfigKind,
    ConfigRecord,
    MigrationError,
    Rejection,
    WriteResult,
    WriteStatus,
    _config_files,
    _ensure_directory_form,
    _orphan_path,
    _parse_line,
    _split_migration,
    apply_keyword_write,
    check_empty_parameters,
    dedupe_tokens,
    default_accept_keywords_path,
    default_legacy_keywords_path,
    first_invalid_keyword,
    flatten_configured_tokens,
    is_config_wildcard,
    is_valid_keyword_token,
    judge_atom,
    resolve_effective_tokens,
    scan_config,
)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class TestScanForms:
    def test_absent_path_is_absent_not_error(self, tmp_path: Path) -> None:
        form = scan_config(str(tmp_path / "package.accept_keywords"))
        assert form.kind is ConfigKind.ABSENT
        assert form.records == ()

    def test_single_file_form(self, tmp_path: Path) -> None:
        path = tmp_path / "package.accept_keywords"
        _write(path, "dev-libs/openssl ~amd64\nsys-apps/portage\n")
        form = scan_config(str(path))
        assert form.kind is ConfigKind.FILE
        assert form.path == str(path)
        assert [(r.atom, r.tokens) for r in form.records] == [
            ("dev-libs/openssl", ("~amd64",)),
            ("sys-apps/portage", ()),
        ]

    def test_directory_form_is_sorted_and_provenanced(self, tmp_path: Path) -> None:
        root = tmp_path / "package.accept_keywords"
        _write(root / "sys-apps", "sys-apps/portage ~amd64\n")
        _write(root / "dev-libs", "# a comment\ndev-libs/openssl ~amd64\n")
        form = scan_config(str(root))
        assert form.kind is ConfigKind.DIRECTORY
        assert [(r.file, r.line_number, r.atom) for r in form.records] == [
            (str(root / "dev-libs"), 2, "dev-libs/openssl"),
            (str(root / "sys-apps"), 1, "sys-apps/portage"),
        ]
        record = form.records[0]
        assert isinstance(record, ConfigRecord)
        assert record.raw == "dev-libs/openssl ~amd64"

    def test_directory_walks_recursively(self, tmp_path: Path) -> None:
        root = tmp_path / "package.accept_keywords"
        _write(root / "sub" / "nested", "cat/nested ~amd64\n")
        form = scan_config(str(root))
        assert [(r.atom) for r in form.records] == ["cat/nested"]

    def test_loader_skip_rules_mirror_traps(self, tmp_path: Path) -> None:
        root = tmp_path / "package.accept_keywords"
        _write(root / "normal", "cat/normal ~amd64\n")
        _write(root / ".hidden", "cat/hidden ~amd64\n")
        _write(root / "backup~", "cat/backup ~amd64\n")
        _write(root / ".git" / "x", "cat/vcs ~amd64\n")
        _write(root / ".hiddendir" / "y", "cat/hiddendir ~amd64\n")
        (root / "CVS").mkdir(exist_ok=True)
        _write(root / "CVS" / "z", "cat/cvs ~amd64\n")
        found = {os.path.basename(p) for p in _config_files(str(root))}
        assert found == {"normal"}

    def test_undecodable_bytes_survive(self, tmp_path: Path) -> None:
        path = tmp_path / "package.accept_keywords"
        path.write_bytes(b"cat/pkg ~\xff amd64\n")
        form = scan_config(str(path))
        (record,) = form.records
        assert record.atom == "cat/pkg"
        assert "\ufffd" in record.raw


class TestLineGrammar:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("cat/pkg ~amd64", ("cat/pkg", ("~amd64",))),
            ("  cat/pkg   ~amd64   ~x86  ", ("cat/pkg", ("~amd64", "~x86"))),
            ("cat/pkg", ("cat/pkg", ())),  # tokenless record survives (trap 32)
            ("cat/pkg # trailing comment ~x86", ("cat/pkg", ())),
            ("cat/pkg\t~amd64", ("cat/pkg", ("~amd64",))),
        ],
    )
    def test_record_lines(self, raw: str, expected: tuple[str, tuple[str, ...]]) -> None:
        record = _parse_line("/f", 1, raw)
        assert record is not None
        assert (record.atom, record.tokens) == expected

    @pytest.mark.parametrize(
        "raw",
        ["", "   ", "# comment", "   # indented comment", "#", "\t#"],
    )
    def test_blank_and_comment_lines_yield_nothing(self, raw: str) -> None:
        assert _parse_line("/f", 1, raw) is None


class TestConfigRoot:
    def test_defaults_to_slash(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("MCP_GENTOO_PORTAGE_CONFIG_ROOT", raising=False)
        assert default_accept_keywords_path() == "/etc/portage/package.accept_keywords"
        assert default_legacy_keywords_path() == "/etc/portage/package.keywords"

    def test_env_var_redirects_both(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("MCP_GENTOO_PORTAGE_CONFIG_ROOT", "/tmp/isolated")
        assert default_accept_keywords_path() == (
            "/tmp/isolated/etc/portage/package.accept_keywords"
        )
        assert default_legacy_keywords_path() == "/tmp/isolated/etc/portage/package.keywords"


class TestKeywordTokenGrammar:
    @pytest.mark.parametrize(
        "token",
        ["amd64", "~amd64", "**", "x86", "~x86", "arm64", "~x64-macos", "x64-solaris"],
    )
    def test_accepted_tokens(self, token: str) -> None:
        assert is_valid_keyword_token(token)

    @pytest.mark.parametrize(
        "token",
        ["", "~", "-", "-x86", "**~", "~**", "amd64*", "*~amd64", "amd 64", "** **"],
    )
    def test_refused_tokens(self, token: str) -> None:
        assert not is_valid_keyword_token(token)

    def test_first_invalid_keyword_reports_the_offender(self) -> None:
        assert first_invalid_keyword(["~amd64", "amd64"]) is None
        assert first_invalid_keyword(["amd64", "no~pe", "~x86"]) == "no~pe"
        assert first_invalid_keyword(["-x86"]) == "-x86"

    def test_dedupe_keeps_request_order(self) -> None:
        assert dedupe_tokens(["~x86", "~amd64", "~x86", "**"]) == ("~x86", "~amd64", "**")
        assert dedupe_tokens([]) == ()


class TestAtomJudgement:
    @staticmethod
    def _accept_all(atom: str) -> bool:
        return True

    @staticmethod
    def _accept_only_pkg(atom: str) -> bool:
        return atom == "cat/pkg"

    def test_wildcard_is_policy_refused_before_grammar(self) -> None:
        # A grammar that accepts everything must still not let cat/* through.
        assert judge_atom("cat/pkg", self._accept_all) is None
        assert judge_atom("cat/*", self._accept_all) is Rejection.CATEGORY_WILDCARD_UNSUPPORTED
        assert judge_atom("*/*", self._accept_all) is Rejection.CATEGORY_WILDCARD_UNSUPPORTED

    def test_suffixed_wildcards_are_caught_too(self) -> None:
        assert judge_atom("cat/*:3", self._accept_all) is Rejection.CATEGORY_WILDCARD_UNSUPPORTED
        assert (
            judge_atom("*/*::gentoo", self._accept_all) is Rejection.CATEGORY_WILDCARD_UNSUPPORTED
        )

    def test_grammar_refusal_is_invalid_atom(self) -> None:
        assert judge_atom("cat/pkg-1.2.3", self._accept_only_pkg) is Rejection.INVALID_ATOM
        assert judge_atom("cat", self._accept_only_pkg) is Rejection.INVALID_ATOM
        assert judge_atom("*", self._accept_only_pkg) is Rejection.INVALID_ATOM

    def test_wildcard_detection_shapes(self) -> None:
        assert is_config_wildcard("cat/*")
        assert is_config_wildcard("*/*")
        assert is_config_wildcard("cat/*:3")
        assert not is_config_wildcard("cat/pkg")
        assert not is_config_wildcard("=cat/pkg-1.2")
        assert not is_config_wildcard(">=cat/pkg-1.0")
        assert not is_config_wildcard("*")


class TestCallLevelChecks:
    def test_empty_parameters_name_the_empty_list(self) -> None:
        assert check_empty_parameters(["cat/pkg"], ["~amd64"]) is None
        assert check_empty_parameters([], ["~amd64"]) == "packages"
        assert check_empty_parameters(["cat/pkg"], []) == "keywords"
        assert check_empty_parameters([], []) == "packages"


class TestMigrationSplit:
    def test_comments_attach_to_the_following_atom(self) -> None:
        text = "# policy note\ndev-libs/openssl ~amd64\n\n# trailing orphan\n"
        plan = _split_migration(text, _accept_all)
        assert plan.files["dev-libs"] == ["# policy note", "dev-libs/openssl ~amd64"]
        assert plan.files["_unclassified_"] == ["# trailing orphan"]

    def test_unparseable_line_goes_to_unclassified(self) -> None:
        text = "cat\n# comment before good atom\nsys-libs/glibc ~amd64\n"
        plan = _split_migration(text, _accept_all)
        assert plan.files["_unclassified_"] == ["cat"]
        assert plan.files["sys-libs"] == [
            "# comment before good atom",
            "sys-libs/glibc ~amd64",
        ]

    def test_wildcards_are_collected_with_line_numbers(self) -> None:
        text = "dev-libs/openssl ~amd64\ndev-ruby/* ~amd64\n*/* ~x86\n"
        plan = _split_migration(text, _accept_all)
        assert plan.wildcards == [(2, "dev-ruby/* ~amd64"), (3, "*/* ~x86")]
        assert plan.files == {"dev-libs": ["dev-libs/openssl ~amd64"]}

    def test_blank_lines_drop_and_lines_stay_verbatim(self) -> None:
        text = "dev-libs/openssl   ~amd64   # note\n\n\n"
        plan = _split_migration(text, _accept_all)
        assert plan.files == {"dev-libs": ["dev-libs/openssl   ~amd64   # note"]}


class TestMigrationEnsure:
    def test_absent_path_is_a_noop(self, tmp_path: Path) -> None:
        path = str(tmp_path / "package.accept_keywords")
        assert _ensure_directory_form(path, _accept_all) is None
        assert not os.path.exists(path)

    def test_directory_is_a_noop(self, tmp_path: Path) -> None:
        config = tmp_path / "package.accept_keywords"
        config.mkdir()
        (config / "dev-libs").write_text("dev-libs/openssl ~amd64\n")
        assert _ensure_directory_form(str(config), _accept_all) is None
        assert (config / "dev-libs").read_text() == "dev-libs/openssl ~amd64\n"

    def test_file_migrates_to_per_category_files(self, tmp_path: Path) -> None:
        path = tmp_path / "package.accept_keywords"
        path.write_text("# note\ndev-libs/openssl ~amd64\ngarbage\n")
        assert _ensure_directory_form(str(path), _accept_all) is None
        assert path.is_dir()
        assert (path / "dev-libs").read_text() == "# note\ndev-libs/openssl ~amd64\n"
        assert (path / "_unclassified_").read_text() == "garbage\n"
        assert not os.path.exists(_orphan_path(str(path)))

    def test_wildcards_block_and_touch_nothing(self, tmp_path: Path) -> None:
        path = tmp_path / "package.accept_keywords"
        path.write_text("dev-libs/openssl ~amd64\ndev-ruby/* ~amd64\n")
        result = _ensure_directory_form(str(path), _accept_all)
        assert result is not None
        assert result.status is WriteStatus.MIGRATION_BLOCKED_BY_WILDCARDS
        assert "line 2" in (result.reason or "")
        assert "dev-ruby/* ~amd64" in (result.reason or "")
        assert path.is_file()  # untouched
        assert path.read_text() == "dev-libs/openssl ~amd64\ndev-ruby/* ~amd64\n"
        assert not os.path.exists(_orphan_path(str(path)))

    def test_orphan_without_directory_completes(self, tmp_path: Path) -> None:
        # A crash between the rename and the mkdir leaves this exact state.
        path = tmp_path / "package.accept_keywords"
        orphan = tmp_path / (".package.accept_keywords" + _MIGRATION_ORPHAN_SUFFIX)
        orphan.write_text("dev-libs/openssl ~amd64\n")
        assert _ensure_directory_form(str(path), _accept_all) is None
        assert (path / "dev-libs").read_text() == "dev-libs/openssl ~amd64\n"
        assert not orphan.exists()

    def test_orphan_with_partial_directory_completes(self, tmp_path: Path) -> None:
        path = tmp_path / "package.accept_keywords"
        path.mkdir()
        (path / "dev-libs").write_text("partial\n")  # garbage from the crashed run
        orphan = tmp_path / (".package.accept_keywords" + _MIGRATION_ORPHAN_SUFFIX)
        orphan.write_text("dev-libs/openssl ~amd64\n")
        assert _ensure_directory_form(str(path), _accept_all) is None
        assert (path / "dev-libs").read_text() == "dev-libs/openssl ~amd64\n"
        assert not orphan.exists()

    def test_failed_write_restores_the_original(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = tmp_path / "package.accept_keywords"
        path.write_text("dev-libs/openssl ~amd64\nsys-libs/glibc ~x86\n")
        original = path.read_text()
        real_write = portage_keywords._write_atomic

        def failing_write(target: str, text: str) -> None:
            if target.endswith("sys-libs"):
                raise OSError("disk on fire")
            real_write(target, text)

        monkeypatch.setattr(portage_keywords, "_write_atomic", failing_write)
        with pytest.raises(OSError, match="disk on fire"):
            _ensure_directory_form(str(path), _accept_all)
        assert path.is_file()
        assert path.read_text() == original
        assert not os.path.exists(_orphan_path(str(path)))

    def test_verification_failure_restores_the_original(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = tmp_path / "package.accept_keywords"
        path.write_text("dev-libs/openssl ~amd64\n")
        original = path.read_text()
        real_write = portage_keywords._write_atomic

        def corrupting_write(target: str, text: str) -> None:
            real_write(target, "corrupted\n" if target.endswith("dev-libs") else text)

        monkeypatch.setattr(portage_keywords, "_write_atomic", corrupting_write)
        with pytest.raises(MigrationError):
            _ensure_directory_form(str(path), _accept_all)
        assert path.is_file()
        assert path.read_text() == original
        assert not os.path.exists(_orphan_path(str(path)))


class TestMatchingCore:
    def test_flatten_preserves_specificity_order_and_dedupes(self) -> None:
        groups = [("~amd64",), ("~amd64", "~x86")]
        assert flatten_configured_tokens(groups) == ("~amd64", "~x86")

    def test_effective_star_star_wins_regardless_of_tree(self) -> None:
        assert resolve_effective_tokens(["~amd64"], ["amd64"], ["**"]) == ("**",)
        assert resolve_effective_tokens([], ["amd64"], ["**"]) == ("**",)

    def test_effective_reports_the_accepted_tree_tokens(self) -> None:
        assert resolve_effective_tokens(["amd64", "~x86"], ["amd64"], []) == ("amd64",)

    def test_effective_config_tokens_need_a_tree_match(self) -> None:
        assert resolve_effective_tokens(["~amd64"], ["amd64"], ["~amd64"]) == ("~amd64",)
        assert resolve_effective_tokens(["~amd64"], ["amd64"], ["~x86"]) == ()

    def test_effective_empty_is_a_fact_not_a_mask(self) -> None:
        assert resolve_effective_tokens(["~amd64"], ["amd64"], []) == ()

    def test_effective_legacy_live_branches(self) -> None:
        assert resolve_effective_tokens(["*"], ["amd64"], []) == ("*",)
        assert resolve_effective_tokens(["~*"], ["amd64"], ["~x86"]) == ("~*",)
        assert resolve_effective_tokens(["~*"], ["amd64"], []) == ()

    def test_effective_matched_tokens_precede_the_legacy_branches(self) -> None:
        assert resolve_effective_tokens(["*", "amd64"], ["amd64"], []) == ("amd64",)


class TestStatusContract:
    """The status names are the client-facing contract — they mirror the spec."""

    def test_write_statuses(self) -> None:
        assert [s.value for s in WriteStatus] == [
            "ok",
            "empty_parameter",
            "invalid_keyword",
            "migration_blocked_by_wildcards",
        ]

    def test_rejections(self) -> None:
        assert [r.value for r in Rejection] == [
            "invalid_atom",
            "category_wildcard_unsupported",
            "covered_by_wildcard",
            "not_found",
        ]


# --- The consolidation engine -----------------------------------------------------


def _accept_all(atom: str) -> bool:
    """A permissive stand-in for the loader-grammar validator (no Portage in unit tests)."""
    return "/" in atom


def _rejecting(*bad: str) -> Callable[[str], bool]:
    def validate(atom: str) -> bool:
        return atom not in bad and "/" in atom

    return validate


def _setup(tmp_path: Path, files: dict[str, str], legacy: str | None = None) -> tuple[str, str]:
    """A directory-form configuration plus an optional legacy file; returns both paths."""
    config = tmp_path / "package.accept_keywords"
    config.mkdir()
    for name, content in files.items():
        (config / name).write_text(content, encoding="utf-8")
    legacy_path = tmp_path / "package.keywords"
    if legacy is not None:
        legacy_path.write_text(legacy, encoding="utf-8")
    return str(config), str(legacy_path)


def _apply(
    config: str,
    legacy: str,
    packages: list[str],
    keywords: list[str],
    *,
    adding: bool = True,
    accept: tuple[str, ...] = ("amd64",),
    validate: Callable[[str], bool] = _accept_all,
) -> WriteResult:
    return apply_keyword_write(
        packages,
        keywords,
        adding=adding,
        accept_keywords=accept,
        validate=validate,
        config_path=config,
        legacy_path=legacy,
    )


class TestAddEngine:
    def test_add_creates_the_category_file(self, tmp_path: Path) -> None:
        config, legacy = _setup(tmp_path, {})
        result = _apply(config, legacy, ["dev-libs/openssl"], ["~amd64"])
        assert result.status is WriteStatus.OK
        (applied,) = result.applied
        assert applied.added == ("~amd64",)
        assert (tmp_path / "package.accept_keywords" / "dev-libs").read_text() == (
            "dev-libs/openssl ~amd64\n"
        )

    def test_add_appends_tokens_in_request_order(self, tmp_path: Path) -> None:
        config, legacy = _setup(tmp_path, {"dev-libs": "dev-libs/openssl ~x86\n"})
        result = _apply(config, legacy, ["dev-libs/openssl"], ["~arm64", "~amd64"])
        (applied,) = result.applied
        assert applied.added == ("~arm64", "~amd64")
        assert (tmp_path / "package.accept_keywords" / "dev-libs").read_text() == (
            "dev-libs/openssl ~x86 ~arm64 ~amd64\n"
        )

    def test_add_is_idempotent_when_nothing_changes(self, tmp_path: Path) -> None:
        config, legacy = _setup(tmp_path, {"dev-libs": "dev-libs/openssl ~amd64\n"})
        result = _apply(config, legacy, ["dev-libs/openssl"], ["~amd64"])
        (applied,) = result.applied
        assert applied.added == ()
        assert applied.already_present == ("~amd64",)
        assert (tmp_path / "package.accept_keywords" / "dev-libs").read_text() == (
            "dev-libs/openssl ~amd64\n"
        )

    def test_add_dedupes_the_request(self, tmp_path: Path) -> None:
        config, legacy = _setup(tmp_path, {})
        result = _apply(config, legacy, ["dev-libs/openssl"], ["~x86", "~x86"])
        (applied,) = result.applied
        assert applied.added == ("~x86",)
        assert (tmp_path / "package.accept_keywords" / "dev-libs").read_text() == (
            "dev-libs/openssl ~x86\n"
        )

    def test_add_consolidates_scattered_records(self, tmp_path: Path) -> None:
        config, legacy = _setup(
            tmp_path,
            {
                "misc": "# keep me\nother/thing ~x86\ndev-libs/openssl ~amd64\n",
                "dev-libs": "dev-libs/openssl ~x86\n",
            },
        )
        result = _apply(config, legacy, ["dev-libs/openssl"], ["~arm64"])
        (applied,) = result.applied
        assert applied.added == ("~arm64",)
        # The dev-libs record IS the canonical one — it is rewritten in place;
        # only the misc record is absorbed, with its provenance.
        assert [(r.file, r.line_number) for r in applied.consolidated_from] == [
            (str(tmp_path / "package.accept_keywords" / "misc"), 3),
        ]
        misc = (tmp_path / "package.accept_keywords" / "misc").read_text()
        assert misc == "# keep me\nother/thing ~x86\n"  # comment + other atom survive
        dev_libs = (tmp_path / "package.accept_keywords" / "dev-libs").read_text()
        # Existing tokens keep their order (scan order: dev-libs before misc),
        # the requested token appends.
        assert dev_libs == "dev-libs/openssl ~x86 ~amd64 ~arm64\n"

    def test_add_drains_the_legacy_file_without_deleting_it(self, tmp_path: Path) -> None:
        config, legacy = _setup(tmp_path, {}, legacy="dev-libs/openssl ~amd64\nother/thing ~x86\n")
        result = _apply(config, legacy, ["dev-libs/openssl"], ["~arm64"])
        (applied,) = result.applied
        assert applied.added == ("~arm64",)
        assert Path(legacy).exists()  # never deleted
        assert Path(legacy).read_text() == "other/thing ~x86\n"  # restructured, not rewritten
        assert (tmp_path / "package.accept_keywords" / "dev-libs").read_text() == (
            "dev-libs/openssl ~amd64 ~arm64\n"
        )

    def test_add_carries_the_record_comment_over(self, tmp_path: Path) -> None:
        config, legacy = _setup(tmp_path, {"misc": "dev-libs/openssl ~x86 # pinned by policy\n"})
        result = _apply(config, legacy, ["dev-libs/openssl"], ["~amd64"])
        (applied,) = result.applied
        assert applied.consolidated_from  # absorbed from misc
        assert (tmp_path / "package.accept_keywords" / "dev-libs").read_text() == (
            "dev-libs/openssl ~x86 ~amd64 # pinned by policy\n"
        )

    def test_add_keeps_trailing_comment_on_rewrite(self, tmp_path: Path) -> None:
        config, legacy = _setup(tmp_path, {"dev-libs": "dev-libs/openssl ~x86 # note\n"})
        _apply(config, legacy, ["dev-libs/openssl"], ["~amd64"])
        assert (tmp_path / "package.accept_keywords" / "dev-libs").read_text() == (
            "dev-libs/openssl ~x86 ~amd64 # note\n"
        )

    def test_add_merges_duplicate_lines_in_the_canonical_file(self, tmp_path: Path) -> None:
        config, legacy = _setup(
            tmp_path,
            {"dev-libs": "dev-libs/openssl ~x86\ndev-libs/openssl ~amd64\n"},
        )
        result = _apply(config, legacy, ["dev-libs/openssl"], ["~arm64"])
        (applied,) = result.applied
        assert applied.added == ("~arm64",)
        assert len(applied.consolidated_from) == 1  # the second line absorbed
        assert (tmp_path / "package.accept_keywords" / "dev-libs").read_text() == (
            "dev-libs/openssl ~x86 ~amd64 ~arm64\n"
        )

    def test_add_materializes_a_tokenless_record_when_editing(self, tmp_path: Path) -> None:
        config, legacy = _setup(tmp_path, {"dev-libs": "dev-libs/openssl\n"})
        result = _apply(config, legacy, ["dev-libs/openssl"], ["~x86"])
        (applied,) = result.applied
        assert applied.added == ("~x86",)
        # The ~arch default (trap 32) becomes explicit once the line is edited.
        assert (tmp_path / "package.accept_keywords" / "dev-libs").read_text() == (
            "dev-libs/openssl ~amd64 ~x86\n"
        )

    def test_add_leaves_a_tokenless_record_alone_when_nothing_changes(self, tmp_path: Path) -> None:
        config, legacy = _setup(tmp_path, {"dev-libs": "dev-libs/openssl\n"})
        result = _apply(config, legacy, ["dev-libs/openssl"], ["~amd64"])
        (applied,) = result.applied
        assert applied.added == ()
        assert applied.already_present == ("~amd64",)
        assert (tmp_path / "package.accept_keywords" / "dev-libs").read_text() == (
            "dev-libs/openssl\n"
        )


class TestRemoveEngine:
    def test_remove_keeps_the_remainder(self, tmp_path: Path) -> None:
        config, legacy = _setup(tmp_path, {"dev-libs": "dev-libs/openssl ~amd64 ~x86\n"})
        result = _apply(config, legacy, ["dev-libs/openssl"], ["~amd64"], adding=False)
        (applied,) = result.applied
        assert applied.removed == ("~amd64",)
        assert (tmp_path / "package.accept_keywords" / "dev-libs").read_text() == (
            "dev-libs/openssl ~x86\n"
        )

    def test_remove_of_the_last_token_deletes_the_line(self, tmp_path: Path) -> None:
        config, legacy = _setup(
            tmp_path,
            {"dev-libs": "# policy\nsys-libs/glibc ~amd64\ndev-libs/openssl ~amd64\n"},
        )
        result = _apply(config, legacy, ["dev-libs/openssl"], ["~amd64"], adding=False)
        (applied,) = result.applied
        assert applied.removed == ("~amd64",)
        assert (tmp_path / "package.accept_keywords" / "dev-libs").read_text() == (
            "# policy\nsys-libs/glibc ~amd64\n"
        )

    def test_remove_of_an_unconfigured_atom_is_not_found(self, tmp_path: Path) -> None:
        config, legacy = _setup(tmp_path, {"dev-libs": "dev-libs/openssl ~amd64\n"})
        result = _apply(config, legacy, ["sys-apps/portage"], ["~amd64"], adding=False)
        assert result.applied == ()
        (rejected,) = result.rejected
        assert rejected.reason is Rejection.NOT_FOUND
        assert "sys-apps/portage" in rejected.detail
        assert (tmp_path / "package.accept_keywords" / "dev-libs").read_text() == (
            "dev-libs/openssl ~amd64\n"
        )

    def test_remove_of_a_token_the_records_do_not_carry(self, tmp_path: Path) -> None:
        config, legacy = _setup(tmp_path, {"dev-libs": "dev-libs/openssl ~amd64\n"})
        result = _apply(config, legacy, ["dev-libs/openssl"], ["~x86"], adding=False)
        (rejected,) = result.rejected
        assert rejected.reason is Rejection.NOT_FOUND
        assert "~amd64" in rejected.detail  # names what IS configured

    def test_remove_moves_a_surviving_remainder_to_the_canonical_file(self, tmp_path: Path) -> None:
        config, legacy = _setup(tmp_path, {"misc": "dev-libs/openssl ~amd64 ~x86\n"})
        result = _apply(config, legacy, ["dev-libs/openssl"], ["~x86"], adding=False)
        (applied,) = result.applied
        assert applied.removed == ("~x86",)
        assert [(r.file, r.line_number) for r in applied.consolidated_from] == [
            (str(tmp_path / "package.accept_keywords" / "misc"), 1)
        ]
        assert (tmp_path / "package.accept_keywords" / "misc").read_text() == ""
        assert (tmp_path / "package.accept_keywords" / "dev-libs").read_text() == (
            "dev-libs/openssl ~amd64\n"
        )

    def test_full_removal_leaves_no_record_anywhere(self, tmp_path: Path) -> None:
        config, legacy = _setup(
            tmp_path, {"misc": "dev-libs/openssl ~amd64\n"}, legacy="dev-libs/openssl ~x86\n"
        )
        result = _apply(config, legacy, ["dev-libs/openssl"], ["~amd64", "~x86"], adding=False)
        (applied,) = result.applied
        assert applied.removed == ("~amd64", "~x86")
        assert applied.consolidated_from == ()  # nothing absorbed — everything deleted
        assert (tmp_path / "package.accept_keywords" / "misc").read_text() == ""
        assert not (tmp_path / "package.accept_keywords" / "dev-libs").exists()
        assert Path(legacy).read_text() == ""
        assert Path(legacy).exists()  # the legacy file itself survives

    def test_remove_from_a_tokenless_record_uses_the_materialized_default(
        self, tmp_path: Path
    ) -> None:
        config, legacy = _setup(tmp_path, {"dev-libs": "dev-libs/openssl\n"})
        result = _apply(config, legacy, ["dev-libs/openssl"], ["~amd64"], adding=False)
        (applied,) = result.applied
        assert applied.removed == ("~amd64",)  # the ~arch default (trap 32)
        assert (tmp_path / "package.accept_keywords" / "dev-libs").read_text() == ""


class TestGateAndRefusals:
    def test_covering_wildcard_gates_add(self, tmp_path: Path) -> None:
        config, legacy = _setup(tmp_path, {"dev-ruby": "dev-ruby/* ~amd64\n"})
        result = _apply(config, legacy, ["dev-ruby/foo"], ["~amd64"])
        assert result.applied == ()
        (rejected,) = result.rejected
        assert rejected.reason is Rejection.COVERED_BY_WILDCARD
        assert rejected.covering[0].atom == "dev-ruby/*"
        assert "dev-ruby" in rejected.detail
        assert (tmp_path / "package.accept_keywords" / "dev-ruby").read_text() == (
            "dev-ruby/* ~amd64\n"
        )  # untouched
        assert not (tmp_path / "package.accept_keywords" / "dev-ruby" / "foo").exists()

    def test_covering_wildcard_gates_remove_too(self, tmp_path: Path) -> None:
        config, legacy = _setup(
            tmp_path,
            {"dev-ruby": "dev-ruby/* ~amd64\ndev-ruby/foo ~x86\n"},
        )
        result = _apply(config, legacy, ["dev-ruby/foo"], ["~amd64"], adding=False)
        assert result.applied == ()
        (rejected,) = result.rejected
        assert rejected.reason is Rejection.COVERED_BY_WILDCARD
        assert (tmp_path / "package.accept_keywords" / "dev-ruby").read_text() == (
            "dev-ruby/* ~amd64\ndev-ruby/foo ~x86\n"
        )

    def test_disjoint_wildcard_does_not_gate(self, tmp_path: Path) -> None:
        config, legacy = _setup(tmp_path, {"dev-ruby": "dev-ruby/* ~x86\n"})
        result = _apply(config, legacy, ["dev-ruby/foo"], ["~amd64"])
        assert result.rejected == ()
        (applied,) = result.applied
        assert applied.added == ("~amd64",)
        # The canonical file for dev-ruby IS the file carrying the wildcard:
        # the new record appends beside it, the wildcard line stays verbatim.
        assert (tmp_path / "package.accept_keywords" / "dev-ruby").read_text() == (
            "dev-ruby/* ~x86\ndev-ruby/foo ~amd64\n"
        )

    def test_a_tokenless_wildcard_record_gates_the_host_tokens(self, tmp_path: Path) -> None:
        # A tokenless record grants "~" + the host's ACCEPT_KEYWORDS (trap
        # 32); the gate must materialise them exactly like the merge logic,
        # or the redundant per-package write slips through.
        config, legacy = _setup(tmp_path, {"dev-ruby": "dev-ruby/*\n"})
        result = _apply(config, legacy, ["dev-ruby/foo"], ["~amd64"])
        assert result.applied == ()
        (rejected,) = result.rejected
        assert rejected.reason is Rejection.COVERED_BY_WILDCARD
        assert rejected.covering[0].atom == "dev-ruby/*"
        assert (tmp_path / "package.accept_keywords" / "dev-ruby").read_text() == (
            "dev-ruby/*\n"
        )  # untouched

    def test_a_tokenless_wildcard_record_gates_only_the_host_tokens(self, tmp_path: Path) -> None:
        config, legacy = _setup(tmp_path, {"dev-ruby": "dev-ruby/*\n"})
        result = _apply(config, legacy, ["dev-ruby/foo"], ["~amd64"], accept=("x86",))
        assert result.rejected == ()
        (applied,) = result.applied
        assert applied.added == ("~amd64",)

    def test_wildcard_input_is_refused_per_package(self, tmp_path: Path) -> None:
        config, legacy = _setup(tmp_path, {})
        result = _apply(config, legacy, ["dev-libs/*", "dev-libs/openssl"], ["~amd64"])
        assert len(result.applied) == 1
        (rejected,) = result.rejected
        assert rejected.reason is Rejection.CATEGORY_WILDCARD_UNSUPPORTED
        assert "once per package" in rejected.detail

    def test_invalid_atom_is_refused_per_package(self, tmp_path: Path) -> None:
        config, legacy = _setup(tmp_path, {})
        result = _apply(
            config,
            legacy,
            ["cat/bad-atom", "dev-libs/openssl"],
            ["~amd64"],
            validate=_rejecting("cat/bad-atom"),
        )
        assert len(result.applied) == 1
        (rejected,) = result.rejected
        assert rejected.reason is Rejection.INVALID_ATOM

    def test_empty_parameters_short_circuit(self, tmp_path: Path) -> None:
        config, legacy = _setup(tmp_path, {})
        result = _apply(config, legacy, [], ["~amd64"])
        assert result.status is WriteStatus.EMPTY_PARAMETER
        assert "packages" in (result.reason or "")
        result = _apply(config, legacy, ["dev-libs/openssl"], [])
        assert result.status is WriteStatus.EMPTY_PARAMETER
        assert "keywords" in (result.reason or "")

    def test_invalid_keyword_is_call_level(self, tmp_path: Path) -> None:
        config, legacy = _setup(tmp_path, {})
        result = _apply(config, legacy, ["dev-libs/openssl"], ["~amd64", "no~pe"])
        assert result.status is WriteStatus.INVALID_KEYWORD
        assert "no~pe" in (result.reason or "")
        assert list(tmp_path.joinpath("package.accept_keywords").iterdir()) == []


class TestEngineExecution:
    def test_one_write_per_file_for_a_batch(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config, legacy = _setup(tmp_path, {})
        written: list[str] = []
        real_write = portage_keywords._write_atomic

        def counting_write(path: str, text: str) -> None:
            written.append(path)
            real_write(path, text)

        monkeypatch.setattr(portage_keywords, "_write_atomic", counting_write)
        _apply(config, legacy, ["dev-libs/openssl", "dev-libs/zlib"], ["~amd64"])
        assert written == [os.path.join(config, "dev-libs")]

    def test_a_failing_write_leaves_other_files_consistent(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config, legacy = _setup(tmp_path, {})
        real_write = portage_keywords._write_atomic

        def failing_write(path: str, text: str) -> None:
            if path.endswith("zzz-category"):
                raise OSError("disk on fire")
            real_write(path, text)

        monkeypatch.setattr(portage_keywords, "_write_atomic", failing_write)
        with pytest.raises(OSError, match="disk on fire"):
            _apply(config, legacy, ["aaa-category/pkg-a", "zzz-category/pkg-b"], ["~amd64"])
        # The first file (sorted first) is written and consistent; the second never is.
        assert (tmp_path / "package.accept_keywords" / "aaa-category").read_text() == (
            "aaa-category/pkg-a ~amd64\n"
        )
        assert not (tmp_path / "package.accept_keywords" / "zzz-category").exists()

    def test_retry_after_a_partial_failure_converges(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config, legacy = _setup(tmp_path, {})
        real_write = portage_keywords._write_atomic

        def failing_write(path: str, text: str) -> None:
            if path.endswith("zzz-category"):
                raise OSError("disk on fire")
            real_write(path, text)

        monkeypatch.setattr(portage_keywords, "_write_atomic", failing_write)
        with pytest.raises(OSError):
            _apply(config, legacy, ["aaa-category/pkg-a", "zzz-category/pkg-b"], ["~amd64"])
        monkeypatch.setattr(portage_keywords, "_write_atomic", real_write)
        result = _apply(config, legacy, ["aaa-category/pkg-a", "zzz-category/pkg-b"], ["~amd64"])
        assert result.status is WriteStatus.OK
        (applied,) = [a for a in result.applied if a.atom == "aaa-category/pkg-a"]
        assert applied.already_present == ("~amd64",)  # converged, not duplicated
        assert (tmp_path / "package.accept_keywords" / "aaa-category").read_text() == (
            "aaa-category/pkg-a ~amd64\n"
        )
        assert (tmp_path / "package.accept_keywords" / "zzz-category").read_text() == (
            "zzz-category/pkg-b ~amd64\n"
        )

    def test_duplicate_packages_collapse(self, tmp_path: Path) -> None:
        config, legacy = _setup(tmp_path, {})
        result = _apply(config, legacy, ["dev-libs/openssl", "dev-libs/openssl"], ["~amd64"])
        assert len(result.applied) == 1
        assert (tmp_path / "package.accept_keywords" / "dev-libs").read_text() == (
            "dev-libs/openssl ~amd64\n"
        )


def test_config_form_is_constructible() -> None:
    form = ConfigForm(path="/p", kind=ConfigKind.ABSENT, records=())
    assert form.kind is ConfigKind.ABSENT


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


def test_build_config_atom_validator_warns_on_drift(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _atom(that: str, **kwargs: object) -> None:
        raise TypeError("Atom signature changed")

    _install_fake_atom(monkeypatch, _atom)
    validate = portage_keywords.build_config_atom_validator()

    with caplog.at_level("WARNING", logger="mcp_gentoo.portage_keywords"):
        assert validate("dev-libs/libbsd") is False

    assert "portage API drift suspected" in caplog.text
    assert "TypeError" in caplog.text
    assert "portage_keywords.build_config_atom_validator/Atom" in caplog.text


def test_build_config_atom_validator_stays_quiet_on_refusals(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _atom(that: str, **kwargs: object) -> None:
        raise ValueError("invalid atom")

    _install_fake_atom(monkeypatch, _atom)
    validate = portage_keywords.build_config_atom_validator()

    with caplog.at_level("WARNING", logger="mcp_gentoo.portage_keywords"):
        assert validate("dev-libs/*") is False

    assert caplog.text == ""
