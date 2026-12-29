"""Unit tests for ``mcp_gentoo.shutdown_drain`` (add-shutdown-drain tasks 1.1, 1.2, 2.1).

The contracts pinned here, per the ``server-lifecycle`` spec and ADR 0029:

1. An open ``GET /mcp`` stream ends when the drain is requested — the
   regression that made ``systemctl restart`` hang until a timeout.
2. New ``/mcp`` requests during the drain — GET and POST alike — are answered
   ``503`` without reaching the downstream app.
3. An in-flight POST (a tool call) survives the drain and its response
   completes; ``/health`` is never rejected or cancelled.
4. The uvicorn signal hook requests the drain on the event loop, once per
   signal, idempotently across repeated signals.

The tests drive the middleware over fake ASGI apps — the pattern
``test_auth.py`` uses — so they need no Gentoo, no Portage, and no socket.
"""

from __future__ import annotations

import asyncio
import logging
import signal
from typing import Any

import pytest
import uvicorn
from conftest import unit_server_config
from mcp.server import MCPServer

from mcp_gentoo.auth import StaticTokenVerifier, build_auth_settings

# The health route must exist on the server before ``build_http_app``
# assembles the app — the same call ``build_server`` makes — so the test
# registers it through the server module's own helper.
from mcp_gentoo.server import _register_health_route, build_http_app
from mcp_gentoo.shutdown_drain import DrainController, DrainServer, ShutdownDrain

MCP_PATH = "/mcp"


def make_scope(method: str = "GET", path: str = MCP_PATH) -> dict[str, Any]:
    """A minimal HTTP scope, the same shape ``test_auth.py`` drives."""
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "scheme": "http",
        "query_string": b"",
        "headers": [(b"host", b"127.0.0.1:1337")],
        "client": ("10.0.0.1", 54321),
        "server": ("127.0.0.1", 1337),
    }


async def empty_receive() -> dict[str, Any]:
    return {"type": "http.request", "body": b"", "more_body": False}


def message_collector() -> tuple[Any, list[dict[str, Any]]]:
    """A ``send`` that collects the response messages, plus the list."""
    messages: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        messages.append(message)

    return send, messages


def statuses(messages: list[dict[str, Any]]) -> list[int]:
    return [m["status"] for m in messages if m["type"] == "http.response.start"]


def body(messages: list[dict[str, Any]]) -> bytes:
    return b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")


# --- task 1.1: the drain ends open streams, rejects new work ----------------


def test_open_get_stream_ends_when_drain_is_requested() -> None:
    """The regression: a held GET SSE stream must not pin the shutdown."""
    controller = DrainController()
    started = asyncio.Event()
    completed = False

    async def held_app(_scope: Any, _receive: Any, _send: Any) -> None:
        nonlocal completed
        started.set()
        await asyncio.Event().wait()  # held forever; only cancellation ends it
        completed = True

    middleware = ShutdownDrain(held_app, controller, MCP_PATH)

    async def noop_send(_message: dict[str, Any]) -> None:
        pass

    async def main() -> None:
        task = asyncio.create_task(middleware(make_scope(), empty_receive, noop_send))
        await started.wait()
        controller.request()
        # The drain cancels the stream: the middleware call must finish.
        await asyncio.wait_for(task, timeout=5)
        assert not completed

    asyncio.run(main())


def test_new_mcp_requests_are_rejected_with_503_while_draining() -> None:
    """GET and POST alike: 503, and the downstream app is never reached."""
    controller = DrainController()
    controller.request()
    reached = False

    async def fake_app(_scope: Any, _receive: Any, _send: Any) -> None:
        nonlocal reached
        reached = True

    middleware = ShutdownDrain(fake_app, controller, MCP_PATH)
    send, messages = message_collector()

    async def main() -> None:
        for method in ("GET", "POST"):
            await middleware(make_scope(method=method), empty_receive, send)
        assert statuses(messages) == [503, 503]
        assert b"shutting down" in body(messages)
        assert not reached

    asyncio.run(main())


