# 0029. Shutdown drain: end idle streams, wait for active tools, 90 s cap

`systemctl restart mcp-gentoo` used to hang until a timeout killed it:
uvicorn's graceful shutdown waits for **every** connection to close before it
runs `lifespan.shutdown()`, and the MCP SDK terminates its sessions — the
standalone GET SSE streams a connected client holds open — only in that
lifespan exit. The wait was broken solely by systemd's default
`TimeoutStopSec` (90 s, then SIGKILL) or the client's own connection timeout.
Verified on the host: the restart hung while a client session was open and
was instant once the client disconnected — the blocker was idle connections,
never tool activity. This record pins the shutdown behaviour that replaces it.

What this commits to:

- **The drain starts on the signal.** SIGTERM and SIGINT start the drain:
  every open standalone SSE stream on `/mcp` ends immediately — no waiting
  for the client to disconnect or for the session idle timeout (30 minutes by
  SDK default) — and new `/mcp` requests, GET and POST alike, are answered
  with a bare `503` until the process exits. The rejection sits above the
  auth layer, so a draining server spends no auth check on work it will not
  serve. The modern 2026-07-28 transport has no GET streams; the drain is a
  no-op there, and its long-lived POST responses are exactly the in-flight
  work worth waiting for.
- **The wait is for tools, not connections.** After the drain, uvicorn's own
  connection wait is the whole shutdown policy: idle keep-alives die when the
  listener closes, and the only connections left are in-flight POSTs — tool
  calls — whose responses are delivered before the process exits. With
  nothing in flight, the process exits immediately. No separate tool-call
  tracker is built: uvicorn's connection set already is the active-work
  registry, and `force_exit` — which would skip the wait — races handler
  completion against response delivery.
- **The mechanism lives in project code.** An ASGI middleware with cancel
  scopes (the shape `AuthRejectionLogger` already has) plus a
  `uvicorn.Server` subclass whose `handle_exit` defers the drain request onto
  the event loop via `call_soon_threadsafe` — anyio's cancellation inspects
  the current task, which is ill-defined inside a raw signal handler. No SDK
  private attributes are touched: reaching through the session manager's
  `_server_instances` to end streams via the SDK's own close path was
  considered and rejected — it breaks on any SDK refactor, and the middleware
  is needed anyway to reject new requests.
- **90 s stays the cap.** The unit sets no `TimeoutStopSec` and none is
  added. A tool call still running when the default 90 s expires is SIGKILLed
  — acceptable by design: the installation run model (ADR 0024) detects the
  orphan and the next call repairs it. uvicorn's own
  `timeout_graceful_shutdown` is deliberately left unset: an ~85 s magic
  number coupled to someone else's default would buy a clean exit code 0,
  and SIGKILL loses no state this design depends on — the session journal is
  append-per-event and stderr is flushed per record.
- **The drain is logged.** One INFO record at drain start names the counts —
  streams ended, requests being waited for — so an operator diagnosing a slow
  restart sees in the journal whether the drain fired and what was still in
  flight (level taxonomy: ADR 0018).

Rejected alternatives:

- **Ending streams through the SDK's session manager** (its per-transport
  `close_standalone_sse_stream`, reached via two private attributes) — the
  client-cleaner stream end, but private API that breaks on SDK refactors,
  and it would not remove the middleware, which is required for rejecting new
  `/mcp` work during the drain.
- **Counting `tools/call` in an SDK middleware and `force_exit` at zero** —
  `force_exit` skips the connection wait, so a finished tool's response can
  be lost in the race between handler completion and flush; the counter
  duplicates what uvicorn tracks per connection anyway.
- **Setting uvicorn's `timeout_graceful_shutdown` (~85 s)** — see the cap
  bullet: a clean exit code is not state this service needs to preserve.
- **Raising or removing `TimeoutStopSec` in the unit** — widens the window a
  hung tool can stall a restart, and the run model already makes an
  interrupted long run survivable.