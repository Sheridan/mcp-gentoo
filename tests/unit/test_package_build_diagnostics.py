"""Unit tests for the build-diagnostics tools (:mod:`mcp_gentoo.package_build_diagnostics`).

The facade reads (the temporary directory, the tree locations, the vdb
records, the CPV splitter) are replaced at their module seams, and the work
directories are real temporary trees shaped like the verified layout (trap
53) — so no test needs Portage, a build, or a Gentoo host.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mcp_gentoo import install_state, portage_read
from mcp_gentoo import package_build_diagnostics as diag


@pytest.fixture
def fake_split(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the facade's CPV splitter with a stdlib stand-in."""

    def split(cpv: str) -> tuple[str, str, str, str]:
        cat, rest = cpv.split("/", 1)
        pkg, _, version = rest.rpartition("-")
        if version.startswith("r") and version[1:].isdigit() and "-" in pkg:
            pkg, _, ver = pkg.rpartition("-")
            return cat, pkg, ver, version
        return cat, pkg, version, "r0"

    monkeypatch.setattr(portage_read, "split_cpv", split)


@pytest.fixture
def tmp_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> str:
    """Point the facade's temporary directory at a fresh tmp directory."""
    root = tmp_path / "tmpdir"
    root.mkdir()
    monkeypatch.setattr(portage_read, "get_tmpdir", lambda: str(root))
    return str(root)


def _build_dir(root: str, cat: str, pf: str, *, markers: tuple[str, ...] = ()) -> Path:
    """Create a work directory shaped like the verified layout (trap 53)."""
    base = Path(root) / "portage" / cat / pf
    (base / "temp").mkdir(parents=True)
    (base / "work").mkdir()
    (base / "build-info").mkdir()
    (base / "temp" / "build.log").write_text("log line\n" * 3, encoding="utf-8")
    (base / "temp" / "environment").write_text("USE=test\n", encoding="utf-8")
    (base / "build-info" / f"{pf}.ebuild").write_text("EAPI=8\n", encoding="utf-8")
    for marker in markers:
        (base / marker).write_text("", encoding="utf-8")
    return base


# --- the pure helpers -------------------------------------------------------------------------


def test_catpkg_strips_operators_versions_revisions_and_slots() -> None:
    assert diag._catpkg("mcgtest/mcgtest-fail") == ("mcgtest", "mcgtest-fail")
    assert diag._catpkg("=mcgtest/mcgtest-fail-1.0") == ("mcgtest", "mcgtest-fail")
    assert diag._catpkg("mcgtest/mcgtest-fail-1.0-r1") == ("mcgtest", "mcgtest-fail")
    assert diag._catpkg("app-admin/tool-1.0:slot") == ("app-admin", "tool")
    # Hyphenated names without a version survive whole.
    assert diag._catpkg("sys-libs/lib32-glibc") == ("sys-libs", "lib32-glibc")


def test_pf_of_uses_the_facade_splitter(monkeypatch: pytest.MonkeyPatch, fake_split: None) -> None:
    assert diag._pf_of("mcgtest/mcgtest-fail-1.0") == ("mcgtest", "mcgtest-fail-1.0")
    assert diag._pf_of("mcgtest/mcgtest-fail-1.0-r1") == ("mcgtest", "mcgtest-fail-1.0-r1")
    assert diag._pf_of("broken") is None


# --- package_install_work_files ------------------------------------------------------------------


def test_work_files_invalid_atom(tmp_root: str) -> None:
    result = diag.handle_package_install_work_files("category/*")
    assert result["status"] == "invalid_atom"


def test_work_files_missing_without_a_build_directory(tmp_root: str) -> None:
    result = diag.handle_package_install_work_files("mcgtest/mcgtest-fail")
    assert result["status"] == "ok"
    assert result["build_state"] == "missing"
    assert result["artifacts"] == []


def test_work_files_tmpdir_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom() -> str:
        raise RuntimeError("no usable PORTAGE_TMPDIR")

    monkeypatch.setattr(portage_read, "get_tmpdir", boom)
    result = diag.handle_package_install_work_files("mcgtest/mcgtest-fail")
    assert result["status"] == "tmpdir_unavailable"


