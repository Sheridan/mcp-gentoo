# 0018. Service logging: the level from config, five tiers, every message traced

[ADR 0002](0002-stderr-only-logging.md) routed all logging to stderr and read
the level from `MCP_GENTOO_LOG_LEVEL`. Its rationale — "journald collects
stderr, stray stdout writes are untraceable" — does not survive contact with
the target host: journald collects stdout and stderr alike
(`DefaultStandardOutput=journal`, `DefaultStandardError=inherit`), and the
server has no stdio transport, so stdout is not a protocol channel here. This
record replaces 0002 with a logging model grounded in what the service actually
is. The stream-hygiene concern 0002 was reaching for is recorded properly in
[ADR 0019](0019-subprocess-output-capture.md).

What this commits to:

- **The level comes from the configuration file.** `[logging] level`, one of
  five names, default `info`. The environment variable is gone: the config file
  is the single source, the same stance the unit already takes for the
  credential (no `EnvironmentFile=`). The loader validates the name and fails
  startup on anything outside the five, so a typo cannot silently mis-level the
  service.
- **Five tiers, each with a fixed meaning.** `fatal` — the service is dying and
  the record is written just before exit (a configuration file that cannot be
  used). `error` — a feature is broken but the service stays healthy (a catalog
  that will not download, a sync that will not start). `warning` — the service
  stumbled and worked around it (a malformed entry skipped, a best-effort
  warm-up that failed). `info` — the operational trace. `debug` — internals and
  payloads. Records are placed by what they mean, not by how they feel to write.
- **Level 50 prints `FATAL`.** Python's canonical name for the top level is
  `CRITICAL`; `logging.addLevelName(50, "FATAL")` registers the taxonomy's name
  so the journal reads in the vocabulary the configuration uses. uvicorn, which
  knows only `critical`, is mapped at the boundary.
- **Startup is two-phase.** `setup_logging` runs at the bootstrap level (`info`)
  before the configuration is read — so a configuration error is still reported
  — then again at the configured level, before anything else logs.
- **Every inbound message is traced.** A `Server.middleware` records each
  message: one INFO line naming the call (the tool name for `tools/call`, the
  method name otherwise), and at DEBUG the request and — for requests — the
  response or error as pretty JSON, each prefixed with the JSON-RPC
  `request_id` so concurrent calls stay correlatable. Notifications carry no
  `request_id` and draw the request line only. The middleware observes and
  passes through; it never alters a message. An authentication rejection never
  reaches it — bearer auth sits at the ASGI layer, above JSON-RPC dispatch — so
  `AuthRejectionLogger` remains the sole writer of those records.
- **One stderr handler, as a convention not a mandate.** The root logger keeps
  a single `StreamHandler` on stderr, and all logging configuration lives in one
  module, `src/mcp_gentoo/logging_setup.py`. This is the daemon convention, not
  a rule with teeth: journald merges both streams, severity is filterable by
  grep on the level field regardless of stream, and splitting info/debug to
  stdout was considered and rejected as machinery without benefit. The audit
  test that enforced stdout-purity is gone with the mandate; `T20` (no `print()`)
  stays, because a daemon logs through `logging`, not `print`.
- **DEBUG is unbounded and may carry secrets.** It is the operator's call; the
  configuration comment warns against production use.

Rejected alternatives:

- **Keeping `MCP_GENTOO_LOG_LEVEL` as an override** — two sources of truth for
  one setting, against the config-file-as-single-source stance.
- **Splitting logs by severity across stdout and stderr** — invisible under
  journald (both merge, no source field, no level parsing from plain text),
  redundant with the level field, and it needs two filtered handlers.
- **An SDK `Extension` for message logging** — it would advertise an extension
  identifier in `ServerCapabilities.extensions`, a wire-visible change for an
  internal concern; `Server.middleware` observes with no protocol surface.
- **Truncating or redacting DEBUG output** — debug means "see everything"; the
  config comment carries the warning instead of the code carrying a cap.