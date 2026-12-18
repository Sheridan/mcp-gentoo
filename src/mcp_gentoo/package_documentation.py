"""The package documentation tools (capability: ``package-documentation``).

Two tools complete the documentation-discovery set:

- ``get_package_documentation`` — the map. A thin, self-describing index
  of where a package's documentation lives: the installed files its
  database records classify as documentation, the tree's metadata
  pointers (homepage, remote-id URLs, metadata.xml), the ebuild
  artifacts (the vdb copy, the repository ebuild, the patch directory,
  the repository ChangeLog, live-ebuild repository hints), and the
  distfiles with their DISTDIR status. Every entry is a typed pointer
  with a ``read_with`` hint naming the tool that consumes it — the map
  never inlines content (design decision 2).
- ``read_package_documentation`` — the reader. Any absolute path, served
  with transparent decompression and the format named: man roff and info
  raw (readable, no new dependencies), local HTML through the shared
  converter chain, text as-is — in the ``read_file`` modes.

All Portage access goes through the typed facade (:mod:`mcp_gentoo.
portage_read`, :mod:`mcp_gentoo.portage_files`,
:mod:`mcp_gentoo.portage_repositories`) under the process lock, so no
untyped Portage object crosses this boundary (ADR 0003). The map is
guarded during synchronization — it reads tree metadata; the reader is a
plain filesystem read, never protected (protection covers mutations).
The handler docstrings are what MCP clients see as tool descriptions —
one source of truth for both.
"""

from __future__ import annotations

import asyncio
import bz2
import functools
import gzip
import io
import logging
import lzma
import os
import re
import shutil
import stat
import subprocess
import zlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from mcp.server.mcpserver import Context
from mcp_types import ToolAnnotations

from mcp_gentoo import portage_files, portage_read, portage_repositories, source_extraction
from mcp_gentoo.fs_inputs import FsInputError, validate_path
from mcp_gentoo.fs_io import BINARY_PROBE_BYTES, resolve_full_read_max_bytes
from mcp_gentoo.fs_status import reason_for_error, status_for_error
from mcp_gentoo.html_convert import MISSING_CONVERTER_PACKAGE, convert_html
from mcp_gentoo.query_args import require_page, require_read_window, resolve_default_limit
from mcp_gentoo.scan_runner import ScanControls, run_scan
from mcp_gentoo.sync_guard import guard_during_sync
from mcp_gentoo.text_modes import resolve_head_tail_lines, slice_text

if TYPE_CHECKING:
    from collections.abc import Callable

    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

TOOL_NAMES = ("get_package_documentation", "read_package_documentation")
"""The MCP tool names clients see, in registration order."""

READ_ONLY = ToolAnnotations(read_only_hint=True)
"""Both tools are reads: the map fetches nothing and writes nothing; the
reader decompresses in memory. The set's only writer is
``extract_package_source``."""

CONVERT_TIMEOUT_SECONDS: int | None = None
"""The per-converter subprocess timeout of the reader's HTML conversion.

The fetch tool bounds conversion by its transfer cap and timeout; the
reader has no network bound to reuse, so the converter gets its own
generous-but-bounded budget (design decision 11: no new config section —
``[read_limits]`` caps the size side via the configured full-read cap).

Unset until the entry point bridges ``[timeouts].doc_convert`` at startup
(ADR 0033); :func:`resolve_convert_timeout` fails loudly when
unconfigured. The private ``_ZSTD_TIMEOUT_SECONDS`` stays a mechanics
constant — ``doc_convert`` covers the documentation converter family.
"""


def configure_convert_timeout(seconds: int) -> None:
    """Bridge the configured conversion timeout; called once at startup.

    The loader has already validated the value (positive — the same domain
    call-time enforcement uses), so this only installs it.
    """
    global CONVERT_TIMEOUT_SECONDS
    CONVERT_TIMEOUT_SECONDS = seconds


def resolve_convert_timeout() -> int:
    """The configured per-converter timeout.

    Raises:
        RuntimeError: When unconfigured — a programming error surfacing as
            a server fault, never as a caller refusal.
    """
    if CONVERT_TIMEOUT_SECONDS is None:
        raise RuntimeError(
            "the documentation convert timeout is not configured — the entry "
            "point must bridge [timeouts].doc_convert before serving"
        )
    return CONVERT_TIMEOUT_SECONDS