def test_work_files_maps_a_failed_build(
    tmp_root: str,
    monkeypatch: pytest.MonkeyPatch,
    fake_split: None,
    portage_files_stub: Any,
) -> None:
    base = _build_dir(
        tmp_root,
        "mcgtest",
        "mcgtest-fail-1.0",
        markers=(".setuped", ".unpacked", ".prepared", ".configured"),
    )
    monkeypatch.setattr(portage_files_stub, "installed_records", lambda atom: None)
    result = diag.handle_package_install_work_files("mcgtest/mcgtest-fail")
    assert result["status"] == "ok"
    assert result["build_dir"] == str(base)
    assert result["build_dir_source"] == "settings_scan"
    assert result["build_state"] == "failed"  # not in the vdb: the build failed
    assert result["phases"] == {
        ".setuped": True,
        ".unpacked": True,
        ".prepared": True,
        ".configured": True,
        ".die_hooks": False,
    }
    artifacts = {Path(entry["path"]).name: entry for entry in result["artifacts"]}
    assert artifacts["build.log"]["exists"] is True
    assert artifacts["build.log"]["size"] == len("log line\n" * 3)
    assert artifacts["build.log"]["mtime"] is not None
    assert artifacts["mcgtest-fail-1.0.ebuild"]["exists"] is True
    assert artifacts["work"]["kind"] == "directory"
    assert result["context"]["installed_in_vdb"] is False
    assert result["context"]["last_attempt"] is not None


def test_work_files_scan_attributes_a_directory_to_exactly_one_package(
    tmp_root: str,
    monkeypatch: pytest.MonkeyPatch,
    fake_split: None,
    portage_files_stub: Any,
) -> None:
    # A prefix match would claim `openjdk-bin-25.0.5.1_p2` for
    # `dev-java/openjdk` too; the facade split must attribute each work
    # directory to exactly one package name (design decision 3).
    older = _build_dir(tmp_root, "dev-java", "openjdk-1.8.0")
    newer = _build_dir(tmp_root, "dev-java", "openjdk-bin-25.0.5.1_p2")
    future = time.time() + 100
    os.utime(newer, (future, future))  # the other package's directory is the newer one
    monkeypatch.setattr(portage_files_stub, "installed_records", lambda atom: None)

    result = diag.handle_package_install_work_files("dev-java/openjdk")
    assert result["status"] == "ok"
    assert result["build_dir"] == str(older)
    assert result["build_dir_source"] == "settings_scan"

    result_bin = diag.handle_package_install_work_files("dev-java/openjdk-bin")
    assert result_bin["status"] == "ok"
    assert result_bin["build_dir"] == str(newer)


def test_work_files_stale_when_the_version_is_installed(
    tmp_root: str,
    monkeypatch: pytest.MonkeyPatch,
    fake_split: None,
    portage_files_stub: Any,
) -> None:
    _build_dir(tmp_root, "mcgtest", "mcgtest-fail-1.0")
    record = SimpleNamespace(cpv="mcgtest/mcgtest-fail-1.0", entries=(), vdb_ebuild="/vdb/x")
    monkeypatch.setattr(portage_files_stub, "installed_records", lambda atom: (record,))
    result = diag.handle_package_install_work_files("mcgtest/mcgtest-fail")
    assert result["build_state"] == "stale"
    assert result["context"]["installed_in_vdb"] is True


def test_work_files_fresh_while_a_run_builds_it(
    tmp_root: str,
    monkeypatch: pytest.MonkeyPatch,
    fake_split: None,
    portage_files_stub: Any,
) -> None:
    base = _build_dir(tmp_root, "mcgtest", "mcgtest-fail-1.0")
    monkeypatch.setattr(portage_files_stub, "installed_records", lambda atom: None)
    assert (
        install_state.try_begin(install_state.RunKind.INSTALL, ("mcgtest/mcgtest-fail",), False)
        is None
    )
    install_state.record_progress(
        state=install_state.RunState.BUILDING, current_package="mcgtest/mcgtest-fail-1.0"
    )
    try:
        result = diag.handle_package_install_work_files("mcgtest/mcgtest-fail")
        assert result["build_state"] == "fresh"
        assert result["build_dir"] == str(base)
    finally:
        install_state.reset()


