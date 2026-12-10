"""The Portage environment tool (capability: ``portage-environment``).

One read-only tool over the environment adapter (:mod:`mcp_gentoo.portage_read`):
``get_portage_environment`` reports the host's effective Portage configuration —
MAKEOPTS, FEATURES, PORTAGE_CONFIGROOT and the rest — as one list sorted by
variable name, each entry carrying the raw effective value and every source
that mentions it.

The scope rule, the source attribution, and the exclusions (copied
environment noise, ``PORTAGE_REPOSITORIES``) are the adapter's; the handler
only shapes the payload. Read only by construction: nothing in the host
configuration is modified, and every call rebuilds the settings snapshot, so
an edit to make.conf shows up on the next call (spec: freshness).

All Portage access goes through the typed adapter, so no untyped Portage
object crosses this boundary (ADR 0003). The tool handler's docstring is what
MCP clients see as the tool description — one source of truth for both.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from mcp_gentoo import portage_read
from mcp_gentoo.portage_read import EnvironmentVariable

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

TOOL_NAME = "get_portage_environment"
"""The MCP tool name clients see."""


def _variable_payload(variable: EnvironmentVariable) -> dict[str, Any]:
    """One variable as a JSON-compatible dict — the documented response shape."""
    return {
        "name": variable.name,
        "value": variable.value,
        "sources": [str(source) for source in variable.sources],
    }


def handle_get_portage_environment() -> dict[str, Any]:
    """Report the host's effective Portage configuration.

    Read only: no configuration file and no Portage database is modified,
    and every call rebuilds the settings snapshot — an edit to make.conf
    shows up on the next call.

    Returns:
        A JSON-compatible dict with ``variables`` — every reported variable
        sorted by name, each entry carrying ``name``, the raw effective
        ``value`` exactly as Portage computes it (empty values included,
        never truncated), and ``sources`` — every configuration origin
        that mentions the variable (``make.conf``, ``make.globals``,
        ``profile``, ``/etc/env.d``, or ``computed by portage`` for the
        variables Portage injects without a file). Variables that exist
        only in the server process's environment are not reported, and
        neither is ``PORTAGE_REPOSITORIES`` (the raw repositories blob;
        structured repositories are a separate tool).
    """
    variables = portage_read.get_environment()
    payload = {"variables": [_variable_payload(variable) for variable in variables]}
    logger.debug("reported %s environment variables", len(payload["variables"]))
    return payload


def register(server: MCPServer[None]) -> None:
    """Register the environment tool on *server*.

    No description string is passed: the SDK takes the handler's
    docstring, which keeps the client-facing description and the API
    reference in sync by construction.
    """
    server.add_tool(handle_get_portage_environment, name=TOOL_NAME)
    logger.debug("registered tool %s", TOOL_NAME)
