# Tasks

## 1. Drain module

- [x] 1.1 Create `src/mcp_gentoo/shutdown_drain.py` with the `DrainController`
  and its ASGI middleware: track in-flight `GET /mcp` streams in cancel scopes
  and cancel them when the drain is requested; while draining, reject new
  `/mcp` GET and POST with `503` (rejection sits above auth, no downstream
  call); let in-flight POSTs run to completion untouched; pass every non-`/mcp`
  path through. The MCP path is a constructor argument, so the module never
  imports `server.py` (no cycle). Add `tests/unit/test_shutdown_drain.py`
  following the fake-ASGI-app pattern of `tests/unit/test_auth.py`, covering:
  an open GET stream ends when the drain is requested; a new GET and a new
  POST during the drain both receive `503` without reaching the downstream
  app; a slow in-flight POST survives the drain and its response completes;
  `/health` is never rejected or cancelled. Verification:
  `.venv/bin/pytest tests/unit/test_shutdown_drain.py` passes on a host
  without Gentoo or Portage.
- [x] 1.2 Log the drain start through the existing stderr logging: one INFO
  record naming what the drain ended and what is being waited for (counts),
  per the level taxonomy of ADR 0018. Verification: a caplog-based unit test
  in `tests/unit/test_shutdown_drain.py` asserts the INFO record and its
  counts; the file's tests still pass.

## 2. Server wiring

- [x] 2.1 Wire the drain into serving: `build_http_app` takes the drain
  controller as a parameter and wraps the streamable app with the middleware
  (outside `AuthRejectionLogger`); `serve()` creates one controller, captures
  the running loop, and runs a `uvicorn.Server` subclass (in
  `shutdown_drain.py`) whose `handle_exit` schedules `drain.request()` via
  `loop.call_soon_threadsafe` and then delegates to the parent. Unit tests:
  `handle_exit(SIGTERM)` on a running loop invokes `request()` exactly once
  and a second signal stays idempotent; `build_http_app` over a minimal
  `MCPServer` (no tool registration) answers `503` for `GET /mcp` while
  draining and serves `/health` normally otherwise. Verification:
  `.venv/bin/pytest tests/unit/test_shutdown_drain.py` passes and
  `.venv/bin/mypy src/mcp_gentoo/shutdown_drain.py src/mcp_gentoo/server.py`
  reports no issues.

## 3. Docs

- [x] 3.1 Finalize ADR 0029 — `docs/adr/0029-shutdown-drain.md` was drafted
  with the change artifacts (ordering constraint, drain decision, 90 s cap);
  reconcile it with the implementation if any decision shifted during build —
  and add the matching `mkdocs.yml` nav entry
  (`"0029 — shutdown drain: end idle streams, wait for active tools":
  adr/0029-shutdown-drain.md`). Verification: `make doc` builds without
  errors and the nav lists 0029.

## 4. Integration verification

- [x] 4.1 Add a restart-drain check to the QEMU harness
  (`tests/qemu/restart-drain.sh`): against a VM served by `serve.sh`, open a
  legacy session with curl inside the guest (`initialize` → read
  `Mcp-Session-Id` → background `GET /mcp` SSE stream holding the connection
  open), then time `systemctl restart mcp-gentoo` over ssh. Assert: the
  restart command returns in under 10 s (the bug made it hang to the 90 s
  cap), the background stream has ended, and `/health` answers `ok` after the
  restart. Verification: `bash -n tests/qemu/restart-drain.sh` is clean and a
  full run against a served VM passes every assertion.
- [x] 4.2 Final gate: `make check` passes end to end (install, lint,
  typecheck, unit tests, doctor). Verification: exit code 0.

## Workflow follow-up

- Run `openspec validate add-shutdown-drain --strict` — expect no errors.
- Archive the change after review; the `commit-and-push` lifecycle action runs
  automatically on archive completion.