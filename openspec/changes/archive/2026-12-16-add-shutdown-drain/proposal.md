# Proposal

## Why

`systemctl restart mcp-gentoo` does not return: uvicorn's graceful shutdown
waits for **every** connection to close, and a connected MCP client keeps a
standalone GET SSE stream open for the lifetime of its session. The SDK only
terminates sessions during lifespan shutdown — which uvicorn runs **after**
waiting for connections — so the wait is broken only by a timeout: systemd's
default `TimeoutStopSec` (90 s, then SIGKILL) or the client's own connection
timeout. Verified on the target host: a restart hangs while a client session
is open, and disconnecting the client makes the restart immediate — the
blocker is idle client connections, not tool activity.

## What Changes

This change introduces spec-level behavior (new capability `server-lifecycle`);
it is not pure tooling.

- Drain-aware shutdown in `serve()`: on SIGTERM/SIGINT the server actively
  ends open standalone GET SSE streams and rejects new `/mcp` requests (GET
  and POST) with `503` until the process exits.
- Shutdown then waits only for in-flight tool calls (POST requests already
  being served, responses included); with no active work the process exits
  immediately, without waiting for idle keep-alive connections (uvicorn
  already closes those the moment the listener shuts).
- The systemd unit is **not** changed: the default `TimeoutStopSec` (90 s)
  stays the hard cap. A tool call still running at 90 s is SIGKILLed —
  acceptable by design: the asynchronous install-run model (ADR 0024)
  survives daemon restarts and repairs the run on the next call.
- No new configuration keys, no dependency changes, no tool changes.

## Capabilities

### New Capabilities

- `server-lifecycle`: how the running service handles termination — draining
  open streams on signal, rejecting new `/mcp` work during the drain, waiting
  for active tool calls, and exiting immediately when idle.

### Modified Capabilities

None. The auth gate (`authorization`), the health route, and every tool
contract are untouched; no existing requirement changes.

## Impact

- **Code**: `src/mcp_gentoo/server.py` (drain wiring in `serve()` and
  `build_http_app()`), plus a new module for the drain controller and its
  ASGI middleware. `build_http_app`'s signature grows a drain argument (or
  the controller is module-scoped — design decision).
- **Deployment**: `deployment/gentoo/app-admin/mcp-gentoo/files/mcp-gentoo.service`
  unchanged — an explicit decision, recorded in design.md. Packaging: the
  ebuild installs through the wheel (`distutils-r1`), so a new module under
  `src/mcp_gentoo/` ships without ebuild changes.
- **Logging**: drain events go through the existing single stderr handler
  (ADR 0002, ADR 0018); no new sinks, levels, or config keys.
- **Tests**: unit tests for the drain middleware and the signal hook, driven
  over fake ASGI apps like `tests/unit/test_auth.py` does — independent of
  Gentoo and Portage. Restart-timing verification fits the existing QEMU
  harness (`tests/qemu/serve.sh` runs a live server under systemd).
- **Docs**: ADR 0029 records the uvicorn/SDK shutdown-ordering constraint —
  the trap this change walks out of.
- **Environment constraints verified during exploration** (host and code,
  not assumed): restart hangs while a client session is open, and is instant
  once the client disconnects (host); uvicorn 0.56 `Server.shutdown()` waits
  for all connections before `lifespan.shutdown()`, with
  `timeout_graceful_shutdown=None` by default (code); MCP SDK 2.3.0
  terminates sessions only in the session manager's lifespan exit
  (code); the legacy stateful transport holds standalone GET SSE streams
  until session teardown or the 30-minute idle timeout (code); the modern
  2026-07-28 transport has no GET streams — its long-lived POST responses
  are exactly the in-flight tool calls worth waiting for (code).