"""The keyword-configuration handler module: the ``package-keywords`` tools.

Thin by construction (the ``package_sets`` pattern): the handler shapes
adapter results into the JSON contract, and every decision — the grammar
judgements, the covering-wildcard gate, the consolidation, the migration —
lives in :mod:`mcp_gentoo.portage_keywords`. The handler's docstrings are
what MCP clients see as the tool descriptions, so they carry the keyword-token
grammar and the status vocabulary (design decision 8 — the single source for
prompt review). No ``portage`` import: the boundary audit
(``tests/unit/test_portage_boundary.py``) keeps this module outside the
adapter set.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from mcp_gentoo import portage_keywords, session_journal
from mcp_gentoo.portage_keywords import (
    AppliedKeywords,
    ConfigRecord,
    ConsolidatedRecord,
    RejectedPackage,
    WriteResult,
    WriteStatus,
)

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)


def _shape_record(record: ConsolidatedRecord | ConfigRecord) -> dict[str, Any]:
    """Shape one provenance record (consolidated source or covering wildcard)."""
    return {
        "file": record.file,
        "line_number": record.line_number,
        "atom": record.atom,
        "tokens": list(record.tokens),
    }


def _shape_applied(item: AppliedKeywords) -> dict[str, Any]:
    """Shape one package's applied detail — every field present, empty where N/A."""
    return {
        "atom": item.atom,
        "added": list(item.added),
        "already_present": list(item.already_present),
        "removed": list(item.removed),
        "consolidated_from": [_shape_record(r) for r in item.consolidated_from],
    }


def _shape_rejected(item: RejectedPackage) -> dict[str, Any]:
    """Shape one package's rejection: the status, the instruction, the provenance."""
    return {
        "atom": item.atom,
        "reason": str(item.reason),
        "detail": item.detail,
        "covering": [_shape_record(r) for r in item.covering],
    }


def _shape_write(result: WriteResult) -> dict[str, Any]:
    """Shape a write result into the client-facing JSON contract.

    The payload is uniform: ``status`` and ``reason`` (``None`` when ``ok``),
    plus ``applied`` and ``rejected`` per-package detail — present and empty
    on a call-level refusal so clients parse one shape for every outcome.
    """
    return {
        "status": str(result.status),
        "reason": result.reason,
        "applied": [_shape_applied(item) for item in result.applied],
        "rejected": [_shape_rejected(item) for item in result.rejected],
    }


def handle_add_keywords(packages: list[str], keywords: list[str]) -> dict[str, Any]:
    """Accept keyword tokens for packages so Portage builds them with those keywords.

    Writes the host's per-package keyword configuration
    (``/etc/portage/package.accept_keywords``): one record per package in the
    file named after its category, created when absent. A keyword token is
    ``**`` (accept anything — the live-ebuild form) or an architecture name
    with an optional ``~`` prefix — ``amd64``, ``~amd64``, ``~x64-macos``.
    Setup for a whole category (``cat/*``, ``*/*``) is not supported: call the
    tool once per package.

    The call applies partially: each package is judged on its own, and every
    package the call does not apply comes back with a reason. Records of the
    same package scattered across other configuration files — including the
    legacy ``package.keywords`` — are consolidated into the category record
    automatically, and the result says where they came from. A wildcard
    record that already grants a requested token gates that package: the
    reason says to consult the operator before replacing it. A single-file
    configuration is migrated to the directory form first; wildcard records
    in that file block the migration untouched.

    Args:
        packages: The package atoms to configure — ``category/package``,
            ``=category/package-version``, or operator forms; wildcards are
            refused with ``category_wildcard_unsupported``.
        keywords: The keyword tokens to accept — ``**`` or an architecture
            name with an optional ``~`` prefix. One invalid token refuses
            the whole call with ``invalid_keyword``.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``no_active_session``,
        ``empty_parameter``, ``invalid_keyword``, or
        ``migration_blocked_by_wildcards``),
        ``reason`` (``null`` when ``ok``; otherwise the instruction), and
        per-package ``applied`` (``atom``, ``added``, ``already_present``,
        ``removed``, ``consolidated_from`` with file and line provenance)
        and ``rejected`` (``atom``, ``reason`` — ``invalid_atom``,
        ``category_wildcard_unsupported``, or ``covered_by_wildcard`` —
        ``detail``, and ``covering`` provenance).
    """
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    result: WriteResult = portage_keywords.add_keywords(packages, keywords)
    payload = _shape_write(result)
    logger.debug(
        "add_keywords %s+%s: %s, %s applied, %s rejected",
        ",".join(packages),
        ",".join(keywords),
        payload["status"],
        len(payload["applied"]),
        len(payload["rejected"]),
    )
    session_journal.record_mutation(
        "add_keywords",
        {"packages": packages, "keywords": keywords},
        payload,
        session=session,
        success_status=str(WriteStatus.OK),
    )
    return payload


