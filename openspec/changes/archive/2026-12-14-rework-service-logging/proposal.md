# Proposal

## Why

The service log records no uniform trace of tool invocations, the log level is fixed by an environment variable the config file explicitly disclaims, and existing records sit at ad hoc levels (84 debug, zero critical, a fatal startup failure logged as `error`). Meanwhile ADR 0002's "stderr only" mandate rests on a premise that does not hold on the target host — journald collects stdout and stderr alike, and the server has no stdio transport — while the genuine stream-hygiene risk (subprocess output inheriting the daemon's streams) is undocumented and violated in one spawn site.

## What Changes

- **Tool-call and message logging** via `Server.middleware`: one INFO line per inbound message (tool name for `tools/call`, method name otherwise); at DEBUG, pretty JSON of the request and — for requests — the response or error, each prefixed with `request_id` so concurrent calls stay correlatable. No size cap.
- **Log level moves to config**: new `[logging] level` key, one of `fatal` / `error` / `warning` / `info` / `debug` (default `info`). **BREAKING:** `MCP_GENTOO_LOG_LEVEL` is removed — systemd drop-ins that set it stop working. Two-phase startup: INFO until the config is read, then the configured level.
- **`FATAL` naming**: `logging.addLevelName(50, "FATAL")` so level-50 records print `FATAL`; `fatal` maps to uvicorn's `critical`.
- **Level taxonomy applied**: `fatal` = the service is dying (startup / config failure); `error` = a feature is broken while the service stays healthy (catalog fetch/parse, sync spawn); `warning` = stumbled and worked around (warm-up, malformed entries). Existing records are remapped accordingly.
- **Stream-hygiene convention replaces stderr-only**: **BREAKING:** ADR 0002's mandate and its audit test are retired; a new ADR requires subprocess stdout/stderr to be explicitly captured into variables. The one spawn that inherits stdout (`source_extraction.py`, tar) is fixed.
- **Docs and config updated**: `docs/logging.md`, `docs/deployment.md`, `deployment/config.example.toml`, the service unit comment, and the `openspec/config.yaml` context.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

None. This change touches operational logging, configuration plumbing, and documentation conventions — not any tool's arguments or response contract, and not the authorization behavior (the `authorization` spec's "failures are logged without the credential" requirement is untouched). Per `openspec/config.yaml` (`rules.specs`: "Do not restate toolchain conventions in specs"), logging conventions live in `docs/` and ADRs. The change therefore sets `skip_specs: true`.

## Impact

- **Code**: `logging_setup.py` (config-driven level, two-phase setup, `addLevelName`), `config.py` (`[logging]` section and validation), `server.py` (message-logging middleware, uvicorn level mapping), `__main__.py` (init order, `fatal` on startup failure), level remapping in `repo_catalog.py` and `warmup.py`; subprocess-capture fix in `source_extraction.py`.
- **Tests**: `tests/unit/test_logging_setup.py` (drop the stdout-handler audit, cover the config-driven level and the five names); new tests for the middleware logging.
- **Deployment and docs**: `deployment/config.example.toml`, `deployment/gentoo/files/mcp-gentoo.service`, `docs/logging.md`, `docs/deployment.md`, ADR 0002 superseded, one new ADR.
- No Portage-access, packaging, or secrets changes.