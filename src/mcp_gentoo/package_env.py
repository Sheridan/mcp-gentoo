"""The env-configuration handler module: the ``package-env`` tools.

Thin by construction (the ``package_masks`` pattern): the handlers shape
adapter results into the JSON contract, and every decision — the scan, the
dangling/orphan cross-reference, the validator's grammar, the write engine —
lives in :mod:`mcp_gentoo.portage_env`. The handler's docstrings are what MCP
clients see as the tool descriptions, so they carry the atom grammar and the
status vocabulary — the single source for prompt review. No ``portage`` import:
the boundary audit (``tests/unit/test_portage_boundary.py``) keeps this module
outside the adapter set.

The four tools: the read side (``list_configured_envs``, ``inspect_env``) and
the write side (``add_package_env``, ``remove_package_env``), the latter two
inside the ADR 0028 write boundary and journaled through the session journal.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from mcp_gentoo import portage_env, session_journal
from mcp_gentoo.config_files import ConsolidatedRecord
from mcp_gentoo.portage_env import (
    AppliedEnvPackage,
    EnvInspectResult,
    EnvListResult,
    EnvWriteResult,
    RejectedEnvPackage,
    WriteStatus,
)

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)


def handle_list_configured_envs(atom: str | None = None) -> dict[str, Any]:
    """List the env files and package.env records the host's configuration carries.

    Read-only overview of both sides of the per-package environment
    configuration, answering "what is configured?": the env files under
    ``/etc/portage/env`` — each with its path, whether it exists, and the atoms
    referencing it — and the ``/etc/portage/package.env`` records — each with
    the atom as written, its env names, and its file-and-line provenance. A
    record naming an env file that is absent is reported dangling; an env file
    no record references is reported orphan. Wildcard records the configuration
    already carries are listed like any other. Only lines the loader reads are
    records.

    Nothing is migrated, consolidated, or modified — reading leaves the
    configuration exactly as it is. An absent or empty configuration is a
    successful empty result, never an error.

    Args:
        atom: Optional filter in the configuration-entry forms: omitted or
            ``*/*`` lists every record, ``cat/*`` lists one category's
            records, an exact atom lists that atom's records. The env-file side
            is always reported in full. Anything else reports ``invalid_atom``.

    Returns:
        A JSON-compatible dict with ``status`` (``ok`` or ``invalid_atom``),
        ``reason`` (``null`` when ``ok``; otherwise the instruction),
        ``env_files`` — ``{"name", "path", "referenced_by", "orphan"}`` entries —
        and ``records`` — ``{"atom", "envs", "file", "line_number", "dangling"}``
        entries — both in scan order (files sorted, lines by number).
    """
    result: EnvListResult = portage_env.list_configured_envs(atom)
    payload: dict[str, Any] = {
        "status": str(result.status),
        "reason": result.reason,
        "env_files": [
            {
                "name": entry.name,
                "path": entry.path,
                "referenced_by": list(entry.referenced_by),
                "orphan": entry.orphan,
            }
            for entry in result.env_files
        ],
        "records": [
            {
                "atom": entry.atom,
                "envs": list(entry.envs),
                "file": entry.file,
                "line_number": entry.line_number,
                "dangling": entry.dangling,
            }
            for entry in result.records
        ],
    }
    logger.debug(
        "list_configured_envs %s: %s, %s env files, %s records",
        atom,
        payload["status"],
        len(payload["env_files"]),
        len(payload["records"]),
    )
    return payload


def handle_inspect_env(env: str) -> dict[str, Any]:
    """Report one env file and every package atom it applies to.

    The exact-match mirror of ``inspect_package``: given one env name, reports
    the env file's path under ``/etc/portage/env`` and whether it exists, plus
    every config atom whose ``package.env`` record names it — each with its
    file-and-line provenance and its full env list, the application-order
    context. This answers "what does this env apply to?"; ``inspect_package``'s
    ``envs`` field answers the reverse, "what envs apply to this package?".

    Read-only. An env with no file and no referencing record is a successful
    ``not_found`` result, never an error; an env a record references whose file
    is absent is reported ``ok`` with its file marked missing (dangling).
    Atoms are reported as written — wildcards are not expanded into the tree.

    Args:
        env: The env name to inspect, as referenced from ``package.env``
            (relative to ``/etc/portage/env``, e.g. ``lto.conf``).

    Returns:
        A JSON-compatible dict with ``status`` (``ok`` or ``not_found``),
        ``reason`` (``null`` when ``ok``; otherwise the explanation),
        ``env_name``, ``file_path``, ``file_exists``, and ``referencing`` —
        ``{"atom", "envs", "file", "line_number"}`` entries — in scan order.
    """
    result: EnvInspectResult = portage_env.inspect_env(env)
    payload: dict[str, Any] = {
        "status": str(result.status),
        "reason": result.reason,
        "env_name": result.env_name,
        "file_path": result.file_path,
        "file_exists": result.file_exists,
        "referencing": [
            {
                "atom": ref.atom,
                "envs": list(ref.envs),
                "file": ref.file,
                "line_number": ref.line_number,
            }
            for ref in result.referencing
        ],
    }
    logger.debug(
        "inspect_env %s: %s, %s referencing atoms",
        env,
        payload["status"],
        len(payload["referencing"]),
    )
    return payload


# --- The write tools: shaping + handlers ------------------------------------------


def _shape_consolidated(record: ConsolidatedRecord) -> dict[str, Any]:
    """Shape one consolidation source: the file and line it was absorbed from."""
    return {
        "file": record.file,
        "line_number": record.line_number,
        "atom": record.atom,
        "tokens": list(record.tokens),
    }


def _shape_env_rejected(item: RejectedEnvPackage) -> dict[str, Any]:
    """Shape one package's rejection: the status and the instruction."""
    return {"atom": item.atom, "reason": str(item.reason), "detail": item.detail}


def _shape_applied_add(item: AppliedEnvPackage) -> dict[str, Any]:
    """Shape one package's add outcome."""
    return {
        "atom": item.atom,
        "added": item.added,
        "already_present": item.already_present,
        "consolidated_from": [_shape_consolidated(r) for r in item.consolidated_from],
    }


def _shape_applied_remove(item: AppliedEnvPackage) -> dict[str, Any]:
    """Shape one package's remove outcome."""
    return {
        "atom": item.atom,
        "removed_envs": list(item.removed_envs),
        "record_removed": item.record_removed,
        "consolidated_from": [_shape_consolidated(r) for r in item.consolidated_from],
    }


def _shape_env_write(
    result: EnvWriteResult,
    shape_applied: Callable[[AppliedEnvPackage], dict[str, Any]],
) -> dict[str, Any]:
    """Shape a write result into the client-facing JSON contract.

    Uniform across both write tools: ``status`` and ``reason`` (``None`` when
    ``ok``), per-package ``applied`` and ``rejected``, and the call-level
    ``created_env_files`` / ``deleted_env_files`` — present and empty on a
    call-level refusal so clients parse one shape for every outcome.
    """
    return {
        "status": str(result.status),
        "reason": result.reason,
        "applied": [shape_applied(item) for item in result.applied],
        "rejected": [_shape_env_rejected(item) for item in result.rejected],
        "created_env_files": list(result.created_env_files),
        "deleted_env_files": list(result.deleted_env_files),
    }


def handle_add_package_env(packages: list[str], envs: list[str]) -> dict[str, Any]:
    """Assign env files to package atoms so Portage applies them when building.

    Writes the host's per-package environment configuration
    (``/etc/portage/package.env``): each package atom is mapped to the named
    env files in its category's record. Env names are relative to
    ``/etc/portage/env`` (e.g. ``lto.conf``). An env file that does not exist
    is created empty and the result reports it needs configuring — Portage
    silently ignores a reference to a missing env file, so a tool that did the
    same would write a mapping that quietly does nothing.

    New env names append to an atom's existing list (env files apply in list
    order, the last winning a scalar variable); an env name already present is
    reported ``already_present`` and not added twice. Records of the same
    package scattered across other files consolidate into the category record
    automatically, and the result says where they came from. A single-file
    configuration is migrated to the directory form first; wildcard lines in
    that file block the migration untouched.

    The call applies partially: each package is judged on its own. Category and
    global wildcards (``cat/*``, ``*/*``) are refused
    ``category_wildcard_unsupported``; a USE-bracket atom is refused
    ``invalid_atom`` (per-package env carries no USE support); an unsafe env
    name (whitespace, an absolute path, a ``..`` component) refuses the whole
    call ``invalid_env_name``. Every successful call is recorded in the session
    journal; a call without an active session is refused ``no_active_session``
    and changes nothing.

    Args:
        packages: The package atoms to assign — ``category/package``,
            ``=category/package-version``, or operator forms.
        envs: The env names to assign, each relative to ``/etc/portage/env``
            (e.g. ``lto.conf``). Non-empty; an unsafe name refuses the call.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``no_active_session``,
        ``empty_parameter``, ``invalid_env_name``, or
        ``migration_blocked_by_wildcards``), ``reason`` (``null`` when ``ok``;
        otherwise the instruction), per-package ``applied`` (``atom``,
        ``added``, ``already_present``, ``consolidated_from``) and ``rejected``
        (``atom``, ``reason`` — ``invalid_atom`` or
        ``category_wildcard_unsupported`` — ``detail``), plus call-level
        ``created_env_files`` and ``deleted_env_files`` (empty on add).
    """
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    result: EnvWriteResult = portage_env.add_package_env(packages, envs)
    payload = _shape_env_write(result, _shape_applied_add)
    logger.debug(
        "add_package_env %s %s: %s, %s applied, %s rejected",
        ",".join(packages),
        ",".join(envs),
        payload["status"],
        len(payload["applied"]),
        len(payload["rejected"]),
    )
    session_journal.record_mutation(
        "add_package_env",
        {"packages": packages, "envs": envs},
        payload,
        session=session,
        success_status=str(WriteStatus.OK),
    )
    return payload


def handle_remove_package_env(packages: list[str], envs: list[str] | None = None) -> dict[str, Any]:
    """Detach env from package atoms so Portage no longer applies them.

    Removes the named env files from each package atom's
    ``/etc/portage/package.env`` record; with ``envs`` omitted it detaches the
    atom from every env. An atom whose env list empties has its record removed
    entirely. An env file the removal leaves referenced by no record — counting
    every record including hand-written wildcards — is deleted, confined to a
    regular file under ``/etc/portage/env`` with no symlink escape, reported by
    path; a file already orphaned before the call is never touched.

    Removal is idempotent: detaching an env the records do not carry is a
    no-op, reported applied with nothing removed — never a ``not_found``
    refusal. Records of the same package scattered across other files
    consolidate into the category record. A single-file configuration is
    migrated to the directory form first; wildcard lines block the migration
    untouched.

    The call applies partially: each package is judged on its own. Category and
    global wildcards are refused ``category_wildcard_unsupported``; a
    USE-bracket atom is refused ``invalid_atom``; an unsafe env name refuses the
    whole call ``invalid_env_name``. Every successful call is recorded in the
    session journal; a call without an active session is refused
    ``no_active_session`` and changes nothing.

    Args:
        packages: The package atoms to detach.
        envs: The env names to detach. Omit to detach every env; an explicit
            empty list is refused ``empty_parameter``.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``no_active_session``,
        ``empty_parameter``, ``invalid_env_name``, or
        ``migration_blocked_by_wildcards``), ``reason``, per-package
        ``applied`` (``atom``, ``removed_envs``, ``record_removed``,
        ``consolidated_from``) and ``rejected``, plus call-level
        ``deleted_env_files`` (the orphaned env files this call deleted) and
        ``created_env_files`` (empty on remove).
    """
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    result: EnvWriteResult = portage_env.remove_package_env(packages, envs)
    payload = _shape_env_write(result, _shape_applied_remove)
    logger.debug(
        "remove_package_env %s %s: %s, %s applied, %s rejected",
        ",".join(packages),
        ",".join(envs) if envs else "(all)",
        payload["status"],
        len(payload["applied"]),
        len(payload["rejected"]),
    )
    session_journal.record_mutation(
        "remove_package_env",
        {"packages": packages, "envs": envs},
        payload,
        session=session,
        success_status=str(WriteStatus.OK),
    )
    return payload


_TOOL_HANDLERS: tuple[tuple[str, Callable[..., dict[str, Any]]], ...] = (
    ("list_configured_envs", handle_list_configured_envs),
    ("inspect_env", handle_inspect_env),
    ("add_package_env", handle_add_package_env),
    ("remove_package_env", handle_remove_package_env),
)
"""Each tool's client-facing name paired with its handler.

The names follow the ``handle_*`` → tool-name convention ``package_masks``
establishes: the handler's docstring is what MCP clients see as the
description, so the name carries the capability.
"""

TOOL_NAMES: tuple[str, ...] = tuple(name for name, _ in _TOOL_HANDLERS)
"""The MCP tool names clients see."""


def register(server: MCPServer[None]) -> None:
    """Register the env tools on *server*.

    No description string is passed: the SDK takes each handler's
    docstring, which keeps the client-facing description and the API
    reference in sync by construction.
    """
    for name, handler in _TOOL_HANDLERS:
        server.add_tool(handler, name=name)
        logger.debug("registered tool %s", name)
