"""The package search tool (capability: ``package-search``).

Read only by construction: the tool matches a search pattern against the
package atoms and version descriptions of the tree — optionally restricted
to one package set's resolved members — the installed database, or the
orphans, and changes nothing — no install, no remove, no merge, no unmerge,
no sync, and no package database lock is held when the call returns (spec:
package search never changes the system).

All Portage access goes through the typed adapters (:mod:`mcp_gentoo.
portage_read` for the scans, :mod:`mcp_gentoo.portage_sets` for the set
registry), so no untyped Portage object crosses this boundary (ADR 0003).
The scan runs on the runner shared with the USE-flag tools
(:mod:`mcp_gentoo.scan_runner`). The response shape is documented in
``docs/package-search.md``; the tool handler's docstring is what MCP
clients see as the tool description — one source of truth for both.
"""

from __future__ import annotations

import functools
import logging
import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from mcp.server.mcpserver import Context

from mcp_gentoo import portage_env, portage_read, portage_sets
from mcp_gentoo.portage_read import (
    InstalledSearchResult,
    SearchMatch,
    SearchResult,
    SearchStatus,
    SearchUnreadable,
)
from mcp_gentoo.portage_sets import SetSearchResult, SetSearchStatus
from mcp_gentoo.scan_runner import ScanControls, run_scan
from mcp_gentoo.sync_guard import guard_during_sync

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 512
"""The page size the tool defaults to (query-conventions)."""

TOOL_NAME = "search_packages"
"""The MCP tool name clients see."""

VALID_SCOPES: tuple[str, ...] = ("tree", "installed", "orphans", "env")
"""The accepted plain ``scope`` values; ``tree`` is the default (design
decision 1). A ``scope`` beginning with ``@`` is a package-set reference and
never lands here (design decision 1 of ``extend-package-search-to-sets``)."""

SET_SCOPE_PREFIX = "@"
"""The ``scope`` prefix that marks a package-set reference: ``@world`` names
the set ``world`` — Portage's own set syntax (design decision 1 of
``extend-package-search-to-sets``)."""

