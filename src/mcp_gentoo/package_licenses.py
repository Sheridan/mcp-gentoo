"""The license-configuration handler module: the ``package-license`` tools.

Thin by construction (the ``package_masks`` pattern): the handler shapes
adapter results into the JSON contract, and every decision — the two-state
write rule, the name validation, the repository discovery, the accept algebra
and the group expansion — lives in :mod:`mcp_gentoo.portage_licenses`. The
handler's docstrings are what MCP clients see as the tool descriptions, so
they carry the atom grammar, the ``@``-group form, the ``*``/``-*`` cases, and
the status vocabulary — the single source for prompt review. No ``portage``
import: the boundary audit (``tests/unit/test_portage_boundary.py``) keeps
this module outside the adapter set.

The four write tools are gated by the session journal like every other host
mutation: they refuse with ``no_active_session`` outside a session and record
their payload on success. The tools that read or validate against the
repositories' tree data — the four tree-reading tools, and the four write
tools through their name validation — refuse with ``sync_in_progress`` while
a repository synchronization runs (query-conventions, via
:func:`mcp_gentoo.sync_guard.guard_during_sync` and the sync guard in the
shared write pipeline, gate order session → sync). ``list_configured_licenses``
reads only configuration and, like the other configuration-only tools, stays
callable mid-sync.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from mcp_gentoo import portage_licenses, session_journal, sync_state
from mcp_gentoo.config_files import ConfigRecord, ConsolidatedRecord
from mcp_gentoo.portage_licenses import (
    GroupInventory,
    LicenseInventory,
    LicenseWriteResult,
    ShowGroupResult,
    ShowLicenseResult,
    WriteStatus,
)
from mcp_gentoo.sync_guard import guard_during_sync

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

_ATOM_DEFAULT = "*/*"
"""The global atom the write tools default to — the tool's recommended form."""


def _shape_provenance(record: ConfigRecord | ConsolidatedRecord) -> dict[str, Any]:
    """Shape one provenance record (a removed opposite or a consolidated source)."""
    return {
        "file": record.file,
        "line": record.line_number,
        "atom": record.atom,
        "tokens": list(record.tokens),
    }


def _shape_license_write(result: LicenseWriteResult, name_field: str, name: str) -> dict[str, Any]:
    """Shape one license write into the client-facing JSON contract.

    The payload is uniform across the four write tools: ``status`` and
    ``reason``, the echoed ``license``/``group`` and ``atom``, the recorded
    ``token``, the ``added`` / ``already_present`` flags, and the provenance of
    the opposite form the call removed and the scattered records it
    consolidated.
    """
    return {
        "status": str(result.status),
        "reason": result.reason,
        name_field: name,
        "atom": result.atom,
        "token": result.token,
        "added": result.added,
        "already_present": result.already_present,
        "removed_opposite": [_shape_provenance(r) for r in result.removed_opposite],
        "consolidated_from": [_shape_provenance(r) for r in result.consolidated_from],
    }


def _write_license(
    tool: str,
    name: str,
    atom: str,
    *,
    group: bool,
    accepting: bool,
) -> dict[str, Any]:
    """The shared write pipeline: session gate, sync guard, adapter, shape, journal.

    Every write tool runs the same steps — the session gate first (a mutation
    outside a session is refused before any filesystem or Portage access),
    then the sync guard (the adapter validates the name against the
    repositories' tree inventory, so a call during a synchronization refuses
    ``sync_in_progress`` before that read — the session → sync gate order of
    ``package_uninstall``), then the adapter, then the shaping, then the
    journal record on success.
    """
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    guard = sync_state.guard_response()
    if guard is not None:
        return guard
    if group:
        result = (
            portage_licenses.accept_license_group(name, atom)
            if accepting
            else portage_licenses.decline_license_group(name, atom)
        )
    else:
        result = (
            portage_licenses.accept_license(name, atom)
            if accepting
            else portage_licenses.decline_license(name, atom)
        )
    name_field = "group" if group else "license"
    payload = _shape_license_write(result, name_field, name)
    logger.debug(
        "%s %s@%s: %s",
        tool,
        name,
        atom,
        payload["status"],
    )
    session_journal.record_mutation(
        tool,
        {name_field: name, "atom": atom},
        payload,
        session=session,
        success_status=str(WriteStatus.OK),
    )
    return payload


