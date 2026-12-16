"""Unit tests for the env-configuration adapter (:mod:`mcp_gentoo.portage_env`).

The read core is pure filesystem logic over the scanned records — the atom
validator is injected and the paths come from ``MCP_GENTOO_PORTAGE_CONFIG_ROOT``
— so every test here runs against ``tmp_path`` fixtures with no Portage import;
the boundary audit in ``test_portage_boundary.py`` enforces the same rule for the
whole unit suite. Real-Portage behaviour — the loader's own merge of a written
configuration, the ``ordered_by_atom_specificity`` match, the USE-bracket
refusal — lives in ``tests/integration``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from mcp_gentoo import portage_env
from mcp_gentoo.config_files import ConfigRecord
from mcp_gentoo.portage_env import (
    InspectStatus,
    ListStatus,
    Rejection,
    WriteStatus,
    apply_env_write,
    default_env_dir,
    default_package_env_path,
    inspect_env,
    list_configured_envs,
)


def _accept_all(atom: str) -> bool:
    """A permissive stand-in for the loader-grammar validator (no Portage in unit tests)."""
    return "/" in atom


@pytest.fixture
def config_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An isolated config root with a fake validator — the listing's test bed."""
    root = tmp_path / "config"
    (root / "etc" / "portage").mkdir(parents=True)
    monkeypatch.setenv("MCP_GENTOO_PORTAGE_CONFIG_ROOT", str(root))
    # The factory returns the validator — patch the factory, not the validator.
    monkeypatch.setattr(portage_env, "build_env_atom_validator", lambda: _accept_all)
    return root


def _package_env(root: Path, files: dict[str, str]) -> None:
    """Create the directory-form ``package.env`` with the given files."""
    penv = root / "etc" / "portage" / "package.env"
    penv.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (penv / name).write_text(content, encoding="utf-8")


def _env_file(root: Path, name: str, content: str = 'CFLAGS="-O2"\n') -> None:
    """Create one env file under the env directory."""
    env_dir = root / "etc" / "portage" / "env"
    env_dir.mkdir(parents=True, exist_ok=True)
    (env_dir / name).write_text(content, encoding="utf-8")


class TestPaths:
    def test_paths_honour_the_config_root(self, config_root: Path) -> None:
        assert default_package_env_path() == str(config_root / "etc" / "portage" / "package.env")
        assert default_env_dir() == str(config_root / "etc" / "portage" / "env")


class TestListBothSides:
    def test_lists_env_files_and_records(self, config_root: Path) -> None:
        _package_env(config_root, {"numpy": "dev-python/numpy lto.conf\n"})
        _env_file(config_root, "lto.conf")
        result = list_configured_envs()
        assert result.status is ListStatus.OK
        assert len(result.env_files) == 1
        (entry,) = result.env_files
        assert entry.name == "lto.conf"
        assert entry.referenced_by == ("dev-python/numpy",)
        assert entry.orphan is False
        assert len(result.records) == 1
        (rec,) = result.records
        assert rec.atom == "dev-python/numpy"
        assert rec.envs == ("lto.conf",)
        assert rec.dangling is False
        assert rec.line_number == 1

    def test_single_file_package_env_is_listed(self, config_root: Path) -> None:
        penv = config_root / "etc" / "portage" / "package.env"
        penv.write_text("dev-python/numpy lto.conf\n", encoding="utf-8")
        _env_file(config_root, "lto.conf")
        result = list_configured_envs()
        assert result.status is ListStatus.OK
        assert len(result.records) == 1
        assert result.records[0].atom == "dev-python/numpy"

    def test_absent_config_is_a_successful_empty_result(self, config_root: Path) -> None:
        result = list_configured_envs()
        assert result.status is ListStatus.OK
        assert result.env_files == ()
        assert result.records == ()


class TestDanglingAndOrphan:
    def test_a_record_naming_a_missing_env_file_is_dangling(self, config_root: Path) -> None:
        _package_env(config_root, {"numpy": "dev-python/numpy missing.conf\n"})
        result = list_configured_envs()
        (rec,) = result.records
        assert rec.dangling is True

    def test_an_unreferenced_env_file_is_orphan(self, config_root: Path) -> None:
        _package_env(config_root, {"numpy": "dev-python/numpy lto.conf\n"})
        _env_file(config_root, "lto.conf")
        _env_file(config_root, "unused.conf")
        result = list_configured_envs()
        by_name = {e.name: e for e in result.env_files}
        assert by_name["lto.conf"].orphan is False
        assert by_name["unused.conf"].orphan is True
        assert by_name["unused.conf"].referenced_by == ()

    def test_referenced_by_collects_every_atom(self, config_root: Path) -> None:
        _package_env(
            config_root, {"a": "dev-python/numpy lto.conf\n", "b": "sci-libs/fftw lto.conf\n"}
        )
        _env_file(config_root, "lto.conf")
        result = list_configured_envs()
        (entry,) = result.env_files
        assert set(entry.referenced_by) == {"dev-python/numpy", "sci-libs/fftw"}
        assert entry.orphan is False


