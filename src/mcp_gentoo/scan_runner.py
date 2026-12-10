"""The shared scan runner for the long-running tree-scan tools.

The scanning tools (USE flags, package search) run their blocking facade
scan on a worker thread while a reporter task forwards the scan's progress
counters through the request ``Context`` — a no-op when the client requested
no progress — and a client disconnect aborts the scan cooperatively so the
Portage lock is released (design decisions 11 and 13 of the
``add-use-flags`` change, verified against SDK 2.3.0). The machinery lives
here so every scanning tool shares one implementation (``add-package-search``
task 2.1 extracted it from ``use_flags`` unchanged).

Worker threads are not cancellable: cancellation is a request the scan
honours at its next poll, not a command (design decision 13).
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import anyio

if TYPE_CHECKING:
    from mcp.server.mcpserver import Context

PROGRESS_TICK_SECONDS = 0.25
"""How often the reporter task reads the scan's progress counters."""


class ScanControls:
    """The shared state between a scan's worker thread and its reporter.

    The scan thread is the single writer of ``done``/``total`` and the
    event loop the single writer of ``aborted``; plain attribute access is
    atomic under the GIL, so no lock is needed. ``aborted`` is the
    cooperative stop the scan core polls (design decision 13): worker
    threads are not cancellable, so cancellation is a request the scan
    honours at its next poll, not a command.
    """

    def __init__(self) -> None:
        self.done = 0
        self.total = 0
        self.finished = False
        self.aborted = False

    def progress(self, done: int, total: int) -> None:
        self.done = done
        self.total = total

    def should_abort(self) -> bool:
        return self.aborted

    def request_abort(self) -> None:
        self.aborted = True


async def run_scan(
    scan: Callable[..., Any],
    controls: ScanControls,
    ctx: Context,
    *,
    message: str,
) -> Any:
    """Run a blocking facade scan on a worker thread, with progress and abort.

    The reporter task reads the scan's counters every tick and forwards
    them through ``ctx.report_progress`` — a no-op when the client
    requested no progress (SDK 2.3.0). When the call is cancelled — the
    transport cancels the request scope on client disconnect — ``aborted``
    is requested so the still-running worker thread stops at its next
    poll and releases the Portage lock (design decision 13).
    """

    async def _report() -> None:
        # Report first, sleep after: a client sees "starting" immediately
        # even for a scan that finishes inside one tick, and every tick
        # carries the freshest counters the scan thread has written.
        while not controls.finished:
            await ctx.report_progress(
                controls.done, controls.total if controls.total else None, message
            )
            await anyio.sleep(PROGRESS_TICK_SECONDS)

    try:
        async with anyio.create_task_group() as tg:
            tg.start_soon(_report)
            try:
                return await anyio.to_thread.run_sync(
                    functools.partial(
                        scan, progress=controls.progress, should_abort=controls.should_abort
                    ),
                    # abandon_on_cancel is what makes cancellation work at
                    # all: the anyio default defers the CancelledError until
                    # the thread finishes naturally (up to minutes), so the
                    # abort flag would never be set in time. Abandoning the
                    # await raises immediately; the thread then stops at its
                    # next poll and releases the Portage lock.
                    abandon_on_cancel=True,
                )
            finally:
                controls.finished = True
    except BaseException:
        controls.request_abort()
        raise