# --- The write tools ------------------------------------------------------------------


def handle_accept_license(license: str, atom: str = _ATOM_DEFAULT) -> dict[str, Any]:
    """Accept a license so Portage installs packages under it on this host.

    Records the license as accepted in the host's license configuration
    (``/etc/portage/package.license``): the bare token is written and any
    negated form for the same atom removed, so the license ends in exactly one
    definite state — accepted. Accepting a license a previous decline marked
    declined re-accepts it; accepting one already accepted is reported
    ``already_present`` and changes nothing. The license applies to every
    package the atom matches — the key is the license, not the package.

    The atom defaults to the global ``*/*`` (every package) and is the
    recommended form; pass a package atom (``category/package``,
    ``=category/package-version``, or an operator form) to configure one
    package instead. ``*`` accepts every license and ``-*`` declines every
    one; both are valid tokens here.

    The license name is validated against the repositories' ``licenses/``
    directories: a name no repository carries is refused ``license_not_found``
    and nothing is written. Call ``list_licenses`` to see what the host knows.

    Args:
        license: The license name (``GPL-2``, ``Apache-2.0``) or ``*`` for
            every license. Validated against the license inventory.
        atom: The package atom the record targets; ``*/*`` (the default, the
            recommended form) targets every package.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``no_active_session``,
        ``sync_in_progress``, ``invalid_atom``, or ``license_not_found``),
        ``reason`` (``null`` when ``ok``; otherwise the instruction), the
        echoed ``license`` and ``atom``, the recorded ``token``, ``added`` /
        ``already_present``, ``removed_opposite`` and ``consolidated_from``
        (provenance with file and line). The sync refusal comes after the
        session gate: the name validation reads the repositories' tree
        inventory, so a call during a synchronization refuses before any
        configuration write.
    """
    return _write_license("accept_license", license, atom, group=False, accepting=True)


def handle_decline_license(license: str, atom: str = _ATOM_DEFAULT) -> dict[str, Any]:
    """Decline a license so Portage refuses packages under it on this host.

    Records the license as declined in the host's license configuration
    (``/etc/portage/package.license``): the negated token (``-<license>``) is
    written and any accepted form for the same atom removed, so the license
    ends in exactly one definite state — declined. Declining a license a
    previous accept marked accepted re-declines it; declining one already
    declined is reported ``already_present`` and changes nothing. A declined
    license the configuration never mentioned reads declined already — this
    records the decision explicitly.

    The atom defaults to the global ``*/*`` (the recommended form); a package
    atom configures one package. ``-*`` declines every license.

    The license name is validated against the repositories' ``licenses/``
    directories; an unknown name is refused ``license_not_found``.

    Args:
        license: The license name or ``-*`` for every license. Validated
            against the license inventory.
        atom: The package atom the record targets; ``*/*`` by default.

    Returns:
        The same shape as ``accept_license``: ``status``, ``reason``, the
        echoed ``license`` and ``atom``, the recorded ``token``, ``added`` /
        ``already_present``, and the provenance lists.
    """
    return _write_license("decline_license", license, atom, group=False, accepting=False)


def handle_accept_license_group(group: str, atom: str = _ATOM_DEFAULT) -> dict[str, Any]:
    """Accept a license group so Portage installs every license in it on this host.

    Records the group as accepted in the host's license configuration
    (``/etc/portage/package.license``): the ``@``-prefixed token is written
    unexpanded — Portage expands it at read time — and any negated form for
    the same atom removed. Accepting a group a previous decline marked
    declined re-accepts it; accepting one already accepted is reported
    ``already_present``.

    The atom defaults to the global ``*/*`` (the recommended form); a package
    atom configures one package.

    The group name is validated against the repositories' ``license_groups``
    definitions: an unknown group is refused ``group_not_found``. Call
    ``list_license_groups`` to see what the host knows, and
    ``show_license_group`` to see a group's membership.

    Args:
        group: The license-group name without the ``@`` prefix (``FREE``,
            ``BINARY-REDISTRIBUTABLE``). Validated against the group inventory.
        atom: The package atom the record targets; ``*/*`` by default.

    Returns:
        The same shape as ``accept_license``, with the echoed ``group`` instead
        of ``license``.
    """
    return _write_license("accept_license_group", group, atom, group=True, accepting=True)