class TestAtomFilter:
    def test_omitted_filter_lists_every_record(self, config_root: Path) -> None:
        _package_env(
            config_root, {"a": "dev-python/numpy lto.conf\n", "b": "sci-libs/fftw lto.conf\n"}
        )
        result = list_configured_envs()
        assert len(result.records) == 2

    def test_category_filter_narrows_the_records(self, config_root: Path) -> None:
        _package_env(
            config_root, {"a": "dev-python/numpy lto.conf\n", "b": "sci-libs/fftw lto.conf\n"}
        )
        result = list_configured_envs("dev-python/*")
        assert [r.atom for r in result.records] == ["dev-python/numpy"]

    def test_exact_atom_filter_narrows_the_records(self, config_root: Path) -> None:
        _package_env(
            config_root, {"a": "dev-python/numpy lto.conf\n", "b": "sci-libs/fftw lto.conf\n"}
        )
        result = list_configured_envs("sci-libs/fftw")
        assert [r.atom for r in result.records] == ["sci-libs/fftw"]

    def test_global_wildcard_filter_lists_everything(self, config_root: Path) -> None:
        _package_env(
            config_root, {"a": "dev-python/numpy lto.conf\n", "b": "sci-libs/fftw lto.conf\n"}
        )
        result = list_configured_envs("*/*")
        assert len(result.records) == 2

    def test_a_hand_written_wildcard_record_is_listed(self, config_root: Path) -> None:
        _package_env(config_root, {"a": "dev-libs/* lto.conf\n"})
        result = list_configured_envs()
        assert [r.atom for r in result.records] == ["dev-libs/*"]

    def test_an_invalid_filter_is_rejected(self, config_root: Path) -> None:
        result = list_configured_envs("not-an-atom")
        assert result.status is ListStatus.INVALID_ATOM
        assert result.reason is not None

    def test_the_filter_does_not_narrow_the_env_files_side(self, config_root: Path) -> None:
        _package_env(config_root, {"a": "dev-python/numpy lto.conf\n"})
        _env_file(config_root, "lto.conf")
        _env_file(config_root, "unused.conf")
        result = list_configured_envs("sci-libs/fftw")
        # No record matches, but the full env-file side is still reported.
        assert result.records == ()
        assert len(result.env_files) == 2


class TestInspectEnv:
    def test_referencing_atoms_are_reported(self, config_root: Path) -> None:
        _package_env(config_root, {"a": "dev-python/numpy lto.conf\n"})
        _env_file(config_root, "lto.conf")
        result = inspect_env("lto.conf")
        assert result.status is InspectStatus.OK
        assert result.file_exists is True
        assert result.file_path == str(config_root / "etc" / "portage" / "env" / "lto.conf")
        assert len(result.referencing) == 1
        (ref,) = result.referencing
        assert ref.atom == "dev-python/numpy"
        assert ref.envs == ("lto.conf",)
        assert ref.line_number == 1

    def test_the_full_env_list_gives_application_order_context(self, config_root: Path) -> None:
        _package_env(config_root, {"a": "dev-python/numpy lto.conf no-march.conf\n"})
        (ref,) = inspect_env("lto.conf").referencing
        assert ref.envs == ("lto.conf", "no-march.conf")

    def test_an_existing_file_with_no_references(self, config_root: Path) -> None:
        _env_file(config_root, "unused.conf")
        result = inspect_env("unused.conf")
        assert result.status is InspectStatus.OK
        assert result.file_exists is True
        assert result.referencing == ()

    def test_a_referenced_but_missing_file_is_dangling(self, config_root: Path) -> None:
        _package_env(config_root, {"a": "dev-python/numpy missing.conf\n"})
        result = inspect_env("missing.conf")
        assert result.status is InspectStatus.OK
        assert result.file_exists is False
        assert len(result.referencing) == 1

    def test_an_unknown_env_is_not_found(self, config_root: Path) -> None:
        result = inspect_env("nosuch.conf")
        assert result.status is InspectStatus.NOT_FOUND
        assert result.reason is not None

    def test_every_referencing_atom_is_reported(self, config_root: Path) -> None:
        _package_env(
            config_root,
            {"a": "dev-python/numpy lto.conf\n", "b": "sci-libs/fftw lto.conf\n"},
        )
        result = inspect_env("lto.conf")
        assert {r.atom for r in result.referencing} == {"dev-python/numpy", "sci-libs/fftw"}

    def test_a_name_escaping_the_env_dir_is_not_found(self, config_root: Path) -> None:
        _env_file(config_root, "lto.conf")
        result = inspect_env("../etc/passwd")
        assert result.status is InspectStatus.NOT_FOUND
        assert result.file_exists is False


