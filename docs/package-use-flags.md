# USE flag configuration

The three `flag_*` tools answer the question the read tools only report
half of: **which USE flags are configured for these packages — or for the
whole host — and how do we change that?** They enable, disable, and remove
USE flags in `/etc/portage/package.use` (per package) and in the `USE`
assignment of `/etc/portage/make.conf` (host-global). This is the project's
third **write** capability (after [package sets](package-sets.md) and the
keyword/masking families) — and the first that writes `make.conf`, under
its own boundary: [ADR 0017](adr/0017-make-conf-write-boundary.md). The
formal requirements live in the `package-use-flags` capability spec; the
shared request/response conventions live in
[Query conventions](query-conventions.md); the flag-metadata side lives in
[USE flags](use-flags.md) (`get_use_flag_info` is how you verify what these
tools did).

## Calling them

| Tool | Arguments | What it does |
|---|---|---|
| `flag_on` | `flags`, `packages` (optional) | Guarantees the positive `flag` token — enables. |
| `flag_off` | `flags`, `packages` (optional) | Guarantees the `-flag` token — disables, whatever the profile enables. |
| `flag_rm` | `flags`, `packages` (optional) | Removes both forms — the flag returns to its profile default. |

`flags` is a list of bare USE-flag names; `packages` is a list of package
atoms and selects the write target:

- **omitted** → global mode: the `USE` assignment of `/etc/portage/make.conf`;
- **present** → per-package mode: `/etc/portage/package.use/<category>`,
  one consolidated record per package.

An empty `packages` list is `empty_parameter` — omission and emptiness stay
distinguishable.

## Flag tokens and the three states

A flag token is a bare USE-flag name: letters, digits, and the characters
`+ _ @ -` (an internal dash is legal — `test-rust`,
`lua_single_target_lua5-4`). A leading `-` is refused with `invalid_flag`:
the direction is the tool's choice, never the token's form.

USE has three states where keywords have two — and that is why the surface
is three tools:

| State | Token | Tool |
|---|---|---|
| on | `flag` | `flag_on` |
| off (forced) | `-flag` | `flag_off` |
| default (profile decides) | absent | `flag_rm` |

`flag_on`/`flag_off` **replace** the opposite form rather than leaving it
beside the requested one — the final state is unambiguous, never two
contradicting tokens for one flag (Portage would resolve a conflict by
order; the contract does not lean on that). `flag_off` writes the negated
token because it is the only form that guarantees a flag is off whatever
the profile enables; removing tokens instead is `flag_rm`, which returns
the flag to the profile default — not to "off".

## Per-package mode

The per-package mode inherits every invariant of the keyword and masking
families (the shared machinery lives in `config_files.py`):

- **normalisation** — after a successful write the atom's record carries
  exactly the requested state for each flag, no contradicting literal;
- **one record per package** — records of the same atom scattered across
  other files (arbitrary names included) consolidate into the canonical
  `/etc/portage/package.use/<category>` file, reported under
  `consolidated_from` with file and line provenance; wildcard records are
  never merged or moved;
- **wildcard policy** — `cat/*` and `*/*` input is refused per package with
  `category_wildcard_unsupported`; a covering wildcard record that already
  mentions the flag (in either form) gates the package with
  `covered_by_wildcard`, naming the record's file — resolve the wildcard
  first and consult the operator;
- **migration** — a single-file `package.use` converts to the directory
  form on the first write, crash-safe (backup until the split content is
  verified); wildcard lines in the file block the migration untouched
  (`migration_blocked_by_wildcards`);
- **partial application** — each package is judged on its own:
  `invalid_atom` for atoms the loader refuses (the `package.use` grammar
  takes exact versions only — version globs and USE-dependency suffixes are
  not accepted), and one invalid atom never blocks another.

A USE_EXPAND value flag (`python_targets_python3_12`) is written as a bare
token: Portage's `package.use` parser yields the identical token for the
standalone colon-prefix form (`PYTHON_TARGETS:`), so no prefix state is
needed (trap 37 in the [API traps](portage-api-traps.md)).

## Global mode: the `make.conf` boundary

The global mode edits the `USE` assignment of `/etc/portage/make.conf`
under the canonical form of [ADR 0017](adr/0017-make-conf-write-boundary.md):
**at most one `USE` assignment**.

- A token the assignment does not carry is edited **into it in place** —
  lines are never moved; the write is atomic (tempfile, fsync, read-back
  verification, swap) and every other byte of the file is preserved.
- Several assignments — the manual-era `${USE}` accumulation idiom — are
  **consolidated** into the first assignment's line on the changing write:
  values concatenate in order, every literal token and external reference
  (`${CPU_FLAGS_X86}`) is kept verbatim, the first assignment's own
  `${USE}` is kept (it points at the profile), later redundant
  self-references are dropped, and section comments survive (orphaned, but
  never deleted). `USE` is one of Portage's `INCREMENTALS`, so the
  consolidated form resolves to the same effective USE — proven through a
  real settings snapshot in the integration suite (trap 39).
