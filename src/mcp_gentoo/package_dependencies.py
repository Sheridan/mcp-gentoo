"""The package dependency tools (capability: ``package-dependencies``).

Five read-only tools, one per Gentoo dependency variable
(:class:`mcp_gentoo.portage_read.DepType`), sharing one adapter core
(:func:`mcp_gentoo.portage_read.get_dependencies`). Each tool reports
only its own type's declared dependencies — the atoms as the package
declares them, USE conditionals evaluated against the server host's
effective USE — and changes nothing: no install, no remove, no merge, no
unmerge, no sync, and no package database lock is held when the call
returns (spec: dependency reporting never changes the system).

All Portage access goes through the typed adapter
(:mod:`mcp_gentoo.portage_read`), so no untyped Portage object crosses
this boundary (ADR 0003). The response shape is documented in
``docs/package-dependencies.md``; the tool handler's docstring is what
MCP clients see as the tool description — one source of truth for both.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from mcp_gentoo import portage_read, sync_state
from mcp_gentoo.portage_read import DependencyResult, DepType

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)


def _report(package: str, version: str | None, dep_type: DepType) -> dict[str, Any]:
    """Call the adapter core and shape the documented response.

    ``version`` is the *resolved* version — the named one, or the newest
    unmasked one — not an echo of the request; ``reason`` explains every
    failure status and is ``None`` when ``FOUND`` (spec: concrete status
    plus a reason). ``dependencies`` is empty exactly when the status
    reports a non-found outcome.
    """
    rejection = sync_state.guard_response()
    if rejection is not None:
        return rejection
    result: DependencyResult = portage_read.get_dependencies(package, version, dep_type)
    return {
        "status": str(result.status),
        "package": package,
        "version": result.version,
        "dep_type": str(dep_type),
        "dependencies": list(result.dependencies),
        "reason": result.reason,
    }


def handle_get_build_dependencies(package: str, version: str | None = None) -> dict[str, Any]:
    """Report a package's BDEPEND dependencies — the tools it needs on the build host (CBUILD).

    Read only: nothing is installed, removed, merged, unmerged, or synced,
    and no package database lock is held when the call returns.

    Args:
        package: A package atom, ``category/package`` (no version).
        version: A version. When named, that version is reported even when
            masked; a version the tree does not carry is reported as not
            found, never substituted. When omitted, the newest version
            unmasked for the server host's architecture is resolved by
            descending from the highest.

    Returns:
        A JSON-compatible dict with ``status`` (``found``,
        ``package_not_found``, ``version_not_found``,
        ``no_version_for_architecture``, ``all_versions_masked``, or ``invalid_atom``), the
        requested ``package``, the resolved ``version`` (``null`` unless
        ``found``), ``dep_type`` (``BDEPEND``), a ``dependencies`` list —
        empty unless ``found`` — and ``reason`` (``null`` when ``found``).
        Entries are ``{"atom": ...}`` for a declared atom, ``{"or": [...]}``
        for an OR group of alternatives, or ``{"blocker": ...}`` for a
        blocker; declared atoms keep their operators, slots, and
        package-side USE deps, and USE conditionals are evaluated against
        the server host's effective USE.
    """
    return _report(package, version, portage_read.DepType.BDEPEND)


def handle_get_target_build_dependencies(
    package: str, version: str | None = None
) -> dict[str, Any]:
    """Report a package's DEPEND dependencies — what it needs to build for the target (CHOST).

    Read only: nothing is installed, removed, merged, unmerged, or synced,
    and no package database lock is held when the call returns.

    Args:
        package: A package atom, ``category/package`` (no version).
        version: A version. When named, that version is reported even when
            masked; a version the tree does not carry is reported as not
            found, never substituted. When omitted, the newest version
            unmasked for the server host's architecture is resolved by
            descending from the highest.

    Returns:
        A JSON-compatible dict with ``status`` (``found``,
        ``package_not_found``, ``version_not_found``,
        ``no_version_for_architecture``, ``all_versions_masked``, or ``invalid_atom``), the
        requested ``package``, the resolved ``version`` (``null`` unless
        ``found``), ``dep_type`` (``DEPEND``), a ``dependencies`` list —
        empty unless ``found`` — and ``reason`` (``null`` when ``found``).
        Entries are ``{"atom": ...}`` for a declared atom, ``{"or": [...]}``
        for an OR group of alternatives, or ``{"blocker": ...}`` for a
        blocker; declared atoms keep their operators, slots, and
        package-side USE deps, and USE conditionals are evaluated against
        the server host's effective USE.
    """
    return _report(package, version, portage_read.DepType.DEPEND)


def handle_get_runtime_dependencies(package: str, version: str | None = None) -> dict[str, Any]:
    """Report a package's RDEPEND dependencies — what it needs at runtime.

    Read only: nothing is installed, removed, merged, unmerged, or synced,
    and no package database lock is held when the call returns.

    Args:
        package: A package atom, ``category/package`` (no version).
        version: A version. When named, that version is reported even when
            masked; a version the tree does not carry is reported as not
            found, never substituted. When omitted, the newest version
            unmasked for the server host's architecture is resolved by
            descending from the highest.

    Returns:
        A JSON-compatible dict with ``status`` (``found``,
        ``package_not_found``, ``version_not_found``,
        ``no_version_for_architecture``, ``all_versions_masked``, or ``invalid_atom``), the
        requested ``package``, the resolved ``version`` (``null`` unless
        ``found``), ``dep_type`` (``RDEPEND``), a ``dependencies`` list —
        empty unless ``found`` — and ``reason`` (``null`` when ``found``).
        Entries are ``{"atom": ...}`` for a declared atom, ``{"or": [...]}``
        for an OR group of alternatives, or ``{"blocker": ...}`` for a
        blocker; declared atoms keep their operators, slots, and
        package-side USE deps, and USE conditionals are evaluated against
        the server host's effective USE.
    """
    return _report(package, version, portage_read.DepType.RDEPEND)


def handle_get_post_dependencies(package: str, version: str | None = None) -> dict[str, Any]:
    """Report a package's PDEPEND dependencies — runtime deps not required immediately at install.

    PDEPEND breaks dependency cycles: the package is usable before they
    are satisfied. Read only: nothing is installed, removed, merged,
    unmerged, or synced, and no package database lock is held when the
    call returns.

    Args:
        package: A package atom, ``category/package`` (no version).
        version: A version. When named, that version is reported even when
            masked; a version the tree does not carry is reported as not
            found, never substituted. When omitted, the newest version
            unmasked for the server host's architecture is resolved by
            descending from the highest.

    Returns:
        A JSON-compatible dict with ``status`` (``found``,
        ``package_not_found``, ``version_not_found``,
        ``no_version_for_architecture``, ``all_versions_masked``, or ``invalid_atom``), the
        requested ``package``, the resolved ``version`` (``null`` unless
        ``found``), ``dep_type`` (``PDEPEND``), a ``dependencies`` list —
        empty unless ``found`` — and ``reason`` (``null`` when ``found``).
        Entries are ``{"atom": ...}`` for a declared atom, ``{"or": [...]}``
        for an OR group of alternatives, or ``{"blocker": ...}`` for a
        blocker; declared atoms keep their operators, slots, and
        package-side USE deps, and USE conditionals are evaluated against
        the server host's effective USE.
    """
    return _report(package, version, portage_read.DepType.PDEPEND)


def handle_get_install_phase_dependencies(
    package: str, version: str | None = None
) -> dict[str, Any]:
    """Report a package's IDEPEND dependencies — what its ``pkg_*`` phase functions need.

    Read only: nothing is installed, removed, merged, unmerged, or synced,
    and no package database lock is held when the call returns.

    Args:
        package: A package atom, ``category/package`` (no version).
        version: A version. When named, that version is reported even when
            masked; a version the tree does not carry is reported as not
            found, never substituted. When omitted, the newest version
            unmasked for the server host's architecture is resolved by
            descending from the highest.

    Returns:
        A JSON-compatible dict with ``status`` (``found``,
        ``package_not_found``, ``version_not_found``,
        ``no_version_for_architecture``, ``all_versions_masked``, or ``invalid_atom``), the
        requested ``package``, the resolved ``version`` (``null`` unless
        ``found``), ``dep_type`` (``IDEPEND``), a ``dependencies`` list —
        empty unless ``found`` — and ``reason`` (``null`` when ``found``).
        Entries are ``{"atom": ...}`` for a declared atom, ``{"or": [...]}``
        for an OR group of alternatives, or ``{"blocker": ...}`` for a
        blocker; declared atoms keep their operators, slots, and
        package-side USE deps, and USE conditionals are evaluated against
        the server host's effective USE.
    """
    return _report(package, version, portage_read.DepType.IDEPEND)


_TOOL_HANDLERS: tuple[tuple[str, Callable[..., dict[str, Any]]], ...] = (
    ("get_build_dependencies", handle_get_build_dependencies),
    ("get_target_build_dependencies", handle_get_target_build_dependencies),
    ("get_runtime_dependencies", handle_get_runtime_dependencies),
    ("get_post_dependencies", handle_get_post_dependencies),
    ("get_install_phase_dependencies", handle_get_install_phase_dependencies),
)
"""Each tool's client-facing name paired with its handler.

The names follow the ``handle_*`` → tool-name convention ``package_info``
establishes (``handle_inspect_package`` → ``inspect_package``): the
handler's docstring is what MCP clients see as the description, so the
name carries the capability, not the module's internal prefix.
"""

TOOL_NAMES: tuple[str, ...] = tuple(name for name, _ in _TOOL_HANDLERS)
"""The five MCP tool names clients see."""


def register(server: MCPServer[None]) -> None:
    """Register the five dependency tools on *server*.

    No description string is passed: the SDK takes each handler's
    docstring, which keeps the client-facing description and the API
    reference in sync by construction.
    """
    for name, handler in _TOOL_HANDLERS:
        server.add_tool(handler, name=name)
        logger.debug("registered tool %s", name)
