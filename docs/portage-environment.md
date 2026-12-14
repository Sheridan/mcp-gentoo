# Portage environment

The `get_portage_environment` tool answers the question every configuration
surprise eventually raises: **what does Portage actually think this host's
settings are?** It reports the host's effective Portage configuration —
`MAKEOPTS`, `FEATURES`, `PORTAGE_CONFIGROOT` and the rest — as one structured
listing with every source attributed, so clients can answer configuration
questions and debug surprises without shell access. It is **read only by
construction**: no configuration file and no Portage database is modified,
and every call rebuilds the settings snapshot. The formal requirements live
in the `portage-environment` capability spec; all Portage access goes
through the typed facade ([ADR 0003](adr/0003-typed-portage-facade.md));
the shared response conventions live in
[Query conventions](query-conventions.md).

## Calling it

The tool takes no arguments and no filtering parameters — a call returns the
complete report.

## Response shape

The tool answers with a JSON object carrying `variables` — every reported
variable sorted by name:

```json
{
  "variables": [
    {
      "name": "FEATURES",
      "value": "cgroup pid-sandbox usersandbox ...",
      "sources": ["make.conf", "make.globals", "computed by portage"]
    },
    {
      "name": "PORTAGE_CONFIGROOT",
      "value": "/etc/portage",
      "sources": ["computed by portage"]
    }
  ]
}
```

Each entry carries three fields:

| Field | Meaning |
|---|---|
| `name` | The variable's name. |
| `value` | The effective value **exactly as Portage computes it** — raw, never interpreted, split, or truncated. A long or multi-line value (`USE`) arrives whole; a variable whose effective value is the empty string (`EPREFIX` on a non-prefix host) is reported with an empty value, never omitted. |
| `sources` | **Every** configuration origin that mentions the variable — `make.conf`, `make.globals`, `profile`, `/etc/env.d`, or `computed by portage` for the variables Portage injects without a file. Several sources are never reduced to a single winner: `FEATURES` defined in make.conf and make.globals and injected by Portage lists all three. |

## What is in scope

The reported set is everything that appears in a file-based configuration
layer — make.conf, make.globals, the profile defaults, the profile USE
settings, `/etc/env.d` — plus everything Portage injects into its own
settings without a file source (`PORTAGE_CONFIGROOT`, `ROOT`, `EPREFIX`,
and the rest of the computed family).

Two exclusions keep the report about configuration, not about the process
or another tool's territory:

- **Process-environment noise is out.** A variable that exists only because
  the server process exports it — present in the process environment, absent
  from every file-based layer, and not injected by Portage — does not appear.
  A variable the process exports **and** a file also defines still appears,
  with the file layer as its source.
- **`PORTAGE_REPOSITORIES` is out.** Its raw repos.conf blob is deferred to
  the structured [repositories](repositories.md) tools.

## Failure semantics

The tool either returns the complete report or fails the call: when the host
configuration cannot be read — Portage raises while building the settings —
the call fails with an error and **no partial list** is returned. A
truncated report would be worse than none: it would read as the whole truth.

## Freshness

Results are never cached across calls. A change made to make.conf between
two calls shows up in the second one — the report always reflects the
configuration as of that call.