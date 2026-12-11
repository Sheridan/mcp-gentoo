"""The package information tool (capability: ``package-inspection``).

Read only by construction: the tool reports what the package tree and the
installed database know about a package and changes nothing — no install,
no remove, no merge, no unmerge, no sync, and no package database lock is
held when the call returns (spec: inspection never changes the system).

All Portage access goes through the typed adapter (:mod:`mcp_gentoo.
portage_read`), so no untyped Portage object crosses this boundary (ADR
0003). The response shape is documented in ``docs/package-inspection.md``;
the tool handler's docstring is what MCP clients see as the tool
description — one source of truth for both.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from mcp_gentoo import portage_read
from mcp_gentoo.portage_read import InspectionResult, VersionInfo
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
        "available_use_flags": list(info.available_use_flags),
        "enabled_use_flags": list(info.enabled_use_flags),
        "disabled_use_flags": list(info.disabled_use_flags),
        "installed": info.installed,
        "masked": info.masked,
    }


def _response(result: InspectionResult, package: str, version: str | None) -> dict[str, Any]:
    """The tool's response: status, the request echoed back, the versions.

    ``versions`` is empty exactly when the status reports a not-found
    outcome — the status field is what tells "unknown package" apart from
    "package with no versions" (spec).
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
        "versions": versions,
    }


@guard_during_sync
def handle_inspect_package(package: str, version: str | None = None) -> dict[str, Any]:
    """Report what the package tree and the installed database know about a package.

    Read only: nothing is installed, removed, merged, unmerged, or synced,
    and no package database lock is held when the call returns.

    Args:
        package: A package atom, ``category/package`` (no version).
        version: A version. When named, only that version is reported, and
            a version the tree does not carry is reported as not found
            rather than substituted. When omitted, every version available
            in the tree is reported.

    Returns:
        A JSON-compatible dict with ``status`` (``found``,
        ``package_not_found``, or ``version_not_found``), the requested
        ``package`` and ``version`` echoed back, and a ``versions`` list —
        empty unless ``status`` is ``found``. Each version entry carries
        ``cpv``, ``description``, ``architectures`` (as the tree records
        them, unstable and masked included), ``available_use_flags``,
        ``enabled_use_flags``, ``disabled_use_flags``, ``installed``, and
        ``masked``. The enabled/disabled USE split and the masking flag
        reflect the server host's own keyword and USE configuration.
    """
    result = portage_read.inspect_package(package, version)
    return _response(result, package, version)


def register(server: MCPServer[None]) -> None:
    """Register the package information tool on *server* (task 2.4).

    No description string is passed: the SDK takes the handler's
    docstring, which keeps the client-facing description and the API
    reference in sync by construction.
    """
    server.add_tool(handle_inspect_package, name=TOOL_NAME)
    logger.debug("registered tool %s", TOOL_NAME)
