"""Unit tests for the package documentation tools (add-package-documentation
tasks 2.2–2.4, 3.1, 4.1–4.2).

The pure helpers are tested as pure; the reader is tested over fabricated
files in temporary directories; the map's blocking core is tested with the
Portage facade stubbed — no Gentoo, no Portage, no network. The real-Portage
coverage belongs to the integration suite and the host smoke test.
"""

from __future__ import annotations

import bz2
import gzip
import shutil
from collections.abc import Callable, Coroutine
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest

from mcp_gentoo import package_documentation as pd
from mcp_gentoo import portage_files, portage_read
from mcp_gentoo.portage_files import ContentsEntry, InstalledRecord
from mcp_gentoo.portage_read import (
    EbuildLocation,
    InspectionStatus,
    PackageMetadata,
    UpstreamRemoteId,
)

# --- helpers ---------------------------------------------------------------------------


def run(awaitable_factory: Callable[[], Coroutine[Any, Any, Any]]) -> Any:
    """Run a handler on the anyio runtime, as the SDK would."""
    return anyio.run(awaitable_factory)


def read_doc(path: str, **kwargs: Any) -> dict[str, Any]:
    return run(lambda: pd.handle_read_package_documentation(path, **kwargs))


def map_docs(package: str, **kwargs: Any) -> dict[str, Any]:
    kwargs.setdefault("ctx", SimpleNamespace(report_progress=_noop_report))
    return run(lambda: pd.handle_get_package_documentation(package, **kwargs))


async def _noop_report(*args: Any, **kwargs: Any) -> None:
    return None


def write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return str(path)


def fake_bin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, script: str) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    exe = bindir / name
    exe.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))


# --- pure helpers: classification ----------------------------------------------------------


def test_classify_doc_path_kinds() -> None:
    families = frozenset({"mc", "mc-4.8.33"})
    assert pd.classify_doc_path("/usr/share/man/man1/mc.1.bz2", families) == "man"
    assert pd.classify_doc_path("/usr/share/info/mc.info-1.bz2", families) == "info"
    assert pd.classify_doc_path("/usr/share/doc/mc-4.8.33/README.bz2", families) == "doc"
    assert pd.classify_doc_path("/usr/share/doc/mc/help.txt", families) == "doc"
    assert pd.classify_doc_path("/usr/share/mc/help/en.hlp", families) == "data"
    assert pd.classify_doc_path("/usr/share/licenses/mc/LICENSE", families) == "data"


def test_classify_doc_path_refusals() -> None:
    families = frozenset({"mc", "mc-4.8.33"})
    # Another package's doc directory is not this package's documentation.
    assert pd.classify_doc_path("/usr/share/doc/other-1.0/README", families) is None
    # Outside /usr/share there is nothing to inventory.
    assert pd.classify_doc_path("/usr/bin/mc", families) is None
    assert pd.classify_doc_path("/etc/mc.conf", families) is None
    # An info directory that is not an info file falls through to data.
    assert pd.classify_doc_path("/usr/share/info/dir", families) == "data"


def test_compressed_kind_by_extension() -> None:
    assert pd.compressed_kind("a.1.gz") == "gz"
    assert pd.compressed_kind("a.tgz") == "gz"
    assert pd.compressed_kind("a.1.bz2") == "bz2"
    assert pd.compressed_kind("a.tar.xz") == "xz"
    assert pd.compressed_kind("a.tar.zst") == "zst"
    assert pd.compressed_kind("a.1") is None


def test_map_remote_id_url() -> None:
    assert pd.map_remote_id_url("github", "zeroc-ice/ice") == "https://github.com/zeroc-ice/ice"
    assert pd.map_remote_id_url("gitlab", "group/proj") == "https://gitlab.com/group/proj"
    assert pd.map_remote_id_url("sourceforge", "proj") == "https://sourceforge.net/projects/proj"
    assert pd.map_remote_id_url("github", "https://github.com/x/y") == "https://github.com/x/y"
    assert pd.map_remote_id_url("cpe", "cpe:/a:gnu:hello") is None
    assert pd.map_remote_id_url("savannah", "hello") is None


def test_scan_repo_uri_hints() -> None:
    text = """# ebuild text
EGIT_REPO_URI="https://github.com/example/repo.git"
ESVN_REPO_URI='svn://example.com/svn'
OTHER_VALUE=1
"""
    hints = pd.scan_repo_uri_hints(text)
    assert [(h.variable, h.value, h.line_number) for h in hints] == [
        ("EGIT_REPO_URI", "https://github.com/example/repo.git", 2),
        ("ESVN_REPO_URI", "svn://example.com/svn", 3),
    ]
    assert pd.scan_repo_uri_hints("no hints here") == ()


