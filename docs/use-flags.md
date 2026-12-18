# USE flags

The USE-flag tools answer flag-centric questions about a Gentoo host: what
a flag **means** (its descriptions in every tier), which packages
**declare or require** it, which flag **names** exist on the system, and
what the USE_EXPAND **variables** allow. They exist because the questions
are tree-wide: Portage keeps no reverse index for USE flags and loads no
flag descriptions at all, so the tools carry their own scan machinery.
They are **read only** — they never install, remove, merge, unmerge, or
sync, and no package database lock is held after a call returns. The
formal requirements live in the `use-flags` capability spec; the shared
request/response conventions live in
[Query conventions](query-conventions.md).

## The four tools

| Tool | What it reports |
|---|---|
| `get_use_flag_info` | One flag's metadata: descriptions in all three tiers, host state (enabled/forced/masked), USE_EXPAND membership. |
| `find_packages_using_use_flag` | Every package that declares the flag or references it in its dependencies, with per-dimension version coverage. |
| `list_use_flags` | Every flag name known to the system — documented flags union tree flags. |
| `list_use_expand_flags` | Every USE_EXPAND variable with its documented values and host-enabled states. |

## `get_use_flag_info`

Takes one argument: `flag` — a USE-flag name.

### The three description tiers

A flag's description lives in up to three places, and the tool reports
all of them:

| Tier | Source | Reported as |
|---|---|---|
| Global | `profiles/use.desc` (and `profiles/desc/*.desc` for USE_EXPAND values) across **all** configured repositories, when they agree | `description` |
| Per-repository | The same files when repositories **disagree** | `repository_descriptions` — one `{repository, description}` per disagreeing repository; `description` is then `null` |
| Per-package | The package's own `metadata.xml` `<use>` section (GLEP 56) | `package_descriptions` — **every** package that carries its own description, each with its repository and the flag's `restrict` (a version constraint), listed without comparison to the other tiers |

The per-package tier is bounded in practice — on the reference host the
most common flag carries a few dozen package-specific descriptions — so
the tool returns that list in full, without pagination.

### Host state

| Field | Meaning |
|---|---|
| `enabled_on_host` | The flag appears in the host's effective USE setting. |
| `forced` | Host configuration forces the flag. |
| `masked` | Host configuration masks the flag. |
| `expand` | The USE_EXPAND variable the flag is a documented value of (e.g. `PYTHON_TARGETS` for `python_targets_python3_13`), or `null`. |

### Statuses