def handle_remove_keywords(packages: list[str], keywords: list[str]) -> dict[str, Any]:
    """Withdraw keyword tokens from packages so Portage builds them with what is left.

    Removes the named tokens from the package's records in the host's
    per-package keyword configuration
    (``/etc/portage/package.accept_keywords``), preserving every other token
    on the line; a record left without tokens is removed, returning the
    package to the keywords its tree defines. A keyword token is ``**``
    (accept anything — the live-ebuild form) or an architecture name with an
    optional ``~`` prefix — ``amd64``, ``~amd64``. Setup for a whole category
    (``cat/*``, ``*/*``) is not supported: call the tool once per package.

    The call applies partially: each package is judged on its own, and every
    package the call does not apply comes back with a reason — including
    ``not_found`` for an atom whose records carry none of the requested
    tokens. The same consolidation invariant as ``add_keywords`` holds:
    scattered records of the targeted package (including legacy
    ``package.keywords`` records) merge into the category record, and a
    surviving remainder moves there too. A wildcard record that grants a
    requested token gates that package: the reason says to consult the
    operator before replacing it — otherwise the wildcard would keep granting
    the token this call is withdrawing. A single-file configuration is
    migrated to the directory form first; wildcard records in that file block
    the migration untouched.

    Args:
        packages: The package atoms to withdraw from — ``category/package``,
            ``=category/package-version``, or operator forms; wildcards are
            refused with ``category_wildcard_unsupported``.
        keywords: The keyword tokens to withdraw — ``**`` or an architecture
            name with an optional ``~`` prefix. One invalid token refuses the
            whole call with ``invalid_keyword``.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``no_active_session``,
        ``empty_parameter``, ``invalid_keyword``, or
        ``migration_blocked_by_wildcards``),
        ``reason`` (``null`` when ``ok``; otherwise the instruction), and
        per-package ``applied`` (``atom``, ``added``, ``already_present``,
        ``removed``, ``consolidated_from`` with file and line provenance)
        and ``rejected`` (``atom``, ``reason`` — ``invalid_atom``,
        ``category_wildcard_unsupported``, ``covered_by_wildcard``, or
        ``not_found`` — ``detail``, and ``covering`` provenance).
    """
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    result: WriteResult = portage_keywords.remove_keywords(packages, keywords)
    payload = _shape_write(result)
    logger.debug(
        "remove_keywords %s+%s: %s, %s applied, %s rejected",
        ",".join(packages),
        ",".join(keywords),
        payload["status"],
        len(payload["applied"]),
        len(payload["rejected"]),
    )
    session_journal.record_mutation(
        "remove_keywords",
        {"packages": packages, "keywords": keywords},
        payload,
        session=session,
        success_status=str(WriteStatus.OK),
    )
    return payload


def handle_list_configured_keywords(atom: str | None = None) -> dict[str, Any]:
    """List the keyword tokens the host's configuration accepts for its packages.

    Read-only overview of ``/etc/portage/package.accept_keywords`` — both the
    directory and the single-file form — answering "what is configured in
    keywords?". Each entry carries the atom as written and its keyword
    tokens; one entry per configuration line, so ``cat/pkg ~amd64`` and
    ``=cat/pkg-9999 **`` stay distinguishable. Wildcard records the
    configuration already carries are listed like any other. The legacy
    ``package.keywords`` file is not part of this listing.

    Nothing is migrated, consolidated, or modified — reading leaves the
    configuration exactly as it is. An absent or empty configuration is a
    successful empty result, never an error.

    Args:
        atom: Optional filter in the configuration-entry forms: omitted or
            ``*/*`` lists every record, ``cat/*`` lists one category's
            records, an exact atom lists that atom's records. Anything else
            reports ``invalid_atom``.

    Returns:
        A JSON-compatible dict with ``status`` (``ok`` or ``invalid_atom``),
        ``reason`` (``null`` when ``ok``; otherwise the instruction), and
        ``entries`` — ``{"atom", "tokens"}`` records in scan order (files
        sorted, lines by number).
    """
    result = portage_keywords.list_configured(atom)
    payload: dict[str, Any] = {
        "status": str(result.status),
        "reason": result.reason,
        "entries": [
            {"atom": record.atom, "tokens": list(record.tokens)} for record in result.entries
        ],
    }
    logger.debug(
        "list_configured_keywords %s: %s, %s entries",
        atom,
        payload["status"],
        len(payload["entries"]),
    )
    return payload


_TOOL_HANDLERS: tuple[tuple[str, Callable[..., dict[str, Any]]], ...] = (
    ("add_keywords", handle_add_keywords),
    ("remove_keywords", handle_remove_keywords),
    ("list_configured_keywords", handle_list_configured_keywords),
)
"""Each tool's client-facing name paired with its handler.

The names follow the ``handle_*`` → tool-name convention ``package_sets``
establishes: the handler's docstring is what MCP clients see as the
description, so the name carries the capability.
"""

TOOL_NAMES: tuple[str, ...] = tuple(name for name, _ in _TOOL_HANDLERS)
"""The MCP tool names clients see."""


def register(server: MCPServer[None]) -> None:
    """Register the keyword-configuration tools on *server*.

    No description string is passed: the SDK takes each handler's docstring,
    which keeps the client-facing description and the API reference in sync
    by construction.
    """
    for name, handler in _TOOL_HANDLERS:
        server.add_tool(handler, name=name)
        logger.debug("registered tool %s", name)