# --- the reader: formats, compression, refusals --------------------------------------------


def test_plain_text_full_and_head(tmp_path: Path) -> None:
    target = write(tmp_path / "doc.txt", b"line one\nline two\nline three\n")
    full = read_doc(target)
    assert full["status"] == "ok"
    assert full["format"] == "text"
    assert full["compressed"] is None
    assert full["content"] == "line one\nline two\nline three\n"
    head = read_doc(target, mode="head", lines=2)
    assert head["lines"] == ["line one", "line two"]
    assert head["more_exists"] is True
    rng = read_doc(target, mode="range", start_line=2, lines=1)
    assert rng["lines"] == ["line two"]
    assert rng["first_line"] == 2 and rng["last_line"] == 2
    assert rng["more_before"] is True and rng["more_exists"] is True


@pytest.mark.parametrize(
    ("compress", "suffix", "expected"),
    [
        (gzip.compress, ".gz", "gz"),
        (lambda b: __import__("bz2").compress(b), ".bz2", "bz2"),
        (lambda b: __import__("lzma").compress(b), ".xz", "xz"),
    ],
)
def test_compressed_content_is_decompressed_and_named(
    tmp_path: Path, compress: Callable[[bytes], bytes], suffix: str, expected: str
) -> None:
    target = write(tmp_path / f"doc.txt{suffix}", compress(b"hello compressed world\n"))
    result = read_doc(target)
    assert result["status"] == "ok"
    assert result["compressed"] == expected
    assert result["format"] == "text"
    assert result["content"] == "hello compressed world\n"


def test_man_roff_is_detected_from_content(tmp_path: Path) -> None:
    roff = b'.TH MC 1 "2025" "1.0" "GNU Midnight Commander"\n.SH NAME\nmc - file manager\n'
    target = write(tmp_path / "mc.1", roff)
    result = read_doc(target, mode="head", lines=3)
    assert result["status"] == "ok"
    assert result["format"] == "man-roff"


def test_info_is_detected_from_header_and_tie_breaker(tmp_path: Path) -> None:
    info = write(tmp_path / "manual.info", b"File: manual.info,  Node: Top,  Up: (dir)\n")
    assert read_doc(info)["format"] == "info"
    plain = write(tmp_path / "notes.info", b"some plain-looking content\n")
    assert read_doc(plain)["format"] == "info"


def test_html_goes_through_the_converter_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_bin(tmp_path, monkeypatch, "html2text", "printf 'converted-local-html\\n'")
    target = write(tmp_path / "doc.html", b"<html><body><p>Hi</p></body></html>")
    result = read_doc(target)
    assert result["status"] == "ok"
    assert result["format"] == "html"
    assert result["converter"] == "html2text"
    assert result["content"] == "converted-local-html\n"


def test_html_without_a_converter_asks_to_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bindir = tmp_path / "emptybin"
    bindir.mkdir()
    monkeypatch.setenv("PATH", str(bindir))
    target = write(tmp_path / "doc.html", b"<html><body><p>Hi</p></body></html>")
    result = read_doc(target)
    assert result["status"] == "missing_html_converter"
    assert "app-text/html2text" in result["reason"]
    assert result["content"] is None


def test_binary_content_is_refused(tmp_path: Path) -> None:
    target = write(tmp_path / "blob.bin", b"\x00\x01\x02binary")
    result = read_doc(target)
    assert result["status"] == "is_binary"


def test_undecodable_content_is_refused(tmp_path: Path) -> None:
    target = write(tmp_path / "bad.txt", b"\xff\xfe\x81garbage")
    result = read_doc(target)
    assert result["status"] == "invalid_encoding"


def test_corrupt_gzip_is_refused(tmp_path: Path) -> None:
    target = write(tmp_path / "broken.gz", b"\x1f\x8b" + b"not-really-gzip")
    result = read_doc(target)
    assert result["status"] == "invalid_encoding"
    assert "corrupt" in result["reason"]


def test_gzip_bomb_hits_the_cap(tmp_path: Path) -> None:
    # A small gzip whose decompressed size passes the 8 MiB cap.
    bomb = gzip.compress(b"\0" * 0 + b"x" * (9 * 1024 * 1024))
    assert len(bomb) < 1024 * 1024
    target = write(tmp_path / "bomb.gz", bomb)
    result = read_doc(target)
    assert result["status"] == "file_too_large"


