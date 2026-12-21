"""The package source extraction tool (capability: ``package-source-extraction``).

The tool is the thin layer: it validates the atom, resolves the versions
and their SRC_URI through the typed Portage facade (ADR 0003), resolves
DISTDIR and the configured repository names the same way, and hands all
of it to the engine (:mod:`mcp_gentoo.source_extraction`) — which is
where the parsing, downloading, unpacking, budgeting, and accounting
live, deliberately free of Portage so unit tests need no Gentoo.

It is the first tool in the documentation-discovery set that writes to
disk, and the only place under ``/tmp/mcp-gentoo`` (configurable) it
writes: never the tree, never the installed database, never system
configuration. Missing distfiles are downloaded by asking Portage
(``emerge --fetchonly``), which brings mirror selection and Manifest
verification with it (design decision 1). Every response carries the
caller's cleanup obligation — the extracted paths, their sizes and file
counts, and the instruction to ask the user before deleting (design
decision 4). The handler docstring is what MCP clients see as the tool
description — one source of truth for both.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from mcp.server.mcpserver import Context
from mcp_types import ToolAnnotations

from mcp_gentoo import (
    portage_read,
    portage_repositories,
    session_journal,
    source_extraction,
    sync_state,
)
from mcp_gentoo.config import ExtractionConfig
from mcp_gentoo.portage_read import InspectionStatus
from mcp_gentoo.scan_runner import ScanControls, run_scan

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

TOOL_NAME = "extract_package_source"
"""The MCP tool name clients see."""

MUTATING = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)
"""The registration annotations (design decision 7): the tool writes under
the scratch root but never overwrites or deletes existing data, re-running
it reports the existing extraction, and the download step reaches out to
mirrors."""

EXTRACTION: ExtractionConfig | None = None
"""The effective bounds — unset until the bridge runs.

The single source of the extraction bounds is the ``[extraction]`` table
(ADR 0033): the bridge global starts unset, the entry point installs the
loader's validated values at startup (:func:`configure_extraction`), and
:func:`resolve_extraction` fails loudly when unconfigured — a server
fault, never a caller refusal.
"""


def configure_extraction(config: ExtractionConfig) -> None:
    """Apply the loader's extraction bounds; called once at startup.

    The loader has already validated every bound (the absolute root, the
    byte cap through the unit-suffix parser, the positive counts), so
    this only installs them (the ``configure_fetch`` pattern).
    """
    global EXTRACTION
    EXTRACTION = config


def resolve_extraction() -> ExtractionConfig:
    """The configured extraction bounds.

    Raises:
        RuntimeError: When unconfigured — a programming error surfacing as
            a server fault, never as a caller refusal.
    """
    if EXTRACTION is None:
        raise RuntimeError(
            "the extraction bounds are not configured — the entry point must "
            "bridge [extraction] before serving"
        )
    return EXTRACTION


def _shape_distfile(result: source_extraction.DistfileResult) -> dict[str, Any]:
    """One distfile entry — the documented response shape."""
    return {
        "filename": result.filename,
        "uri": result.uri,
        "mirror_repository": result.mirror_repository,
        "condition": result.condition,
        "status": result.status,
        "reason": result.reason,
        "path": result.path,
        "size_bytes": result.size_bytes,
        "file_count": result.file_count,
    }


def _shape_version(version: source_extraction.VersionExtraction) -> dict[str, Any]:
    """One version's accounted distfiles, in SRC_URI order."""
    return {
        "cpv": version.cpv,
        "distfiles": [_shape_distfile(entry) for entry in version.distfiles],
    }


def _refusal(status: str, reason: str, package: str, version: str | None) -> dict[str, Any]:
    """A call-level refusal — every key present for every status."""
    return {
        "status": status,
        "reason": reason,
        "package": package,
        "version": version,
        "scratch_root": resolve_extraction().root,
        "distdir": None,
        "versions": [],
        "total_extracted_bytes": 0,
        "total_files": 0,
        "cleanup_hint": None,
    }