class TestSearchRecords:
    """``search_records`` — the env scope of ``search_packages``: a pure,
    read-only scan matching the optional pattern against each loader-valid
    record's atom or env names. The atom is reported as written, never
    expanded into the tree."""

    def test_an_omitted_pattern_lists_every_record(self, config_root: Path) -> None:
        _package_env(
            config_root,
            {"a": "dev-python/numpy lto.conf\n", "b": "sci-libs/fftw native-flags.conf\n"},
        )
        results = portage_env.search_records(None)
        assert {r.atom for r in results} == {"dev-python/numpy", "sci-libs/fftw"}

    def test_a_pattern_matching_an_atom_reports_the_record(self, config_root: Path) -> None:
        _package_env(
            config_root,
            {"a": "dev-python/numpy lto.conf\n", "b": "sci-libs/fftw native-flags.conf\n"},
        )
        results = portage_env.search_records(re.compile("numpy"))
        assert [r.atom for r in results] == ["dev-python/numpy"]
        (rec,) = results
        assert rec.envs == ("lto.conf",)

    def test_a_pattern_matching_an_env_name_reports_the_record(self, config_root: Path) -> None:
        _package_env(
            config_root,
            {"a": "dev-python/numpy lto.conf\n", "b": "sci-libs/fftw native-flags.conf\n"},
        )
        results = portage_env.search_records(re.compile("lto"))
        assert [r.atom for r in results] == ["dev-python/numpy"]

    def test_a_wildcard_record_is_reported_like_any_other(self, config_root: Path) -> None:
        _package_env(config_root, {"a": "cat/* wildcard.conf\n"})
        results = portage_env.search_records(re.compile("wildcard"))
        assert [r.atom for r in results] == ["cat/*"]
        (rec,) = results
        assert rec.envs == ("wildcard.conf",)

    def test_a_pattern_matching_nothing_yields_an_empty_tuple(self, config_root: Path) -> None:
        _package_env(config_root, {"a": "dev-python/numpy lto.conf\n"})
        assert portage_env.search_records(re.compile("zzz")) == ()


def _record(
    atom: str, *tokens: str, file: str = "/etc/portage/package.env/a", line: int = 1
) -> ConfigRecord:
    """One scanned ``package.env`` record — the matcher core's input."""
    return ConfigRecord(
        file=file,
        line_number=line,
        atom=atom,
        tokens=tokens,
        raw=" ".join((atom, *tokens)),
    )