def test_zstd_without_the_tool_asks_to_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bindir = tmp_path / "emptybin"
    bindir.mkdir()
    monkeypatch.setenv("PATH", str(bindir))
    target = write(tmp_path / "pkg.txt.zst", b"\x28\xb5\x2f\xfd" + b"payload")
    result = read_doc(target)
    assert result["status"] == "missing_dependency"
    assert "app-arch/zstd" in result["reason"]


def test_zstd_with_the_tool_decompresses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A fake zstd that emits the prepared plaintext regardless of input:
    # the pump plumbing is what this test exercises, hermetically. The
    # cat it calls is resolved before PATH narrows to the fake bin.
    cat = shutil.which("cat")
    assert cat is not None
    plain = tmp_path / "plain.txt"
    plain.write_text("decompressed through the pump\n", encoding="utf-8")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    exe = bindir / "zstd"
    exe.write_text(f"#!/bin/sh\n{cat} {plain}\n", encoding="utf-8")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    target = write(tmp_path / "pkg.txt.zst", b"\x28\xb5\x2f\xfd" + b"payload")
    result = read_doc(target)
    assert result["status"] == "ok"
    assert result["compressed"] == "zst"
    assert result["content"] == "decompressed through the pump\n"


def test_reader_refusals(tmp_path: Path) -> None:
    missing = read_doc(str(tmp_path / "nope.txt"))
    assert missing["status"] == "not_found"
    relative = read_doc("relative.txt")
    assert relative["status"] == "invalid_path"
    directory = read_doc(str(tmp_path))
    assert directory["status"] == "special_file"


def test_reader_validates_mode_arguments(tmp_path: Path) -> None:
    target = write(tmp_path / "doc.txt", b"x\n")
    mode = read_doc(target, mode="middle")
    assert mode["status"] == "invalid_chunk"
    assert "mode must be one of full, head, tail, range" in mode["reason"]
    lines = read_doc(target, lines=0)
    assert lines["status"] == "invalid_chunk"
    assert "lines must be at least 1, got 0" in lines["reason"]
    missing = read_doc(target, mode="range")
    assert missing["status"] == "invalid_chunk"
    assert "start_line" in missing["reason"]


# --- the map: the blocking core with the facade stubbed ------------------------------------


def _stub_version(cpv: str, *, homepage: str = "", live: bool = False, src_uri: str = "") -> Any:
    return SimpleNamespace(cpv=cpv, homepage=homepage, live=live, src_uri=src_uri)


def _stub_inspection(
    versions: tuple[Any, ...], status: InspectionStatus = InspectionStatus.FOUND
) -> Any:
    package = SimpleNamespace(versions=versions) if versions else None
    return SimpleNamespace(status=status, package=package)


