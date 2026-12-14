# Tasks

## 1. Logging level: config and setup

- [x] 1.1 Add the optional `[logging]` section to `src/mcp_gentoo/config.py`: a single `level` key validated against the five names `fatal`/`error`/`warning`/`info`/`debug` (case-insensitive), defaulting to `info`; unknown keys still fail startup. Expose it as `ServerConfig.log_level`. Verify: `tests/unit/test_config.py` gains cases for a valid level, a missing section (defaults to `info`), and an invalid level failing with a `ConfigError` naming the key.
- [x] 1.2 Rewrite `src/mcp_gentoo/logging_setup.py`: `setup_logging(level)` takes an explicit level; `resolve_level` accepts only the five canonical names (reject `NOTSET`/`WARN`/`CRITICAL` spellings); call `logging.addLevelName(50, "FATAL")`; remove every `MCP_GENTOO_LOG_LEVEL` reference. Verify: rework `tests/unit/test_logging_setup.py` — drop the stdout-handler audit assertions and the env-var tests, keep the single-handler/idempotency tests, and add coverage for the explicit level argument, rejection of a non-canonical name, and a level-50 record formatting as `FATAL`. `make test-unit` passes.
- [x] 1.3 Document `[logging]` in `deployment/config.example.toml`: the five level names, the default, and the required warning that `debug`/`fatal`-era output is unbounded and may contain secrets — "не для прода, огромные объёмы лога". Verify: the section parses (the server starts with `make run`) and the warning text is present.

## 2. Message-logging middleware and server wiring

- [x] 2.1 Add a message-logging middleware module (e.g. `src/mcp_gentoo/message_log.py`) and append it to `server.middleware` in `build_server`. It logs every inbound message: one INFO line carrying the tool name for `tools/call` or the method name otherwise; at DEBUG, pretty JSON (`indent=2`) of `ctx.params`, plus — for requests only — the `call_next` result or raised error, each DEBUG line prefixed with `ctx.request_id`. Notifications (`request_id is None`) get the params line only. Use a serialization fallback for non-JSON-serializable results. Verify: unit tests with a fake `ServerRequestContext` and `call_next` cover a tool call, a non-tool request (`initialize`), a notification, and a raised `MCPError`, asserting the INFO name, the `request_id` prefix, and that a notification produces no response line.
- [x] 2.2 Update `src/mcp_gentoo/server.py`: `_uvicorn_log_level()` reads the configured level instead of the env var, mapping `fatal`→`critical` (the other four names pass through to uvicorn unchanged). Verify: a unit test asserting each of the five configured names maps to the expected uvicorn level, with `fatal`→`critical`.
- [x] 2.3 Update `src/mcp_gentoo/__main__.py` for two-phase startup: `setup_logging("info")` before `load_config()`, then `setup_logging(config.log_level)` immediately after a successful load and before the remaining `configure`/`build_server` steps; log a startup failure at `fatal` (not `error`). Verify: running the entry point with a config whose `level` is invalid exits non-zero and prints a `FATAL` record; with a valid config it starts and logs at the configured level.

## 3. Level remapping and subprocess capture

- [x] 3.1 Remap existing records to the taxonomy: `repo_catalog.py` fetch/parse failures `warning`→`error`; `warmup.py` `logger.exception`→`warning` (best-effort, non-blocking). Leave `repo_sync.py` at `error` and the `file_tools.py` mutation audit at `info`. Verify: `grep` confirms the changed levels and `make check` passes.
- [x] 3.2 Fix the one inheriting spawn: `source_extraction.py` (tar, ~line 560) must explicitly assign stdout (`PIPE` or `DEVNULL`) so no subprocess stream inherits the daemon's. Verify: `make check` passes and a review of every `subprocess.Popen`/`run` call in `src/` confirms each assigns stdout/stderr explicitly.

## 4. ADRs and documentation

- [x] 4.1 Author `docs/adr/0018-service-logging.md` (level from `[logging] level`, five-name taxonomy, single stderr handler as convention, middleware message/tool-call logging, `FATAL` as the level-50 name) superseding ADR 0002, and `docs/adr/0019-subprocess-output-capture.md` (every external command captures stdout/stderr explicitly). Mark 0002 superseded with a banner pointing at 0018, and add both to the `mkdocs.yml` nav. Verify: `make doc` builds strict and both ADR pages render.
- [x] 4.2 Rewrite `docs/logging.md`: level from `[logging] level` (five names, default `info`), the level taxonomy, middleware logging of every inbound message (INFO name, DEBUG pretty JSON with `request_id`), and the single stderr handler retained as a daemon convention rather than a mandate. Verify: `make doc` builds and the page matches design.md.
- [x] 4.3 Drop `MCP_GENTOO_LOG_LEVEL` from `docs/deployment.md`, the comment in `deployment/gentoo/files/mcp-gentoo.service`, and the `openspec/config.yaml` context block, pointing each at `[logging] level` instead. Verify: `grep -rn MCP_GENTOO_LOG_LEVEL` returns no stale references (except an intentional note that it was removed) and `make doc` builds.

## 5. Integration

- [x] 5.1 Run the full gate. Verify: `make check` (install, lint, typecheck, test-unit, doctor) passes end to end.

## Workflow follow-up

- Archive the change after the project's review requirements are satisfied.
- Verify the archived result.