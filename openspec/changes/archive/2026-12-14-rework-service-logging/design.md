# Design

## Context

See proposal.md — Why. The constraints that shape the approach:

- **Server is Streamable-HTTP only.** No stdio transport exists (`grep stdio src/ tools/ deployment/` is empty), so stdout is not a protocol channel here.
- **journald collects both streams.** Verified on the target host: `DefaultStandardOutput=journal`, `DefaultStandardError=inherit`. ADR 0002's premise ("stray stdout writes are untraceable") does not hold.
- **The SDK pins the interception surface.** `MCPServer.middleware` is a live list read per-request by `ServerRunner._compose_server_middleware`; an `Extension` would advertise its identifier under `ServerCapabilities.extensions` on the wire (`_apply_extension` writes `lowlevel_server.extensions[identifier]`).
- **uvicorn accepts only** `critical/error/warning/info/debug/trace` (verified `uvicorn.config.LOG_LEVELS`); it has no `fatal`.
- **Python's canonical name for level 50 is `CRITICAL`**; `FATAL` is an alias and `getLevelName(50)` returns `CRITICAL` unless `addLevelName` overrides it (verified).
- **Config loader is strict**: unknown sections and keys are rejected at startup; the existing sections are `server`, `repositories`, `protected_paths`, `read_limits`, `fetch`, `extraction`.
- **Subprocess hygiene today**: 9 of 10 spawn sites already capture (`capture_output=True` or `stdout=PIPE`/`stderr=PIPE`); `source_extraction.py:560` (tar) inherits stdout.

## Goals / Non-Goals

**Goals:**

- A uniform trace of every inbound MCP message — tool calls and protocol messages — at INFO, with full request/response JSON at DEBUG.
- Log level driven by the config file, with a five-name taxonomy (`fatal`/`error`/`warning`/`info`/`debug`) applied consistently across existing records.
- Retire the stderr-only mandate and codify the real stream-hygiene rule (subprocess output capture).

**Non-Goals:**