@pytest.fixture
def stubbed_map(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The facade surface the map's core touches, all stubbed."""
    from mcp_gentoo import portage_repositories

    distdir = tmp_path / "distfiles"
    distdir.mkdir()
    monkeypatch.setattr(portage_read, "is_valid_atom", lambda atom: True)
    monkeypatch.setattr(portage_read, "get_distdir", lambda: str(distdir))
    monkeypatch.setattr(portage_read, "split_cpv", lambda cpv: ("app-misc", "mc", "4.8.33", "r0"))
    monkeypatch.setattr(
        portage_repositories, "list_repositories", lambda: (SimpleNamespace(name="gentoo"),)
    )
    monkeypatch.setattr(
        portage_read,
        "locate_ebuilds",
        lambda cpvs: tuple(EbuildLocation(cpv=c, ebuild=None, repo_location=None) for c in cpvs),
    )
    monkeypatch.setattr(portage_read, "read_package_metadata", lambda path: None)
    monkeypatch.setattr(portage_files, "installed_records", lambda atom: None)
    return {"distdir": distdir, "monkeypatch": monkeypatch, "tmp_path": tmp_path}


def test_map_installed_inventory(tmp_path: Path, stubbed_map: dict[str, Any]) -> None:
    monkeypatch = stubbed_map["monkeypatch"]

    # The fabricated tree lives under tmp_path, but the production
    # classifier's rules are anchored at /usr/share — the pure-helper
    # tests above cover those rules; here the map core is exercised with
    # a tmp-anchored stand-in, which is what the wiring (record filtering,
    # stat facts, entry schema) is about.
    def classify_tmp(path: str, families: frozenset[str]) -> str | None:
        if "/man/" in path:
            return "man"
        if "/doc/other-" in path:
            return None  # another package's doc directory is not ours
        if "/doc/mc-4.8.33/" in path:
            return "doc"
        if path.startswith("/usr/share/"):
            return "data"
        return None

    monkeypatch.setattr(pd, "classify_doc_path", classify_tmp)
    man = write(tmp_path / "usr/share/man/man1/mc.1.bz2", bz2.compress(b".TH MC 1\n"))
    doc = write(tmp_path / "usr/share/doc/mc-4.8.33/README.bz2", bz2.compress(b"readme\n"))
    other = write(tmp_path / "usr/share/doc/other-1.0/README", b"not ours\n")
    vdb_ebuild = write(tmp_path / "var/db/pkg/app-misc/mc-4.8.33/mc-4.8.33.ebuild", b"EAPI=8\n")
    record = InstalledRecord(
        cpv="app-misc/mc-4.8.33",
        entries=(
            ContentsEntry(kind="obj", path=man),
            ContentsEntry(kind="obj", path=doc),
            ContentsEntry(kind="obj", path=other),
            ContentsEntry(kind="dir", path="/usr/share/doc/mc-4.8.33"),
            ContentsEntry(kind="obj", path="/usr/share/licenses/mc/LICENSE"),
            ContentsEntry(kind="obj", path="/usr/bin/mc"),
        ),
        vdb_ebuild=vdb_ebuild,
    )
    monkeypatch.setattr(portage_files, "installed_records", lambda atom: (record,))
    monkeypatch.setattr(
        portage_read,
        "inspect_package",
        lambda package, version=None: _stub_inspection(
            (_stub_version("app-misc/mc-4.8.33", homepage="https://mc.example.org/"),)
        ),
    )

    result = map_docs("app-misc/mc", limit=1000)
    assert result["status"] == "ok"
    assert result["installed"] is True
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for entry in result["sources"]:
        by_kind.setdefault(entry["kind"], []).append(entry)
    assert [e["location"] for e in by_kind["man"]] == [man]
    assert by_kind["man"][0]["compressed"] == "bz2"
    assert by_kind["man"][0]["read_with"] == "read_package_documentation"
    assert [e["location"] for e in by_kind["doc"]] == [doc]
    # Another package's doc entry and non-/usr/share entries are not ours.
    assert other not in [e["location"] for entries in by_kind.values() for e in entries]
    assert "/usr/bin/mc" not in [e["location"] for entries in by_kind.values() for e in entries]
    assert by_kind["data"][0]["location"] == "/usr/share/licenses/mc/LICENSE"
    assert by_kind["ebuild-copy"][0]["location"] == vdb_ebuild
    assert by_kind["upstream"][0]["location"] == "https://mc.example.org/"
    assert by_kind["upstream"][0]["read_with"] == "fetch_url"


def test_map_tree_only_reports_not_installed(tmp_path: Path, stubbed_map: dict[str, Any]) -> None:
    monkeypatch = stubbed_map["monkeypatch"]
    distfile = stubbed_map["distdir"] / "mc-4.8.33.tar.xz"
    write(distfile, b"xz-bytes")
    monkeypatch.setattr(
        portage_read,
        "inspect_package",
        lambda package, version=None: _stub_inspection(
            (
                _stub_version(
                    "app-misc/mc-4.8.33",
                    src_uri="mirror://gentoo/dist/mc-4.8.33.tar.xz doc? ( mc-docs.pdf )",
                ),
            )
        ),
    )
    monkeypatch.setattr(
        portage_read,
        "locate_ebuilds",
        lambda cpvs: (
            EbuildLocation(
                cpv="app-misc/mc-4.8.33",
                ebuild="/repo/app-misc/mc/mc-4.8.33.ebuild",
                repo_location="/repo",
            ),
        ),
    )
    monkeypatch.setattr(portage_read, "read_package_metadata", lambda path: None)

    result = map_docs("app-misc/mc", limit=1000)
    assert result["installed"] is False
    kinds = {entry["kind"]: entry for entry in result["sources"]}
    for kind in ("man", "info", "doc", "data"):
        assert kinds[kind]["status"] == "not_installed"
    distfiles = [e for e in result["sources"] if e["kind"] == "distfile"]
    by_status = {e["status"]: e for e in distfiles}
    assert by_status["found"]["location"] == str(distfile)
    assert by_status["found"]["read_with"] == "extract_package_source"
    skipped = [e for e in distfiles if e["status"] == "skipped"]
    assert skipped and "doc" in (skipped[0]["detail"] or "")


def test_map_live_ebuild_repo_uri_hint(tmp_path: Path, stubbed_map: dict[str, Any]) -> None:
    monkeypatch = stubbed_map["monkeypatch"]
    ebuild = write(
        tmp_path / "vdb/mc-9999.ebuild",
        b'EAPI=8\ninherit git-r3\nEGIT_REPO_URI="https://example.org/mc.git"\n',
    )
    record = InstalledRecord(
        cpv="app-misc/mc-9999",
        entries=(),
        vdb_ebuild=ebuild,
    )
    monkeypatch.setattr(portage_files, "installed_records", lambda atom: (record,))
    monkeypatch.setattr(
        portage_read,
        "inspect_package",
        lambda package, version=None: _stub_inspection(
            (_stub_version("app-misc/mc-9999", live=True),)
        ),
    )
    result = map_docs("app-misc/mc", limit=1000)
    hints = [e for e in result["sources"] if e["kind"] == "repo-uri"]
    assert len(hints) == 1
    assert hints[0]["location"] == "https://example.org/mc.git"
    assert hints[0]["read_with"] == "fetch_url"
    assert "line 3" in hints[0]["detail"]


def test_map_remote_id_urls_and_verbatim_passthrough(
    tmp_path: Path, stubbed_map: dict[str, Any]
) -> None:
    monkeypatch = stubbed_map["monkeypatch"]
    metadata = PackageMetadata(
        path="/repo/app-misc/mc/metadata.xml",
        remote_ids=(
            UpstreamRemoteId(type="github", value="mc/core"),
            UpstreamRemoteId(type="cpe", value="cpe:/a:mc:mc"),
        ),
        has_longdescription=True,
        maintainers=("mc@example.org",),
    )
    monkeypatch.setattr(portage_read, "read_package_metadata", lambda path: metadata)
    write(tmp_path / "repo/app-misc/mc/mc-4.8.33.ebuild", b"EAPI=8\n")
    monkeypatch.setattr(
        portage_read,
        "locate_ebuilds",
        lambda cpvs: (
            EbuildLocation(
                cpv="app-misc/mc-4.8.33",
                ebuild=str(tmp_path / "repo/app-misc/mc/mc-4.8.33.ebuild"),
                repo_location=str(tmp_path / "repo"),
            ),
        ),
    )
    monkeypatch.setattr(
        portage_read,
        "inspect_package",
        lambda package, version=None: _stub_inspection((_stub_version("app-misc/mc-4.8.33"),)),
    )
    result = map_docs("app-misc/mc", limit=1000)
    upstream = {e["location"]: e for e in result["sources"] if e["kind"] == "upstream"}
    assert upstream["https://github.com/mc/core"]["detail"] == "remote-id type=github"
    assert upstream["cpe:/a:mc:mc"]["read_with"] is None
    assert "not mappable" in upstream["cpe:/a:mc:mc"]["detail"]
    meta = [e for e in result["sources"] if e["kind"] == "metadata"][0]
    assert meta["status"] == "found"
    assert "has longdescription" in meta["detail"]
    assert "mc@example.org" in meta["detail"]


def test_map_refusals_and_pagination(stubbed_map: dict[str, Any]) -> None:
    monkeypatch = stubbed_map["monkeypatch"]
    monkeypatch.setattr(portage_read, "is_valid_atom", lambda atom: False)
    bad = map_docs("hello")
    assert bad["status"] == "invalid_atom"
    monkeypatch.setattr(portage_read, "is_valid_atom", lambda atom: True)
    monkeypatch.setattr(
        portage_read,
        "inspect_package",
        lambda package, version=None: _stub_inspection(
            (), status=InspectionStatus.PACKAGE_NOT_FOUND
        ),
    )
    missing = map_docs("zzz/nope")
    assert missing["status"] == "package_not_found"
    assert missing["sources"] == []
    # The default page size is the query-conventions 512, applied
    # uniformly (design decision 10).
    assert missing["limit"] == 512

    versions = tuple(
        _stub_version(f"app-misc/mc-{i}.0", homepage=f"https://mc{i}.example.org/")
        for i in range(15)
    )
    monkeypatch.setattr(
        portage_read, "inspect_package", lambda package, version=None: _stub_inspection(versions)
    )
    page = map_docs("app-misc/mc", offset=2, limit=5)
    assert page["total"] >= 15
    assert len(page["sources"]) == 5
    assert page["offset"] == 2 and page["limit"] == 5
    kinds = [pd.KIND_ORDER.index(e["kind"]) for e in page["sources"]]
    assert kinds == sorted(kinds)  # deterministic kind order within the page
