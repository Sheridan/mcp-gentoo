# Design

## Context

See proposal.md — Why: `systemctl restart` hangs on idle client connections.
The mechanism, verified in code (uvicorn 0.56.0, mcp 2.3.0 — both pinned by
the ebuilds) and on the host:

- uvicorn's `Server.shutdown()` runs in this order: close the listener →
  `connection.shutdown()` on every connection → `_wait_tasks_to_complete()`
  (wait for **all** connections and tasks; `timeout_graceful_shutdown` defaults
  to `None`, i.e. forever) → **then** `lifespan.shutdown()`.
- The MCP SDK's `StreamableHTTPSessionManager.run()` terminates sessions —
  cancelling its task group and clearing `_server_instances` — only in the
  lifespan's `finally`, i.e. during `lifespan.shutdown()`.
- The legacy stateful transport holds a standalone GET SSE stream per session
  (`GET /mcp`) open until session teardown or the session idle timeout
  (default 30 minutes).
- `connection.shutdown()` (h11) closes an idle connection immediately
  (`response_complete` → `ConnectionClosed`) and only defers an in-progress
  one (`keep_alive = False`, wait for the response).

So: uvicorn waits for streams that only the SDK can end, and the SDK cleans up
only after uvicorn stops waiting. The deadlock breaks solely via a timeout —
systemd's default `TimeoutStopSec` (90 s, unit sets none) or the client's own.
Host-verified: restart hangs while a client session is open; disconnecting the
client makes the restart immediate.

The modern 2026-07-28 transport has no GET streams (self-contained POSTs);
its long-lived connections are in-flight tool responses — exactly the work
worth waiting for.

## Goals / Non-Goals

**Goals:**

- Restart exits promptly when idle; waits only for in-flight tool calls when
  active (user-confirmed semantics).
- The mechanism lives entirely in project code: no SDK private attributes, no
  monkey-patching, no new dependencies.
- New `/mcp` work during the drain is rejected, not queued (user decision).

**Non-Goals:**

- No change to `deployment/gentoo/.../mcp-gentoo.service`: the default
  90 s `TimeoutStopSec` stays the hard cap (user decision: «90с — мне
  нравится»). A tool call outliving it is SIGKILLed; the install-run model
  (ADR 0024) already treats that as a repairable restart.
- No `/health` changes — design decision 8 keeps the route dumb; the drain
  applies to `/mcp` only.
- No uvicorn `timeout_graceful_shutdown` — see decision 5.
- No delivery guarantee for clients that reconnect mid-restart: the listener
  is closed, so they fail fast until the new instance is up. Inherent to any
  restart.

## Decisions

### 1. Drain at the ASGI layer, not in SDK internals

A drain middleware wraps the streamable app in `build_http_app` (the same
shape as `AuthRejectionLogger`, which it joins): it tracks open `GET /mcp`
requests in anyio cancel scopes, cancels them when the drain starts, and
rejects new `/mcp` GET/POST with `503` while draining. POSTs already in
flight pass through untouched.

- **Why:** transport-agnostic — it covers the legacy GET streams, is a no-op
  for the modern transport (which has none), and touches no private API.
- **Alternative considered:** reach `server._lowlevel_server._session_manager.
  _server_instances` and call each transport's public
  `close_standalone_sse_stream()` — the SDK-blessed, client-cleaner stream end
  ("triggering client reconnection", per its docstring). Rejected: two private
  hops that break on any SDK refactor, and the middleware is needed anyway for
  rejecting new requests, so the private path would not remove a component.
- **Consequence accepted:** a cancelled stream surfaces to the client as a
  disconnected stream (truncated response), not a clean SSE close event.
  MCP clients treat a dropped stream as a disconnect and reconnect — the same
  recovery the SDK's own close path drives.

### 2. Uvicorn's connection set is the active-work registry

No separate tool-call tracker. Once the drain cancels GET streams and uvicorn
closes idle keep-alives, the only connections left in `server_state` are the
in-flight POSTs — tool calls included — and `_wait_tasks_to_complete` waits
for exactly those, exiting the moment the set empties. "Wait for the active
tool, exit immediately when idle" falls out of uvicorn's existing semantics.

- **Alternative considered:** an SDK-level middleware counting `tools/call`
  (like `message_log`) plus `force_exit` on zero. Rejected: `force_exit`
  skips the connection wait, racing handler completion against response
  delivery — a finished tool's answer could be lost; and the counter would
  duplicate what uvicorn already tracks per connection.

### 3. Signal hook: uvicorn.Server subclass, deferred drain request