class TestGroupedEnvNames:
    """``_grouped_env_names`` — the pure loader-merge core behind the env facts:
    group by atom, concatenate a same-atom record's env names across files,
    dedupe keeping order, and separate the global ``*/*`` (trap 62)."""

    def test_merges_a_same_atom_record_across_files_in_scan_order(self) -> None:
        records = [
            _record("dev-python/numpy", "lto.conf", file="/etc/portage/package.env/a", line=1),
            _record("dev-python/numpy", "no-march.conf", file="/etc/portage/package.env/b", line=1),
        ]
        cpdict, global_envs = portage_env._grouped_env_names(records, _accept_all)
        assert cpdict == {"dev-python/numpy": ("lto.conf", "no-march.conf")}
        assert global_envs == ()

    def test_dedupes_a_multi_file_duplicate_keeping_order(self) -> None:
        records = [
            _record("dev-python/numpy", "lto.conf", file="/a", line=1),
            _record("dev-python/numpy", "lto.conf", file="/b", line=1),
            _record("dev-python/numpy", "no-march.conf", file="/c", line=1),
        ]
        cpdict, _ = portage_env._grouped_env_names(records, _accept_all)
        # The duplicate lto.conf is not a second application.
        assert cpdict == {"dev-python/numpy": ("lto.conf", "no-march.conf")}

    def test_separates_the_global_wildcard_into_global_envs(self) -> None:
        records = [
            _record("*/*", "global.conf"),
            _record("dev-python/numpy", "lto.conf"),
        ]
        cpdict, global_envs = portage_env._grouped_env_names(records, _accept_all)
        assert global_envs == ("global.conf",)
        assert cpdict == {"dev-python/numpy": ("lto.conf",)}
        assert "*/*" not in cpdict

    def test_keeps_a_category_wildcard_as_a_matcher_key(self) -> None:
        records = [_record("dev-libs/*", "catwild.conf")]
        cpdict, global_envs = portage_env._grouped_env_names(records, _accept_all)
        # cat/* is NOT the global wildcard — it stays a matcher key.
        assert cpdict == {"dev-libs/*": ("catwild.conf",)}
        assert global_envs == ()

    def test_groups_pinned_and_bare_atoms_as_separate_keys(self) -> None:
        records = [
            _record("=dev-libs/fftw-3.3.10", "pinned.conf"),
            _record("dev-libs/fftw", "bare.conf"),
        ]
        cpdict, global_envs = portage_env._grouped_env_names(records, _accept_all)
        assert cpdict == {
            "=dev-libs/fftw-3.3.10": ("pinned.conf",),
            "dev-libs/fftw": ("bare.conf",),
        }
        assert global_envs == ()

    def test_skips_records_the_validator_refuses(self) -> None:
        records = [
            _record("dev-python/numpy", "lto.conf"),
            _record("not an atom", "x.conf"),
        ]
        cpdict, _ = portage_env._grouped_env_names(records, _accept_all)
        # "not an atom" carries no "/", so the validator refuses it — the loader
        # would drop the line, so the matcher core must too.
        assert cpdict == {"dev-python/numpy": ("lto.conf",)}

    def test_no_records_yields_empty(self) -> None:
        cpdict, global_envs = portage_env._grouped_env_names([], _accept_all)
        assert cpdict == {}
        assert global_envs == ()


class TestFlattenMatchingEnvs:
    """``_flatten_matching_envs`` — the pure assembly of the cumulative env list:
    the ``*/*`` envs first, then the matched groups least-to-most specific,
    deduped keeping order."""

    def test_global_envs_come_first_then_the_matched_groups(self) -> None:
        # A version matching a bare and a pinned record plus the global one: the
        # matcher returns the groups least-to-most specific ([bare, pinned]).
        result = portage_env._flatten_matching_envs(
            ("global.conf",), [("bare.conf",), ("pinned.conf",)]
        )
        assert result == ("global.conf", "bare.conf", "pinned.conf")

    def test_an_env_named_by_both_global_and_a_record_is_reported_once(self) -> None:
        result = portage_env._flatten_matching_envs(
            ("shared.conf",), [("shared.conf", "extra.conf")]
        )
        assert result == ("shared.conf", "extra.conf")

    def test_groups_only_with_no_global(self) -> None:
        result = portage_env._flatten_matching_envs((), [("bare.conf",), ("pinned.conf",)])
        assert result == ("bare.conf", "pinned.conf")

    def test_no_global_and_no_groups_is_empty(self) -> None:
        assert portage_env._flatten_matching_envs((), []) == ()


# --- The write engine: pure over the scanned records, fake validator, tmp paths ----


def _no_use(atom: str) -> bool:
    """A validator stand-in that also refuses USE-bracket atoms (no Portage)."""
    return "/" in atom and "[" not in atom


def _seed_write(
    tmp_path: Path, package_env: dict[str, str], env_files: dict[str, str]
) -> tuple[Path, Path]:
    """Create a directory-form ``package.env`` and env files under *tmp_path*."""
    penv = tmp_path / "package.env"
    penv.mkdir(parents=True, exist_ok=True)
    for name, content in package_env.items():
        (penv / name).write_text(content, encoding="utf-8")
    env_dir = tmp_path / "env"
    env_dir.mkdir(parents=True, exist_ok=True)
    for name, content in env_files.items():
        (env_dir / name).write_text(content, encoding="utf-8")
    return penv, env_dir


