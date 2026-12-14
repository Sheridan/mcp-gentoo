"""The mask-configuration handler module: the ``package-masking`` tools.

Thin by construction (the ``package_keywords`` pattern): the handler shapes
adapter results into the JSON contract, and every decision — the grammar
judgements, the covering-wildcard gates, the cross-family cleanup, the
consolidation, the migration — lives in :mod:`mcp_gentoo.portage_masks`.
The handler's docstrings are what MCP clients see as the tool descriptions,
so they carry the atom grammar and the status vocabulary — the single
source for prompt review. No ``portage`` import: the boundary audit
(``tests/unit/test_portage_boundary.py``) keeps this module outside the
adapter set.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from mcp_gentoo import portage_masks, session_journal
from mcp_gentoo.config_files import ConfigRecord, ConsolidatedRecord
from mcp_gentoo.portage_masks import (
    AppliedPackage,
    ListResult,
    RejectedPackage,
    RemovedRecord,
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


def _shape_removed(record: RemovedRecord) -> dict[str, Any]:
    """Shape one cross-family removal — the cleanup the call performed."""
    return {
        "file": record.file,
        "line_number": record.line_number,
        "atom": record.atom,
        "reason": record.reason,
    }


def _shape_applied_mask(item: AppliedPackage) -> dict[str, Any]:
    """Shape one package's mask detail — every field present, empty where N/A."""
    return {
        "atom": item.atom,
        "added": item.added,
        "already_masked": item.already_present,
        "existing_reason": item.existing_reason,
        "removed_unmask": [_shape_removed(r) for r in item.removed],
        "consolidated_from": [_shape_record(r) for r in item.consolidated_from],
    }


