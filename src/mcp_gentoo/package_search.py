"""The package search tool (capability: ``package-search``).

Read only by construction: the tool matches a search pattern against the
package atoms and version descriptions of the tree, the installed database,
or the orphans, and changes nothing — no install, no remove, no merge, no
unmerge, no sync, and no package database lock is held when the call returns
(spec: package search never changes the system).

All Portage access goes through the typed adapter (:mod:`mcp_gentoo.
portage_read`), so no untyped Portage object crosses this boundary (ADR
0003). The scan runs on the runner shared with the USE-flag tools
(:mod:`mcp_gentoo.scan_runner`). The response shape is documented in
``docs/package-search.md``; the tool handler's docstring is what MCP
clients see as the tool description — one source of truth for both.
"""

from __future__ import annotations

import functools
import logging
import re
from typing import TYPE_CHECKING, Any

from mcp.server.mcpserver import Context

from mcp_gentoo import portage_read
from mcp_gentoo.portage_read import (
    InstalledSearchResult,
    SearchMatch,
    SearchResult,
    SearchStatus,
)
from mcp_gentoo.scan_runner import ScanControls, run_scan

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 512
"""The page size the tool defaults to (query-conventions)."""

TOOL_NAME = "search_packages"
"""The MCP tool name clients see."""

VALID_SCOPES: tuple[str, ...] = ("tree", "installed", "orphans")
"""The accepted ``scope`` values; ``tree`` is the default (design decision 1)."""


def _require_page(offset: int, limit: int) -> None:
    """Reject pagination arguments outside the query-conventions domain.

    ``offset`` at least 0 and ``limit`` at least 1 is the accepted domain;
    anything else is caller misuse, reported as a tool error rather than
    silently corrected — the conventions promise the domain, not a repair.
    """
    if offset < 0:
        raise ValueError(f"offset must be at least 0, got {offset}")
    if limit < 1:
        raise ValueError(f"limit must be at least 1, got {limit}")


def _invalid_scope_response(
    scope: str, pattern: str | None, offset: int, limit: int
) -> dict[str, Any]:
    """The ``invalid_scope`` response: every key of the tool's shape present.

    The ``valid_scopes`` list names the accepted values so a client can
    correct the call without parsing the reason prose (design decision 2 of
    ``extend-package-search-to-installed``); the scope is validated before
    any pattern compilation or scan, never silently corrected to ``tree``.
    """
    return {
        "status": str(SearchStatus.INVALID_SCOPE),
        "pattern": pattern,
        "scope": scope,
        "reason": f"scope must be one of {', '.join(VALID_SCOPES)}, got {scope!r}",
        "valid_scopes": list(VALID_SCOPES),
        "packages": [],
        "unreadable": [],
        "total": 0,
        "offset": offset,
        "limit": limit,
    }


def _invalid_pattern_response(
    pattern: str, exc: re.error, scope: str, offset: int, limit: int
) -> dict[str, Any]:
    """The ``invalid_pattern`` response: every key of the tool's shape present.

    The semantics are query-conventions': a search string is a
    case-sensitive regular expression with search (substring) semantics; a
    pattern that cannot compile never reaches the scan.
    """
    return {
        "status": str(SearchStatus.INVALID_PATTERN),
        "pattern": pattern,
        "scope": scope,
        "reason": f"the pattern {pattern!r} is not a valid regular expression: {exc}",
        "packages": [],
        "unreadable": [],
        "total": 0,
        "offset": offset,
        "limit": limit,
    }


def _shape_match(match: SearchMatch) -> dict[str, str]:
    """One matching (repository, package) pair — the documented tree entry."""
    return {"repository": match.repository, "package": match.package}


def _shape_unreadable(result: SearchResult) -> list[dict[str, str]]:
    """The tree's unreadable versions, each carrying the repository."""
    return [
        {"repository": entry.repository, "cpv": entry.cpv, "reason": entry.reason}
        for entry in result.unreadable
    ]


def _shape_tree_response(
    result: SearchResult, pattern: str | None, scope: str, offset: int, limit: int
) -> dict[str, Any]:
    """Shape the tree-scope response: (repository, package) entries."""
    matches = result.matches
    return {
        "status": str(result.status),
        "pattern": pattern,
        "scope": scope,
        "reason": result.reason,
        "packages": [_shape_match(match) for match in matches[offset : offset + limit]],
        "unreadable": _shape_unreadable(result),
        "total": len(matches),
        "offset": offset,
        "limit": limit,
    }


def _shape_vdb_response(
    result: InstalledSearchResult, pattern: str | None, scope: str, offset: int, limit: int
) -> dict[str, Any]:
    """Shape the installed/orphans response: {package, versions} entries.

    No repository — the installed database attributes none (design decision
    5) — and the unreadable entries carry the CPV and reason only.
    """
    matches = result.matches
    return {
        "status": str(result.status),
        "pattern": pattern,
        "scope": scope,
        "reason": result.reason,
        "packages": [
            {"package": match.package, "versions": list(match.versions)}
            for match in matches[offset : offset + limit]
        ],
        "unreadable": [{"cpv": entry.cpv, "reason": entry.reason} for entry in result.unreadable],
        "total": len(matches),
        "offset": offset,
        "limit": limit,
    }