def handle_decline_license_group(group: str, atom: str = _ATOM_DEFAULT) -> dict[str, Any]:
    """Decline a license group so Portage refuses every license in it on this host.

    Records the group as declined in the host's license configuration
    (``/etc/portage/package.license``): the ``-@``-prefixed token is written
    and any accepted form for the same atom removed. Declining a group a
    previous accept marked accepted re-declines it; declining one already
    declined is reported ``already_present``.

    The atom defaults to the global ``*/*`` (the recommended form); a package
    atom configures one package.

    The group name is validated against the repositories' ``license_groups``
    definitions; an unknown group is refused ``group_not_found``.

    Args:
        group: The license-group name without the ``@`` prefix. Validated
            against the group inventory.
        atom: The package atom the record targets; ``*/*`` by default.

    Returns:
        The same shape as ``accept_license``, with the echoed ``group``.
    """
    return _write_license("decline_license_group", group, atom, group=True, accepting=False)


# --- The read tools -------------------------------------------------------------------


@guard_during_sync
def handle_list_licenses() -> dict[str, Any]:
    """List every license the host's repositories carry, with its acceptance status.

    The inventory is the merge of every configured repository's ``licenses/``
    directory. Each license carries a binary status: ``accepted`` when the
    host's effective license configuration accepts it, ``declined`` otherwise
    — a license the configuration never mentions reads declined. The status is
    Portage's own accept algebra applied over the inventory, so it reflects
    ``ACCEPT_LICENSE``, the ``*/*`` records in ``package.license``, and the
    license groups exactly as Portage evaluates them.

    Read only: nothing is modified. Like every tree reader, the call refuses
    with ``sync_in_progress`` while a repository synchronization runs: the
    inventory is tree data.

    Returns:
        A JSON-compatible dict with ``licenses`` — every license sorted by
        name, each ``{"name", "status"}`` with ``status`` ``accepted`` or
        ``declined``.
    """
    inventory: LicenseInventory = portage_licenses.list_licenses()
    payload: dict[str, Any] = {
        "licenses": [
            {"name": entry.name, "status": str(entry.status)} for entry in inventory.licenses
        ]
    }
    logger.debug("listed %s licenses", len(payload["licenses"]))
    return payload


@guard_during_sync
def handle_list_license_groups() -> dict[str, Any]:
    """List every license group the host's repositories define, with its members.

    The merge is Portage's own: a group defined in several repositories (or in
    the user config) unions its members. Each member is a license name or a
    nested group reference (``@NAME``); ``show_license_group`` expands a group
    to its concrete licenses.

    Read only: nothing is modified. Like every tree reader, the call refuses
    with ``sync_in_progress`` while a repository synchronization runs: the
    group definitions are tree data.

    Returns:
        A JSON-compatible dict with ``groups`` — every group sorted by name,
        each ``{"name", "members"}``.
    """
    inventory: GroupInventory = portage_licenses.list_license_groups()
    payload: dict[str, Any] = {
        "groups": [
            {"name": entry.name, "members": list(entry.members)} for entry in inventory.groups
        ]
    }
    logger.debug("listed %s license groups", len(payload["groups"]))
    return payload


def handle_list_configured_licenses(atom: str | None = None) -> dict[str, Any]:
    """List the license records the host's ``package.license`` configuration carries.

    Read-only overview of ``/etc/portage/package.license`` — both the
    single-file and directory forms — answering "what is configured in
    licenses?". Each entry carries the atom as written and its license tokens;
    a negated token (``-GPL-2``) is a declined record, a bare token an
    accepted one. Wildcard records the configuration already carries are listed
    like any other.

    Nothing is migrated, consolidated, or modified — reading leaves the
    configuration exactly as it is. An absent or empty configuration is a
    successful empty result, never an error.

    Args:
        atom: Optional filter in the configuration-entry forms: omitted or
            ``*/*`` lists every record, ``cat/*`` lists one category's records,
            an exact atom lists that atom's records. Anything else reports
            ``invalid_atom``.

    Returns:
        A JSON-compatible dict with ``status`` (``ok`` or ``invalid_atom``),
        ``reason`` (``null`` when ``ok``; otherwise the instruction), and
        ``entries`` — ``{"atom", "tokens"}`` records in scan order (files
        sorted, lines by number), returned in full.
    """
    result = portage_licenses.list_configured(atom)
    payload: dict[str, Any] = {
        "status": str(result.status),
        "reason": result.reason,
        "entries": [{"atom": entry.atom, "tokens": list(entry.tokens)} for entry in result.entries],
    }
    logger.debug(
        "list_configured_licenses %s: %s, %s entries",
        atom,
        payload["status"],
        len(payload["entries"]),
    )
    return payload