def _write(
    tmp_path: Path,
    packages: list[str],
    envs: list[str] | None,
    *,
    adding: bool,
    validate=_accept_all,
):
    """One ``apply_env_write`` call over a fresh tmp root."""
    result = apply_env_write(
        packages,
        envs,
        adding=adding,
        validate=validate,
        package_env_path=str(tmp_path / "package.env"),
        env_dir=str(tmp_path / "env"),
    )
    return result, tmp_path / "package.env", tmp_path / "env"


class TestWriteAdd:
    def test_assigns_a_new_env_and_creates_the_file(self, tmp_path: Path) -> None:
        result, penv, env_dir = _write(tmp_path, ["dev-python/numpy"], ["lto.conf"], adding=True)
        assert result.status is WriteStatus.OK
        (applied,) = result.applied
        assert applied.added is True
        assert applied.already_present is False
        assert (penv / "dev-python").read_text() == "dev-python/numpy lto.conf\n"
        assert result.created_env_files == ("lto.conf",)
        assert (env_dir / "lto.conf").exists()

    def test_appends_after_the_existing_envs(self, tmp_path: Path) -> None:
        _seed_write(tmp_path, {"dev-python": "dev-python/numpy lto.conf\n"}, {"lto.conf": "C\n"})
        result, penv, _ = _write(
            tmp_path, ["dev-python/numpy"], ["lto.conf", "no-march.conf"], adding=True
        )
        (applied,) = result.applied
        assert applied.added is True
        assert (penv / "dev-python").read_text() == "dev-python/numpy lto.conf no-march.conf\n"

    def test_an_already_present_env_is_a_noop(self, tmp_path: Path) -> None:
        _seed_write(tmp_path, {"dev-python": "dev-python/numpy lto.conf\n"}, {})
        result, penv, _ = _write(tmp_path, ["dev-python/numpy"], ["lto.conf"], adding=True)
        (applied,) = result.applied
        assert applied.already_present is True
        assert applied.added is False
        assert (penv / "dev-python").read_text() == "dev-python/numpy lto.conf\n"

    def test_scattered_records_consolidate(self, tmp_path: Path) -> None:
        _seed_write(
            tmp_path,
            {"dev-python": "dev-python/numpy lto.conf\n", "other": "dev-python/numpy old.conf\n"},
            {},
        )
        result, penv, _ = _write(tmp_path, ["dev-python/numpy"], ["new.conf"], adding=True)
        (applied,) = result.applied
        assert applied.added is True
        assert len(applied.consolidated_from) >= 1
        assert (penv / "dev-python").read_text().count("dev-python/numpy") == 1


class TestWriteRemove:
    def test_detaches_a_named_env_and_deletes_the_orphan(self, tmp_path: Path) -> None:
        _seed_write(
            tmp_path,
            {"dev-python": "dev-python/numpy lto.conf no-march.conf\n"},
            {"lto.conf": "C\n", "no-march.conf": "C\n"},
        )
        result, penv, env_dir = _write(tmp_path, ["dev-python/numpy"], ["lto.conf"], adding=False)
        (applied,) = result.applied
        assert applied.removed_envs == ("lto.conf",)
        assert applied.record_removed is False
        assert (penv / "dev-python").read_text() == "dev-python/numpy no-march.conf\n"
        assert result.deleted_env_files == (str(env_dir / "lto.conf"),)
        assert not (env_dir / "lto.conf").exists()
        assert (env_dir / "no-march.conf").exists()

    def test_detaching_every_env_removes_the_record(self, tmp_path: Path) -> None:
        _seed_write(tmp_path, {"dev-python": "dev-python/numpy lto.conf\n"}, {"lto.conf": "C\n"})
        result, penv, env_dir = _write(tmp_path, ["dev-python/numpy"], None, adding=False)
        (applied,) = result.applied
        assert applied.record_removed is True
        assert result.deleted_env_files == (str(env_dir / "lto.conf"),)
        assert not (env_dir / "lto.conf").exists()

    def test_removing_an_absent_env_is_an_idempotent_noop(self, tmp_path: Path) -> None:
        _seed_write(tmp_path, {"dev-python": "dev-python/numpy lto.conf\n"}, {"lto.conf": "C\n"})
        result, penv, _ = _write(tmp_path, ["dev-python/numpy"], ["nosuch.conf"], adding=False)
        (applied,) = result.applied
        assert applied.removed_envs == ()
        assert applied.record_removed is False
        assert (penv / "dev-python").read_text() == "dev-python/numpy lto.conf\n"

    def test_a_still_referenced_env_file_is_kept(self, tmp_path: Path) -> None:
        _seed_write(
            tmp_path,
            {"dev-python": "dev-python/numpy lto.conf\n", "sci": "sci-libs/fftw lto.conf\n"},
            {"lto.conf": "C\n"},
        )
        result, _, env_dir = _write(tmp_path, ["dev-python/numpy"], None, adding=False)
        assert result.deleted_env_files == ()
        assert (env_dir / "lto.conf").exists()

    def test_a_preexisting_orphan_is_not_deleted(self, tmp_path: Path) -> None:
        _seed_write(
            tmp_path,
            {"dev-python": "dev-python/numpy lto.conf\n"},
            {"lto.conf": "C\n", "orphan.conf": "C\n"},
        )
        result, _, env_dir = _write(tmp_path, ["dev-python/numpy"], None, adding=False)
        assert result.deleted_env_files == (str(env_dir / "lto.conf"),)
        assert (env_dir / "orphan.conf").exists()


