"""The package information tool (capability: ``package-inspection``).

Read only by construction: the tool reports what the package tree and the
installed database know about a package and changes nothing — no install,
no remove, no merge, no unmerge, no sync, and no package database lock is
held when the call returns (spec: inspection never changes the system).

All Portage access goes through the typed adapters (:mod:`mcp_gentoo.
portage_read` for the tree and the installed database, :mod:`mcp_gentoo.
portage_sets` for the curated set membership), so no untyped Portage
object crosses this boundary (ADR 0003). The response shape is documented
in ``docs/package-inspection.md``; the tool handler's docstring is what
MCP clients see as the tool description — one source of truth for both.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from mcp_gentoo import portage_read, portage_sets
from mcp_gentoo.portage_read import InspectionResult, InspectionStatus, VersionInfo
from mcp_gentoo.sync_guard import guard_during_sync

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

TOOL_NAME = "inspect_package"
"""The MCP tool name clients see."""


def _version_payload(info: VersionInfo) -> dict[str, Any]:
    """One version as a JSON-compatible dict — the documented response shape."""
    return {
        "cpv": info.cpv,
        "description": info.description,
        "architectures": list(info.architectures),
        "configured_keywords": list(info.configured_keywords),
        "effective_keywords": list(info.effective_keywords),
        "envs": list(info.envs),
        "available_use_flags": list(info.available_use_flags),
        "enabled_use_flags": list(info.enabled_use_flags),
        "disabled_use_flags": list(info.disabled_use_flags),
        "installed": info.installed,
        "masked": info.masked,
        "masking_reasons": list(info.masking_reasons),
        "repositories": list(info.repositories),
        "license": info.license,
        "homepage": info.homepage,
        "slot": info.slot,
        "live": info.live,
        "restricted": list(info.restricted),
        "required_use": info.required_use,
        "src_uri": info.src_uri,
        "installed_from": info.installed_from,
        "installed_use": None if info.installed_use is None else list(info.installed_use),
        "installed_at": info.installed_at,
        "repo_revision": info.repo_revision,
        "inherited": None if info.inherited is None else list(info.inherited),
    }


def _response(
    result: InspectionResult,
    package: str,
    version: str | None,
    sets: Sequence[str],
) -> dict[str, Any]:
    """The tool's response: status, the request echoed back, the sets, the versions.

    ``versions`` is empty exactly when the status reports a not-found
    outcome — the status field is what tells "unknown package" apart from
    "package with no versions" (spec). ``sets`` is empty for a not-found
    result: membership is only resolved for a package the tree carries, so
    the expensive half never runs for an unknown atom. ``reason`` carries
    the human- and LLM-readable explanation for every non-found status
    (``null`` when found) — for ``invalid_atom`` it names the accepted
    forms (query-conventions).
    """
    versions = (
        [_version_payload(info) for info in result.package.versions]
        if result.package is not None
        else []
    )
    return {
        "status": str(result.status),
        "package": package,
        "version": version,
        "sets": list(sets),
        "versions": versions,
        "reason": result.reason,
    }


@guard_during_sync
def handle_inspect_package(package: str, version: str | None = None) -> dict[str, Any]:
    """Report what the package tree and the installed database know about a package.

    Read only: nothing is installed, removed, merged, unmerged, or synced,
    and no package database lock is held when the call returns. Set
    membership resolves only the whitelisted, Portage-implemented sets —
    third-party, expensive, and derivable sets are never resolved
    (traps 20–21 in ``docs/portage-api-traps.md``).

    Args:
        package: A package atom, ``category/package`` (no version).
        version: A version. When named, only that version is reported, and
            a version the tree does not carry is reported as not found
            rather than substituted. When omitted, every version available
            in the tree is reported.

    Returns:
        A JSON-compatible dict with ``status`` (``found``,
        ``package_not_found``, ``version_not_found``, or ``invalid_atom``),
        the requested ``package`` and ``version`` echoed back, ``sets`` —
        the sorted names of the whitelisted sets the package belongs to,
        empty for a not-found result — a ``versions`` list, empty unless
        ``status`` is ``found``, and ``reason`` — the human- and
        LLM-readable explanation for a non-found status (``null`` when
        found; for ``invalid_atom`` it names the accepted forms). Each
        version entry carries ``cpv``, ``description``,
        ``architectures`` (as the tree records them, unstable and masked
        included), ``configured_keywords`` (the keyword tokens the host's
        configuration records for the version, empty when nothing is
        configured), ``effective_keywords`` (the tokens the version is
        accepted with on this host — its tree keywords resolved against the
        host's ``ACCEPT_KEYWORDS`` and the configuration; empty when no
        accepted token covers it, which is a fact, never a masking verdict),
        ``envs`` (the env files that apply to the version on this host — the
        env names of every ``package.env`` record matching it, in cumulative
        application order, least-to-most specific with the ``*/*`` global record
        first; empty when no env applies, and the version is still reported),
        ``available_use_flags``, ``enabled_use_flags``,
        ``disabled_use_flags``, ``installed``, ``masked``,
        ``masking_reasons`` (the reasons this version is masked on the
        host, phrased for LLM clients — ``package.mask``, a keyword
        requirement, LICENSE and friends — empty exactly when ``masked``
        is false), ``repositories``
        (every configured repository carrying the version, sorted; when
        several carry it, the metadata fields describe the highest-priority
        copy), ``license``, ``homepage``, ``slot``, ``live``, ``restricted``,
        ``required_use``, and ``src_uri``. For an installed version the
        entry also carries the installation facts ``installed_from``
        (repository), ``installed_use`` (flags at build time, host-derived
        ones included), ``installed_at`` (host-local ISO-8601 with offset), ``repo_revision``
        (repository → commit map), and ``inherited`` (eclasses) — every one
        ``null`` for a version that is not installed. The enabled/disabled
        USE split and the masking fields (``masked``, ``masking_reasons``)
        reflect the server host's own keyword and USE configuration; an env
        that sets ``USE`` is reported as an applying file in ``envs``, but its
        flags are not folded into the USE lists — no per-package USE resolution
        is introduced.
    """
    result = portage_read.inspect_package(package, version)
    sets = (
        portage_sets.list_sets_containing(package)
        if result.status is InspectionStatus.FOUND
        else ()
    )
    return _response(result, package, version, sets)


def register(server: MCPServer[None]) -> None:
    """Register the package information tool on *server* (task 2.4).

    No description string is passed: the SDK takes the handler's
    docstring, which keeps the client-facing description and the API
    reference in sync by construction.
    """
    server.add_tool(handle_inspect_package, name=TOOL_NAME)
    logger.debug("registered tool %s", TOOL_NAME)
