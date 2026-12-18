"""The package files tool (capability: ``package-files``).

Read only by construction: the tool lists what an installed package owns —
the files its database entry records, plus the files that appeared while
the package was running — and changes nothing: no install, no remove, no
merge, no unmerge, no sync, no systemd state change, and the installed
database is never written (spec: the tool never changes the system).

All Portage access goes through the typed adapter (:mod:`mcp_gentoo.
portage_files`), so no untyped Portage object crosses this boundary
(ADR 0003). The systemd queries the adapter makes are read-only
``systemctl show`` calls (ADR 0012). The repository tree is never read, so
no sync guard applies (design decision 2). The response shape is documented
in ``docs/package-files.md``; the tool handler's docstring is what MCP
clients see as the tool description — one source of truth for both.
"""

from __future__ import annotations

import functools
import logging
from typing import TYPE_CHECKING, Any

from mcp.server.mcpserver import Context

from mcp_gentoo import portage_files
from mcp_gentoo.portage_files import FileEntry, PackageFilesResult
from mcp_gentoo.query_args import require_page, resolve_default_limit
from mcp_gentoo.scan_runner import ScanControls, run_scan

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

TOOL_NAME = "list_package_files"
"""The MCP tool name clients see."""


def _page_refusal(
    package: str, offset: int, limit: int, refusal: tuple[str, str]
) -> dict[str, Any]:
    """The ``invalid_page`` refusal in the tool's full shape: every key of
    :func:`_response` present, the page empty — the refused call performed
    no work, and per-tool consistency wins (design decision 4 of
    ``unify-argument-misuse-statuses``)."""
    status, reason = refusal
    return {
        "status": status,
        "package": package,
        "reason": reason,
        "cpvs": [],
        "service_users": [],
        "warnings": [],
        "files": [],
        "runtime_directories": [],
        "total": 0,
        "total_size": 0,
        "offset": offset,
        "limit": limit,
    }


def _shape_entry(entry: FileEntry) -> dict[str, Any]:
    """One file or directory entry — the documented response shape."""
    return {
        "cpv": entry.cpv,
        "path": entry.path,
        "type": entry.type,
        "mode": entry.mode,
        "size": entry.size,
        "owner": entry.owner,
        "group": entry.group,
        "status": str(entry.status),
        "target": entry.target,
    }


def _response(result: PackageFilesResult, offset: int, limit: int) -> dict[str, Any]:
    """The tool's response: every key present for every status, the page
    sliced out of the full entry list, and the totals over the full list.

    ``total`` and ``total_size`` describe the whole list, not the page —
    truncation exists only through pagination (query conventions: nothing
    hidden). ``runtime_directories`` echoes where the ``runtime`` entries
    came from, and ``warnings`` reports any degraded service-user
    resolution (an unavailable systemd query, an unreadable unit file).
    """
    entries = result.entries
    return {
        "status": str(result.status),
        "package": result.package,
        "reason": result.reason,
        "cpvs": list(result.cpvs),
        "service_users": list(result.service_users),
        "warnings": list(result.warnings),
        "files": [_shape_entry(entry) for entry in entries[offset : offset + limit]],
        "runtime_directories": list(result.runtime_directories),
        "total": len(entries),
        "total_size": result.total_size,
        "offset": offset,
        "limit": limit,
    }


