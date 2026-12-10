"""Unit tests for the Portage environment tool handlers
(:mod:`mcp_gentoo.portage_environment`).

The handler is thin: it delegates to ``portage_read.get_environment`` and
shapes the documented response. A fake adapter — a stand-in injected over
the module attribute the handler calls — pins the response shape clients
see. The real-Portage behaviour (the scope rule, the source attribution)
lives in the adapter's unit tests and in ``tests/integration``; the
boundary audit in ``test_portage_boundary.py`` keeps this module free of
``portage`` imports.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest

from mcp_gentoo import portage_environment, portage_read
from mcp_gentoo.portage_read import EnvironmentSource, EnvironmentVariable


@pytest.fixture
def fake_get(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Stands in for ``portage_read.get_environment``; records every call."""
    calls: list[int] = []

    def _get_environment() -> tuple[EnvironmentVariable, ...]:
        calls.append(1)
        return (
            EnvironmentVariable(
                name="MAKEOPTS",
                value="-j16",
                sources=(EnvironmentSource.MAKE_CONF,),
            ),
            EnvironmentVariable(
                name="EPREFIX",
                value="",
                sources=(EnvironmentSource.PORTAGE_COMPUTED,),
            ),
        )

    monkeypatch.setattr(portage_read, "get_environment", _get_environment)
    return calls


def test_the_payload_shapes_each_variable(fake_get: list[int]) -> None:
    payload = portage_environment.handle_get_portage_environment()
    assert payload == {
        "variables": [
            {"name": "MAKEOPTS", "value": "-j16", "sources": ["make.conf"]},
            {"name": "EPREFIX", "value": "", "sources": ["computed by portage"]},
        ]
    }
    assert len(fake_get) == 1


def test_empty_values_pass_through_untouched(fake_get: list[int]) -> None:
    """An empty value is a value, never an absence (spec: shown, not
    hidden) — the handler must not drop or substitute it."""
    payload = portage_environment.handle_get_portage_environment()
    eprefix = next(entry for entry in payload["variables"] if entry["name"] == "EPREFIX")
    assert eprefix["value"] == ""


def test_the_payload_preserves_the_adapter_order(fake_get: list[int]) -> None:
    """The adapter returns the entries sorted by name; the handler passes
    them through in that order — no reshuffling."""
    payload = portage_environment.handle_get_portage_environment()
    names = [entry["name"] for entry in payload["variables"]]
    assert names == ["MAKEOPTS", "EPREFIX"]


def test_the_payload_is_json_compatible(fake_get: list[int]) -> None:
    payload = portage_environment.handle_get_portage_environment()
    assert json.loads(json.dumps(payload)) == payload


def test_the_handler_logs_the_reported_count(
    caplog: pytest.LogCaptureFixture, fake_get: list[int]
) -> None:
    with caplog.at_level(logging.DEBUG, logger="mcp_gentoo.portage_environment"):
        portage_environment.handle_get_portage_environment()
    assert any(
        "reported 2 environment variables" in record.getMessage() for record in caplog.records
    )


def test_register_adds_the_tool_with_a_docstring() -> None:
    """The registration shape: the handler under the pinned name, and the
    handler's docstring — the SDK takes it as the client-facing description."""
    registered: list[tuple[Any, str]] = []

    class FakeServer:
        def add_tool(self, handler: Any, name: str) -> None:
            registered.append((handler, name))

    portage_environment.register(FakeServer())  # type: ignore[arg-type]
    assert [name for _, name in registered] == [portage_environment.TOOL_NAME]
    for handler, _ in registered:
        assert handler.__doc__, "the handler must document itself for MCP clients"
