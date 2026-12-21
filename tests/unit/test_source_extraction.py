"""Unit tests for the source-extraction engine (add-source-extraction tasks
1.3, 2.1, 3.1–3.6).

The contract under test: SRC_URI parsing, the download hook's contract,
and the extraction engine over fabricated archives in temporary scratch
roots — no Gentoo, no Portage, no real network. The download step is
injected: the engine's tests never let a real ``emerge`` run, and the
hook's own tests run it against a fake ``emerge`` script on a controlled
PATH. The real-Portage and real-download coverage belongs to the
integration suite and the host smoke test.
"""

from __future__ import annotations

import io
import shutil
import tarfile
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest

from mcp_gentoo import source_extraction as se
from mcp_gentoo.source_extraction import emerge_fetchonly

# --- fabrication helpers -------------------------------------------------------------


def make_tar(path: Path, members: dict[str, bytes], mode: str = "w:gz") -> None:
    with tarfile.open(path, mode) as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))


def make_zip(path: Path, members: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)


def fake_bin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, script: str) -> Path:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    exe = bindir / name
    exe.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    return exe


def run_engine(
    versions: list[tuple[str, str]],
    distdir: Path,
    scratch: Path,
    *,
    limits: se.ExtractionLimits | None = None,
    fetch: se.FetchHook | None = None,
    repos: frozenset[str] = frozenset(),
    should_abort: Callable[[], bool] | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> se.ExtractionOutcome:
    return se.extract_versions(
        versions,
        distdir=str(distdir),
        scratch_root=str(scratch),
        limits=limits,
        known_repos=repos,
        fetch=fetch,
        should_abort=should_abort,
        progress=progress,
    )


def refusing_fetch(cpv: str) -> tuple[bool, str]:
    raise AssertionError(f"the download hook must not run in this test (cpv={cpv})")


CPV = "app-misc/hello-2.12.1"
HELLO = "hello-2.12.1.tar.gz"


# --- 1.3 SRC_URI parsing ----------------------------------------------------------------


def test_parse_plain_entries() -> None:
    entries = se.parse_src_uri("https://ftp.gnu.org/gnu/hello/hello-2.12.1.tar.gz")
    assert len(entries) == 1
    assert entries[0].filename == "hello-2.12.1.tar.gz"
    assert entries[0].condition is None
    assert entries[0].mirror_repository is None


def test_parse_mirror_entries_resolve_against_known_repos() -> None:
    uri = "mirror://gentoo/app-misc/hello-2.12.1.tar.gz"
    known = se.parse_src_uri(uri, frozenset({"gentoo"}))
    assert known[0].mirror_repository == "gentoo"
    assert known[0].filename == "hello-2.12.1.tar.gz"
    unknown = se.parse_src_uri(uri, frozenset())
    assert unknown[0].mirror_repository is None


def test_parse_rename_binds_to_the_preceding_uri() -> None:
    entries = se.parse_src_uri("https://x.example/logo.svg => gentoo-logo.svg")
    assert entries[0].uri == "https://x.example/logo.svg"
    assert entries[0].filename == "gentoo-logo.svg"


def test_parse_plus_prefix_is_stripped_from_the_filename_only() -> None:
    entries = se.parse_src_uri("+https://x.example/patch.tar.gz")
    assert entries[0].uri == "+https://x.example/patch.tar.gz"
    assert entries[0].filename == "patch.tar.gz"


def test_parse_use_conditional_entries_carry_their_condition() -> None:
    entries = se.parse_src_uri("hello.tar.gz doc? ( hello-docs.pdf ) !debug? ( debug-src.tar.gz )")
    by_name = {entry.filename: entry for entry in entries}
    assert by_name["hello.tar.gz"].condition is None
    assert by_name["hello-docs.pdf"].condition == "doc"
    assert by_name["debug-src.tar.gz"].condition == "!debug"


def test_parse_nested_conditions_join() -> None:
    entries = se.parse_src_uri("a? ( b? ( c.tar.gz ) )")
    assert entries[0].condition == "a and b"


def test_parse_bare_parens_stay_unconditional() -> None:
    entries = se.parse_src_uri("( hello.tar.gz )")
    assert entries[0].condition is None


# --- 3.1 format sniffing ------------------------------------------------------------------


def test_sniff_recognises_every_supported_format(tmp_path: Path) -> None:
    cases: dict[str, str] = {
        "tar.gz": "w:gz",
        "tar.bz2": "w:bz2",
        "tar.xz": "w:xz",
        "tar": "w:",
    }
    for kind, mode in cases.items():
        path = tmp_path / f"archive.{kind}"
        make_tar(path, {"a.txt": b"x"}, mode=mode)
        fmt = se.sniff_format(str(path))
        assert fmt is not None and fmt.kind == kind, kind
    zip_path = tmp_path / "archive.zip"
    make_zip(zip_path, {"a.txt": b"x"})
    assert se.sniff_format(str(zip_path)) is not None
    assert se.sniff_format(str(zip_path)).kind == "zip"


def test_sniff_recognises_zstd_by_magic(tmp_path: Path) -> None:
    path = tmp_path / "archive.tar.zst"
    path.write_bytes(b"\x28\xb5\x2f\xfd" + b"payload")
    fmt = se.sniff_format(str(path))
    assert fmt is not None and fmt.kind == "zstd"


def test_sniff_refuses_random_bytes(tmp_path: Path) -> None:
    path = tmp_path / "mystery"
    path.write_bytes(bytes(range(64)))
    assert se.sniff_format(str(path)) is None


# --- 3.2/3.3 extraction and its safety ------------------------------------------------------


def test_tar_gz_extracts_under_the_scratch_root(tmp_path: Path) -> None:
    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    scratch = tmp_path / "scratch"
    make_tar(
        distdir / HELLO, {"hello-2.12.1/README": b"hi", "hello-2.12.1/src/main.c": b"int main{};"}
    )
    outcome = run_engine([(CPV, HELLO)], distdir, scratch, fetch=refusing_fetch)
    assert outcome.status == "ok"
    entry = outcome.versions[0].distfiles[0]
    assert entry.status == "extracted"
    target = scratch / "app-misc-hello-2.12.1" / "hello-2.12.1"
    assert entry.path == str(target)
    assert (target / "hello-2.12.1" / "README").read_bytes() == b"hi"
    assert entry.file_count == 2
    assert entry.size_bytes == len(b"hi") + len(b"int main{};")
    assert outcome.total_files == 2
    assert outcome.cleanup_hint is not None
    assert "delete_path" in outcome.cleanup_hint
    assert "/tmp" in outcome.cleanup_hint or str(scratch) in outcome.cleanup_hint
    assert "harmless" in outcome.cleanup_hint


def test_zip_extracts(tmp_path: Path) -> None:
    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    scratch = tmp_path / "scratch"
    (distdir / "pkg.zip").write_bytes(b"")
    make_zip(distdir / "pkg.zip", {"pkg/README.md": b"# hi"})
    outcome = run_engine([(CPV, "pkg.zip")], distdir, scratch, fetch=refusing_fetch)
    entry = outcome.versions[0].distfiles[0]
    assert entry.status == "extracted"
    assert (scratch / "app-misc-hello-2.12.1" / "pkg" / "pkg" / "README.md").read_bytes() == b"# hi"


def test_plain_tar_extracts(tmp_path: Path) -> None:
    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    scratch = tmp_path / "scratch"
    make_tar(distdir / "plain.tar", {"a.txt": b"x"}, mode="w:")
    outcome = run_engine([(CPV, "plain.tar")], distdir, scratch, fetch=refusing_fetch)
    assert outcome.versions[0].distfiles[0].status == "extracted"


def test_traversal_member_is_refused_and_nothing_escapes(tmp_path: Path) -> None:
    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    scratch = tmp_path / "scratch"
    make_tar(
        distdir / HELLO,
        {"ok.txt": b"x", "../evil.txt": b"escaped"},
    )
    outcome = run_engine([(CPV, HELLO)], distdir, scratch, fetch=refusing_fetch)
    entry = outcome.versions[0].distfiles[0]
    assert entry.status == "extract_failed"
    assert "../evil.txt" in (entry.reason or "")
    # Nothing written outside the scratch root, at any level.
    assert not (tmp_path / "evil.txt").exists()
    assert not (scratch.parent / "evil.txt").exists()
    assert not (scratch / "evil.txt").exists()


def test_absolute_member_is_refused_not_relocated(tmp_path: Path) -> None:
    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    scratch = tmp_path / "scratch"
    make_tar(distdir / HELLO, {"ok.txt": b"x", "/etc/absolute.txt": b"no"})
    outcome = run_engine([(CPV, HELLO)], distdir, scratch, fetch=refusing_fetch)
    entry = outcome.versions[0].distfiles[0]
    assert entry.status == "extract_failed"
    assert "/etc/absolute.txt" in (entry.reason or "")
    target = scratch / "app-misc-hello-2.12.1" / "hello-2.12.1"
    assert not (target / "etc" / "absolute.txt").exists()


def test_zip_traversal_member_is_refused(tmp_path: Path) -> None:
    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    scratch = tmp_path / "scratch"
    try:
        make_zip(distdir / "evil.zip", {"../evil.txt": b"escaped"})
    except (ValueError, zipfile.BadZipFile):
        pytest.skip("this zipfile refuses to fabricate the traversal member")
    outcome = run_engine([(CPV, "evil.zip")], distdir, scratch, fetch=refusing_fetch)
    entry = outcome.versions[0].distfiles[0]
    assert entry.status == "extract_failed"
    assert not (scratch.parent / "evil.txt").exists()


def test_rename_with_separators_is_refused_before_any_join(tmp_path: Path) -> None:
    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    scratch = tmp_path / "scratch"
    make_tar(distdir / "real.tar.gz", {"a.txt": b"x"})
    outcome = run_engine(
        [(CPV, "real.tar.gz => ../../evil.tar.gz")],
        distdir,
        scratch,
        fetch=refusing_fetch,
    )
    entry = outcome.versions[0].distfiles[0]
    assert entry.status == "extract_failed"
    assert "not a plain filename" in (entry.reason or "")
    assert not (tmp_path / "evil.tar.gz").exists()


def test_unsupported_format_reports_its_first_bytes(tmp_path: Path) -> None:
    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    scratch = tmp_path / "scratch"
    (distdir / "mystery.bin").write_bytes(b"\x00\x01\x02\x03junk")
    outcome = run_engine([(CPV, "mystery.bin")], distdir, scratch, fetch=refusing_fetch)
    entry = outcome.versions[0].distfiles[0]
    assert entry.status == "unsupported_format"
    assert "not a recognized archive" in (entry.reason or "")


# --- 3.4 zstd and the explicit-dependency principle ------------------------------------------


def test_zstd_without_the_tool_asks_to_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    scratch = tmp_path / "scratch"
    (distdir / "pkg.tar.zst").write_bytes(b"\x28\xb5\x2f\xfd" + b"payload")
    fake_bin(tmp_path, monkeypatch, "zstd-absent-placeholder", "true")
    outcome = run_engine([(CPV, "pkg.tar.zst")], distdir, scratch, fetch=refusing_fetch)
    entry = outcome.versions[0].distfiles[0]
    assert entry.status == "missing_dependency"
    assert "app-arch/zstd" in (entry.reason or "")


# --- 3.5 limits ------------------------------------------------------------------------------


def test_byte_cap_precheck_refuses_before_unpacking(tmp_path: Path) -> None:
    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    scratch = tmp_path / "scratch"
    make_tar(distdir / HELLO, {"big.txt": b"x" * 5000})
    outcome = run_engine(
        [(CPV, HELLO)],
        distdir,
        scratch,
        limits=se.ExtractionLimits(max_total_bytes=1000),
        fetch=refusing_fetch,
    )
    entry = outcome.versions[0].distfiles[0]
    assert entry.status == "limits_exceeded"
    assert "budget" in (entry.reason or "")
    target = scratch / "app-misc-hello-2.12.1" / "hello-2.12.1"
    assert not target.exists() or not any(target.rglob("big.txt"))


def test_member_budget_stops_mid_archive(tmp_path: Path) -> None:
    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    scratch = tmp_path / "scratch"
    make_tar(
        distdir / HELLO,
        {"first.txt": b"a" * 80, "second.txt": b"b" * 80, "third.txt": b"c" * 80},
    )
    outcome = run_engine(
        [(CPV, HELLO)],
        distdir,
        scratch,
        limits=se.ExtractionLimits(max_total_bytes=100),
        fetch=refusing_fetch,
    )
    entry = outcome.versions[0].distfiles[0]
    assert entry.status == "limits_exceeded"
    assert outcome.status == "failed"


def test_file_count_cap(tmp_path: Path) -> None:
    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    scratch = tmp_path / "scratch"
    make_tar(
        distdir / HELLO,
        {"a.txt": b"x", "b.txt": b"y", "c.txt": b"z"},
    )
    outcome = run_engine(
        [(CPV, HELLO)],
        distdir,
        scratch,
        limits=se.ExtractionLimits(max_files=2),
        fetch=refusing_fetch,
    )
    entry = outcome.versions[0].distfiles[0]
    assert entry.status == "limits_exceeded"


# --- 3.6 idempotency ----------------------------------------------------------------------------


def test_existing_extraction_is_reported_not_refreshed(tmp_path: Path) -> None:
    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    scratch = tmp_path / "scratch"
    make_tar(distdir / HELLO, {"fresh.txt": b"new"})
    target = scratch / "app-misc-hello-2.12.1" / "hello-2.12.1"
    target.mkdir(parents=True)
    sentinel = target / "sentinel.txt"
    sentinel.write_text("old content", encoding="utf-8")
    outcome = run_engine([(CPV, HELLO)], distdir, scratch, fetch=refusing_fetch)
    entry = outcome.versions[0].distfiles[0]
    assert entry.status == "already_extracted"
    assert entry.path == str(target)
    assert sentinel.read_text(encoding="utf-8") == "old content"
    assert not (target / "fresh.txt").exists()
    # The directory occupies the scratch root no matter when it was made —
    # the cleanup obligation covers it (design decision 12).
    assert outcome.status == "ok"
    assert outcome.cleanup_hint is not None
    assert str(target) in outcome.cleanup_hint


def test_the_cleanup_hint_mixes_new_and_already_extracted(tmp_path: Path) -> None:
    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    scratch = tmp_path / "scratch"
    make_tar(distdir / HELLO, {"fresh.txt": b"new"})
    make_tar(distdir / "hello-extra.tar.gz", {"extra.txt": b"x"})
    old_target = scratch / "app-misc-hello-2.12.1" / "hello-2.12.1"
    old_target.mkdir(parents=True)
    (old_target / "sentinel.txt").write_text("old", encoding="utf-8")
    outcome = run_engine(
        [(CPV, HELLO), (CPV, "hello-extra.tar.gz")], distdir, scratch, fetch=refusing_fetch
    )
    statuses = [entry.status for version in outcome.versions for entry in version.distfiles]
    assert statuses == ["already_extracted", "extracted"]
    assert outcome.cleanup_hint is not None
    assert str(old_target) in outcome.cleanup_hint
    assert str(scratch / "app-misc-hello-2.12.1" / "hello-extra") in outcome.cleanup_hint


def test_target_that_is_a_file_is_refused(tmp_path: Path) -> None:
    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    scratch = tmp_path / "scratch"
    make_tar(distdir / HELLO, {"a.txt": b"x"})
    target = scratch / "app-misc-hello-2.12.1" / "hello-2.12.1"
    target.mkdir(parents=True)
    (target / "blocker").write_text("x", encoding="utf-8")
    # A non-empty existing directory is the already-extracted path; make
    # the exact target a file instead:
    import shutil

    shutil.rmtree(target)
    target.write_text("I am a file", encoding="utf-8")
    outcome = run_engine([(CPV, HELLO)], distdir, scratch, fetch=refusing_fetch)
    entry = outcome.versions[0].distfiles[0]
    assert entry.status == "extract_failed"
    assert "not a directory" in (entry.reason or "")


# --- 2.1 the download hook -------------------------------------------------------------------------


def test_download_success_produces_the_distfile(tmp_path: Path) -> None:
    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    scratch = tmp_path / "scratch"
    calls: list[str] = []

    def fetch(cpv: str) -> tuple[bool, str]:
        calls.append(cpv)
        make_tar(distdir / HELLO, {"hello/README": b"hi"})
        return True, ""

    outcome = run_engine([(CPV, HELLO)], distdir, scratch, fetch=fetch)
    assert calls == [CPV]
    assert outcome.versions[0].distfiles[0].status == "extracted"


def test_download_failure_carries_portages_detail(tmp_path: Path) -> None:
    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    scratch = tmp_path / "scratch"
    calls: list[str] = []

    def fetch(cpv: str) -> tuple[bool, str]:
        calls.append(cpv)
        return False, "emerge: another instance holds the portage lock"

    outcome = run_engine([(CPV, HELLO)], distdir, scratch, fetch=fetch)
    entry = outcome.versions[0].distfiles[0]
    assert calls == [CPV]  # one attempt, never a retry
    assert entry.status == "download_failed"
    assert "portage lock" in (entry.reason or "")


def test_conditional_entries_are_never_downloaded(tmp_path: Path) -> None:
    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    scratch = tmp_path / "scratch"
    outcome = run_engine(
        [(CPV, "doc? ( hello-docs.pdf )")],
        distdir,
        scratch,
        fetch=refusing_fetch,
    )
    entry = outcome.versions[0].distfiles[0]
    assert entry.status == "skipped"
    assert entry.condition == "doc"
    assert outcome.status == "ok"


def test_emerge_hook_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_bin(tmp_path, monkeypatch, "emerge", "exit 0")
    ok, detail = emerge_fetchonly(CPV, 10)
    assert ok is True
    assert detail == ""


def test_emerge_hook_failure_carries_the_tail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_bin(
        tmp_path, monkeypatch, "emerge", 'echo "another emerge is holding the lock" >&2; exit 1'
    )
    ok, detail = emerge_fetchonly(CPV, 10)
    assert ok is False
    assert "holding the lock" in detail
    assert f"={CPV}" in detail or CPV in detail


def test_emerge_hook_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sleep = shutil.which("sleep")
    assert sleep is not None  # the test host has one; the fake calls it by absolute path
    fake_bin(tmp_path, monkeypatch, "emerge", f"exec {sleep} 5")
    ok, detail = emerge_fetchonly(CPV, 1)
    assert ok is False
    assert "timed out" in detail


def test_emerge_hook_missing_names_the_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_bin(tmp_path, monkeypatch, "not-emerge", "true")
    ok, detail = emerge_fetchonly(CPV, 10)
    assert ok is False
    assert "sys-apps/portage" in detail


# --- protection, abort, progress, overall status ---------------------------------------------------


def test_protected_scratch_root_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Violation:
        reason = "the path matches a protected pattern"

    monkeypatch.setattr(se, "check_mutation", lambda request: Violation())
    outcome = run_engine([(CPV, HELLO)], tmp_path / "distfiles", tmp_path / "scratch")
    assert outcome.status == "protected_path"
    assert "protected" in (outcome.reason or "")
    assert outcome.versions == ()


def test_abort_skips_the_rest(tmp_path: Path) -> None:
    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    scratch = tmp_path / "scratch"
    make_tar(distdir / HELLO, {"a.txt": b"x"})
    make_tar(distdir / "second.tar.gz", {"b.txt": b"y"})
    outcome = run_engine(
        [(CPV, HELLO), (CPV, "second.tar.gz")],
        distdir,
        scratch,
        fetch=refusing_fetch,
        should_abort=lambda: True,
    )
    statuses = [entry.status for v in outcome.versions for entry in v.distfiles]
    assert statuses[0] == "extracted"
    assert statuses[1] == "skipped"
    assert "cancelled" in (outcome.reason or "")


def test_progress_counts_every_entry(tmp_path: Path) -> None:
    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    scratch = tmp_path / "scratch"
    make_tar(distdir / HELLO, {"a.txt": b"x"})
    seen: list[tuple[int, int]] = []
    run_engine(
        [(CPV, HELLO)],
        distdir,
        scratch,
        fetch=refusing_fetch,
        progress=lambda done, total: seen.append((done, total)),
    )
    assert seen == [(1, 1)]


def test_mixed_outcomes_report_partial(tmp_path: Path) -> None:
    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    scratch = tmp_path / "scratch"
    make_tar(distdir / HELLO, {"a.txt": b"x"})
    (distdir / "mystery.bin").write_bytes(b"\x00\x01random")
    outcome = run_engine(
        [(CPV, HELLO), (CPV, "mystery.bin")],
        distdir,
        scratch,
        fetch=refusing_fetch,
    )
    assert outcome.status == "partial"
    assert outcome.reason is not None


def test_multiple_versions_get_their_own_directories(tmp_path: Path) -> None:
    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    scratch = tmp_path / "scratch"
    make_tar(distdir / "hello-2.12.1.tar.gz", {"a.txt": b"1"})
    make_tar(distdir / "hello-2.12.tar.gz", {"b.txt": b"2"})
    outcome = run_engine(
        [("app-misc/hello-2.12", "hello-2.12.tar.gz"), (CPV, HELLO)],
        distdir,
        scratch,
        fetch=refusing_fetch,
    )
    assert [v.cpv for v in outcome.versions] == ["app-misc/hello-2.12", CPV]
    first = scratch / "app-misc-hello-2.12" / "hello-2.12"
    second = scratch / "app-misc-hello-2.12.1" / "hello-2.12.1"
    assert first.is_dir() and second.is_dir()
    assert outcome.status == "ok"
