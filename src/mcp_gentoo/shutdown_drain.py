"""Shutdown drain: end idle streams, wait for active tools (ADR 0029).

``systemctl restart`` sends SIGTERM. uvicorn's graceful shutdown then waits
for every connection to close before the ASGI lifespan runs — and the MCP
SDK terminates its sessions, with the standalone GET SSE streams a connected
client holds open, only in that lifespan exit. Left alone, an idle client
session pins the shutdown until systemd's stop timeout kills the process;
that is the hang this module replaces (ADR 0029).

The drain breaks the cycle at the ASGI layer, entirely in project code:

- :class:`DrainController` holds the drain state: the flag, the open
  ``GET /mcp`` streams (anyio cancel scopes), and the in-flight POST count.
- :class:`ShutdownDrain` wraps the serving app outside the auth layer: it
  ends the tracked streams when the drain is requested, rejects new ``/mcp``
  requests — GET and POST alike — with ``503`` while draining, and lets
  in-flight POSTs (tool calls) run to completion. Uvicorn's own connection
  wait then covers exactly the active work: an idle server exits at once, a
  busy one exits when its last tool call has delivered.
- :class:`DrainServer` is the uvicorn signal hook: ``handle_exit`` defers
  the drain request onto the event loop — anyio's cancellation inspects the
  current task, which is ill-defined inside a raw signal handler — and keeps
  uvicorn's own shutdown semantics. Its ``shutdown()`` additionally runs an
  optional injected *interrupt* callback at the top of the sequence — the
  shutdown interrupt of ``interrupt-runs-on-shutdown`` (ADR 0039) — so a
  tracked run is finalized and its process group killed before the
  connection wait.

The MCP path is a constructor argument, and the interrupt is an injected
callback, so this module never imports :mod:`mcp_gentoo.server` or any run
module and the two cannot form an import cycle.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
from collections.abc import Awaitable, Callable, Iterator
from types import FrameType

import anyio
import uvicorn
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)

_SHUTTING_DOWN = "server is shutting down"
"""The bare body of the drain rejection — the health route's minimalism carries
over (design decision 4): a short text, no ``Retry-After``."""


class DrainController:
    """The drain state for one serving run (design decision 6).

    ``serve()`` creates the controller, the middleware reads it, and the
    uvicorn signal hook requests the drain through it. Every method is meant
    to run on the event loop thread — the middleware and :meth:`request`
    both do, the hook defers via ``call_soon_threadsafe`` — so no locking is
    needed and the register/check ordering in :meth:`tracked_stream` cannot
    interleave with a drain request.
    """

    def __init__(self) -> None:
        self._draining = False
        self._streams: set[anyio.CancelScope] = set()
        self._in_flight_posts = 0

    @property
    def draining(self) -> bool:
        """True once the drain was requested; new ``/mcp`` work is rejected."""
        return self._draining

    def request(self) -> None:
        """Start the drain: end every open stream. Idempotent.

        Cancelling a tracked scope delivers ``CancelledError`` to the request
        inside it at its next checkpoint; the middleware's tracking context
        absorbs it (anyio's structured cancellation), so the connection
        closes instead of hanging. In-flight POSTs are untouched — they are
        the active work uvicorn's shutdown waits for.
        """
        if self._draining:
            return
        self._draining = True
        streams = tuple(self._streams)
        for stream in streams:
            stream.cancel("shutdown drain")
        logger.info(
            "shutdown drain started: ended %d open stream(s), %d request(s) in flight",
            len(streams),
            self._in_flight_posts,
        )

    @contextlib.contextmanager
    def tracked_stream(self) -> Iterator[None]:
        """Register the entering ``GET /mcp`` stream, unregistering on the way out.

        The scope is cancelled from :meth:`request` when the drain lands while
        the stream is open. A stream that opens after the drain was already
        requested is cancelled immediately — registration and the check run
        synchronously on the loop thread, so the two cannot interleave.
        """
        with anyio.CancelScope() as stream:
            self._streams.add(stream)
            if self._draining:
                stream.cancel("shutdown drain")
            try:
                yield
            finally:
                self._streams.discard(stream)

    @contextlib.contextmanager
    def counted_post(self) -> Iterator[None]:
        """Count one in-flight non-GET ``/mcp`` request while it runs.

        The count exists for the drain's log record (an operator diagnosing a
        slow restart sees how much work was still in flight); the waiting
        itself is uvicorn's, over its connection set (design decision 2).
        """
        self._in_flight_posts += 1
        try:
            yield
        finally:
            self._in_flight_posts -= 1


class ShutdownDrain:
    """ASGI middleware that makes the shutdown drain-aware (ADR 0029).

    It wraps the serving app outside the auth layer, so a draining server
    answers new ``/mcp`` work with ``503`` without spending an auth check.
    Every other path — ``/health`` included — passes through untouched and
    untracked: the drain applies to the MCP endpoint only.
    """

    def __init__(self, app: ASGIApp, controller: DrainController, mcp_path: str) -> None:
        self._app = app
        self._controller = controller
        self._mcp_path = mcp_path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") != self._mcp_path:
            await self._app(scope, receive, send)
            return
        if self._controller.draining:
            await PlainTextResponse(_SHUTTING_DOWN, status_code=503)(scope, receive, send)
            return
        if scope.get("method") == "GET":
            # A standalone GET is the SSE stream: tracked, so the drain can end it.
            with self._controller.tracked_stream():
                await self._app(scope, receive, send)
        else:
            # A POST is a request in flight — a tool call included: it runs to
            # completion, uvicorn's connection wait covering the delivery.
            with self._controller.counted_post():
                await self._app(scope, receive, send)


class DrainServer(uvicorn.Server):
    """uvicorn's server with the drain hook on its exit signals (ADR 0029).

    ``handle_exit`` runs inside uvicorn's ``signal.signal`` handler on the
    main thread; the drain request is deferred onto the event loop with
    ``call_soon_threadsafe`` so anyio's cancellation sees a well-defined task
    context. The parent handler still sets ``should_exit`` — and ``force_exit``
    on a second SIGINT — so uvicorn's shutdown semantics are preserved, and
    :meth:`DrainController.request` is idempotent across repeated signals.

    The optional *interrupt* callback (``interrupt-runs-on-shutdown``, ADR
    0039) runs at the top of :meth:`shutdown`: the shutdown interrupt
    finalizes and kills the tracked runs before uvicorn's connection wait —
    the journal write lands ahead of any later SIGKILL, and the kill's waits
    (off the loop) do not block the wait that follows. The callback is
    injected, so this module keeps importing no run module.
    """

    def __init__(
        self,
        config: uvicorn.Config,
        *,
        drain: DrainController,
        loop: asyncio.AbstractEventLoop,
        interrupt: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__(config)
        self._drain = drain
        self._loop = loop
        self._interrupt = interrupt

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        self._loop.call_soon_threadsafe(self._drain.request)
        super().handle_exit(sig, frame)

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        """Request the drain, await the interrupt, then run uvicorn's shutdown.

        The drain request is idempotent — the signal hook may not have run
        yet when the shutdown takes another path — and the interrupt is
        awaited to completion before the delegation, so the tracked runs are
        finalized and their process groups dead before uvicorn waits for the
        connections and the process exits.
        """
        self._drain.request()
        if self._interrupt is not None:
            await self._interrupt()
        await super().shutdown(sockets)
