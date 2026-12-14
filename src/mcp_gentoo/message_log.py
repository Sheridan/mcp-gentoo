"""Middleware that records every inbound MCP message.

The journal carries a uniform trace of what the service was asked to do: one
INFO line per inbound message naming the call — the tool name for ``tools/call``,
the method name for anything else. At DEBUG the full request follows, and for
requests (those carrying a JSON-RPC ``request_id``) the response or error too,
each as pretty-printed JSON prefixed with the ``request_id`` so concurrent
calls stay correlatable. Notifications carry no ``request_id`` and draw no
response, so they get the request line only.

This middleware observes and passes through: it never alters a message and
re-raises any handler error. DEBUG output is unbounded and can contain file
contents and URLs the tools touch — see the ``[logging]`` warning in
``deployment/config.example.toml``.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from pydantic import BaseModel

logger = logging.getLogger(__name__)

_TOOLS_CALL = "tools/call"


def _label(method: str, params: Any) -> str:
    """The INFO message: the tool name for a tool call, the method otherwise."""
    if method == _TOOLS_CALL and isinstance(params, dict):
        name = params.get("name")
        if isinstance(name, str) and name:
            return name
    return method


def _pretty(value: Any) -> str:
    """Pretty-print *value* as JSON, rendering models and odd types tolerantly."""
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    return json.dumps(value, indent=2, default=str, ensure_ascii=False)


def _as_mapping(params: Any) -> Any:
    """Normalize inbound params to something :func:`json.dumps` accepts."""
    if params is None:
        return None
    return dict(params)


async def log_inbound_messages(
    ctx: ServerRequestContext[Any, Any],
    call_next: CallNext,
) -> HandlerResult:
    """Log one inbound message, then run the rest of the chain unchanged.

    Args:
        ctx: The request context; ``method``, ``params`` and ``request_id`` are
            all this middleware reads.
        call_next: Invokes the rest of the chain and the handler, returning the
            handler's result or raising the handler's error.

    Returns:
        Whatever ``call_next`` returned, unmodified.
    """
    method = ctx.method
    params = ctx.params
    logger.info("%s", _label(method, params))

    if not logger.isEnabledFor(logging.DEBUG):
        return await call_next(ctx)

    request_id = ctx.request_id
    is_notification = request_id is None
    rid = "[notification]" if is_notification else f"[{request_id}]"
    logger.debug("%s --> %s", rid, _pretty(_as_mapping(params)))
    try:
        result = await call_next(ctx)
    except Exception as exc:
        logger.debug("%s <-- failed: %s: %s", rid, type(exc).__name__, exc)
        raise
    if not is_notification:
        logger.debug("%s <-- %s", rid, _pretty(result))
    return result