def _extract_sync(
    package: str,
    version: str | None,
    *,
    progress: Callable[[int, int], None] | None = None,
    should_abort: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """The blocking core: atom validation, resolution, and the engine.

    Every Portage call lives here — on the worker thread ``run_scan``
    provides. Portage's synchronous ``aux_get`` drives its own event
    loop and refuses to run inside one that is already running, so the
    facade calls must never happen on the handler's loop thread (the
    ``list_package_files`` precedent).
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
    if inspection.status is InspectionStatus.PACKAGE_NOT_FOUND:
        return _refusal(
            "package_not_found",
            f"no package matches {package!r} in any configured repository",
            package,
            version,
        )
    if inspection.status is InspectionStatus.VERSION_NOT_FOUND:
        return _refusal(
            "version_not_found",
            f"the tree carries no version of {package!r} named {version!r}",
            package,
            version,
        )
    assert inspection.package is not None  # FOUND always carries the package
    distdir = portage_read.get_distdir()
    known_repos = frozenset(entry.name for entry in portage_repositories.list_repositories())
    versions = [(info.cpv, info.src_uri) for info in inspection.package.versions]
    extraction = resolve_extraction()
    limits = source_extraction.ExtractionLimits(
        max_total_bytes=extraction.max_total_bytes,
        max_files=extraction.max_files,
        download_timeout_seconds=extraction.download_timeout_seconds,
    )
    outcome = source_extraction.extract_versions(
        versions,
        distdir=distdir,
        scratch_root=extraction.root,
        limits=limits,
        known_repos=known_repos,
        progress=progress,
        should_abort=should_abort,
    )
    return {
        "status": outcome.status,
        "reason": outcome.reason,
        "package": package,
        "version": version,
        "scratch_root": outcome.scratch_root,
        "distdir": outcome.distdir,
        "versions": [_shape_version(entry) for entry in outcome.versions],
        "total_extracted_bytes": outcome.total_extracted_bytes,
        "total_files": outcome.total_files,
        "cleanup_hint": outcome.cleanup_hint,
    }


@session_journal.session_gated
async def handle_extract_package_source(
    package: str,
    version: str | None = None,
    *,
    ctx: Context,
) -> dict[str, Any]:
    """Unpack a package's source archives so you can read the code itself.

    For every version of ``package`` (all of them when ``version`` is
    omitted, oldest first; exactly one when named), the tool lists the
    distfiles its SRC_URI records and unpacks every archive that is
    present in DISTDIR under ``<scratch root>/<category>-<package>-<version>/<archive>/``
    — ``/tmp/mcp-gentoo`` by default, cleared on reboot. A distfile that
    is missing is downloaded first by asking Portage (``emerge
    --fetchonly``), which brings mirror selection and Manifest
    verification with it; USE-conditional SRC_URI entries are reported
    as ``skipped`` with their condition and never fetched. Works for
    tree-only packages — nothing needs to be installed.

    Archives are unpacked safely: tar through the stdlib safe filter
    plus an explicit member validation (absolute paths and ``..``
    traversal are refused, naming the member), zip under the same
    validation, zstd through the external zstd/tar tools — with the
    configured byte and file-count budgets enforced member by member.
    Supported formats: tar.gz, tar.bz2, tar.xz, plain tar, zip, and
    zstd-compressed tar (needs ``app-arch/zstd``; without it the entry
    asks to install it). Extraction into an existing non-empty
    directory is idempotent: the entry reports ``already_extracted``
    with the path and nothing is refreshed or overwritten.

    **Cleanup obligation:** every extracted entry carries its ``path``,
    ``size_bytes``, and ``file_count``, and a successful call carries a
    ``cleanup_hint``. These are temporary files under ``/tmp``, also
    cleared on reboot, and leaving them in place is harmless: when you
    report the extraction results, ask the user for permission, then
    delete each directory with ``delete_path(recursive=true)``. The tool
    keeps no registry of what it extracted and never deletes anything
    itself.

    Every distfile of every processed version is accounted for —
    statuses ``extracted``, ``already_extracted``, ``skipped``,
    ``download_failed``, ``extract_failed``, ``limits_exceeded``,
    ``missing_dependency``, ``unsupported_format`` — and the overall
    ``status`` (``ok``, ``partial``, ``failed``) reflects the mix. The
    response is read-side safe: no tree, installed-database, or system
    configuration change; writes are confined to the scratch root and,
    through Portage, DISTDIR.

    Args:
        package: A package atom in the query-conventions grammar —
            ``category/package``, ``=category/package-version``, operator
            forms, slot suffixes, USE-dependency suffixes.
        version: A version. When named, only that version is processed;
            when omitted, every version in the tree is.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``partial``,
        ``failed``, ``no_active_session``, ``invalid_atom``,
        ``package_not_found``, ``version_not_found``, ``protected_path``,
        ``sync_in_progress``),
        ``reason`` (``null`` on full success), ``package`` and ``version``
        echoed back, ``scratch_root``, ``distdir``, ``versions`` — one
        entry per processed version, each with its ``cpv`` and its
        ``distfiles`` list —, ``total_extracted_bytes``, ``total_files``,
        and ``cleanup_hint`` (``null`` only when no extracted directory
        exists under the scratch root — an ``already_extracted`` entry
        occupies it all the same). Every
        key is present for every status.
    """
    session = session_journal.active_session()
    guard = sync_state.guard_response()
    if guard is not None:
        return guard
    controls = ScanControls()
    response: dict[str, Any] = await run_scan(
        functools.partial(_extract_sync, package, version),
        controls,
        ctx,
        message=f"extracting the sources of {package}",
    )
    # A partial extraction wrote files that still need cleaning: the
    # journal record is the cleanup breadcrumb, so both success
    # statuses record — the second call is a no-op on a non-matching
    # status.
    session_journal.record_mutation(
        TOOL_NAME,
        {"package": package, "version": version},
        response,
        session=session,
        success_status="ok",
    )
    session_journal.record_mutation(
        TOOL_NAME,
        {"package": package, "version": version},
        response,
        session=session,
        success_status="partial",
    )
    return response


def register(server: MCPServer[None]) -> None:
    """Register the source-extraction tool on *server*.

    No description string is passed: the SDK takes the handler's
    docstring, which keeps the client-facing description and the API
    reference in sync by construction. The handler carries a ``Context``
    parameter the SDK injects at call time and keeps out of the tool's
    JSON schema.
    """
    server.add_tool(handle_extract_package_source, name=TOOL_NAME, annotations=MUTATING)
    logger.debug("registered tool %s", TOOL_NAME)
