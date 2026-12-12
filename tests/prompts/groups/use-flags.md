# USE flags

The four USE-flag tools in depth: flag metadata with its description tiers,
the reverse lookup, the two listings, and the flag-grammar refusals.
Read-only module — safe on any server.

## Target

Any running server.

## Prerequisites

A reachable server and a client chat connected to it.

## Scenarios

### 1. One flag, fully explained

```text
Explain the USE flag "ssl" on this host: what it means (and if the
repositories disagree about that, show me the disagreement), whether it is
enabled in the effective USE setting, whether configuration forces or masks
it, and which USE_EXPAND variable it belongs to, if any. Then pick a flag
from a package we inspected earlier and do the same for it.
```

Observe:

1. The `get_use_flag_info` description arrives in its tiers: the global
   description, per-repository descriptions when repositories disagree, and
   the packages that describe the flag in their own metadata — each tier
   distinct.
2. The host state answers three questions: enabled in the effective USE,
   forced/masked by configuration, and documented value of which USE_EXPAND
   variable.
3. A flag no description source records still comes back `found` — with a
   reason accompanying it, not silently empty.

### 2. Who uses this flag

```text
Find which packages use the "ssl" flag. For a few of them, distinguish
whether the package declares the flag (it can be toggled for it) or merely
references it in its dependencies. Show me the total count and page through
the results. Then narrow the same question to one package with an atom
filter.
```

Observe:

1. Each `find_packages_using_use_flag` entry reports the declared and
   referenced dimensions separately, with per-version granularity where not
   every version satisfies.
2. Unreadable packages are listed with their reason instead of vanishing.
3. The atom filter narrows the scan; the total stays consistent across
   pages.

### 3. The name listings

```text
List the USE-flag names the system knows, filtered to names matching
"python" — and tell me why the set is what it is. Then list the USE_EXPAND
variables with their documented values, and tell me which of those values
the host's effective configuration enables.
```

Observe:

1. The `list_use_flags` name list is the union of documented flags (profile
   description files) and tree flags (declared across every version) — the
   model can explain why neither alone is complete.
2. The listing paginates with a total; the `list_use_expand_flags` listing
   comes in full without pagination — it is bounded by the variable set, and
   the model says so.
3. A USE_EXPAND variable no repository documents appears with an empty
   value list, never omitted.
4. The pattern filters by variable name or value name, and the model
   reports which rule included what.

### 4. The grammar refusals

```text
Show me the refusals: ask about a flag name that violates the grammar —
"bad flag!" with a space and an exclamation mark. Then ask about a flag
that is mentioned nowhere — definitely-not-a-flag. Then filter one of the
listings with a broken regular expression. Finally, run the package lookup
with a rejected atom form — a bare category name. Report the exact status
of each.
```

Observe:

1. The grammar violation returns `invalid_flag`; the unknown name returns
   `flag_not_found` — distinct statuses, each with a reason.
2. The broken pattern returns `invalid_pattern` on the listing tool.
3. The rejected atom on the package lookup returns `invalid_atom` with the
   accepted forms named — the four tools each refuse in their own
   documented way.

## Covers

- `get_use_flag_info`
- `find_packages_using_use_flag`
- `list_use_flags`
- `list_use_expand_flags`