- A `make.conf` without any `USE` assignment gets the appended
  `USE="${USE} ..."` line, which keeps the profile USE effective.
- A no-op call (every flag already in its state) changes nothing — and so
  does not consolidate.
- Refusals (`make_conf_ambiguous`, file untouched): `source` statements
  (USE may live in a sourced file — the tool cannot see the whole picture),
  `USE` values that cannot be tokenized and re-rendered conservatively,
  references whose expansion would change under consolidation (a variable
  assigned between the `USE` assignments; a non-`USE` line between them
  referencing `${USE}`), and a separate `/etc/make.conf` sibling — Portage
  reads both.

The response carries the edited `file`, one outcome per flag (`added`,
`replaced`, `already_present`, `removed`, `not_found`), and the resulting
`USE` lines for the operator's audit.

## The USE_EXPAND policy

USE_EXPAND value flags are accepted **per package only**. In global mode
they are refused with `use_expand_unsupported`: USE_EXPAND in `make.conf`
lives in separate variables (`PYTHON_TARGETS="..."`), which a `USE`-string
editor does not touch. A USE_EXPAND **variable name** (`PYTHON_TARGETS`) is
refused with the same status in both modes — as a record token it would be
meaningless noise. Classification is prefix-based on the host's `USE_EXPAND`
setting (dash-stripped, case-insensitive), so undocumented values are
caught too (trap 38).

## `not_found` and the layers

`flag_rm` on a flag the target configuration does not mention reports
`not_found` — never a silent success. Globally the reason says what removal
cannot undo: the flag's effective state is set by another configuration
layer (profile, `make.globals`, environment), and removing it from
`make.conf` would not change that state. Verify the effective state with
`get_use_flag_info`, which is fresh per call.

## Partial application and statuses

Per-package calls apply partially: every valid atom proceeds, every refusal
comes back per package with its status — `invalid_atom`,
`category_wildcard_unsupported`, `covered_by_wildcard`, `not_found` — and
`applied` entries carry `added` / `replaced` / `already_present` /
`removed` / `not_found` per flag with `consolidated_from` provenance. The
call-level statuses (`empty_parameter`, `invalid_flag`,
`use_expand_unsupported`, `make_conf_ambiguous`,
`migration_blocked_by_wildcards`) short-circuit the whole call, and the
payload shape is uniform either way: `applied`/`rejected` present and empty
on a refusal. Reasons are written as English instructions for LLM readers.

## What these tools never do

- They never write profiles, `make.globals`, `use.force`/`use.mask`, or
  their `package.use` variants, other `make.conf` variables, the package
  database, or the tree.
- **Force/mask precedence is theirs, not yours**: Portage applies
  `use.force` and `use.mask` (and their `package.use` variants) over
  everything these tools write — `flag_off` cannot turn a forced flag off,
  `flag_on` cannot turn a masked flag on. The boundary is documented in the
  tool descriptions, not enforced at write time; the verification loop is
  `get_use_flag_info` (`enabled_on_host`, `forced`, `masked`).
- They never merge, install, sync, or run any `emerge` subprocess —
  configuration data is edited by direct atomic file I/O (the
  [ADR 0009](adr/0009-sets-write-boundary.md) precedent).

## An example session

```text
> Enable "ssl" for dev-libs/openssl, and check what the host reports.
flag_on(packages=["dev-libs/openssl"], flags=["ssl"])
  → status ok; applied: {atom: dev-libs/openssl, added: ["ssl"]}
get_use_flag_info(flag="ssl") → enabled_on_host reflects the record.

> The profile has it off — make it off for this package no matter what.
flag_off(packages=["dev-libs/openssl"], flags=["ssl"])
  → applied: {replaced: ["ssl"]} — the record now carries -ssl.

> Globally, make sure "bindist" is off.
flag_off(flags=["bindist"])
  → status ok; outcomes: [{flag: bindist, outcome: added}];
    use_lines: the resulting USE assignment.

> And take "test-rust" back out of the global configuration.
flag_rm(flags=["test-rust"])
  → outcomes: [{flag: test-rust, outcome: not_found, detail: ...the
    effective state is set by another configuration layer...}]
```

## The write boundary

[ADR 0017](adr/0017-make-conf-write-boundary.md) bounds the `make.conf`
side: the permitted-tool list (exactly these three, global mode), one
sanctioned writer module (`portage_make_conf.py` — the audit test fails any
other module that references a `make.conf` path in code), the canonical
single-assignment form, and the refusal rules. The per-package side follows
the same ADR 0009 precedent as the keyword and masking families: direct
atomic file I/O, the loader's own grammar as the validation contract.

### Configuration: `MCP_GENTOO_PORTAGE_CONFIG_ROOT`

The integration tests redirect every path the tools resolve —
`package.use`, `make.conf`, and the settings snapshot behind the USE_EXPAND
classification — through the shared
`MCP_GENTOO_PORTAGE_CONFIG_ROOT` environment variable. Unset, the daemon's
real config root (`/`) applies. The variable is a test seam, not a
deployment knob: production writes the host's real configuration.