# Logging

The service records every inbound MCP message and every notable internal event.
This page covers where the logs go, how the level is chosen, and what each tier
means. The decisions behind it are [ADR 0018](adr/0018-service-logging.md)
(service logging) and [ADR 0019](adr/0019-subprocess-output-capture.md)
(subprocess output); they supersede the original stderr-only rule in
[ADR 0002](adr/0002-stderr-only-logging.md).

## Where logs go

A single `StreamHandler` on **stderr**. The server runs as a systemd service and
journald collects its output — stdout and stderr alike — so the journal is where
every record lands. stderr is the daemon convention for logs, kept here as a
convention rather than a mandate: nothing forces stdout to stay empty, but the
daemon writes its logs to one stream, and `print()` is banned in `src/` and
`tests/` by ruff's `T20` rule (`tools/` CLI helpers are the exemption — writing
to stdout is their job). All logging configuration lives in one module,
`src/mcp_gentoo/logging_setup.py`.

## The level

The level comes from the `[logging]` section of the configuration file:

```toml
[logging]
level = "info"
```

One of five names, case-insensitive, default `info`. The loader validates it and
the service refuses to start on a name outside the five, so a typo cannot
silently mis-level the service. The former `MCP_GENTOO_LOG_LEVEL` environment
variable is removed — the configuration file is the single source, the same
stance the unit takes for the credential.

Startup is two-phase: logging is configured at the bootstrap level (`info`)
before the configuration file is read, so a configuration error is still
reported, then reconfigured at the configured level before anything else logs.

## The five levels

| Level     | Meaning                                              | Example                                              |
| --------- | ---------------------------------------------------- | ---------------------------------------------------- |
| `fatal`   | The service is dying; the record precedes exit.      | A configuration file that cannot be used.            |
| `error`   | A feature is broken, but the service stays healthy.  | The repository catalog will not download; the rest serves. |
| `warning` | The service stumbled and worked around it.           | A malformed entry skipped; a best-effort warm-up failed. |
| `info`    | The operational trace: what the service was asked.   | One line per tool call and per inbound message.      |
| `debug`   | Internals and payloads.                              | The full JSON of every call and response.            |

Level 50 prints `FATAL`: Python's canonical name for it is `CRITICAL`, and the
service registers the taxonomy's name so the journal reads in the vocabulary the
configuration uses.

## What gets logged per call

A `Server.middleware` records every inbound message:

- **INFO** — one line naming the call: the tool name for `tools/call`, the
  method name for anything else (`initialize`, `tools/list`,
  `notifications/cancelled`, …).
- **DEBUG** — the request as pretty-printed JSON and, for requests (those with
  a JSON-RPC `request_id`), the response or error too. Each DEBUG line is
  prefixed with the `request_id` so concurrent calls stay correlatable.
  Notifications draw the request line only.

An authentication rejection never reaches the middleware — bearer auth sits at
the ASGI layer, above JSON-RPC dispatch — so those records stay with
`AuthRejectionLogger`, which logs the cause without the credential.

DEBUG output is **not for production**: the volume is unbounded — a single
`read_file` can log megabytes — and the dump can contain the file contents and
URLs the tools touch, i.e. secrets. The `[logging]` configuration comment
repeats the warning. An operator who enables `debug` in production owns the
consequences.

## Subprocess output

External commands (`emerge`, `systemctl`, `tar`, the converters, the toolchain
probes) are spawned with stdout and stderr explicitly assigned — captured into a
variable when the output is read, or `DEVNULL` when it is not — so a child never
inherits the daemon's streams. See
[ADR 0019](adr/0019-subprocess-output-capture.md).