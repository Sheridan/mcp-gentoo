"""Unit tests for the inbound-message logging middleware.

The middleware observes every message and passes it through unchanged: one INFO
line names the call, and at DEBUG the request — and, for requests, the response
or error — follow as pretty JSON prefixed with the JSON-RPC ``request_id``.
These tests drive :func:`log_inbound_messages` directly with a fake context and
a fake ``call_next``, so they need no server, no Portage, and no real session.
"""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace
from typing import Any

import pytest
from mcp.shared.exceptions import MCPError
from pydantic import BaseModel

from mcp_gentoo.message_log import log_inbound_messages

LOGGER_NAME = "mcp_gentoo.message_log"


def _ctx(method: str, params: Any, request_id: Any) -> SimpleNamespace:
    """A stand-in for ``ServerRequestContext`` exposing the three fields read."""
    return SimpleNamespace(method=method, params=params, request_id=request_id)


def _messages(caplog: pytest.LogCaptureFixture, level: str) -> list[str]:
    """The middleware's records at *level*, in emission order."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == LOGGER_NAME and record.levelname == level
    ]


async def _ok(ctx: Any) -> dict[str, Any]:
    return {"status": "ok", "value": 42}


async def _none(ctx: Any) -> Any:
    return None


def test_tool_call_logs_tool_name_and_exchange(caplog: pytest.LogCaptureFixture) -> None:
    """INFO is the bare tool name; DEBUG is the request and response, both rid-prefixed."""
    ctx = _ctx(
        "tools/call",
        {"name": "inspect_package", "arguments": {"package": "dev-libs/openssl"}},
        7,
    )
    with caplog.at_level(logging.DEBUG):
        result = asyncio.run(log_inbound_messages(ctx, _ok))

    assert result == {"status": "ok", "value": 42}
    assert _messages(caplog, "INFO") == ["inspect_package"]
    debug = _messages(caplog, "DEBUG")
    assert len(debug) == 2
    assert debug[0].startswith("[7] -->")
    assert debug[1].startswith("[7] <--")
    request_json = json.loads(debug[0].split("-->", 1)[1])
    assert request_json == {
        "name": "inspect_package",
        "arguments": {"package": "dev-libs/openssl"},
    }
    response_json = json.loads(debug[1].split("<--", 1)[1])
    assert response_json == {"status": "ok", "value": 42}


def test_non_tool_request_logs_method_name(caplog: pytest.LogCaptureFixture) -> None:
    """A request that is not a tool call is named by its method, not a tool name."""
    ctx = _ctx("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}}, 0)
    with caplog.at_level(logging.DEBUG):
        asyncio.run(log_inbound_messages(ctx, _ok))

    assert _messages(caplog, "INFO") == ["initialize"]
    debug = _messages(caplog, "DEBUG")
    assert len(debug) == 2
    # request_id 0 is a valid id, not a notification: the prefix reflects it.
    assert debug[0].startswith("[0] -->")
    assert debug[1].startswith("[0] <--")


def test_notification_logs_request_line_only(caplog: pytest.LogCaptureFixture) -> None:
    """A notification (no request_id) gets the request line and no response line."""
    ctx = _ctx("notifications/cancelled", {"requestId": 7, "reason": "user"}, None)
    with caplog.at_level(logging.DEBUG):
        result = asyncio.run(log_inbound_messages(ctx, _none))

    assert result is None
    assert _messages(caplog, "INFO") == ["notifications/cancelled"]
    debug = _messages(caplog, "DEBUG")
    assert len(debug) == 1
    assert debug[0].startswith("[notification]")


def test_handler_error_is_logged_and_reraised(caplog: pytest.LogCaptureFixture) -> None:
    """A handler error is recorded at DEBUG and propagates; the INFO line still landed."""
    ctx = _ctx("tools/call", {"name": "inspect_package"}, 9)

    async def boom(context: Any) -> Any:
        raise MCPError(code=-32602, message="invalid params")

    with caplog.at_level(logging.DEBUG), pytest.raises(MCPError):
        asyncio.run(log_inbound_messages(ctx, boom))

    assert _messages(caplog, "INFO") == ["inspect_package"]
    debug = _messages(caplog, "DEBUG")
    assert len(debug) == 2
    assert debug[0].startswith("[9] -->")
    assert debug[1].startswith("[9]")
    assert "failed" in debug[1]
    assert "MCPError" in debug[1]


def test_info_level_skips_debug_and_still_calls_next(caplog: pytest.LogCaptureFixture) -> None:
    """At INFO the JSON dump is skipped entirely, but the chain still runs."""
    called: list[bool] = []

    async def spy(ctx: Any) -> dict[str, Any]:
        called.append(True)
        return {"status": "ok"}

    ctx = _ctx("tools/call", {"name": "inspect_package"}, 1)
    with caplog.at_level(logging.INFO):
        result = asyncio.run(log_inbound_messages(ctx, spy))

    assert result == {"status": "ok"}
    assert called == [True]
    assert "DEBUG" not in [r.levelname for r in caplog.records if r.name == LOGGER_NAME]
    assert _messages(caplog, "INFO") == ["inspect_package"]


def test_model_result_is_serialized(caplog: pytest.LogCaptureFixture) -> None:
    """A pydantic-model result is dumped as JSON rather than a repr."""

    class Payload(BaseModel):
        status: str
        count: int

    async def model_next(ctx: Any) -> Any:
        return Payload(status="ok", count=3)

    ctx = _ctx("tools/call", {"name": "list_packages"}, 5)
    with caplog.at_level(logging.DEBUG):
        asyncio.run(log_inbound_messages(ctx, model_next))

    debug = _messages(caplog, "DEBUG")
    response_json = json.loads(debug[1].split("<--", 1)[1])
    assert response_json == {"status": "ok", "count": 3}