`serve()` runs a small `uvicorn.Server` subclass whose `handle_exit` schedules
`drain.request()` via `loop.call_soon_threadsafe` (loop captured at startup)
and then delegates to the parent (which sets `should_exit`).

- **Why deferred:** anyio's `CancelScope.cancel()` inspects `current_task()`
  and schedules `task.cancel()` through the running loop
  (`_deliver_cancellation`, with retry via `call_soon`); from a raw
  `signal.signal` handler context those are ill-defined. One loop tick of
  deferral makes them well-defined and costs nothing next to uvicorn's own
  0.1 s shutdown tick. Ordering is safe either way: the drain lands before or
  early in uvicorn's 0.1 s-polling wait loop, and the wait loop re-polls, so
  no interleaving deadlocks.
- **Alternative considered:** installing a project signal handler before
  `serve()` — uvicorn's `capture_signals` overwrites handlers for SIGTERM and
  SIGINT, so it would not survive. Rejected.
- A second signal keeps uvicorn's semantics (double SIGINT → `force_exit`);
  `drain.request()` is idempotent.

### 4. `503`, bare, for new `/mcp` during the drain

Plain `503 Service Unavailable` with a short text body; no `Retry-After`
(the health-route minimalism carries over; MCP clients retry on connection
failure regardless). The rejection sits above auth, so a draining server
answers `503` without spending an auth check. In practice the listener is
already closed when SIGTERM lands, so `503` is observable mainly on
keep-alive reuse — precisely the case where a client on a live TCP connection
tries to open a new stream.

### 5. No uvicorn `timeout_graceful_shutdown`; systemd's 90 s stays the cap

User decision: wait for the active tool, but 90 s is an acceptable hard cap.
The unit is unchanged; a tool call still running at the cap is SIGKILLed.

- **Alternative considered:** set uvicorn's timeout ~85 s so the process exits
  cleanly (code 0, lifespan runs, "Cancel N running task(s)" in the journal)
  just before SIGKILL. Rejected: a magic number coupled to someone else's
  default, and nothing needs the clean path — the journal is append-per-event
  and stderr is flushed per record, so SIGKILL loses no state the design
  depends on.

### 6. Explicit `DrainController` wiring, new module

A new module (`src/mcp_gentoo/shutdown_drain.py`) holds the controller class
and the middleware. `serve()` instantiates one controller and passes it
explicitly to `build_http_app` (new parameter; `serve()` is its only caller)
and to the uvicorn subclass.

- **Why explicit:** two wiring points, one owner; tests instantiate their own
  controller with no global reset. The codebase does use module-level
  `configure()` globals elsewhere (session journal, path protection), but
  those are process-wide singletons by nature; drain state is per-run and
  per-test-instance, so the global pattern would only add cross-test leakage.

### 7. One INFO line at drain start

`drain.request()` logs one INFO record naming the counts (streams ended,
requests being waited for) through the existing stderr handler — the operator
diagnosing a slow restart sees in the journal whether the drain fired and what
was still in flight. Level taxonomy per ADR 0018: this is the operational
trace, not a stumble.

## Risks / Trade-offs

- [Cancelled stream looks like an error to the client] → MCP clients already
  handle stream drops by reconnecting; the listener is closed, so reconnects
  fail fast until the new instance serves. Documented consequence of decision
  1.
- [Double SIGINT (`force_exit`) abandons in-flight tool responses] → that is
  uvicorn's documented "force quit" semantics and an explicit operator act;
  preserved, not extended.
- [Tool call outlives 90 s → SIGKILL mid-response] → accepted cap (decision
  5); the run model detects the orphan and the next call repairs it (ADR
  0024).
- [anyio cancel-scope delivery from signal-adjacent context] → deferred via
  `call_soon_threadsafe` into loop context (decision 3); anyio retries
  delivery until tasks settle (`_deliver_cancellation` retry loop).
- [Middleware cost on every `/mcp` request] → one flag check plus a set
  add/discard per GET; negligible against SDK dispatch and tool work.

## Migration Plan

No data or configuration migration; the unit and packaging are unchanged (the
ebuild installs through the wheel, so the new module ships with the package).
Deploy is a normal emerge of the new version; rollback is the previous package
version. Verification: unit tests over fake ASGI apps (the
`tests/unit/test_auth.py` pattern — no Gentoo or Portage needed), plus a
restart-timing check in the QEMU harness against a live client session.

## Open Questions

None — the three decisions that were open with the user (90 s cap, rejecting
new POSTs during drain, diagnosis confirmation) are settled above.