_ZSTD_TIMEOUT_SECONDS = 30
"""The zstd subprocess timeout of the reader's decompression."""

KIND_ORDER = (
    "man",
    "info",
    "doc",
    "data",
    "ebuild-copy",
    "ebuild",
    "patches",
    "changelog",
    "metadata",
    "upstream",
    "repo-uri",
    "distfile",
)
"""The deterministic source-kind order: the local files first — man,
info, doc, data — then the ebuild artifacts, then the pointers
(metadata, upstream, repo-uri), then the distfiles last."""

_REPO_URI_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*_REPO_URI)\s*=\s*(.*)$")
"""A ``*_REPO_URI=`` assignment line in ebuild text — the live-ebuild
repository hint (design decision 4: a text scan, never sourcing)."""

_TH_MACRO = re.compile(r"^\.TH[\s(]")
"""A man page's title macro — the man-roff format marker."""

_DECOMPRESSION_ERRORS = (OSError, EOFError, ValueError, zlib.error, lzma.LZMAError)
"""What a corrupt or truncated compressed stream raises across gzip,
bzip2, and xz — one refusal, ``invalid_encoding``, for all of them."""


# --- pure helpers: classification and mapping --------------------------------------


def classify_doc_path(path: str, families: frozenset[str]) -> str | None:
    """Classify a CONTENTS-recorded path: ``man``, ``info``, ``doc``, ``data``, or ``None``.

    The rules are prefix rules on ``/usr/share`` (design decision 1):
    ``/usr/share/man/**`` is a man page, ``/usr/share/info/*.info*`` an
    info file, ``/usr/share/doc/<family>/**`` the package's own doc
    directory when the family matches one of the package's name forms,
    and any other recorded ``/usr/share`` entry is package ``data`` —
    licenses, desktop files, completions. Everything outside
    ``/usr/share`` is not documentation, and a ``/usr/share/doc`` entry
    of a *different* package is not this package's documentation either:
    both classify ``None`` and stay out of the map.
    """
    if not path.startswith("/usr/share/"):
        return None
    rest = path[len("/usr/share/") :]
    if rest.startswith("man/"):
        return "man"
    head, _, tail = rest.partition("/")
    if head == "info" and ".info" in tail.rsplit("/", 1)[-1]:
        return "info"
    if head == "doc":
        family = tail.partition("/")[0]
        return "doc" if family in families else None
    return "data"


def doc_families(cpv: str) -> frozenset[str]:
    """The name forms a package's doc directory may use, from its CPV.

    ``app-misc/hello-2.12.3-r1`` accepts ``hello``, ``hello-2.12.3``,
    and ``hello-2.12.3-r1`` — the three forms Gentoo's doc installs use.
    The split is Portage's ``catpkgsplit`` through the facade, so
    hyphenated package names split correctly.
    """
    _cat, pkg, ver, rev = portage_read.split_cpv(cpv)
    families = {pkg, f"{pkg}-{ver}"}
    if rev != "r0":
        families.add(f"{pkg}-{ver}-{rev}")
    return frozenset(families)


_COMPRESSED_BY_EXT = {
    ".gz": "gz",
    ".tgz": "gz",
    ".bz2": "bz2",
    ".tbz2": "bz2",
    ".xz": "xz",
    ".txz": "xz",
    ".zst": "zst",
}


def compressed_kind(path: str) -> str | None:
    """The compression a path's extension denotes, or ``None``.

    The extension is the map's report of what the reader will undo; the
    reader itself decides by magic bytes, never by name (spec: formats
    are detected from content, extension as tie-breaker).
    """
    lowered = path.lower()
    for ext, kind in _COMPRESSED_BY_EXT.items():
        if lowered.endswith(ext):
            return kind
    return None


def map_remote_id_url(remote_type: str, value: str) -> str | None:
    """The upstream URL a known remote-id type denotes, or ``None``.

    ``github`` → ``https://github.com/<id>``, ``gitlab`` →
    ``https://gitlab.com/<id>``, ``sourceforge`` →
    ``https://sourceforge.net/projects/<id>``; a value that is already an
    http(s) URL passes through verbatim. Unknown types and non-URL ids
    (``cpe`` and friends) map to ``None`` — the caller reports them
    verbatim rather than dropping them (spec: remote-id entries of
    unknown types are reported; design decision 3).
    """
    if value.startswith(("http://", "https://")):
        return value
    if remote_type == "github":
        return f"https://github.com/{value}"
    if remote_type == "gitlab":
        return f"https://gitlab.com/{value}"
    if remote_type == "sourceforge":
        return f"https://sourceforge.net/projects/{value}"
    return None


