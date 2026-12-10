"""The package search tool (capability: ``package-search``).

Read only by construction: the tool matches a search pattern against the
tree's package atoms and version descriptions and changes nothing — no
install, no remove, no merge, no unmerge, no sync, and no package database
lock is held when the call returns (spec: package search never changes the
system).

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
from mcp_gentoo.portage_read import SearchMatch, SearchResult, SearchStatus
from mcp_gentoo.scan_runner import ScanControls, run_scan

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 512
"""The page size the tool defaults to (query-conventions)."""

TOOL_NAME = "search_packages"
"""The MCP tool name clients see."""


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


def _invalid_pattern_response(
    pattern: str, exc: re.error, offset: int, limit: int
) -> dict[str, Any]:
    """The ``invalid_pattern`` response: every key of the tool's shape present.

    The semantics are query-conventions': a search string is a
    case-sensitive regular expression with search (substring) semantics; a
    pattern that cannot compile never reaches the scan.
    """
    return {
        "status": str(SearchStatus.INVALID_PATTERN),
        "pattern": pattern,
        "reason": f"the pattern {pattern!r} is not a valid regular expression: {exc}",
        "packages": [],
        "unreadable": [],
        "total": 0,
        "offset": offset,
        "limit": limit,
    }


def _shape_match(match: SearchMatch) -> dict[str, str]:
    """One matching (repository, package) pair — the documented entry shape."""
    return {"repository": match.repository, "package": match.package}


def _shape_unreadable(result: SearchResult) -> list[dict[str, str]]:
    """The unreadable versions, each carrying the repository it lives in."""
    return [
        {"repository": entry.repository, "cpv": entry.cpv, "reason": entry.reason}
        for entry in result.unreadable
    ]


async def handle_search_packages(
    pattern: str,
    offset: int = 0,
    limit: int = DEFAULT_LIMIT,
    *,
    ctx: Context,
) -> dict[str, Any]:
    """Search the package tree for packages matching a regular expression.

    The pattern is a case-sensitive regular expression with search
    (substring) semantics. A repository copy of a package matches when the
    pattern matches its ``category/package`` atom or the ``DESCRIPTION``
    recorded for any of that repository's versions; copies are evaluated
    independently, so a package present in several repositories is reported
    once per repository whose copy matches. Each entry carries the
    ``repository`` and the ``package`` atom — never a version. Results are
    ordered by package atom and then repository name.

    Versions whose metadata cannot be read are listed under ``unreadable``
    with their repository and a reason, never silently dropped; a name
    match never depends on readable metadata.

    Statuses: ``found`` (a ``reason`` accompanies a pattern that matches
    nothing — empty is never an error) and ``invalid_pattern`` (the pattern
    cannot compile). Results paginate: ``total`` counts every matching
    (repository, package) pair, ``offset`` and ``limit`` (default 512)
    select one page, and the order is deterministic. Every page reflects
    the tree as of its own call.

    Read only: nothing is installed, removed, merged, unmerged, or synced,
    and no package database lock is held when the call returns.

    Args:
        pattern: A case-sensitive regular expression (search semantics)
            matched against package atoms and version descriptions.
        offset: How many entries to skip (at least 0).
        limit: The page size (at least 1, default 512, no hard maximum).

    Returns:
        A JSON-compatible dict with ``status``, the requested ``pattern``
        echoed back, ``reason`` (``null`` when at least one pair matched),
        ``packages`` — the page, each entry ``{repository, package}`` —
        ``unreadable`` (list of ``{repository, cpv, reason}``), ``total``,
        ``offset``, and ``limit``.
    """
    try:
        compiled = re.compile(pattern)
    except re.error as exc:
        return _invalid_pattern_response(pattern, exc, offset, limit)
    _require_page(offset, limit)
    controls = ScanControls()
    result: SearchResult = await run_scan(
        functools.partial(portage_read.search_packages, compiled),
        controls,
        ctx,
        message=f"searching the tree for {pattern!r}",
    )
    matches = result.matches
    return {
        "status": str(result.status),
        "pattern": pattern,
        "reason": result.reason,
        "packages": [_shape_match(match) for match in matches[offset : offset + limit]],
        "unreadable": _shape_unreadable(result),
        "total": len(matches),
        "offset": offset,
        "limit": limit,
    }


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