def _shape_applied_unmask(item: AppliedPackage) -> dict[str, Any]:
    """Shape one package's unmask detail — every field present, empty where N/A."""
    return {
        "atom": item.atom,
        "added": item.added,
        "already_present": item.already_present,
        "removed_mask": [_shape_removed(r) for r in item.removed],
        "overridden_wildcards": [_shape_record(r) for r in item.overridden_wildcards],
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


def _shape_write(
    result: WriteResult,
    shape_applied: Callable[[AppliedPackage], dict[str, Any]],
) -> dict[str, Any]:
    """Shape a write result into the client-facing JSON contract.

    The payload is uniform: ``status`` and ``reason`` (``None`` when
    ``ok``), plus ``applied`` and ``rejected`` per-package detail —
    present and empty on a call-level refusal so clients parse one shape
    for every outcome. The applied shape is tool-specific: the same
    adapter fields carry ``already_masked``/``removed_unmask`` for
    ``mask_package`` and ``already_present``/``removed_mask`` for
    ``unmask_package``.
    """
    return {
        "status": str(result.status),
        "reason": result.reason,
        "applied": [shape_applied(item) for item in result.applied],
        "rejected": [_shape_rejected(item) for item in result.rejected],
    }


def handle_mask_package(packages: list[str], reason: str) -> dict[str, Any]:
    """Mask packages so Portage refuses to build them on this host.

    Writes the host's per-package mask configuration
    (``/etc/portage/package.mask``): one record per package in the file
    named after its category, created when absent. Each record is a bare
    atom carrying the call's reason as a trailing comment — Portage's
    loader reads bare-atom lines only, so the comment is the one place
    the reason can live while the record stays valid. A mask record
    documents why the package is masked: the reason is required and
    shared by the whole batch.

    A mask an unmask record would cancel is a no-op (``package.unmask``
    overrides any mask), so the call also removes the packages' exact
    unmask records — the result names each removed record with file and
    line. A wildcard record is never removed: one that already masks the
    package or would cancel the new mask gates it with
    ``covered_by_wildcard``, and the reason directs the operator to
    resolve it. Records of the same package scattered across other files
    are consolidated into the category record automatically, and the
    result says where they came from. A single-file configuration is
    migrated to the directory form first; wildcard records in that file
    block the migration untouched.

    An atom that already carries a mask record is reported
    ``already_masked`` with its existing reason preserved — the call never
    changes a recorded reason. To replace one, call ``unmask_package``
    for the atom and then this tool again; the round trip converges,
    because each step's cleanup undoes what the previous step recorded.

    The call applies partially: each package is judged on its own, and
    every package the call does not apply comes back with a reason.

    Args:
        packages: The package atoms to mask — ``category/package``,
            ``=category/package-version``, or operator forms. Category
            wildcards (``cat/*``, ``*/*``) are refused with
            ``category_wildcard_unsupported`` and negative atoms
            (``-category/package``) with ``negative_atom_unsupported``;
            call the tool once per package.
        reason: Why the packages are masked. Recorded as a trailing
            comment on every record of the call, whitespace-normalised to
            a single line. An empty or whitespace-only reason rejects the
            whole call with ``empty_parameter``.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``,
        ``no_active_session``, ``empty_parameter``, or
        ``migration_blocked_by_wildcards``),
        ``reason`` (``null`` when ``ok``; otherwise the instruction), and
        per-package ``applied`` (``atom``, ``added``, ``already_masked``,
        ``existing_reason``, ``removed_unmask``, ``consolidated_from`` —
        the provenance lists carry file and line) and ``rejected``
        (``atom``, ``reason`` — ``invalid_atom``,
        ``category_wildcard_unsupported``, ``negative_atom_unsupported``,
        or ``covered_by_wildcard`` — ``detail``, and ``covering``
        provenance).
    """
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    result: WriteResult = portage_masks.mask_package(packages, reason)
    payload = _shape_write(result, _shape_applied_mask)
    logger.debug(
        "mask_package %s: %s, %s applied, %s rejected",
        ",".join(packages),
        payload["status"],
        len(payload["applied"]),
        len(payload["rejected"]),
    )
    session_journal.record_mutation(
        "mask_package",
        {"packages": packages, "reason": reason},
        payload,
        session=session,
        success_status=str(WriteStatus.OK),
    )
    return payload


def handle_unmask_package(packages: list[str]) -> dict[str, Any]:
    """Unmask packages so Portage builds them again on this host.

    Removes the packages' mask records from ``/etc/portage/package.mask``
    and records an unmask entry for each in ``/etc/portage/package.unmask``
    — the family that overrides matching masks at any level: repository
    profiles, user profiles, and the user's own mask records alike. The
    entry is recorded unconditionally, so a package masked by a repository
    profile becomes installable with nothing else to do; for a package
    nothing masks, the entry is inert and idempotent. No contradictory
    record survives: the removed mask records are named in the result
    with file and line.

    A wildcard mask record does not gate the call — the entry overrides it
    for that one package, and the result names the wildcards it
    overrides. A wildcard unmask record that already covers the package
    does gate it with ``covered_by_wildcard``: the entry would add
    nothing and wildcard records are never removed — the reason directs
    the operator to resolve it. Records of the same package scattered
    across other files are consolidated into the category file
    automatically. A single-file configuration is migrated to the
    directory form first; wildcard records in that file block the
    migration untouched.

    The call applies partially: each package is judged on its own. An
    atom that already carries an unmask entry is reported
    ``already_present`` — and its mask records are removed anyway.

    Args:
        packages: The package atoms to unmask — ``category/package``,
            ``=category/package-version``, or operator forms. Category
            wildcards (``cat/*``, ``*/*``) are refused with
            ``category_wildcard_unsupported`` and negative atoms
            (``-category/package``) with ``negative_atom_unsupported``;
            call the tool once per package.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``,
        ``no_active_session``, ``empty_parameter``, or
        ``migration_blocked_by_wildcards``),
        ``reason`` (``null`` when ``ok``; otherwise the instruction), and
        per-package ``applied`` (``atom``, ``added``, ``already_present``,
        ``removed_mask``, ``overridden_wildcards``, ``consolidated_from``
        — the provenance lists carry file and line) and ``rejected``
        (``atom``, ``reason`` — ``invalid_atom``,
        ``category_wildcard_unsupported``, ``negative_atom_unsupported``,
        or ``covered_by_wildcard`` — ``detail``, and ``covering``
        provenance).
    """
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    result: WriteResult = portage_masks.unmask_package(packages)
    payload = _shape_write(result, _shape_applied_unmask)
    logger.debug(
        "unmask_package %s: %s, %s applied, %s rejected",
        ",".join(packages),
        payload["status"],
        len(payload["applied"]),
        len(payload["rejected"]),
    )
    session_journal.record_mutation(
        "unmask_package",
        {"packages": packages},
        payload,
        session=session,
        success_status=str(WriteStatus.OK),
    )
    return payload


def handle_list_configured_masks(atom: str | None = None) -> dict[str, Any]:
    """List the mask and unmask records the host's configuration carries.

    Read-only overview of ``/etc/portage/package.mask`` and
    ``/etc/portage/package.unmask`` — both the directory and the
    single-file form — answering "what is configured in masking?". Each
    mask entry carries the atom as written and its reason — the trailing
    comment's text, empty for a bare record; each unmask entry carries the
    atom. Wildcard records the configuration already carries are listed
    like any other. A line is a record only when the loader reads it — a
    bare atom, a trailing comment stripped — and free text after the atom
    is an invalid atom Portage never sees; such lines are left out,
    mirroring the loader.

    Nothing is migrated, consolidated, or modified — reading leaves the
    configuration exactly as it is. An absent or empty configuration is a
    successful empty result, never an error.

    Args:
        atom: Optional filter in the configuration-entry forms: omitted or
            ``*/*`` lists every record, ``cat/*`` lists one category's
            records in both families, an exact atom lists that atom's
            records. Anything else reports ``invalid_atom``.

    Returns:
        A JSON-compatible dict with ``status`` (``ok`` or
        ``invalid_atom``), ``reason`` (``null`` when ``ok``; otherwise the
        instruction), ``masks`` — ``{"atom", "reason"}`` records — and
        ``unmasks`` — ``{"atom"}`` records — both in scan order (files
        sorted, lines by number), returned in full.
    """
    result: ListResult = portage_masks.list_configured_masks(atom)
    payload: dict[str, Any] = {
        "status": str(result.status),
        "reason": result.reason,
        "masks": [{"atom": entry.atom, "reason": entry.reason} for entry in result.masks],
        "unmasks": [{"atom": entry.atom} for entry in result.unmasks],
    }
    logger.debug(
        "list_configured_masks %s: %s, %s masks, %s unmasks",
        atom,
        payload["status"],
        len(payload["masks"]),
        len(payload["unmasks"]),
    )
    return payload


_TOOL_HANDLERS: tuple[tuple[str, Callable[..., dict[str, Any]]], ...] = (
    ("mask_package", handle_mask_package),
    ("unmask_package", handle_unmask_package),
    ("list_configured_masks", handle_list_configured_masks),
)
"""Each tool's client-facing name paired with its handler.

The names follow the ``handle_*`` → tool-name convention ``package_sets``
establishes: the handler's docstring is what MCP clients see as the
description, so the name carries the capability.
"""

TOOL_NAMES: tuple[str, ...] = tuple(name for name, _ in _TOOL_HANDLERS)
"""The MCP tool names clients see."""


def register(server: MCPServer[None]) -> None:
    """Register the masking tools on *server*.

    No description string is passed: the SDK takes each handler's
    docstring, which keeps the client-facing description and the API
    reference in sync by construction.
    """
    for name, handler in _TOOL_HANDLERS:
        server.add_tool(handler, name=name)
        logger.debug("registered tool %s", name)