def _scan_message(scope: str, pattern: str | None) -> str:
    """The progress message for one scan — a list-all or a search."""
    if pattern is None:
        return {
            "tree": "listing the tree",
            "installed": "listing installed packages",
            "orphans": "listing orphan packages",
        }[scope]
    return {
        "tree": f"searching the tree for {pattern!r}",
        "installed": f"searching installed packages for {pattern!r}",
        "orphans": f"searching orphans for {pattern!r}",
    }[scope]


async def handle_search_packages(
    pattern: str | None = None,
    scope: str = "tree",
    offset: int = 0,
    limit: int = DEFAULT_LIMIT,
    *,
    ctx: Context,
) -> dict[str, Any]:
    """Search packages for a regular expression, in the tree, the installed
    database, or the orphans.

    ``pattern`` is an optional case-sensitive regular expression with search
    (substring) semantics (query-conventions). When omitted, every package in
    the selected ``scope`` is listed (paginated) without matching; when
    present, a package matches when the pattern matches its atom
    ``category/package`` or the ``DESCRIPTION`` recorded for any of its
    versions in the scope.

    ``scope`` selects where to search: ``tree`` (the default) — the
    configured repositories; ``installed`` — the installed database, every
    installed package orphans included; ``orphans`` — installed versions
    absent from every configured tree. An unrecognized ``scope`` is reported
    as ``invalid_scope`` with a ``valid_scopes`` list, never silently
    corrected.

    The result unit differs by scope. ``tree`` reports ``(repository,
    package)`` pairs — ``packages`` entries are ``{repository, package}``,
    with no version. ``installed`` and ``orphans`` report ``{package,
    versions}`` — the installed database attributes no repository, and
    ``versions`` are the package's installed versions (``installed``) or
    exactly its orphan versions (``orphans``). Results are ordered
    deterministically — by package atom, then repository for ``tree`` — and
    paginate with ``offset`` and ``limit`` (default 512); ``total`` counts
    every matching entry.

    Versions whose metadata cannot be read are listed under ``unreadable``
    with a reason, never silently dropped; a name match never depends on
    readable metadata.

    Statuses: ``found`` (a ``reason`` accompanies a pattern that matches
    nothing — empty is never an error), ``invalid_pattern`` (the pattern
    cannot compile), and ``invalid_scope`` (the scope is not ``tree``,
    ``installed``, or ``orphans``). The response echoes ``pattern`` and
    ``scope``.

    Read only: nothing is installed, removed, merged, unmerged, or synced,
    and no package database lock is held when the call returns.

    Args:
        pattern: An optional case-sensitive regular expression (search
            semantics) matched against package atoms and version
            descriptions; omitted to list every package in the scope.
        scope: Where to search — ``tree`` (default), ``installed``, or
            ``orphans``.
        offset: How many entries to skip (at least 0).
        limit: The page size (at least 1, default 512, no hard maximum).

    Returns:
        A JSON-compatible dict with ``status``, the requested ``pattern``
        and ``scope`` echoed back, ``reason`` (``null`` when at least one
        entry matched), ``packages`` — the page (tree: ``{repository,
        package}``; installed/orphans: ``{package, versions}``),
        ``unreadable``, ``total``, ``offset``, and ``limit``; an
        ``invalid_scope`` response additionally carries ``valid_scopes``.
    """
    if scope not in VALID_SCOPES:
        return _invalid_scope_response(scope, pattern, offset, limit)
    compiled: re.Pattern[str] | None = None
    if pattern is not None:
        try:
            compiled = re.compile(pattern)
        except re.error as exc:
            return _invalid_pattern_response(pattern, exc, scope, offset, limit)
    _require_page(offset, limit)
    controls = ScanControls()
    message = _scan_message(scope, pattern)
    if scope == "tree":
        tree_result: SearchResult = await run_scan(
            functools.partial(portage_read.search_packages, compiled),
            controls,
            ctx,
            message=message,
        )
        return _shape_tree_response(tree_result, pattern, scope, offset, limit)
    vdb_scan = (
        portage_read.search_installed_packages
        if scope == "installed"
        else portage_read.search_orphan_packages
    )
    vdb_result: InstalledSearchResult = await run_scan(
        functools.partial(vdb_scan, compiled),
        controls,
        ctx,
        message=message,
    )
    return _shape_vdb_response(vdb_result, pattern, scope, offset, limit)


def register(server: MCPServer[None]) -> None:
    """Register the package search tool on *server*.

    No description string is passed: the SDK takes the handler's
    docstring, which keeps the client-facing description and the API
    reference in sync by construction. The handler carries a ``Context``
    parameter the SDK injects at call time and keeps out of the tool's
    JSON schema.
    """
    server.add_tool(handle_search_packages, name=TOOL_NAME)
    logger.debug("registered tool %s", TOOL_NAME)
