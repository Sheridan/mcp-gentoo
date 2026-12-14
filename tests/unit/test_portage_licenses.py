"""Unit tests for the license adapter (:mod:`mcp_gentoo.portage_licenses`).

The write engine is pure filesystem logic over the scanned records — the atom
validator is injected and the path is explicit, so every test here runs
against ``tmp_path`` fixtures with no Portage import; the boundary audit in
``test_portage_boundary.py`` enforces the same rule for the whole unit suite.
The listing tests redirect the config root with ``MCP_GENTOO_PORTAGE_CONFIG_ROOT``
and swap the validator for a fake. Real-Portage behaviour — the loader's own
view of a written configuration, the accept algebra against a live
``LicenseManager``, the group expansion — lives in ``tests/integration``.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from mcp_gentoo import portage_licenses
from mcp_gentoo.portage_licenses import (
    ConfiguredLicense,
    ListStatus,
    WriteStatus,
    accepted_licenses,
    apply_license_write,
    is_valid_license_token,
    judge_atom,
    list_configured,
    opposite_token,
    scan_license_names,
    target_token,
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


def _setup(tmp_path: Path, files: dict[str, str | list[str]] | None = None) -> str:
    """A directory-form ``package.license``; returns the path.

    A list value is joined with newlines (one record per line) for readability.
    """
    root = tmp_path / "package.license"
    root.mkdir()
    for name, content in (files or {}).items():
        if isinstance(content, list):
            content = "\n".join(content) + "\n"
        (root / name).write_text(content, encoding="utf-8")
    return str(root)


def _records(root: str) -> dict[str, list[str]]:
    """The directory-form configuration as ``{filename: [lines]}``."""
    out: dict[str, list[str]] = {}
    for entry in sorted(Path(root).iterdir()):
        if entry.is_file():
            out[entry.name] = entry.read_text(encoding="utf-8").splitlines()
    return out


def _provenance(records) -> list[tuple[str, int, str, tuple[str, ...]]]:
    """(file, line, atom, tokens) tuples for comparing consolidation sources."""
    return [(Path(r.file).name, r.line_number, r.atom, r.tokens) for r in records]


# --- The token grammar and the two-state helpers --------------------------------------


class TestTokenGrammar:
    @pytest.mark.parametrize(
        "token",
        ["GPL-2", "Apache-2.0", "MIT", "@FREE", "@GPL-COMPATIBLE", "*", "-GPL-2", "-@FREE", "-*"],
    )
    def test_valid_tokens(self, token: str) -> None:
        assert is_valid_license_token(token)

    @pytest.mark.parametrize("token", ["", "GPL 2", "@", "-", "GPL-2 ", "GPL\t2", "GPL/2"])
    def test_invalid_tokens(self, token: str) -> None:
        assert not is_valid_license_token(token)


class TestOppositeToken:
    def test_bare_and_negated_flip(self) -> None:
        assert opposite_token("GPL-2") == "-GPL-2"
        assert opposite_token("-GPL-2") == "GPL-2"
        assert opposite_token("@FREE") == "-@FREE"
        assert opposite_token("-@FREE") == "@FREE"
        assert opposite_token("*") == "-*"
        assert opposite_token("-*") == "*"

    def test_flip_is_an_involution(self) -> None:
        for token in ["GPL-2", "-GPL-2", "@FREE", "-@FREE", "*", "-*"]:
            assert opposite_token(opposite_token(token)) == token


class TestTargetToken:
    def test_accept_records_the_bare_form(self) -> None:
        assert target_token("GPL-2", group=False, accepting=True) == "GPL-2"
        assert target_token("FREE", group=True, accepting=True) == "@FREE"

    def test_decline_records_the_negated_form(self) -> None:
        assert target_token("GPL-2", group=False, accepting=False) == "-GPL-2"
        assert target_token("FREE", group=True, accepting=False) == "-@FREE"


# --- The input policy -----------------------------------------------------------------


class TestJudgeAtom:
    def test_wildcards_are_valid_targets_for_licenses(self) -> None:
        # Unlike the keyword and masking families, the license family accepts
        # */* and cat/* as first-class targets (trap 44).
        assert judge_atom("*/*", _accept_all) is None
        assert judge_atom("dev-libs/*", _accept_all) is None
        assert judge_atom("dev-libs/openssl", _accept_all) is None

    def test_malformed_atom_is_refused(self) -> None:
        assert judge_atom("barecpv", _accept_all) is WriteStatus.INVALID_ATOM
        assert judge_atom("", _rejecting()) is WriteStatus.INVALID_ATOM


# --- The write engine: the definite two-state rule ------------------------------------


class TestApplyLicenseWrite:
    def test_accept_records_a_new_license(self, tmp_path: Path) -> None:
        root = _setup(tmp_path)
        result = apply_license_write("*/*", "GPL-2", validate=_accept_all, config_path=root)
        assert result.status is WriteStatus.OK
        assert result.added
        assert not result.already_present
        assert _records(root) == {"*": ["*/* GPL-2"]}

    def test_decline_records_the_negated_token(self, tmp_path: Path) -> None:
        root = _setup(tmp_path)
        result = apply_license_write("*/*", "-GPL-2", validate=_accept_all, config_path=root)
        assert result.status is WriteStatus.OK
        assert result.added
        assert _records(root) == {"*": ["*/* -GPL-2"]}

    def test_accept_over_decline_flips_the_record(self, tmp_path: Path) -> None:
        root = _setup(tmp_path, {"*": ["*/* -GPL-2 MIT"]})
        result = apply_license_write("*/*", "GPL-2", validate=_accept_all, config_path=root)
        assert result.status is WriteStatus.OK
        assert result.added  # the bare form was not present
        # The negated form is gone, the bare form is present, MIT survives.
        assert _records(root) == {"*": ["*/* MIT GPL-2"]}

    def test_decline_over_accept_flips_the_record(self, tmp_path: Path) -> None:
        root = _setup(tmp_path, {"*": ["*/* GPL-2 MIT"]})
        result = apply_license_write("*/*", "-GPL-2", validate=_accept_all, config_path=root)
        assert result.status is WriteStatus.OK
        assert result.added
        assert _records(root) == {"*": ["*/* MIT -GPL-2"]}

    def test_already_present_is_a_no_op(self, tmp_path: Path) -> None:
        root = _setup(tmp_path, {"*": ["*/* GPL-2 MIT"]})
        before = _records(root)
        result = apply_license_write("*/*", "GPL-2", validate=_accept_all, config_path=root)
        assert result.status is WriteStatus.OK
        assert result.already_present
        assert not result.added
        assert _records(root) == before  # nothing written

    def test_already_present_still_removes_a_scattered_opposite(self, tmp_path: Path) -> None:
        root = _setup(
            tmp_path,
            {"*": ["*/* GPL-2"], "misc": ["*/* -GPL-2"]},
        )
        result = apply_license_write("*/*", "GPL-2", validate=_accept_all, config_path=root)
        assert result.status is WriteStatus.OK
        assert result.already_present  # the bare form was already recorded
        # The scattered negated record is absorbed (its file empties but is
        # never deleted) and the opposite removed.
        assert _records(root) == {"*": ["*/* GPL-2"], "misc": []}
        assert _provenance(result.removed_opposite) == [("misc", 1, "*/*", ("-GPL-2",))]

    def test_round_trip_converges(self, tmp_path: Path) -> None:
        root = _setup(tmp_path)
        atom = "dev-libs/openssl"
        # accept -> decline -> accept, each step leaving exactly one record.
        apply_license_write(atom, "GPL-2", validate=_accept_all, config_path=root)
        assert _records(root) == {"dev-libs": ["dev-libs/openssl GPL-2"]}
        apply_license_write(atom, "-GPL-2", validate=_accept_all, config_path=root)
        assert _records(root) == {"dev-libs": ["dev-libs/openssl -GPL-2"]}
        apply_license_write(atom, "GPL-2", validate=_accept_all, config_path=root)
        assert _records(root) == {"dev-libs": ["dev-libs/openssl GPL-2"]}

    def test_scattered_records_consolidate_into_the_canonical(self, tmp_path: Path) -> None:
        root = _setup(
            tmp_path,
            {"dev-libs": ["dev-libs/openssl GPL-2"], "other": ["dev-libs/openssl MIT"]},
        )
        result = apply_license_write(
            "dev-libs/openssl", "Apache-2.0", validate=_accept_all, config_path=root
        )
        assert result.status is WriteStatus.OK
        assert result.added
        # Both records merge into the canonical category file; the scattered
        # source empties but is never deleted.
        assert _records(root) == {
            "dev-libs": ["dev-libs/openssl GPL-2 MIT Apache-2.0"],
            "other": [],
        }
        assert ("other", 1, "dev-libs/openssl", ("MIT",)) in [
            (Path(r.file).name, r.line_number, r.atom, r.tokens) for r in result.consolidated_from
        ]

    def test_other_atoms_are_left_alone(self, tmp_path: Path) -> None:
        root = _setup(
            tmp_path,
            {"*": ["*/* GPL-2"], "dev-libs": ["dev-libs/openssl MIT"]},
        )
        apply_license_write("*/*", "Apache-2.0", validate=_accept_all, config_path=root)
        assert _records(root) == {
            "*": ["*/* GPL-2 Apache-2.0"],
            "dev-libs": ["dev-libs/openssl MIT"],
        }

    def test_invalid_atom_writes_nothing(self, tmp_path: Path) -> None:
        root = _setup(tmp_path, {"*": ["*/* GPL-2"]})
        before = _records(root)
        result = apply_license_write("barecpv", "GPL-2", validate=_rejecting(), config_path=root)
        assert result.status is WriteStatus.INVALID_ATOM
        assert result.reason
        assert _records(root) == before

    def test_comments_and_blank_lines_survive(self, tmp_path: Path) -> None:
        root = _setup(
            tmp_path,
            {"*": ["# a comment", "", "*/* GPL-2", "# trailing"]},
        )
        apply_license_write("*/*", "MIT", validate=_accept_all, config_path=root)
        lines = _records(root)["*"]
        assert "# a comment" in lines
        assert "# trailing" in lines
        assert any(line.startswith("*/* ") and "MIT" in line for line in lines)

    def test_mid_write_failure_leaves_a_consistent_state(self, tmp_path: Path, monkeypatch) -> None:
        # Two files are touched: the canonical and a scattered source. Failing
        # the second write must not corrupt the first — each file is atomic.
        root = _setup(
            tmp_path,
            {"dev-libs": ["dev-libs/openssl GPL-2"], "aaa-other": ["dev-libs/openssl MIT"]},
        )
        calls = {"n": 0}
        real_write = portage_licenses._write_atomic

        def flaky(path: str, text: str) -> None:
            calls["n"] += 1
            if calls["n"] > 1:
                raise OSError("injected failure")
            real_write(path, text)

        monkeypatch.setattr(portage_licenses, "_write_atomic", flaky)
        with pytest.raises(OSError):
            apply_license_write(
                "dev-libs/openssl", "Apache-2.0", validate=_accept_all, config_path=root
            )
        # The first file was written atomically; the second is untouched.
        assert _records(root)["dev-libs"] == ["dev-libs/openssl GPL-2"]


# --- The migration: the license family's wildcard seam --------------------------------


class TestMigrationAllowsWildcards:
    """The license family migrates ``*/*`` and ``cat/*`` records instead of gating.

    The host's ``package.license`` is a single file carrying ``*/* *`` (trap
    47): for licenses the wildcard is a first-class target, so the conversion
    splits it into its category file rather than blocking — the keyword and
    masking families gate on exactly this shape.
    """

    def test_wildcard_record_migrates_into_its_category_file(self, tmp_path: Path) -> None:
        path = tmp_path / "package.license"
        path.write_text("*/* *\n", encoding="utf-8")
        block = portage_licenses.ensure_directory_form(
            str(path),
            _accept_all,
            write_atomic=portage_licenses._write_atomic,
            allow_wildcards=True,
        )
        assert block is None  # the gate never fires for licenses
        assert path.is_dir()
        assert (path / "*").read_text(encoding="utf-8") == "*/* *\n"

    def test_mixed_records_split_by_category(self, tmp_path: Path) -> None:
        path = tmp_path / "package.license"
        path.write_text("*/* GPL-2\ndev-libs/openssl MIT\ncat/* BSD\n", encoding="utf-8")
        block = portage_licenses.ensure_directory_form(
            str(path),
            _accept_all,
            write_atomic=portage_licenses._write_atomic,
            allow_wildcards=True,
        )
        assert block is None
        assert path.is_dir()
        # Each wildcard record lands in its own category file: */* -> "*",
        # cat/* -> "cat" (the category part of the atom).
        assert (path / "*").read_text(encoding="utf-8") == "*/* GPL-2\n"
        assert (path / "cat").read_text(encoding="utf-8") == "cat/* BSD\n"
        assert (path / "dev-libs").read_text(encoding="utf-8") == "dev-libs/openssl MIT\n"

    def test_the_default_still_gates_wildcards(self, tmp_path: Path) -> None:
        # Backward compatibility: the keyword/masking families (allow_wildcards
        # default False) still block on a wildcard record.
        path = tmp_path / "package.mask"
        path.write_text("dev-libs/* ~arch\n", encoding="utf-8")
        block = portage_licenses.ensure_directory_form(
            str(path), _accept_all, write_atomic=portage_licenses._write_atomic
        )
        assert block is not None  # gated, as before
        assert path.is_file()  # untouched


# --- The listing ----------------------------------------------------------------------


class TestListConfigured:
    @pytest.fixture
    def config_root(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        root = tmp_path / "config"
        (root / "etc" / "portage").mkdir(parents=True)
        monkeypatch.setenv("MCP_GENTOO_PORTAGE_CONFIG_ROOT", str(root))
        monkeypatch.setattr(portage_licenses, "build_config_atom_validator", lambda: _accept_all)
        return root

    def test_lists_every_record(self, config_root: Path) -> None:
        lic = config_root / "etc" / "portage" / "package.license"
        lic.mkdir()
        (lic / "*").write_text("*/* GPL-2 MIT\n", encoding="utf-8")
        (lic / "dev-libs").write_text("dev-libs/openssl -GPL-3\n", encoding="utf-8")
        result = list_configured()
        assert result.status is ListStatus.OK
        assert {e.atom: e.tokens for e in result.entries} == {
            "*/*": ("GPL-2", "MIT"),
            "dev-libs/openssl": ("-GPL-3",),
        }

    def test_absent_configuration_is_an_empty_success(self, config_root: Path) -> None:
        result = list_configured()
        assert result.status is ListStatus.OK
        assert result.entries == ()

    def test_single_file_form_is_listed_untouched(self, config_root: Path) -> None:
        lic = config_root / "etc" / "portage" / "package.license"
        lic.write_text("*/* GPL-2\n", encoding="utf-8")
        result = list_configured()
        assert result.status is ListStatus.OK
        assert result.entries == (ConfiguredLicense("*/*", ("GPL-2",)),)
        assert lic.is_file()  # not migrated by a read

    def test_category_filter(self, config_root: Path) -> None:
        lic = config_root / "etc" / "portage" / "package.license"
        lic.mkdir()
        (lic / "*").write_text("*/* GPL-2\n", encoding="utf-8")
        (lic / "dev-libs").write_text("dev-libs/openssl MIT\n", encoding="utf-8")
        result = list_configured("dev-libs/*")
        assert [e.atom for e in result.entries] == ["dev-libs/openssl"]

    def test_exact_atom_filter(self, config_root: Path) -> None:
        lic = config_root / "etc" / "portage" / "package.license"
        lic.mkdir()
        (lic / "dev-libs").write_text("dev-libs/openssl MIT\ndev-libs/zlib BSD\n", encoding="utf-8")
        result = list_configured("dev-libs/openssl")
        assert [e.atom for e in result.entries] == ["dev-libs/openssl"]

    def test_invalid_filter_is_refused(self, config_root: Path) -> None:
        result = list_configured("barecpv")
        assert result.status is ListStatus.INVALID_ATOM
        assert result.reason


# --- Repository discovery -------------------------------------------------------------


class TestScanLicenseNames:
    def test_merges_across_repositories(self, tmp_path: Path) -> None:
        repo_a = tmp_path / "a"
        repo_b = tmp_path / "b"
        (repo_a / "licenses").mkdir(parents=True)
        (repo_b / "licenses").mkdir(parents=True)
        (repo_a / "licenses" / "GPL-2").write_text("text", encoding="utf-8")
        (repo_a / "licenses" / "MIT").write_text("text", encoding="utf-8")
        (repo_b / "licenses" / "GPL-2").write_text("text", encoding="utf-8")
        (repo_b / "licenses" / "Custom").write_text("text", encoding="utf-8")
        assert scan_license_names([str(repo_a), str(repo_b)]) == frozenset(
            {"GPL-2", "MIT", "Custom"}
        )

    def test_absent_licenses_dir_contributes_nothing(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        assert scan_license_names([str(repo)]) == frozenset()

    def test_subdirectories_are_not_license_names(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        (repo / "licenses" / "subdir").mkdir(parents=True)
        (repo / "licenses" / "GPL-2").write_text("text", encoding="utf-8")
        assert scan_license_names([str(repo)]) == frozenset({"GPL-2"})


# --- The group wiring: the merged view off the settings snapshot ----------------------


class TestMergedGroups:
    """``_merged_groups`` reads Portage's own merged view (trap 46).

    The merge itself is ``LicenseManager``'s; what the adapter owns is reading
    it off the snapshot defensively — a settings without a license manager, or
    a manager without groups, degrades to an empty view rather than failing.
    """

    def test_extracts_the_groups_as_tuples(self) -> None:
        class _FakeLM:
            _license_groups = {
                "FREE": frozenset({"@FREE-SOFTWARE", "MIT"}),
                "EULA": frozenset({"X"}),
            }

        class _FakeSettings:
            _license_manager = _FakeLM()

        result = portage_licenses._merged_groups(_FakeSettings())
        # The members arrive as tuples; a frozenset's order is not deterministic,
        # so compare each group's members as a set.
        assert set(result) == {"FREE", "EULA"}
        assert set(result["FREE"]) == {"@FREE-SOFTWARE", "MIT"}
        assert result["EULA"] == ("X",)
        assert all(isinstance(value, tuple) for value in result.values())

    def test_a_settings_without_a_license_manager_yields_empty(self) -> None:
        class _FakeSettings:
            pass

        assert portage_licenses._merged_groups(_FakeSettings()) == {}

    def test_a_manager_without_groups_yields_empty(self) -> None:
        class _FakeLM:
            _license_groups = None

        class _FakeSettings:
            _license_manager = _FakeLM()

        assert portage_licenses._merged_groups(_FakeSettings()) == {}


# --- The acceptance algebra -----------------------------------------------------------


class TestAcceptedLicenses:
    inventory = frozenset({"GPL-2", "MIT", "Apache-2.0", "BSD"})

    def test_star_accepts_the_whole_inventory(self) -> None:
        assert accepted_licenses(self.inventory, ["*"]) == self.inventory

    def test_neg_star_accepts_nothing(self) -> None:
        assert accepted_licenses(self.inventory, ["-*"]) == frozenset()

    def test_explicit_tokens(self) -> None:
        assert accepted_licenses(self.inventory, ["GPL-2", "MIT"]) == {"GPL-2", "MIT"}

    def test_star_minus_one(self) -> None:
        assert accepted_licenses(self.inventory, ["*", "-MIT"]) == {
            "GPL-2",
            "Apache-2.0",
            "BSD",
        }

    def test_order_matters_like_portage(self) -> None:
        # A negation before the star clears nothing; the star then accepts all.
        assert accepted_licenses(self.inventory, ["-GPL-2", "*"]) == self.inventory
        # The star then the negation removes the one.
        assert accepted_licenses(self.inventory, ["*", "-GPL-2"]) == self.inventory - {"GPL-2"}

    def test_a_token_outside_the_inventory_is_irrelevant(self) -> None:
        assert accepted_licenses(self.inventory, ["GPL-2", "NOT-A-LICENSE"]) == {"GPL-2"}