class TestWriteGates:
    def test_a_category_wildcard_is_refused(self, tmp_path: Path) -> None:
        result, _, _ = _write(tmp_path, ["dev-libs/*"], ["lto.conf"], adding=True)
        assert result.status is WriteStatus.OK
        (rej,) = result.rejected
        assert rej.reason is Rejection.CATEGORY_WILDCARD_UNSUPPORTED

    def test_an_invalid_atom_is_refused(self, tmp_path: Path) -> None:
        result, _, _ = _write(tmp_path, ["garbage"], ["lto.conf"], adding=True)
        (rej,) = result.rejected
        assert rej.reason is Rejection.INVALID_ATOM

    def test_a_use_bracket_atom_is_refused(self, tmp_path: Path) -> None:
        result, _, _ = _write(
            tmp_path, ["dev-libs/openssl[ssl]"], ["lto.conf"], adding=True, validate=_no_use
        )
        (rej,) = result.rejected
        assert rej.reason is Rejection.INVALID_ATOM

    def test_empty_packages_is_refused(self, tmp_path: Path) -> None:
        result, _, _ = _write(tmp_path, [], ["lto.conf"], adding=True)
        assert result.status is WriteStatus.EMPTY_PARAMETER

    def test_empty_envs_on_add_is_refused(self, tmp_path: Path) -> None:
        result, _, _ = _write(tmp_path, ["dev-python/numpy"], [], adding=True)
        assert result.status is WriteStatus.EMPTY_PARAMETER

    def test_an_unsafe_env_name_is_refused(self, tmp_path: Path) -> None:
        result, _, _ = _write(tmp_path, ["dev-python/numpy"], ["my env.conf"], adding=True)
        assert result.status is WriteStatus.INVALID_ENV_NAME


class TestWriteEntryMigration:
    """The entry point's single-file→directory migration, via the real wiring.

    These drive ``add_package_env`` (not the pure engine), so the config-root
    fixture's monkeypatched validator stands in for Portage and the migration
    runs through ``ensure_directory_form`` under the lock.
    """

    def test_a_single_file_migrates_on_write(self, config_root: Path) -> None:
        penv = config_root / "etc" / "portage" / "package.env"
        penv.write_text("# note\ndev-python/numpy lto.conf\n", encoding="utf-8")
        result = portage_env.add_package_env(["dev-python/scipy"], ["new.conf"])
        assert result.status is WriteStatus.OK
        assert penv.is_dir()
        category_file = (penv / "dev-python").read_text()
        assert "dev-python/numpy lto.conf" in category_file  # the migrated line
        assert "dev-python/scipy new.conf" in category_file  # the new record

    def test_a_wildcard_line_blocks_migration(self, config_root: Path) -> None:
        penv = config_root / "etc" / "portage" / "package.env"
        penv.write_text("dev-libs/* lto.conf\n", encoding="utf-8")
        result = portage_env.add_package_env(["dev-python/numpy"], ["new.conf"])
        assert result.status is WriteStatus.MIGRATION_BLOCKED_BY_WILDCARDS
        assert penv.is_file()
        assert penv.read_text() == "dev-libs/* lto.conf\n"  # untouched

    def test_a_read_never_migrates(self, config_root: Path) -> None:
        penv = config_root / "etc" / "portage" / "package.env"
        penv.write_text("dev-python/numpy lto.conf\n", encoding="utf-8")
        portage_env.list_configured_envs()
        assert penv.is_file()  # the read left the single file exactly as it was
