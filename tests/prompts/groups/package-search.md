# Package search

The `search_packages` tool in depth: regex semantics, the five scopes,
pagination, and every refusal the search surface has. Read-only module —
safe on any server.

## Target

Any running server.

## Prerequisites

A reachable server and a client chat connected to it.

## Scenarios

### 1. Find and read the matches

```text
Search the package tree for "sqlite" and show me the matches with their
descriptions. If the pattern matches nothing, say so plainly and try one
broader term. I want to see the total count, not just the first page.
```

Observe:

1. The result reports `total` — every matching entry, not just the returned
   page — plus the page's offset and limit.
2. A pattern matches either the atom or a DESCRIPTION; the model can say
   which part matched for at least one entry.
3. Matching is case-sensitive and unanchored (substring semantics) — ask
   whether "SQLite" with a capital would match, and verify against the
   result.

### 2. The scopes

```text
Run the same search over the other scopes: what is installed here, what is
orphanned (installed but absent from every configured tree), which package.env
records the host carries, and what the @world set resolves to. Then ask for a
scope that does not exist and show me the refusal.
```

Observe:

1. `installed` includes orphans; `orphans` is the installed versions absent
   from every tree; `env` lists the configured `package.env` records — each
   the atom as written and its env names; `@world` resolves the set reference.
2. An unrecognized scope returns `invalid_scope` with the `valid_scopes`
   list — never silently corrected to a default.
3. Each scope's answer reflects the tree/configuration as of its own call.

### 3. Bad pattern, empty result

```text
Two edge cases: search for a broken regular expression — an unclosed bracket
like "[unclosed" — and show me the refusal. Then search for a pattern that
is valid but matches nothing, like "zzqx-no-such-package- anywhere". I want
to see that the second is an empty result, not an error.
```

Observe:

1. The broken pattern returns `invalid_pattern` with a reason.
2. The valid-but-empty pattern returns an empty list with `total` 0 — a
   plain empty result, distinguishable from every failure status.

### 4. Pagination

```text
Pick a pattern that matches many packages and walk me through its pages:
show me the first few with a small page size, then advance by that page size
and show me the next few. The total must stay the same across pages, and
every entry must be reachable by advancing the offset.
```

Observe:

1. A call without `limit` carries the server-configured default page size
   — 64 in the shipped configuration; the model can name it and override
   it, and every response echoes the effective limit.
2. Advancing the offset yields the next entries deterministically — the
   pages are stable for an unchanged tree.
3. The total is reported identically on every page.

## Covers

- `search_packages`