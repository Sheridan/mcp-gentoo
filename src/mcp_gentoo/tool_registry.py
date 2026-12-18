"""The shared tool-registration mechanics (extract-tool-registration-helper).

Every tool module keeps its own ``_TOOL_HANDLERS`` table and delegates its
``register(server)`` to :func:`register_tools` here, so the loop, the
per-tool debug line, and the description convention live in one place: a
future registration tweak — a new ``add_tool`` kwarg, a log change, an
annotation policy — lands once instead of twenty-two times.

The description convention, owned here: **no description string is passed
to ``add_tool``**. The SDK takes each handler's docstring, which keeps the
client-facing description and the API reference in sync by construction.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from mcp_types import ToolAnnotations

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

type ToolEntry = tuple[str, Callable[..., Any]] | tuple[str, Callable[..., Any], ToolAnnotations]
"""One registered tool: a ``(name, handler)`` pair, or a
``(name, handler, annotations)`` triple when the tool carries an MCP
annotation (read-only, destructive)."""


def register_tools(server: MCPServer[None], handlers: Sequence[ToolEntry]) -> None:
    """Register every entry of *handlers* on *server*, in table order.

    The ``annotations`` kwarg is passed only when the entry carries one,
    so each ``add_tool`` call matches the entry's declared contract
    exactly. No description string is passed: the SDK takes each
    handler's docstring (module convention, owned here).
    """
    for entry in handlers:
        name, handler = entry[0], entry[1]
        if len(entry) == 3:
            server.add_tool(handler, name=name, annotations=entry[2])
        else:
            server.add_tool(handler, name=name)
        logger.debug("registered tool %s", name)