@dataclass(frozen=True, slots=True)
class RepoUriHint:
    """One ``*_REPO_URI=`` assignment found in ebuild text."""

    variable: str
    value: str
    line_number: int


def scan_repo_uri_hints(text: str) -> tuple[RepoUriHint, ...]:
    """The repository-URI hints an ebuild's text carries (pure).

    A line scan for ``<NAME>_REPO_URI=`` assignments — the values are
    reported as recorded, quotes stripped, variable references intact:
    hints, never resolutions (design decision 4: the ebuild is read as
    text, never sourced or executed).
    """
    hints: list[RepoUriHint] = []
    for number, line in enumerate(text.splitlines(), start=1):
        match = _REPO_URI_LINE.match(line)
        if match is None:
            continue
        variable, value = match.group(1), match.group(2).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if value:
            hints.append(RepoUriHint(variable=variable, value=value, line_number=number))
    return tuple(hints)


def _source(
    kind: str,
    cpv: str | None,
    location: str | None,
    status: str,
    read_with: str | None,
    *,
    compressed: str | None = None,
    size_bytes: int | None = None,
    detail: str | None = None,
) -> dict[str, Any]:
    """One map entry — every key present for every status."""
    return {
        "kind": kind,
        "cpv": cpv,
        "location": location,
        "compressed": compressed,
        "size_bytes": size_bytes,
        "status": status,
        "read_with": read_with,
        "detail": detail,
    }


def _stat_facts(path: str | None) -> tuple[str, int | None]:
    """``(status, size_bytes)`` of a recorded path: ``found`` or ``missing``."""
    if not path:
        return "missing", None
    try:
        info = os.stat(path)
    except OSError:
        return "missing", None
    if not stat.S_ISREG(info.st_mode):
        return "missing", None
    return "found", info.st_size