async def handle_list_package_files(
    package: str,
    runtime_paths: list[str] | None = None,
    service_users: list[str] | None = None,
    offset: int = 0,
    limit: int | None = None,
    *,
    ctx: Context,
) -> dict[str, Any]:
    """List the files a package owns — what it installed and what appeared
    while it was running.

    For every installed version matching ``package``, the result lists each
    file and directory that version owns: the entries its installed
    database record (``CONTENTS``) carries, plus the files and directories
    found under the package's runtime directories. Each entry carries the
    full ``path``, the ``type`` (``dir``, ``file``, ``symlink``, ``device``,
    ``fifo``), the ``mode`` as a symbolic permission string, the ``size`` in
    bytes, the ``owner`` and ``group``, the symlink ``target`` (symlinks
    only), and a ``status``:

    - ``installed`` — the package's own database record lists it;
    - ``runtime`` — it appeared under one of the package's runtime
      directories and no record lists it: created while the package was
      running (service state, logs, caches);
    - ``missing`` — the record lists it but the path is gone from disk.

    A version with no installed match yields ``not_installed`` — the
    installed database is the only source of file records, so a tree-only
    package has no files to list. An atom Portage refuses yields
    ``invalid_atom`` with a reason (query conventions).

    Runtime directories come from three sources, unioned: the name
    conventions (``/var/lib/<package>``, ``/var/log/<package>``,
    ``/var/cache/<package>``, ``/var/spool/<package>``); the top-level
    entries of those roots owned by one of the package's service users —
    the service users are resolved from the package's own systemd units
    (``User=``, template specifiers resolved through active or enabled
    instances), its ``acct-user`` dependencies, and the ``acct-user``
    naming convention, or named exactly by the ``service_users`` parameter;
    and the caller's ``runtime_paths``. The directories actually walked are
    echoed in ``runtime_directories``.

    **Verification caveat:** entries are classified only against the
    queried package's own records. A ``runtime`` entry could belong to a
    different package — if something looks off (an unexpected owner, a
    directory name that matches no package you expected), verify by calling
    this tool for the candidate packages and checking whether the path
    appears among their ``installed`` entries; the ``owner``/``group``
    fields suggest whom to ask. The tool deliberately does not attribute
    files across packages.

    Results are ordered deterministically — by CPV, then path — and
    paginate with ``offset`` and ``limit`` (the server-configured
    default — 64 in the shipped configuration); ``total`` counts
    every entry across every listed version, and ``total_size`` sums the
    sizes of the existing files (directories and missing entries excluded)
    over the full list, not the page. When an atom matches several installed
    versions (slots), each version's entries are listed under its own CPV.

    Read only: nothing is created, modified, or deleted, the installed
    database is never written, and the systemd queries are ``systemctl
    show`` — a read (ADR 0012). A systemd query that fails degrades only
    the service-user resolution; the response reports it under ``warnings``.

    Args:
        package: A package atom in the query-conventions grammar —
            ``category/package``, ``=category/package-version``, operator
            forms, slot suffixes, USE-dependency suffixes.
        runtime_paths: Additional runtime directories to scan, unioned
            with the discovered ones. Every path must be absolute; a
            relative path is rejected as ``invalid_runtime_path``.
        service_users: Service users to use, named exactly — when given,
            automatic resolution (units, dependencies, naming convention)
            is skipped.
        offset: How many entries to skip (at least 0).
        limit: The page size (at least 1; the server-configured default —
            64 in the shipped configuration — when omitted; no hard maximum).

    Returns:
        A JSON-compatible dict with ``status`` (``found``,
        ``not_installed``, ``invalid_atom``, ``invalid_runtime_path``, or
        ``invalid_page`` — the pagination arguments outside their domain),
        the requested ``package`` echoed back, ``reason`` (``null`` when
        found), ``cpvs`` — the matched installed versions —, ``service_users``
        the resolution settled on, ``warnings``, ``files`` — the page of
        entries, ``runtime_directories``, ``total``, ``total_size``,
        ``offset``, and ``limit``.
    """
    if limit is None:
        limit = resolve_default_limit()
    refusal = require_page(offset, limit)
    if refusal is not None:
        return _page_refusal(package, offset, limit, refusal)
    controls = ScanControls()
    result: PackageFilesResult = await run_scan(
        functools.partial(
            portage_files.list_package_files,
            package,
            runtime_paths or (),
            service_users,
        ),
        controls,
        ctx,
        message=f"listing the files of {package}",
    )
    return _response(result, offset, limit)


def register(server: MCPServer[None]) -> None:
    """Register the package files tool on *server*.

    No description string is passed: the SDK takes the handler's
    docstring, which keeps the client-facing description and the API
    reference in sync by construction. The handler carries a ``Context``
    parameter the SDK injects at call time and keeps out of the tool's
    JSON schema.
    """
    server.add_tool(handle_list_package_files, name=TOOL_NAME)
    logger.debug("registered tool %s", TOOL_NAME)