| `status` | When |
|---|---|
| `found` | The flag is described somewhere, declared by some package, or described by some package's metadata. A `reason` accompanies a found flag that **no** description source records. |
| `used_but_not_found` | The flag appears in the host's USE setting, but no profile file describes it and no package declares it — a real host configuration mentioning an unknown flag. |
| `flag_not_found` | The flag is mentioned nowhere: no description source, no package's declared flags, no host USE setting. |
| `invalid_flag` | The name violates the [flag-name grammar](query-conventions.md#use-flag-names). |

## `find_packages_using_use_flag`

| Argument | Required | Meaning |
|---|---|---|
| `flag` | yes | A USE-flag name. |
| `package` | no | A package-atom filter in the [accepted atom subset](query-conventions.md#package-atom-parameters). Omitted: the whole tree is scanned. Named: only matching versions are considered, and granularity is computed within them. |
| `offset`, `limit` | no | Pagination (below). |

### What "uses" means

A package appears when it **declares** the flag — the flag is in one of
its versions' declared flags (IUSE), so it can be toggled for that
package — or when it **references** the flag in its dependencies: a
`flag?` conditional or a `pkg[flag]` USE-dependency (modifiers included)
in any of the five dependency types. The *manner* of a reference is
deliberately not reported: the tool answers "this package depends on the
flag", not "in which form".

### Version granularity

Each entry states, per dimension (`declared`, `referenced`), whether
**every** version of the package satisfies it — `{"all_versions": true,
"versions": []}` — or exactly **which** versions do —
`{"all_versions": false, "versions": ["20260719", ...]}`, ordered by
Gentoo version semantics. A package with an **unreadable** version never
claims "all versions": an unreadable version blocks the claim even when
every readable version satisfies the dimension.

### Repositories and unreadable packages

Every entry names the `repository` providing the package. A package
present in several repositories is reported **once**, with the data and
name of the repository whose version wins — the same copy Portage itself
resolves.

Versions whose metadata Portage cannot read (broken ebuilds, missing
ebuild files) are listed under `unreadable` with a `reason` — never
silently dropped. On the reference host eight packages are in this state;
they are stale-overlay ebuilds whose metadata phase fails.

### Statuses

| `status` | When |
|---|---|
| `found` | Packages were found — or the flag exists (a profile file describes it) but no package uses it: an **empty list with a `reason`**, never an error. |
| `flag_not_found` | No package declares or references the flag and no profile file describes it. This tool does not consult the host USE setting — `get_use_flag_info` is the tool that reports `used_but_not_found`. |
| `invalid_flag` | The name violates the flag-name grammar. |
| `invalid_atom` | The `package` filter is not an atom Portage accepts. |
| `invalid_page` | The pagination arguments (`offset`, `limit`) are outside the query-conventions domain; no scan runs. |

## `list_use_flags`

| Argument | Required | Meaning |
|---|---|---|
| `pattern` | no | A case-sensitive regular expression (search semantics) filtering the names. Omitted: the full set. |
| `offset`, `limit` | no | Pagination (below). |

The set is the **union** of two worlds, and both directions matter on a
real host: thousands of tree flags are documented nowhere (package-local
flags), and dozens of documented flags are absent from the tree (stale
descriptions). Only the union is complete. The result carries names
only — `get_use_flag_info` is the tool for a flag's meaning.

## `list_use_expand_flags`

| Argument | Required | Meaning |
|---|---|---|
| `pattern` | no | A case-sensitive regular expression matching **variable names and value names**. Omitted: everything. |

Every USE_EXPAND variable the host configuration knows is reported with
its documented values (from the repositories'
`profiles/desc/<variable>.desc` files), each value with its description
and `enabled_on_host` state. When the pattern matches a **variable's own
name**, all of its values are returned; when it matches a **value name**,
only those values are. A variable no repository documents is reported
with an empty value list, never omitted. The listing is bounded by the
set of USE_EXPAND variables and returned in full — no pagination, no
tree scan.

## Pagination, performance, and long calls

The three scanning tools (`get_use_flag_info`,
`find_packages_using_use_flag`, `list_use_flags`) scan the whole tree per
call: Portage offers no cheaper path to tree-wide USE-flag knowledge.
Measured on the reference host: **~157 s cold, ~8 s warm** for the
IUSE scan (39,613 versions on a network-backed tree), with the metadata
walk adding to `get_use_flag_info`. Consequences, by design:

- **Pagination**: `offset`/`limit` (default limit **512**, no hard
  maximum) with a `total` count and deterministic order. Arguments outside
  the domain refuse with `invalid_page` (query-conventions) — no scan
  runs. Every page is a
  fresh full scan — paging through a large result costs a scan per page;
  narrowing with `pattern` or `package` first is the normal path.
- **No snapshot guarantee**: pages reflect the tree as of each call; a
  tree sync between calls can shift entries.
- **Warm-up**: the daemon pre-reads the tree's metadata files into the OS
  page cache at startup (`src/mcp_gentoo/warmup.py`), so the first real
  request runs warm. Requests arriving mid-warm-up are served normally.
- **Progress notifications**: a client that passes a progress token
  receives progress notifications while a scan runs; a client that passes
  none gets the ordinary result. The mechanism is a no-op without a
  token. Practical consequence for client configuration: a read timeout
  shorter than a scan kills the connection mid-call unless the client
  carries a progress token — the notifications arrive every fraction of
  a second and keep such a timeout alive between ticks.
- **Cancellation**: a client that disconnects mid-scan triggers a
  cooperative abort — the scan stops at its next poll and the Portage
  lock is released, instead of running to completion for a dead client.

The strategy, its measured evidence, and the rejected alternatives
(cached index, early-stop, async batching) are recorded in
[ADR 0008](adr/0008-scan-per-call-with-warmup.md).

## Failure behaviour

Every failure carries a `reason` phrased to be understood and relayed by
an LLM client; the `status` is the stable machine contract. A failure
inside Portage itself propagates and fails the call rather than guessing.
The Portage API traps behind these tools — `aux_get` raising
`PortageKeyError` on broken ebuilds, duplicate CPVs across repositories,
the atom-validator/matcher mismatch — are documented in
[Portage API traps](portage-api-traps.md).