def test_work_files_prefers_the_run_output_over_the_scan(
    tmp_root: str,
    monkeypatch: pytest.MonkeyPatch,
    fake_split: None,
    portage_files_stub: Any,
) -> None:
    scanned = _build_dir(tmp_root, "mcgtest", "mcgtest-fail-1.0")
    recorded = Path(tmp_root) / "elsewhere" / "mcgtest-fail-1.0"
    (recorded / "temp").mkdir(parents=True)
    monkeypatch.setattr(portage_files_stub, "installed_records", lambda atom: None)
    assert (
        install_state.try_begin(install_state.RunKind.INSTALL, ("mcgtest/mcgtest-fail",), False)
        is None
    )
    install_state.record_progress(work_dir=("mcgtest/mcgtest-fail-1.0", str(recorded)))
    try:
        result = diag.handle_package_install_work_files("mcgtest/mcgtest-fail")
        assert result["build_dir"] == str(recorded)
        assert result["build_dir_source"] == "run_output"
        assert str(scanned) != result["build_dir"]
    finally:
        install_state.reset()


# --- package_ebuild ------------------------------------------------------------------------------


@pytest.fixture
def portage_files_stub(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Route the tool's vdb reads through a patchable stand-in module."""
    from mcp_gentoo import portage_files

    monkeypatch.setattr(diag, "portage_files", portage_files)
    monkeypatch.setattr(portage_files, "installed_records", lambda atom: None, raising=False)
    return portage_files


def _inspect_stub(monkeypatch: pytest.MonkeyPatch, status: Any, package: Any) -> None:
    monkeypatch.setattr(
        portage_read,
        "inspect_package",
        lambda atom, version=None: SimpleNamespace(status=status, package=package),
    )


def test_ebuild_invalid_atom(tmp_root: str) -> None:
    assert diag.handle_package_ebuild("bad atom!")["status"] == "invalid_atom"


def test_ebuild_package_not_found(tmp_root: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _inspect_stub(monkeypatch, portage_read.InspectionStatus.PACKAGE_NOT_FOUND, None)
    result = diag.handle_package_ebuild("mcgtest/nothing")
    assert result["status"] == "package_not_found"


def test_ebuild_version_not_found(tmp_root: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _inspect_stub(monkeypatch, portage_read.InspectionStatus.VERSION_NOT_FOUND, None)
    result = diag.handle_package_ebuild("mcgtest/mcgtest-conf", version="9.9")
    assert result["status"] == "version_not_found"
    assert result["version"] == "9.9"


def test_ebuild_maps_paths_files_and_snapshot(
    tmp_root: str,
    monkeypatch: pytest.MonkeyPatch,
    fake_split: None,
    portage_files_stub: Any,
) -> None:
    # The tree side: an ebuild referencing one of the two files.
    repo = Path(tmp_root).parent / "repo"
    pkg_dir = repo / "mcgtest" / "mcgtest-conf"
    (pkg_dir / "files").mkdir(parents=True)
    ebuild = pkg_dir / "mcgtest-conf-1.0.ebuild"
    ebuild.write_text(
        'EAPI=8\nsrc_install() {\n\tinsinto /etc\n\tdoins "${FILESDIR}"/mcgtest.conf\n}\n',
        encoding="utf-8",
    )
    (pkg_dir / "files" / "mcgtest.conf").write_text("x\n", encoding="utf-8")
    (pkg_dir / "files" / "unused.patch").write_text("y\n", encoding="utf-8")

    version = SimpleNamespace(cpv="mcgtest/mcgtest-conf-1.0")
    _inspect_stub(
        monkeypatch,
        portage_read.InspectionStatus.FOUND,
        SimpleNamespace(package="mcgtest/mcgtest-conf", versions=(version,)),
    )
    monkeypatch.setattr(
        portage_read,
        "locate_ebuilds",
        lambda cpvs: tuple(
            SimpleNamespace(cpv=cpv, ebuild=str(ebuild), repo_location=str(repo)) for cpv in cpvs
        ),
    )
    record = SimpleNamespace(
        cpv="mcgtest/mcgtest-conf-1.0",
        entries=(),
        vdb_ebuild="/var/db/pkg/x/mcgtest-conf-1.0.ebuild",
    )
    monkeypatch.setattr(portage_files_stub, "installed_records", lambda atom: (record,))
    # The build side: a build-info snapshot under the settings tmpdir.
    _build_dir(tmp_root, "mcgtest", "mcgtest-conf-1.0")

    result = diag.handle_package_ebuild("mcgtest/mcgtest-conf")
    assert result["status"] == "ok"
    entry = result["versions"][0]
    assert entry["cpv"] == "mcgtest/mcgtest-conf-1.0"
    assert entry["ebuild_path"] == str(ebuild)
    assert entry["repo_location"] == str(repo)
    assert entry["files_dir"] == str(pkg_dir / "files")
    by_name = {Path(item["path"]).name: item for item in entry["files"]}
    assert by_name["mcgtest.conf"]["referenced_in_ebuild"] is True
    assert by_name["unused.patch"]["referenced_in_ebuild"] is False
    assert entry["build_snapshot"] == str(
        Path(tmp_root)
        / "portage"
        / "mcgtest"
        / "mcgtest-conf-1.0"
        / "build-info"
        / "mcgtest-conf-1.0.ebuild"
    )
    assert entry["snapshot_authoritative"] is True
    assert entry["installed_copy"] == record.vdb_ebuild
    assert entry["installed"] is True


def test_ebuild_files_inventory_is_capped_and_flagged(
    tmp_root: str,
    monkeypatch: pytest.MonkeyPatch,
    fake_split: None,
    portage_files_stub: Any,
) -> None:
    monkeypatch.setattr(diag, "_FILES_LIST_CAP", 2)
    repo = Path(tmp_root).parent / "repo2"
    pkg_dir = repo / "mcgtest" / "mcgtest-conf"
    (pkg_dir / "files").mkdir(parents=True)
    ebuild = pkg_dir / "mcgtest-conf-1.0.ebuild"
    ebuild.write_text("EAPI=8\n", encoding="utf-8")
    for index in range(4):
        (pkg_dir / "files" / f"file{index}").write_text("", encoding="utf-8")
    version = SimpleNamespace(cpv="mcgtest/mcgtest-conf-1.0")
    _inspect_stub(
        monkeypatch,
        portage_read.InspectionStatus.FOUND,
        SimpleNamespace(package="mcgtest/mcgtest-conf", versions=(version,)),
    )
    monkeypatch.setattr(
        portage_read,
        "locate_ebuilds",
        lambda cpvs: tuple(
            SimpleNamespace(cpv=cpv, ebuild=str(ebuild), repo_location=str(repo)) for cpv in cpvs
        ),
    )
    result = diag.handle_package_ebuild("mcgtest/mcgtest-conf")
    entry = result["versions"][0]
    assert entry["files_truncated"] is True
    assert len(entry["files"]) == 2


def test_ebuild_without_a_snapshot_degrades_quietly(
    tmp_root: str,
    monkeypatch: pytest.MonkeyPatch,
    fake_split: None,
    portage_files_stub: Any,
) -> None:
    repo = Path(tmp_root).parent / "repo3"
    pkg_dir = repo / "mcgtest" / "mcgtest-conf"
    pkg_dir.mkdir(parents=True)
    ebuild = pkg_dir / "mcgtest-conf-1.0.ebuild"
    ebuild.write_text("EAPI=8\n", encoding="utf-8")  # no files/ directory at all
    version = SimpleNamespace(cpv="mcgtest/mcgtest-conf-1.0")
    _inspect_stub(
        monkeypatch,
        portage_read.InspectionStatus.FOUND,
        SimpleNamespace(package="mcgtest/mcgtest-conf", versions=(version,)),
    )
    monkeypatch.setattr(
        portage_read,
        "locate_ebuilds",
        lambda cpvs: tuple(
            SimpleNamespace(cpv=cpv, ebuild=str(ebuild), repo_location=str(repo)) for cpv in cpvs
        ),
    )
    result = diag.handle_package_ebuild("mcgtest/mcgtest-conf")
    entry = result["versions"][0]
    assert entry["files_dir"] is None
    assert entry["files"] == []
    assert entry["build_snapshot"] is None
    assert entry["snapshot_authoritative"] is False
    assert entry["installed_copy"] is None
    assert entry["note"] is None


def test_tools_are_read_only_and_named() -> None:
    assert diag.TOOL_NAMES == ("package_install_work_files", "package_ebuild")
    assert diag.READ_ONLY.read_only_hint is True


def test_registration_covers_both_tools() -> None:
    registered: list[tuple[str, Any]] = []

    class FakeServer:
        def add_tool(self, handler: Any, name: str, annotations: Any = None) -> None:
            registered.append((name, handler))

    diag.register(FakeServer())  # type: ignore[arg-type]
    assert [name for name, _ in registered] == list(diag.TOOL_NAMES)