def _read_text_file(path: str) -> str:
    """A text file's content, replacement-decoded — hints tolerate odd bytes."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return ""


# --- the map's blocking core ----------------------------------------------------------


def _map_sync(
    package: str,
    version: str | None,
    *,
    progress: Callable[[int, int], None] | None = None,
    should_abort: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """The blocking core: resolution, inventory, and pointers (ADR 0003 facade).

    Every Portage call happens here, on the worker thread ``run_scan``
    provides — Portage's synchronous API refuses to run inside a
    running event loop.
    """
    if not portage_read.is_valid_atom(package):
        return _refusal(
            "invalid_atom",
            f"{package!r} is not a valid package atom — the accepted forms are "
            "category/package, =category/package-version, operator forms, slot "
            "suffixes, and USE-dependency suffixes (query conventions)",
            package,
            version,
        )
    inspection = portage_read.inspect_package(package, version)
    if inspection.status is portage_read.InspectionStatus.PACKAGE_NOT_FOUND:
        return _refusal(
            "package_not_found",
            f"no package matches {package!r} in any configured repository",
            package,
            version,
        )
    if inspection.status is portage_read.InspectionStatus.VERSION_NOT_FOUND:
        return _refusal(
            "version_not_found",
            f"the tree carries no version of {package!r} named {version!r}",
            package,
            version,
        )
    assert inspection.package is not None  # FOUND always carries the package
    versions = inspection.package.versions

    records = {record.cpv: record for record in portage_files.installed_records(package) or ()}
    installed = bool(records)
    distdir = portage_read.get_distdir()
    known_repos = frozenset(entry.name for entry in portage_repositories.list_repositories())
    locations = {loc.cpv: loc for loc in portage_read.locate_ebuilds([v.cpv for v in versions])}

    sources: list[dict[str, Any]] = []
    upstream_seen: set[str] = set()
    metadata_done = False

    for info in versions:
        loc = locations.get(info.cpv)
        record = records.get(info.cpv)
        package_dir = os.path.dirname(loc.ebuild) if loc and loc.ebuild else None

        # The installed inventory: the database's own records, classified.
        if record is not None:
            families = doc_families(info.cpv)
            for entry in record.entries:
                if entry.kind not in ("obj", "sym"):
                    continue  # directory, device, and FIFO records are containers
                kind = classify_doc_path(entry.path, families)
                if kind is None:
                    continue
                status, size = _stat_facts(entry.path)
                sources.append(
                    _source(
                        kind,
                        info.cpv,
                        entry.path,
                        status,
                        "read_package_documentation",
                        compressed=compressed_kind(entry.path),
                        size_bytes=size,
                    )
                )
            vdb_status, vdb_size = _stat_facts(record.vdb_ebuild)
            sources.append(
                _source(
                    "ebuild-copy",
                    info.cpv,
                    record.vdb_ebuild,
                    vdb_status,
                    "read_package_documentation",
                    size_bytes=vdb_size,
                )
            )

        # The tree's ebuild artifacts, per version.
        ebuild_status, ebuild_size = (
            _stat_facts(loc.ebuild) if loc and loc.ebuild else ("missing", None)
        )
        sources.append(
            _source(
                "ebuild",
                info.cpv,
                loc.ebuild if loc else None,
                ebuild_status,
                "read_package_documentation",
                size_bytes=ebuild_size,
                detail=(
                    None if loc and loc.ebuild else "no configured repository carries this version"
                ),
            )
        )
        if package_dir:
            patches = os.path.join(package_dir, "files")
            patches_status = "found" if os.path.isdir(patches) else "missing"
            sources.append(
                _source(
                    "patches",
                    info.cpv,
                    patches,
                    patches_status,
                    "list_directory",
                    detail="the repository's patch directory for the package",
                )
            )
        if loc and loc.repo_location:
            changelog = os.path.join(loc.repo_location, "ChangeLog")
            cl_status, cl_size = _stat_facts(changelog)
            sources.append(
                _source(
                    "changelog",
                    None,
                    changelog,
                    cl_status,
                    "read_package_documentation",
                    size_bytes=cl_size,
                )
            )

        # Live ebuilds: the repository hints in the ebuild text.
        if info.live:
            ebuild_text_path = None
            if record is not None and os.path.isfile(record.vdb_ebuild):
                ebuild_text_path = record.vdb_ebuild
            elif loc and loc.ebuild and os.path.isfile(loc.ebuild):
                ebuild_text_path = loc.ebuild
            if ebuild_text_path is not None:
                for hint in scan_repo_uri_hints(_read_text_file(ebuild_text_path)):
                    sources.append(
                        _source(
                            "repo-uri",
                            info.cpv,
                            hint.value,
                            "found",
                            "fetch_url",
                            detail=(
                                f"{hint.variable} at {ebuild_text_path} line {hint.line_number}"
                            ),
                        )
                    )

        # The distfiles, with their DISTDIR status.
        for dist in source_extraction.parse_src_uri(info.src_uri, known_repos):
            if dist.condition is not None:
                sources.append(
                    _source(
                        "distfile",
                        info.cpv,
                        None,
                        "skipped",
                        "extract_package_source",
                        detail=f"USE-conditional entry ({dist.condition}); uri {dist.uri}",
                    )
                )
                continue
            dist_path = os.path.join(distdir, dist.filename)
            status, size = _stat_facts(dist_path)
            sources.append(
                _source(
                    "distfile",
                    info.cpv,
                    dist_path,
                    status,
                    "extract_package_source",
                    compressed=compressed_kind(dist.filename),
                    size_bytes=size,
                    detail=f"uri {dist.uri}",
                )
            )

        # Package-level pointers, once per distinct value: the homepage.
        if info.homepage and info.homepage not in upstream_seen:
            upstream_seen.add(info.homepage)
            sources.append(
                _source("upstream", None, info.homepage, "found", "fetch_url", detail="HOMEPAGE")
            )

        # The metadata.xml pointer and its remote-id URLs — once per package.
        if not metadata_done and package_dir:
            metadata_done = True
            metadata_path = os.path.join(package_dir, "metadata.xml")
            metadata = portage_read.read_package_metadata(metadata_path)
            if metadata is not None:
                detail_parts = []
                if metadata.has_longdescription:
                    detail_parts.append("has longdescription")
                if metadata.maintainers:
                    detail_parts.append("maintainers: " + ", ".join(metadata.maintainers))
                sources.append(
                    _source(
                        "metadata",
                        None,
                        metadata_path,
                        "found",
                        "read_package_documentation",
                        detail="; ".join(detail_parts) or None,
                    )
                )
                for remote in metadata.remote_ids:
                    url = map_remote_id_url(remote.type, remote.value)
                    if url is not None and url not in upstream_seen:
                        upstream_seen.add(url)
                        sources.append(
                            _source(
                                "upstream",
                                None,
                                url,
                                "found",
                                "fetch_url",
                                detail=f"remote-id type={remote.type}",
                            )
                        )
                    elif url is None:
                        sources.append(
                            _source(
                                "upstream",
                                None,
                                remote.value,
                                "found",
                                None,
                                detail=f"remote-id type={remote.type} — not mappable to a URL",
                            )
                        )
            else:
                sources.append(
                    _source(
                        "metadata",
                        None,
                        metadata_path,
                        "missing",
                        "read_package_documentation",
                        detail="the package carries no metadata.xml — normal, not an error",
                    )
                )

    if not installed:
        # The spec: local categories report not-installed, never omitted.
        for kind in ("man", "info", "doc", "data"):
            sources.append(
                _source(
                    kind,
                    None,
                    None,
                    "not_installed",
                    None,
                    detail=(
                        "no installed version matches — the installed database is "
                        "the only source of local file records"
                    ),
                )
            )

    sources.sort(
        key=lambda entry: (
            KIND_ORDER.index(entry["kind"]),
            entry["cpv"] or "",
            entry["location"] or "",
        )
    )
    if progress is not None:
        progress(len(sources), len(sources))
    return {
        "status": "ok",
        "reason": None,
        "package": package,
        "version": version,
        "installed": installed,
        "distdir": distdir,
        "sources": sources,
        "total": len(sources),
    }


def _refusal(status: str, reason: str, package: str, version: str | None) -> dict[str, Any]:
    """A call-level refusal — every key present for every status."""
    return {
        "status": status,
        "reason": reason,
        "package": package,
        "version": version,
        "installed": False,
        "distdir": None,
        "sources": [],
        "total": 0,
    }


# --- the map's handler -----------------------------------------------------------------


@guard_during_sync
async def handle_get_package_documentation(
    package: str,
    version: str | None = None,
    offset: int = 0,
    limit: int | None = None,
    *,
    ctx: Context,
) -> dict[str, Any]:
    """Map where a package's documentation lives — every source, as typed pointers.

    For every version of ``package`` (all when ``version`` is omitted,
    oldest first), the map inventories the documentation the installed
    database records for it — man pages, info files, the package's
    ``/usr/share/doc`` directory, and its other ``/usr/share`` files —
    plus the tree's pointers: the homepage, the upstream URLs derived
    from metadata.xml remote-ids, the metadata.xml file itself, the
    ebuild artifacts (the vdb copy, the repository ebuild, the patch
    directory, the repository ChangeLog), live-ebuild repository-URI
    hints, and the distfiles with their DISTDIR status.

    **Every entry is a pointer, never content** — kind, location,
    compression, size, status, and a ``read_with`` hint naming the tool
    that consumes it: ``read_package_documentation`` for local files,
    ``fetch_url`` for URLs, ``extract_package_source`` for distfiles,
    ``list_directory`` for the patch directory. The map makes no network
    request and writes nothing; read the content the pointers name.

    Entry statuses: ``found`` (the file exists / the pointer is derived),
    ``missing`` (recorded but gone, or no repository carries the
    version), ``skipped`` (a USE-conditional distfile — reported with
    its condition, never fetched), and ``not_installed`` (a local
    category with no installed version to inventory — reported, never
    omitted). A package in no repository reports ``package_not_found``;
    an invalid atom reports ``invalid_atom``; during a synchronization
    the tool refuses with ``sync_in_progress``. Works for tree-only
    packages: the metadata and distfile sources are returned, and the
    local categories say not-installed.

    Sources are ordered by kind (man, info, doc, data, ebuild-copy,
    ebuild, patches, changelog, metadata, upstream, repo-uri, distfile),
    then CPV, then location, and paginate with ``offset`` and ``limit``
    (the server-configured default — 64 in the shipped configuration,
    applied like every other list on the server). ``total`` counts the full
    list; ``installed`` says whether any version is in the database.

    Args:
        package: A package atom in the query-conventions grammar.
        version: A version. When named, only that version is mapped;
            when omitted, every version in the tree is.
        offset: How many sources to skip (at least 0).
        limit: The page size (at least 1; the server-configured default —
            64 in the shipped configuration — when omitted; no hard maximum).

    Returns:
        A JSON-compatible dict with ``status`` (``ok``,
        ``invalid_atom``, ``package_not_found``, ``version_not_found``,
        ``sync_in_progress``, or ``invalid_page`` — the pagination
        arguments outside their domain), ``reason``, ``package`` and
        ``version`` echoed back, ``installed``, ``distdir``, ``sources`` —
        the page, each entry ``{kind, cpv, location, compressed,
        size_bytes, status, read_with, detail}`` —, ``total``, ``offset``,
        and ``limit``. Every key is present for every status.
    """
    if limit is None:
        limit = resolve_default_limit()
    refusal = require_page(offset, limit)
    if refusal is not None:
        return {"status": refusal[0], "reason": refusal[1]}
    controls = ScanControls()
    result: dict[str, Any] = await run_scan(
        functools.partial(_map_sync, package, version),
        controls,
        ctx,
        message=f"mapping the documentation of {package}",
    )
    sources: list[dict[str, Any]] = result["sources"]
    result["sources"] = sources[offset : offset + limit]
    result["offset"] = offset
    result["limit"] = limit
    return result


# --- the reader -------------------------------------------------------------------------


def _decompress_bounded(make: Callable[[], Any], raw: bytes, cap: int) -> bytes:
    """Decompress *raw* under *cap* bytes; the caller checks the bound.

    The stdlib decompressors take a ``max_length`` — the cap is enforced
    during decompression, so a bomb cannot balloon memory. Corrupt or
    truncated streams raise into the caller's ``invalid_encoding``
    refusal (design decision: the read limits apply post-decompression,
    exact).
    """
    out: bytes = make().decompress(raw, cap + 1)
    return out


def _decompress_gzip(raw: bytes, cap: int) -> bytes:
    """Decompress gzip data under *cap* bytes via ``GzipFile.read``.

    Python 3.14 removed ``gzip.decompressobj``; ``GzipFile`` over a
    buffer is the bounded reader — ``read(cap + 1)`` never materialises
    more than the cap plus the one byte that proves it, and a truncated
    stream raises ``EOFError`` into the refusal.
    """
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as handle:
        return handle.read(cap + 1)


def _decompress_zstd(raw: bytes, cap: int) -> tuple[bytes | None, str | None, str | None]:
    """Decompress zstd data through ``zstd -d -c``: ``(data, status, reason)``.

    The pump reads the child's stdout in chunks and stops at the cap —
    the CLI has no output bound of its own. A missing tool returns the
    ``missing_dependency`` status naming ``app-arch/zstd``; a corrupt
    stream returns ``invalid_encoding`` with the tool's error tail.
    """
    zstd = shutil.which("zstd")
    if zstd is None:
        return None, "missing_dependency", "the zstd tool is not installed — install app-arch/zstd"
    try:
        proc = subprocess.Popen(
            [zstd, "-d", "-c"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError as exc:
        return None, "read_timeout", f"zstd could not start: {exc}"
    assert proc.stdin is not None and proc.stdout is not None
    chunks: list[bytes] = []
    total = 0
    try:
        proc.stdin.write(raw)
        proc.stdin.close()
        while True:
            chunk = proc.stdout.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > cap:
                return None, "file_too_large", f"the decompressed content passes the {cap}-byte cap"
            chunks.append(chunk)
        stderr_tail = b""
        if proc.stderr is not None:
            try:
                stderr_tail = proc.stderr.read()
            except OSError:
                pass
        try:
            proc.wait(timeout=_ZSTD_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            return None, "read_timeout", f"zstd did not finish within {_ZSTD_TIMEOUT_SECONDS}s"
        if proc.returncode != 0:
            tail = stderr_tail.decode("utf-8", "replace").strip()[-200:]
            return (
                None,
                "invalid_encoding",
                f"zstd exited {proc.returncode}" + (f": {tail}" if tail else ""),
            )
        return b"".join(chunks), None, None
    except OSError as exc:
        return None, "read_timeout", f"the zstd decompression failed: {exc}"
    finally:
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        if proc.poll() is None:
            proc.kill()


def _detect_format(text: str, path: str) -> str:
    """The content format the reader names: ``html``, ``man-roff``, ``info``, ``text``.

    Detection is by content first (design decision 6): a ``.TH`` macro
    marks man roff, an ``Info:``/``File:`` header line marks an info
    file, a doctype or ``<html`` opening marks HTML. The file name is
    the tie-breaker the spec allows: a ``.info`` in the name settles an
    otherwise plain-looking info part.
    """
    head = text[:4096].lstrip("\ufeff").lstrip()
    lowered = head.lower()
    if lowered.startswith("<!doctype html") or lowered.startswith("<html"):
        return "html"
    first_lines = [line for line in head.splitlines()[:50] if line.strip()][:3]
    if any(_TH_MACRO.match(line) for line in first_lines):
        return "man-roff"
    if first_lines and (first_lines[0].startswith("Info:") or first_lines[0].startswith("File:")):
        return "info"
    if ".info" in os.path.basename(path).lower():
        return "info"
    return "text"


def _read_doc_sync(path: str, mode: str, lines: int, start_line: int | None) -> dict[str, Any]:
    """The blocking core of the reader: decompress, detect, convert, slice."""
    base: dict[str, Any] = {
        "path": path,
        "mode": mode,
        "format": None,
        "compressed": None,
        "converter": None,
        "size_bytes": None,
        "content": None,
        "lines": None,
        "lines_returned": 0,
        "more_exists": False,
        "line_truncated": False,
    }
    if mode == "range":
        base["first_line"] = None
        base["last_line"] = None
        base["more_before"] = False

    def refuse(status: str, reason: str) -> dict[str, Any]:
        return {"status": status, "reason": reason, **base}

    try:
        info = os.stat(path)
    except FileNotFoundError:
        return refuse("not_found", f"{path!r} does not exist")
    except OSError as exc:
        return refuse(str(status_for_error(exc)), reason_for_error(exc))
    if not stat.S_ISREG(info.st_mode):
        return refuse("special_file", f"{path!r} is not a regular file — the reader serves files")
    base["size_bytes"] = info.st_size

    cap = resolve_full_read_max_bytes()
    try:
        with open(path, "rb") as handle:
            raw = handle.read(cap + 1)
    except OSError as exc:
        return refuse(str(status_for_error(exc)), reason_for_error(exc))
    if len(raw) > cap:
        return refuse(
            "file_too_large",
            f"{path!r} is {info.st_size} bytes — above the {cap}-byte cap",
        )

    head = raw[:6]
    compressed: str | None = None
    data = raw
    try:
        if head.startswith(b"\x1f\x8b"):
            compressed = "gz"
            data = _decompress_gzip(raw, cap)
        elif head.startswith(b"BZh"):
            compressed = "bz2"
            data = _decompress_bounded(bz2.BZ2Decompressor, raw, cap)
        elif head.startswith(b"\xfd7zXZ\x00"):
            compressed = "xz"
            data = _decompress_bounded(lzma.LZMADecompressor, raw, cap)
    except _DECOMPRESSION_ERRORS as exc:
        return refuse(
            "invalid_encoding",
            f"{path!r} is {compressed}-compressed but corrupt or truncated: {exc}",
        )
    if head.startswith(b"\x28\xb5\x2f\xfd"):
        compressed = "zst"
        decompressed, status, reason = _decompress_zstd(raw, cap)
        if decompressed is None:
            if status == "missing_dependency":
                return refuse("missing_dependency", f"{path!r} is zstd-compressed and {reason}")
            return refuse(status or "read_timeout", f"{path!r}: {reason}")
        data = decompressed
    elif compressed is not None and len(data) > cap:
        return refuse("file_too_large", f"{path!r} decompresses beyond the {cap}-byte cap")
    base["compressed"] = compressed

    if b"\0" in data[:BINARY_PROBE_BYTES]:
        return refuse(
            "is_binary",
            f"{path!r} carries NUL bytes in its first {BINARY_PROBE_BYTES} bytes — "
            "it is binary, not text",
        )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        return refuse("invalid_encoding", f"{path!r} is not valid UTF-8: {exc}")

    fmt = _detect_format(text, path)
    base["format"] = fmt
    if fmt == "html":
        conversion = convert_html(data, timeout_seconds=resolve_convert_timeout(), max_bytes=cap)
        if conversion.text is None:
            if not conversion.failures:
                return refuse(
                    "missing_html_converter",
                    f"{path!r} is HTML, but no converter is installed to turn it into "
                    f"text; install {MISSING_CONVERTER_PACKAGE} (www-client/w3m or "
                    "net-misc/lynx also work). Raw HTML is never returned as a fallback",
                )
            return refuse(
                "convert_failed",
                f"every installed HTML converter failed on {path!r}: "
                + "; ".join(conversion.failures),
            )
        text = conversion.text
        base["converter"] = conversion.converter

    fragment = slice_text(text, mode, lines, start_line)
    reason = fragment.pop("reason")
    return {"status": "ok", "reason": reason, **base, **fragment}


async def handle_read_package_documentation(
    path: str,
    mode: str = "full",
    lines: int | None = None,
    start_line: int | None = None,
) -> dict[str, Any]:
    """Read a documentation file: decompressed, format-named, in chunks.

    Any absolute path — the map's sources are pointers, not a whitelist.
    gz, bz2, xz, and zstd content is decompressed in memory (zstd needs
    the ``app-arch/zstd`` tool; without it the entry asks to install it),
    and the response names the ``format`` (``man-roff``, ``info``,
    ``html``, ``text``) and the ``compressed`` layer that was removed.
    Local HTML goes through the same converter chain ``fetch_url`` uses
    — html2text, then w3m, then lynx — and the response names the
    converter; with none installed the tool asks to install
    ``app-text/html2text`` and returns no content. Man roff and info
    files are served decompressed-raw: readable as they are, no new
    dependencies.

    ``mode`` selects ``full``, ``head``, ``tail``, or ``range`` — the
    same contract as ``read_file`` and ``fetch_url``: head and tail count
    lines (the server-configured default — 20 in the shipped
    configuration — when ``lines`` is omitted); range reads the ``lines``
    lines starting at the 1-based ``start_line``, reported with
    ``first_line``/``last_line`` and ``more_before``/``more_exists``. Over-long lines come back
    truncated with an explicit ``line_truncated`` flag. Binary content
    refuses with ``is_binary``; undecodable content with
    ``invalid_encoding``; content above the size cap with
    ``file_too_large``.

    Read only: decompression happens in memory, no file is created,
    modified, or deleted, and reads stay available on protected paths —
    protection covers mutations.

    Args:
        path: An absolute path to a regular file.
        mode: ``full``, ``head``, ``tail``, or ``range``.
        lines: The line count for head, tail, and range (at least 1; the
            server-configured default — 20 in the shipped configuration —
            when omitted).
        start_line: The 1-based line the range chunk starts at — required
            in range mode, at least 1; rejected in every other mode.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``invalid_path``,
        ``not_found``, ``special_file``, ``is_binary``,
        ``invalid_encoding``, ``file_too_large``, ``missing_dependency``,
        ``missing_html_converter``, ``convert_failed``, ``read_timeout``,
        or ``invalid_chunk`` — the read-window arguments outside their
        domain), ``reason``, ``path``, ``mode``, ``format``, ``compressed``,
        ``converter``, ``size_bytes``, ``content`` (full mode, else
        ``null``), ``lines`` (head/tail/range, else ``null``),
        ``lines_returned``, ``more_exists``, ``line_truncated`` — and,
        in range mode, ``first_line``, ``last_line``, ``more_before``.
        Every key is present for every status.
    """
    shape: dict[str, Any] = {
        "path": path,
        "mode": mode,
        "format": None,
        "compressed": None,
        "converter": None,
        "size_bytes": None,
        "content": None,
        "lines": None,
        "lines_returned": 0,
        "more_exists": False,
        "line_truncated": False,
    }
    if mode == "range":
        shape["first_line"] = None
        shape["last_line"] = None
        shape["more_before"] = False
    if lines is None:
        lines = resolve_head_tail_lines()
    refusal = require_read_window(mode, lines, start_line)
    if refusal is not None:
        return {"status": refusal[0], "reason": refusal[1]}
    try:
        target = validate_path(path)
    except FsInputError as exc:
        return {"status": str(exc.status), "reason": exc.reason, **shape}
    return await asyncio.to_thread(_read_doc_sync, target, mode, lines, start_line)


def register(server: MCPServer[None]) -> None:
    """Register both documentation tools on *server*.

    No description strings are passed: the SDK takes each handler's
    docstring, which keeps the client-facing descriptions and the API
    reference in sync by construction. The map's handler carries a
    ``Context`` parameter the SDK injects and keeps out of the schema;
    the reader needs no context — it is a plain filesystem read.
    """
    server.add_tool(handle_get_package_documentation, name=TOOL_NAMES[0], annotations=READ_ONLY)
    server.add_tool(handle_read_package_documentation, name=TOOL_NAMES[1], annotations=READ_ONLY)
    logger.debug("registered tools %s", ", ".join(TOOL_NAMES))