def test_in_flight_post_completes_after_drain() -> None:
    """A tool call in flight when the drain lands runs to completion."""
    controller = DrainController()
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_app(_scope: Any, _receive: Any, send: Any) -> None:
        started.set()
        await release.wait()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"done", "more_body": False})

    middleware = ShutdownDrain(slow_app, controller, MCP_PATH)
    send, messages = message_collector()

    async def main() -> None:
        task = asyncio.create_task(middleware(make_scope(method="POST"), empty_receive, send))
        await started.wait()
        controller.request()  # drain while the POST is in flight
        release.set()
        await asyncio.wait_for(task, timeout=5)
        assert statuses(messages) == [200]
        assert body(messages) == b"done"

    asyncio.run(main())


def test_health_is_neither_rejected_nor_cancelled() -> None:
    """The drain applies to the MCP endpoint only; /health passes through."""
    controller = DrainController()
    started = asyncio.Event()
    release = asyncio.Event()

    async def health_app(_scope: Any, _receive: Any, send: Any) -> None:
        started.set()
        await release.wait()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok", "more_body": False})

    middleware = ShutdownDrain(health_app, controller, MCP_PATH)

    async def main() -> None:
        # A held /health stream survives a drain requested mid-stream…
        send, messages = message_collector()
        task = asyncio.create_task(middleware(make_scope(path="/health"), empty_receive, send))
        await started.wait()
        controller.request()
        release.set()
        await asyncio.wait_for(task, timeout=5)
        assert statuses(messages) == [200]
        assert body(messages) == b"ok"
        # …and a /health request arriving during the drain still reaches the app.
        send2, messages2 = message_collector()
        await middleware(make_scope(path="/health"), empty_receive, send2)
        assert statuses(messages2) == [200]

    asyncio.run(main())


# --- task 1.2: the drain is logged with its counts --------------------------