_NOT_IN_TREE_REASON = "the set names this atom but no configured repository carries it"
"""The reason a ``not_in_tree`` entry carries: absence, never a silent drop
(design decision 5 of ``extend-package-search-to-sets``)."""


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
    The reason teaches the set-reference convention: a value beginning with
    ``@`` is a package-set reference, and ``list_sets`` is how a client
    discovers the set names (design decision 6 of
    ``extend-package-search-to-sets``).
    """
    return {
        "status": str(SearchStatus.INVALID_SCOPE),
        "pattern": pattern,
        "scope": scope,
        "reason": (
            f"scope must be one of {', '.join(VALID_SCOPES)} or an @-prefixed "
            f"package-set reference, got {scope!r} — see list_sets for the "
            "sets this host carries"
        ),
        "valid_scopes": list(VALID_SCOPES),
        "packages": [],
        "unreadable": [],
        "total": 0,
        "offset": offset,
        "limit": limit,
    }


def _invalid_pattern_reason(pattern: str, exc: re.error) -> str:
    """The ``invalid_pattern`` reason, shared by the plain and set scopes.

    The semantics are query-conventions': a search string is a
    case-sensitive regular expression with search (substring) semantics; a
    pattern that cannot compile never reaches the scan.
    """
    return f"the pattern {pattern!r} is not a valid regular expression: {exc}"


def _invalid_pattern_response(
    pattern: str, exc: re.error, scope: str, offset: int, limit: int
) -> dict[str, Any]:
    """The ``invalid_pattern`` response: every key of the plain scopes' shape
    present. The set scope's variant carries ``not_in_tree`` as well (design
    decision 5 of ``extend-package-search-to-sets``)."""
    return {
        "status": str(SearchStatus.INVALID_PATTERN),
        "pattern": pattern,
        "scope": scope,
        "reason": _invalid_pattern_reason(pattern, exc),
        "packages": [],
        "unreadable": [],
        "total": 0,
        "offset": offset,
        "limit": limit,
    }


def _shape_match(match: SearchMatch) -> dict[str, str]:
    """One matching (repository, package) pair — the documented tree entry."""
    return {"repository": match.repository, "package": match.package}


def _shape_unreadable(unreadable: Sequence[SearchUnreadable]) -> list[dict[str, str]]:
    """The tree-shaped unreadable entries, each carrying the repository —
    shared by the tree and set scopes, whose scans read the same reader."""
    return [
        {"repository": entry.repository, "cpv": entry.cpv, "reason": entry.reason}
        for entry in unreadable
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
        "unreadable": _shape_unreadable(result.unreadable),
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


def _search_env_scope(
    compiled: re.Pattern[str] | None, pattern: str | None, scope: str, offset: int, limit: int
) -> dict[str, Any]:
    """The env-scope response: the ``package.env`` records the pattern matches.

    A pure scan over the configuration — no package database, no tree lock, no
    sync involvement. Entries carry the atom as written and its env names,
    ordered by atom then env name. Empty is never an error: a pattern that
    matches nothing carries a reason (the env-scope spec).
    """
    ordered = sorted(portage_env.search_records(compiled), key=lambda r: (r.atom, r.envs))
    reason = (
        f"no package.env record matches {pattern!r}"
        if pattern is not None and not ordered
        else None
    )
    return {
        "status": str(SearchStatus.FOUND),
        "pattern": pattern,
        "scope": scope,
        "reason": reason,
        "packages": [
            {"atom": record.atom, "envs": list(record.envs)}
            for record in ordered[offset : offset + limit]
        ],
        "unreadable": [],
        "total": len(ordered),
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


# --- The set scope: a tree search restricted to a set's resolved members --------------


def _set_response_keys(pattern: str | None, scope: str, offset: int, limit: int) -> dict[str, Any]:
    """The set-scope response skeleton: every key present, lists empty.

    The set scope's responses — found and error alike — carry
    ``not_in_tree`` (design decision 5 of ``extend-package-search-to-sets``);
    the three plain scopes keep their shapes byte for byte.
    """
    return {
        "status": None,
        "pattern": pattern,
        "scope": scope,
        "reason": None,
        "packages": [],
        "unreadable": [],
        "not_in_tree": [],
        "total": 0,
        "offset": offset,
        "limit": limit,
    }


def _set_not_found_response(
    scope: str, pattern: str | None, offset: int, limit: int
) -> dict[str, Any]:
    """The ``set_not_found`` response: every key of the set-scope shape
    present, lists empty. The reason names the set and points at
    ``list_sets`` so an LLM client can correct the call (design decision 6;
    spec: a reason naming the set and pointing at ``list_sets``)."""
    response = _set_response_keys(pattern, scope, offset, limit)
    response["status"] = str(SetSearchStatus.SET_NOT_FOUND)
    response["reason"] = (
        f"no set named {scope[len(SET_SCOPE_PREFIX) :]!r} exists on this host"
        " — see list_sets for the sets it carries"
    )
    return response


def _set_invalid_pattern_response(
    pattern: str, exc: re.error, scope: str, offset: int, limit: int
) -> dict[str, Any]:
    """The set scope's ``invalid_pattern`` response — the plain variant plus
    ``not_in_tree`` (design decision 5)."""
    response = _set_response_keys(pattern, scope, offset, limit)
    response["status"] = str(SearchStatus.INVALID_PATTERN)
    response["reason"] = _invalid_pattern_reason(pattern, exc)
    return response


def _shape_set_response(
    result: SetSearchResult, pattern: str | None, scope: str, offset: int, limit: int
) -> dict[str, Any]:
    """Shape the set-scope response: tree-style entries plus the set's
    absent members under ``not_in_tree``."""
    matches = result.matches
    response = _set_response_keys(pattern, scope, offset, limit)
    response["status"] = str(result.status)
    response["reason"] = result.reason
    response["packages"] = [_shape_match(match) for match in matches[offset : offset + limit]]
    response["unreadable"] = _shape_unreadable(result.unreadable)
    response["not_in_tree"] = [
        {"atom": member.atom, "reason": _NOT_IN_TREE_REASON} for member in result.absent
    ]
    response["total"] = len(matches)
    return response


def _scan_message_set(scope: str, pattern: str | None) -> str:
    """The progress message for one set-scope scan — a list-all or a search."""
    if pattern is None:
        return f"listing the tree copies of set {scope}'s members"
    return f"searching set {scope} for {pattern!r}"


async def _search_set_scope(
    scope: str, pattern: str | None, offset: int, limit: int, ctx: Context
) -> dict[str, Any]:
    """The ``@set`` scope: a tree search restricted to the set's members.

    Validation order follows the plain scopes (design decision 6 of
    ``extend-package-search-to-sets``): the set existence check is the scope
    phase — ``set_not_found`` precedes pattern compilation — then the
    pattern, then the page, then the scan. Member resolution and the
    membership-filtered scan run inside the scan runner's worker thread
    (design decision 7), so the event loop never walks profile data.
    """
    set_name = scope[len(SET_SCOPE_PREFIX) :]
    if not portage_sets.set_exists(set_name):
        return _set_not_found_response(scope, pattern, offset, limit)
    compiled: re.Pattern[str] | None = None
    if pattern is not None:
        try:
            compiled = re.compile(pattern)
        except re.error as exc:
            return _set_invalid_pattern_response(pattern, exc, scope, offset, limit)
    _require_page(offset, limit)
    controls = ScanControls()
    message = _scan_message_set(scope, pattern)
    result: SetSearchResult = await run_scan(
        functools.partial(portage_sets.search_packages_in_set, compiled, set_name),
        controls,
        ctx,
        message=message,
    )
    if result.status is SetSearchStatus.SET_NOT_FOUND:
        # The set vanished between the existence check and the resolution —
        # the handler shapes the same status it produces pre-scan.
        return _set_not_found_response(scope, pattern, offset, limit)
    return _shape_set_response(result, pattern, scope, offset, limit)


@guard_during_sync
async def handle_search_packages(
    pattern: str | None = None,
    scope: str = "tree",
    offset: int = 0,
    limit: int = DEFAULT_LIMIT,
    *,
    ctx: Context,
) -> dict[str, Any]:
    """Search for a regular expression in the tree, the installed database,
    the orphans, a package set, or the host's env configuration.

    ``pattern`` is an optional case-sensitive regular expression with search
    (substring) semantics (query-conventions). When omitted, every package in
    the selected ``scope`` is listed (paginated) without matching; when
    present, a package matches when the pattern matches its atom
    ``category/package`` or the ``DESCRIPTION`` recorded for any of its
    versions in the scope.

    ``scope`` selects where to search: ``tree`` (the default) — the
    configured repositories; ``installed`` — the installed database, every
    installed package orphans included; ``orphans`` — installed versions
    absent from every configured tree; ``env`` — the host's configured
    ``package.env`` records, the pattern matching each record's atom or its
    env names. An unrecognized ``scope`` is reported as ``invalid_scope``
    with a ``valid_scopes`` list, never silently corrected.

    A ``scope`` beginning with ``@`` is a package-set reference — ``@world``
    names the set ``world``, Portage's own set syntax; call ``list_sets`` to
    discover the set names. The set scope is a tree search restricted to the
    set's **resolved** members — references to other sets expanded, so
    ``@world`` reports its true membership: a ``(repository, package)`` pair
    is reported when its package atom is a member and the pair matches as in
    ``tree``. Set members written with an operator or slot suffix match by
    their bare ``category/package``. Set members the configured trees do not
    carry are reported under ``not_in_tree`` — each entry ``{atom, reason}``,
    the atom as the set writes it — never silently dropped; with a pattern,
    only the absent members whose atom matches the pattern are listed. An
    ``@``-scope naming no set on this host is reported as ``set_not_found``
    before the pattern is compiled.

    The result unit differs by scope. ``tree`` reports ``(repository,
    package)`` pairs — ``packages`` entries are ``{repository, package}``,
    with no version; the set scope reports the same entries. ``installed``
    and ``orphans`` report ``{package, versions}`` — the installed database
    attributes no repository, and ``versions`` are the package's installed
    versions (``installed``) or exactly its orphan versions (``orphans``).
    ``env`` reports the matching ``package.env`` records — ``packages``
    entries are ``{atom, envs}``, the atom as written and its env names.
    Results are ordered deterministically — by package atom, then repository
    for ``tree`` and the set scope, and by atom then env name for ``env`` —
    and paginate with ``offset`` and ``limit`` (default 512); ``total``
    counts every matching entry.

    Versions whose metadata cannot be read are listed under ``unreadable``
    with a reason, never silently dropped; a name match never depends on
    readable metadata.

    Statuses: ``found`` (a ``reason`` accompanies a pattern that matches
    nothing — empty is never an error), ``invalid_pattern`` (the pattern
    cannot compile), ``invalid_scope`` (the scope is not ``tree``,
    ``installed``, ``orphans``, ``env``, or an ``@``-prefixed set reference),
    and ``set_not_found`` (an ``@``-scope names no set on this host; the
    reason points at ``list_sets``). The response echoes ``pattern`` and
    ``scope``; set-scope responses additionally carry ``not_in_tree``.

    Read only: nothing is installed, removed, merged, unmerged, or synced,
    and no package database lock is held when the call returns.

    Args:
        pattern: An optional case-sensitive regular expression (search
            semantics) matched against package atoms and version
            descriptions; omitted to list every package in the scope.
        scope: Where to search — ``tree`` (default), ``installed``,
            ``orphans``, ``env``, or an ``@``-prefixed package-set reference
            such as ``@world`` (see ``list_sets``).
        offset: How many entries to skip (at least 0).
        limit: The page size (at least 1, default 512, no hard maximum).

    Returns:
        A JSON-compatible dict with ``status``, the requested ``pattern``
        and ``scope`` echoed back, ``reason`` (``null`` when at least one
        entry matched), ``packages`` — the page (tree and set scope:
        ``{repository, package}``; installed/orphans: ``{package,
        versions}``), ``unreadable``, ``total``, ``offset``, and ``limit``;
        set-scope responses additionally carry ``not_in_tree`` (``{atom,
        reason}`` entries), and an ``invalid_scope`` response carries
        ``valid_scopes``.
    """
    if scope.startswith(SET_SCOPE_PREFIX):
        return await _search_set_scope(scope, pattern, offset, limit, ctx)
    if scope not in VALID_SCOPES:
        return _invalid_scope_response(scope, pattern, offset, limit)
    compiled: re.Pattern[str] | None = None
    if pattern is not None:
        try:
            compiled = re.compile(pattern)
        except re.error as exc:
            return _invalid_pattern_response(pattern, exc, scope, offset, limit)
    _require_page(offset, limit)
    if scope == "env":
        # The env scope reads configuration files only — no tree scan, no
        # run_scan progress machinery, no package-database lock.
        return _search_env_scope(compiled, pattern, scope, offset, limit)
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