@guard_during_sync
def handle_show_license(license: str) -> dict[str, Any]:
    """Show the text of one license.

    The text is read from the host's base repository (the main repository,
    gentoo) when it carries the license, and otherwise from the first overlay
    that does; the result names the repository it came from. A license no
    repository carries is refused ``license_not_found``. Like every tree
    reader, the call refuses with ``sync_in_progress`` while a repository
    synchronization runs: the texts are tree data.

    Read only: nothing is modified.

    Args:
        license: The license name. Validated against the license inventory.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``license_not_found``,
        or ``sync_in_progress``), ``reason`` (``null`` when ``ok``; otherwise
        the instruction), the echoed ``license``, its ``text``, and the
        ``repository`` the text was read from.
    """
    result: ShowLicenseResult = portage_licenses.resolve_license_text(license)
    payload: dict[str, Any] = {
        "status": str(result.status),
        "reason": result.reason,
        "license": result.name,
        "text": result.text,
        "repository": result.repository,
    }
    logger.debug("show_license %s: %s", license, payload["status"])
    return payload


@guard_during_sync
def handle_show_license_group(group: str) -> dict[str, Any]:
    """Show one license group's membership and its expanded concrete licenses.

    The result carries the group's raw member tokens — as the repositories
    define them, licenses and nested ``@GROUP`` references alike — and the
    fully expanded list of concrete licenses, with the nested references
    resolved the way Portage resolves them. A group no repository defines is
    refused ``group_not_found``. Like every tree reader, the call refuses
    with ``sync_in_progress`` while a repository synchronization runs: the
    group definitions are tree data.

    Read only: nothing is modified.

    Args:
        group: The license-group name without the ``@`` prefix. Validated
            against the group inventory.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``group_not_found``,
        or ``sync_in_progress``), ``reason`` (``null`` when ``ok``; otherwise
        the instruction), the echoed ``group``, its raw ``members``, and its
        expanded ``licenses``.
    """
    result: ShowGroupResult = portage_licenses.show_license_group(group)
    payload: dict[str, Any] = {
        "status": str(result.status),
        "reason": result.reason,
        "group": result.name,
        "members": list(result.members),
        "licenses": list(result.licenses),
    }
    logger.debug("show_license_group %s: %s", group, payload["status"])
    return payload


_TOOL_HANDLERS: tuple[tuple[str, Callable[..., dict[str, Any]]], ...] = (
    ("accept_license", handle_accept_license),
    ("decline_license", handle_decline_license),
    ("accept_license_group", handle_accept_license_group),
    ("decline_license_group", handle_decline_license_group),
    ("list_licenses", handle_list_licenses),
    ("list_license_groups", handle_list_license_groups),
    ("list_configured_licenses", handle_list_configured_licenses),
    ("show_license", handle_show_license),
    ("show_license_group", handle_show_license_group),
)
"""Each tool's client-facing name paired with its handler.

The names follow the ``handle_*`` → tool-name convention ``package_sets``
establishes: the handler's docstring is what MCP clients see as the
description, so the name carries the capability.
"""

TOOL_NAMES: tuple[str, ...] = tuple(name for name, _ in _TOOL_HANDLERS)
"""The MCP tool names clients see."""


def register(server: MCPServer[None]) -> None:
    """Register the license tools on *server*.

    No description string is passed: the SDK takes each handler's
    docstring, which keeps the client-facing description and the API
    reference in sync by construction.
    """
    for name, handler in _TOOL_HANDLERS:
        server.add_tool(handler, name=name)
        logger.debug("registered tool %s", name)
