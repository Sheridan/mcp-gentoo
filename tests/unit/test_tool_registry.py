"""Unit tests for the shared registration helper (:mod:`mcp_gentoo.tool_registry`).

Hermetic: a recording fake server stands in for the MCP SDK, so nothing
here imports Portage or needs a Gentoo host (the unit suite's rule). The
assertions pin the contract the 22 migrated table modules depend on —
per entry, the exact ``add_tool`` call shape (the ``annotations`` kwarg
only when the entry carries one, never ``description`` or ``title``),
the table order, and the per-tool debug record.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest
from mcp_types import ToolAnnotations

from mcp_gentoo.tool_registry import register_tools

_READ_ONLY = ToolAnnotations(read_only_hint=True)
_DESTRUCTIVE = ToolAnnotations(destructive_hint=True)


def _handler() -> dict[str, Any]:
    """A stand-in tool handler — identity is what the calls record."""
    return {"status": "ok"}


class _RecordingServer:
    """A fake server recording every ``add_tool`` call as ``(name, handler, kwargs)``.

    The kwargs land in a dict rather than a fixed signature so the tests
    can prove which keyword arguments the helper does *not* pass — the
    fake servers in the per-module tests each accept a different subset.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any, dict[str, Any]]] = []

    def add_tool(self, handler: Any, name: str, **kwargs: Any) -> None:
        self.calls.append((name, handler, kwargs))


def test_two_tuple_entries_register_without_an_annotations_kwarg() -> None:
    server = _RecordingServer()
    register_tools(server, (("alpha", _handler), ("beta", _handler)))
    assert [(name, kwargs) for name, _, kwargs in server.calls] == [
        ("alpha", {}),
        ("beta", {}),
    ]


def test_three_tuple_entries_forward_their_annotation_unchanged() -> None:
    server = _RecordingServer()
    register_tools(
        server,
        (
            ("check", _handler, _READ_ONLY),
            ("mutate", _handler, _DESTRUCTIVE),
        ),
    )
    assert [(name, kwargs) for name, _, kwargs in server.calls] == [
        ("check", {"annotations": _READ_ONLY}),
        ("mutate", {"annotations": _DESTRUCTIVE}),
    ]
    # The very annotation object from the table, not a copy or a default.
    assert server.calls[0][2]["annotations"] is _READ_ONLY
    assert server.calls[1][2]["annotations"] is _DESTRUCTIVE


def test_the_handler_is_the_entry_s_handler() -> None:
    server = _RecordingServer()
    register_tools(server, (("alpha", _handler), ("beta", _handler, _READ_ONLY)))
    assert [handler for _, handler, _ in server.calls] == [_handler, _handler]


def test_registration_order_matches_the_table() -> None:
    server = _RecordingServer()
    register_tools(
        server,
        (
            ("zeta", _handler),
            ("alpha", _handler, _READ_ONLY),
            ("mid", _handler),
        ),
    )
    assert [name for name, _, _ in server.calls] == ["zeta", "alpha", "mid"]


def test_no_description_or_title_kwarg_is_passed() -> None:
    """The SDK takes each handler's docstring — the convention the helper owns."""
    server = _RecordingServer()
    register_tools(server, (("alpha", _handler), ("beta", _handler, _READ_ONLY)))
    for _, _, kwargs in server.calls:
        assert "description" not in kwargs
        assert "title" not in kwargs


def test_each_tool_logs_one_debug_record(caplog: pytest.LogCaptureFixture) -> None:
    server = _RecordingServer()
    with caplog.at_level(logging.DEBUG, logger="mcp_gentoo.tool_registry"):
        register_tools(server, (("alpha", _handler), ("beta", _handler, _READ_ONLY)))
    records = [record for record in caplog.records if record.name == "mcp_gentoo.tool_registry"]
    assert [(record.levelno, record.getMessage()) for record in records] == [
        (logging.DEBUG, "registered tool alpha"),
        (logging.DEBUG, "registered tool beta"),
    ]
