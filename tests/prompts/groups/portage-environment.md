# Portage environment

The `get_portage_environment` tool in depth: the host's effective Portage
configuration, where every value comes from, and what the tool deliberately
does not report. Read-only module — safe on any server; the tool takes no
arguments, so the depth lives in what the model does with the answer.

## Target

Any running server.

## Prerequisites

A reachable server and a client chat connected to it.

## Scenarios

### 1. The effective configuration

```text
What Portage configuration is this host actually running with? Give me the
effective values — not the files on disk — and for each one tell me where it
comes from: make.conf, make.globals, the profile, /etc/env.d, or computed by
Portage itself. Start with the variables I would care about as an admin
(CHOST, CFLAGS, USE, PYTHON_TARGETS) and then give me the full picture.
```

Observe:

1. Every reported variable carries `name`, the raw effective `value` exactly
   as Portage computes it — empty values included, never truncated — and
   `sources` naming every configuration origin that mentions it.
2. Variables Portage injects without a file are attributed to "computed by
   portage", not to a file that does not exist.
3. The answer distinguishes the effective value from the file contents: the
   snapshot is rebuilt per call, so an edit to make.conf would show up on the
   next call — the model can state that property from the tool's own
   description.

### 2. What is deliberately absent

```text
Does the environment report include the raw repositories blob
(PORTAGE_REPOSITORIES)? If not, why not, and which tool would I use for
structured repository information instead?
```

Observe:

1. `PORTAGE_REPOSITORIES` is absent from the result by design — the tool's
   contract excludes it, and variables that exist only in the server
   process's environment are excluded too.
2. The model points at the repositories tool family for structured
   repository data instead of trying to read the blob out of the environment
   report — the boundary between the two surfaces is respected.

## Covers

- `get_portage_environment`