- No change to any tool's arguments or response contract.
- No change to authorization behavior; `AuthRejectionLogger` and its spec requirement are untouched.
- No truncation, redaction, or rotation of DEBUG output — debug means "see everything" (operator's responsibility).
- No splitting of logs across stdout/stderr; the single stderr handler stays.
- No stdio transport, no log persistence beyond journald.

## Decisions

### 1. Intercept at `Server.middleware`, not an `Extension` or per-handler wrappers

`server.middleware.append(fn)` observes every inbound message — requests and notifications alike, because `_compose_server_middleware` is shared by `_on_request` and `_on_notify`. The handler receives `ctx.method`, raw `ctx.params` (pre-validation), the `HandlerResult` from `call_next`, and any raised `MCPError`/`ValidationError`.

*Alternatives rejected:*

- **`Extension.intercept_tool_call`** — gives typed params but advertises an extension identifier in `ServerCapabilities.extensions`, a wire-visible change for an internal concern. The SDK offers no opt-out.
- **Wrapping each handler in `register()`** — ~20 modules, ~50 handlers; invasive and easy to miss one.

The middleware API is marked provisional in the SDK, but the SDK is pinned via `uv.lock` (ADR 0005) and the middleware is isolated in one module, so a signature change is a contained fix.

*Note:* a 401 rejection never reaches the middleware — bearer auth sits at the ASGI layer, above JSON-RPC dispatch — so `AuthRejectionLogger` remains the sole writer of auth-rejection records.

### 2. Log every inbound message; INFO carries only the name

Filter is "all methods", not "tools/call only". INFO emits one line: the tool name for `tools/call`, the method name otherwise (`initialize`, `tools/list`, `notifications/cancelled`, …). This satisfies the request to see handshakes, cancellations, and progress updates. Volume is not a concern: `initialize` is once per connection, `tools/list` is rare, and notifications are sparse relative to tool calls; our tools emit no `notifications/progress`.

### 3. DEBUG carries pretty JSON with a `request_id` correlation prefix

At DEBUG, emit the request params as pretty JSON (`json.dumps(..., indent=2)`); for requests (those with a `ctx.request_id`), also emit the response or error returned by `call_next`. Each DEBUG line is prefixed with `request_id` so concurrent calls stay correlatable. Notifications have `request_id is None`, so they get a single DEBUG line (params only, no response). No size cap — `read_file` can return 8 MiB and `fetch_url` 4 MiB; that is accepted (the config comment warns DEBUG is not for production).

*Alternative rejected:* omitting `request_id` — with multiple sessions, interleaved DEBUG lines would be unpairable.

### 4. Level comes from `[logging] level`; two-phase startup

New optional config section `[logging]` with a single key `level`, one of the five names (case-insensitive), default `info`. The loader validates it like every other key: an unknown name fails startup.

Startup is two-phase because `setup_logging()` must run before `load_config()` so config errors are still reported:

1. `setup_logging(level="info")` — bootstrap; INFO shows everything from `info` up, including a `fatal` startup failure.
2. `load_config()`.
3. `setup_logging(level=config.log_level)` — reconfigure immediately after a successful load, before `path_protection.configure()` and `build_server()` so those records obey the configured level.

`MCP_GENTOO_LOG_LEVEL` is removed. `resolve_level()` is restricted to the five canonical names — `NOTSET`, `WARN`, and `CRITICAL` as spellings are no longer accepted, keeping the vocabulary exactly the five the taxonomy defines.

*Alternative rejected:* keeping the env var as an override — two sources of truth contradict the project's "config file is the single source" stance (the unit already carries no `EnvironmentFile=`).

### 5. `FATAL` is the printed name; map `fatal`→`critical` for uvicorn

`logging.addLevelName(50, "FATAL")` makes `getLevelName(50)` return `FATAL`, so level-50 records literally print `FATAL` (verified). The config keyword is `fatal`. uvicorn has no `fatal`, so `server.py` maps it: the existing `_UVICORN_LOG_LEVELS` table collapses to `{"FATAL": "CRITICAL"}` plus identity for the other four, and `_uvicorn_log_level()` reads the configured level instead of the env var.

### 6. Single stderr handler stays; the split was considered and rejected

The root logger keeps exactly one `StreamHandler(sys.stderr)`. Splitting info/debug→stdout and warning+→stderr was raised and rejected: under journald both streams merge into one journal with no source field and no level parsing from plain text, so the split is invisible in production; severity is already filterable by grep on `%(levelname)s`; and a split needs two handlers with level filters — machinery without benefit. The stderr destination is retained as a daemon convention, no longer as a mandate.

### 7. ADRs: 0018 supersedes 0002; 0019 codifies subprocess capture

- **ADR 0018 "Service logging"** supersedes 0002. It records the durable model: level from `[logging] level` (five names), single stderr handler as convention, middleware-based message/tool-call logging, `FATAL` as the level-50 name. 0002's "stderr only" mandate and its rationale are retired; the behavior continues, the mandate does not.
- **ADR 0019 "Subprocess output is explicitly captured"** is a separate ADR: every external command is spawned with stdout/stderr explicitly assigned (`capture_output=True`, `PIPE`, or `DEVNULL`) so output lands in variables and never inherits the daemon's streams. This replaces 0002's implicit stream concern with the real one.

The one violation — `source_extraction.py:560` (tar), which inherits stdout — is fixed as part of this change.

### 8. Level taxonomy and remapping

- `fatal` — the service is dying; a record is written just before exit (startup / config failure).
- `error` — a feature is broken but the service stays healthy (catalog fetch/parse failure, sync spawn failure).
- `warning` — stumbled and worked around (warm-up, malformed entries).
- `info` / `debug` — lifecycle and tool-call trace (INFO), internals and payload (DEBUG).

Remapping existing records: `__main__.py` startup failure `error`→`fatal`; `repo_catalog.py` fetch/parse `warning`→`error`; `warmup.py` `exception`→`warning` (best-effort, non-blocking — the service serves requests normally, just slower on first call). `repo_sync.py` errors stay `error`. The filesystem-mutation audit (`file_tools.py`) stays `info` — it is a security record of what changed, not a duplicate of the middleware call line.

### 9. T20 stays; the stdout audit test goes

Ruff `T20` (no `print()` in `src/`/`tests/`) is retained: `print()` in a daemon is worse than logging regardless of stream purity. The `test_logging_setup.py` assertions that existed to enforce the stderr-only *rule* (stdout-handler detection/reconfiguration) are removed; the single-handler, idempotency, and level tests are kept and extended for the config-driven level and the five names.

## Risks / Trade-offs

- **[Risk] Middleware API is provisional** (SDK 2.x minor may change the signature) → *Mitigation:* SDK pinned via `uv.lock` (ADR 0005); middleware isolated in one module, so a change is contained.
- **[Risk] DEBUG pretty JSON of large responses floods the log** (`read_file` 8 MiB, `fetch_url` 4 MiB) → *Mitigation:* accepted by decision — debug means "see everything"; the config comment warns it is not for production.
- **[Risk] DEBUG JSON may contain secrets** (tool args/results) → *Mitigation:* accepted — if an operator enables debug in production that is their call; noted in the config comment.
- **[Risk] Removing `MCP_GENTOO_LOG_LEVEL` breaks existing drop-ins** → *Mitigation:* flagged **BREAKING** in the proposal; docs and the unit comment updated to point at `[logging] level`.
- **[Trade-off] Logging all messages adds INFO volume** → *Mitigation:* notifications are rare relative to tool calls; if `notifications/progress` ever appears and floods, it can be lowered to DEBUG later.
- **[Trade-off] Restricting level names rejects `CRITICAL`/`WARN`/`NOTSET`** → *Mitigation:* deliberate, for a clean five-name vocabulary; the error message lists the accepted names.

## Migration Plan

The project ships artifacts and does not deploy. There is no runtime migration and no data change.

- Administrators who set the level via a `MCP_GENTOO_LOG_LEVEL` systemd drop-in must move it to `[logging] level` in `/etc/portage/mcp-gentoo.toml`. The config example and `docs/logging.md` state this.
- Rollback is a revert of the change; the config section is additive and optional, so an older binary ignores `[logging]` only if the loader tolerates it — but the loader rejects unknown sections, so rollback means also removing the section. This is acceptable for an undeployed project.