def test_drain_request_logs_one_info_record_with_counts(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One INFO record names what the drain ended and what it waits for
    (ADR 0018 taxonomy: the operational trace), and repeats never."""
    controller = DrainController()
    stream_started = asyncio.Event()
    post_started = asyncio.Event()
    release = asyncio.Event()

    async def held_app(_scope: Any, _receive: Any, _send: Any) -> None:
        stream_started.set()
        await asyncio.Event().wait()  # held until the drain cancels it

    async def slow_app(_scope: Any, _receive: Any, send: Any) -> None:
        post_started.set()
        await release.wait()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"done", "more_body": False})

    async def noop_send(_message: dict[str, Any]) -> None:
        pass

    async def dispatch(scope: Any, receive: Any, send: Any) -> None:
        if scope.get("method") == "GET":
            await held_app(scope, receive, send)
        else:
            await slow_app(scope, receive, send)

    middleware = ShutdownDrain(dispatch, controller, MCP_PATH)

    async def main() -> None:
        stream_task = asyncio.create_task(middleware(make_scope(), empty_receive, noop_send))
        await stream_started.wait()
        post_task = asyncio.create_task(
            middleware(make_scope(method="POST"), empty_receive, noop_send)
        )
        await post_started.wait()
        with caplog.at_level(logging.INFO, logger="mcp_gentoo.shutdown_drain"):
            controller.request()
            controller.request()  # idempotent: no second record
        records = [r for r in caplog.records if r.name == "mcp_gentoo.shutdown_drain"]
        assert len(records) == 1
        assert records[0].levelno == logging.INFO
        assert "ended 1 open stream(s), 1 request(s) in flight" in records[0].getMessage()
        release.set()
        await asyncio.wait_for(stream_task, timeout=5)
        await asyncio.wait_for(post_task, timeout=5)

    asyncio.run(main())


# --- task 2.1: the signal hook and the serving wiring -----------------------


def test_handle_exit_requests_drain_on_the_loop() -> None:
    """The uvicorn hook defers the drain onto the loop; repeats stay idempotent."""
    calls: list[int] = []

    class SpyingController(DrainController):
        def request(self) -> None:
            calls.append(1)
            super().request()

    async def dummy_app(_scope: Any, _receive: Any, _send: Any) -> None:
        pass

    async def main() -> None:
        controller = SpyingController()
        server = DrainServer(
            uvicorn.Config(dummy_app), drain=controller, loop=asyncio.get_running_loop()
        )
        server.handle_exit(signal.SIGTERM, None)
        await asyncio.sleep(0)  # let the scheduled callback run
        assert calls == [1]
        assert controller.draining
        # A second signal schedules another request(), but the controller's
        # idempotence guard makes it a no-op (the 1.2 test pins that).
        server.handle_exit(signal.SIGTERM, None)
        await asyncio.sleep(0)
        assert len(calls) == 2
        assert controller.draining

    asyncio.run(main())


# --- the shutdown interrupt wiring (interrupt-runs-on-shutdown, task 1.5) ---------------


def test_shutdown_awaits_the_interrupt_before_delegating(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The interrupt completes before uvicorn's shutdown — the ordering the
    journal-finalization-lands-early guarantee rests on."""
    order: list[str] = []

    async def fake_interrupt() -> None:
        order.append("interrupt")
        await asyncio.sleep(0)  # a real await, not a bare call

    async def fake_uvicorn_shutdown(self: Any, sockets: Any = None) -> None:
        order.append("uvicorn-shutdown")

    monkeypatch.setattr(uvicorn.Server, "shutdown", fake_uvicorn_shutdown)

    async def dummy_app(_scope: Any, _receive: Any, _send: Any) -> None:
        pass

    async def main() -> None:
        controller = DrainController()
        server = DrainServer(
            uvicorn.Config(dummy_app),
            drain=controller,
            loop=asyncio.get_running_loop(),
            interrupt=fake_interrupt,
        )
        await server.shutdown()
        assert order == ["interrupt", "uvicorn-shutdown"]
        assert controller.draining  # the drain was requested, idempotently

    asyncio.run(main())


def test_shutdown_without_an_interrupt_still_requests_the_drain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No callback wired: the override is the drain request plus the delegation."""
    order: list[str] = []

    async def fake_uvicorn_shutdown(self: Any, sockets: Any = None) -> None:
        order.append("uvicorn-shutdown")

    monkeypatch.setattr(uvicorn.Server, "shutdown", fake_uvicorn_shutdown)

    async def dummy_app(_scope: Any, _receive: Any, _send: Any) -> None:
        pass

    async def main() -> None:
        controller = DrainController()
        server = DrainServer(
            uvicorn.Config(dummy_app), drain=controller, loop=asyncio.get_running_loop()
        )
        await server.shutdown()
        assert order == ["uvicorn-shutdown"]
        assert controller.draining

    asyncio.run(main())


def test_the_drain_module_imports_no_run_module() -> None:
    """The import rule holds: the interrupt arrives as an injected callback."""
    from pathlib import Path

    import mcp_gentoo.shutdown_drain as drain_module

    source = (
        Path(drain_module.__file__).read_text(encoding="utf-8") if drain_module.__file__ else ""
    )
    for run_module in (
        "install_state",
        "install_runner",
        "sync_state",
        "repo_sync",
        "shutdown_interrupt",
        "interrupted_runs",
        "mcp_gentoo.server",
    ):
        assert f"mcp_gentoo.{run_module}" not in source, f"drain imports {run_module}"


def test_build_http_app_wires_drain_and_health() -> None:
    """/health answers while not draining; GET /mcp is 503 once draining —
    above auth, so no credential and no session are needed for the rejection."""
    auth = build_auth_settings(
        issuer_url="http://127.0.0.1:1337",
        resource_server_url="http://127.0.0.1:1337/mcp",
    )
    verifier = StaticTokenVerifier(
        expected_token="unit-test-credential",
        resource="http://127.0.0.1:1337/mcp",
    )
    server: MCPServer[None] = MCPServer(
        name="drain-test", version="0.0.0", token_verifier=verifier, auth=auth
    )
    _register_health_route(server)
    controller = DrainController()
    app = build_http_app(server, unit_server_config(), controller)

    async def main() -> None:
        send, messages = message_collector()
        await app(make_scope(path="/health"), empty_receive, send)
        assert statuses(messages) == [200]
        assert body(messages) == b"ok"

        controller.request()
        send2, messages2 = message_collector()
        await app(make_scope(), empty_receive, send2)
        assert statuses(messages2) == [503]
        assert b"shutting down" in body(messages2)

    asyncio.run(main())
