"""The package-set tools (capability: ``package-sets``).

Five tools over the package-set adapter (:mod:`mcp_gentoo.portage_sets`):
``list_sets`` enumerates the host's sets with their ``system``/``user``
kind, and ``create_set``, ``delete_set``, ``add_to_set``, ``remove_from_set``
manage user sets. System sets are read-only — the four write tools refuse a
system-set name with a ``system_set`` status and a reason (spec: system sets
are read-only).

This is the project's first write capability: the four mutation tools change
host configuration (files under ``/etc/portage/sets``), through the typed
adapter and the write boundary recorded in ADR 0009 — direct atomic file
edits, never the ``emerge`` subprocess, which cannot create or delete a set.
Authorization is unchanged: the single credential already covers writes
(authorization spec), and the daemon runs as root under systemd.

The add/remove tools take a **list** of atoms and apply it partially
(design decision 5): valid atoms are applied in one atomic write and every
atom not applied is returned with a per-atom reason — ``invalid_atom`` (the
query-conventions grammar rejects it), ``already_in_set`` (on add), or
``not_in_set`` (on remove). Output hides nothing: the reason is phrased for
an LLM client, and the status remains the stable machine contract.

All Portage access goes through the typed adapter, so no untyped Portage
object crosses this boundary (ADR 0003). The response shape is documented in
``docs/package-sets.md``; the tool handler's docstring is what MCP clients
see as the tool description — one source of truth for both.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from mcp_gentoo import portage_sets, session_journal
from mcp_gentoo.portage_sets import (
    DEFAULT_LIMIT,
    SetEntry,
    SetMembershipResult,
    SetMutationResult,
    SetStatus,
)
from mcp_gentoo.sync_guard import guard_during_sync

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)


def _shape_list(entries: Sequence[SetEntry]) -> dict[str, Any]:
    """Shape the listing: ``{"sets": [{"name", "kind"}, ...]}``, sorted."""
    return {"sets": [{"name": entry.name, "kind": str(entry.kind)} for entry in entries]}


def _shape_mutation(result: SetMutationResult, *, per_atom: bool) -> dict[str, Any]:
    """Shape a mutation result.

    Every mutation carries ``status`` and ``reason`` (``None`` when the call
    is uneventfully ``ok``). The edit tools additionally carry ``applied``
    and ``rejected`` — the per-atom outcome — because a list is applied
    partially and the client must see every atom that was not applied.
    """
    payload: dict[str, Any] = {"status": str(result.status), "reason": result.reason}
    if per_atom:
        payload["applied"] = list(result.applied)
        payload["rejected"] = [
            {"atom": atom.atom, "reason": str(atom.reason)} for atom in result.rejected
        ]
    return payload


def _require_page(offset: int, limit: int) -> None:
    """Reject pagination arguments outside the query-conventions domain.

    ``offset`` at least 0 and ``limit`` at least 1 is the accepted domain;
    anything else is caller misuse, reported as a tool error rather than
    silently corrected — the convention the USE-flag tools follow.
    """
    if offset < 0:
        raise ValueError(f"offset must be at least 0, got {offset}")
    if limit < 1:
        raise ValueError(f"limit must be at least 1, got {limit}")


def _shape_membership(result: SetMembershipResult) -> dict[str, Any]:
    """Shape a membership read: the set's name and kind, one sorted page of
    atoms, and the ``total`` that lets a client page through the rest."""
    return {
        "status": str(result.status),
        "set": result.set,
        "kind": str(result.kind) if result.kind is not None else None,
        "atoms": list(result.atoms),
        "total": result.total,
        "offset": result.offset,
        "limit": result.limit,
        "reason": result.reason,
    }


def handle_list_sets() -> dict[str, Any]:
    """List every package set on the host with its kind.

    Read only: no set is created, modified, or deleted. Each entry carries
    the set's name and its kind — ``system`` for the sets the host's Portage
    configuration defines (``world``, ``system``, ``security``, the rebuild
    sets, and any repository-provided set) or ``user`` for the file-backed
    sets under ``/etc/portage/sets`` that this server and ``emerge`` let you
    curate.

    Returns:
        A JSON-compatible dict with ``sets`` — a list of ``{"name", "kind"}``
        entries sorted by name. ``kind`` is ``"system"`` or ``"user"``.
    """
    entries: tuple[SetEntry, ...] = portage_sets.list_sets()
    payload = _shape_list(entries)
    logger.debug("listed %s sets", len(payload["sets"]))
    return payload


@guard_during_sync
def handle_get_set(name: str, offset: int = 0, limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
    """Show the members of a package set.

    Read only: nothing is created, modified, or deleted. Membership is the
    set's **resolved** members — references to other sets expanded — so a set
    defined by references (``world`` composing ``@profile @selected @system``)
    reports its true members rather than an empty literal body. Members are
    sorted and paginated; ``total`` counts every member. Works for system sets
    too — read-only forbids modification, not listing.

    Args:
        name: The set name.
        offset: How many members to skip (at least 0).
        limit: The page size (at least 1, default 512, no hard maximum).

    Returns:
        A JSON-compatible dict with ``status`` (``found`` or
        ``set_not_found``), ``set`` (the requested name), ``kind``
        (``system``, ``user``, or ``null`` when not found), ``atoms`` (one
        sorted page), ``total``, ``offset``, ``limit``, and ``reason``
        (``null`` when ``found``).
    """
    _require_page(offset, limit)
    result: SetMembershipResult = portage_sets.get_set(name, offset, limit)
    payload = _shape_membership(result)
    logger.debug(
        "get_set %s: %s, %s of %s members",
        name,
        payload["status"],
        len(payload["atoms"]),
        payload["total"],
    )
    return payload


def handle_create_set(name: str) -> dict[str, Any]:
    """Create an empty user package set.

    Writes a new file under ``/etc/portage/sets``; the set then appears in
    ``list_sets`` with kind ``user`` and is editable with ``add_to_set`` /
    ``remove_from_set``. A name that collides with an existing set — system
    or user — is refused, so a created set never shadows a system set.

    Args:
        name: The set name: one path component, not empty, not beginning with
            ``@``, not beginning with ``.``, not ending with ``~`` or
            ``.metadata``.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``no_active_session``,
        ``invalid_set_name``, or ``set_exists``) and ``reason`` (``null``
        when ``ok``; otherwise the rule the name broke or the collision).
    """
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    result: SetMutationResult = portage_sets.create_set(name)
    payload = _shape_mutation(result, per_atom=False)
    logger.debug("create_set %s: %s", name, payload["status"])
    session_journal.record_mutation(
        "create_set", {"name": name}, payload, session=session, success_status=str(SetStatus.OK)
    )
    return payload


def handle_delete_set(name: str) -> dict[str, Any]:
    """Delete a user package set.

    Removes the set's file under ``/etc/portage/sets``; the set then
    disappears from ``list_sets``. A system set is refused — system sets are
    read-only.

    Args:
        name: The set name.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``no_active_session``,
        ``system_set``, or ``set_not_found``) and ``reason`` (``null`` when
        ``ok``; otherwise why the set was not deleted).
    """
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    result: SetMutationResult = portage_sets.delete_set(name)
    payload = _shape_mutation(result, per_atom=False)
    logger.debug("delete_set %s: %s", name, payload["status"])
    session_journal.record_mutation(
        "delete_set", {"name": name}, payload, session=session, success_status=str(SetStatus.OK)
    )
    return payload


def handle_add_to_set(name: str, atoms: list[str]) -> dict[str, Any]:
    """Add a list of package atoms to a user package set.

    Partial application: every valid atom the set does not already carry is
    added in one atomic write; each atom not applied is returned with a
    reason. A system set is refused — system sets are read-only.

    Args:
        name: The user-set name.
        atoms: The package atoms to add, each conforming to the
            query-conventions atom grammar.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``no_active_session``,
        ``system_set``, or ``set_not_found``), ``reason`` (``null`` when
        ``ok``), ``applied`` (the atoms added), and ``rejected`` (``{"atom",
        "reason"}`` entries — ``invalid_atom`` or ``already_in_set``).
    """
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    result: SetMutationResult = portage_sets.add_to_set(name, atoms)
    payload = _shape_mutation(result, per_atom=True)
    logger.debug(
        "add_to_set %s: %s, %s applied, %s rejected",
        name,
        payload["status"],
        len(payload.get("applied", [])),
        len(payload.get("rejected", [])),
    )
    session_journal.record_mutation(
        "add_to_set",
        {"name": name, "atoms": atoms},
        payload,
        session=session,
        success_status=str(SetStatus.OK),
    )
    return payload


def handle_remove_from_set(name: str, atoms: list[str]) -> dict[str, Any]:
    """Remove a list of package atoms from a user package set.

    Partial application, symmetric to ``add_to_set``: every valid atom the
    set carries is removed in one atomic write; each atom not removed is
    returned with a reason. A system set is refused — system sets are
    read-only.

    Args:
        name: The user-set name.
        atoms: The package atoms to remove, each conforming to the
            query-conventions atom grammar.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``no_active_session``,
        ``system_set``, or ``set_not_found``), ``reason`` (``null`` when
        ``ok``), ``applied`` (the atoms removed), and ``rejected`` (``{"atom",
        "reason"}`` entries — ``invalid_atom`` or ``not_in_set``).
    """
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    result: SetMutationResult = portage_sets.remove_from_set(name, atoms)
    payload = _shape_mutation(result, per_atom=True)
    logger.debug(
        "remove_from_set %s: %s, %s applied, %s rejected",
        name,
        payload["status"],
        len(payload.get("applied", [])),
        len(payload.get("rejected", [])),
    )
    session_journal.record_mutation(
        "remove_from_set",
        {"name": name, "atoms": atoms},
        payload,
        session=session,
        success_status=str(SetStatus.OK),
    )
    return payload


_TOOL_HANDLERS: tuple[tuple[str, Callable[..., dict[str, Any]]], ...] = (
    ("list_sets", handle_list_sets),
    ("get_set", handle_get_set),
    ("create_set", handle_create_set),
    ("delete_set", handle_delete_set),
    ("add_to_set", handle_add_to_set),
    ("remove_from_set", handle_remove_from_set),
)
"""Each tool's client-facing name paired with its handler.

The names follow the ``handle_*`` → tool-name convention ``package_info``
establishes: the handler's docstring is what MCP clients see as the
description, so the name carries the capability.
"""

TOOL_NAMES: tuple[str, ...] = tuple(name for name, _ in _TOOL_HANDLERS)
"""The five MCP tool names clients see."""


def register(server: MCPServer[None]) -> None:
    """Register the five package-set tools on *server*.

    No description string is passed: the SDK takes each handler's docstring,
    which keeps the client-facing description and the API reference in sync
    by construction.
    """
    for name, handler in _TOOL_HANDLERS:
        server.add_tool(handler, name=name)
        logger.debug("registered tool %s", name)
