# Design

## Context

See proposal.md — Why, and its verified host facts (Portage 3.0.83 on the
target host). The server already runs read cores behind the typed Portage
facade (`portage_read.py`, ADR 0003), every Portage access serialized on
`_PORTAGE_LOCK` (trap 7), handler modules registering tools in `build_server`
with the `handle_*` → tool-name convention (`inspect_package`,
`search_packages`, `get_use_flag_info`, `list_sets`, ...). `test_portage_boundary.py`
sanctions exactly `portage_read.py` and `portage_sets.py` as Portage-importing
modules. The behavior contract lives in `specs/portage-environment/spec.md`.

Two structural facts about Portage's settings object shape everything here,
both verified on the target host:

- `settings.configdict` exposes the merge layers by name (`conf`, `globals`,
  `defaults`, `features`, `env.d`, `repo`, `pkginternal`, `pkg`, `env`), and
  the merge precedence is `env.d < repo < features < pkginternal < globals <
  defaults < conf < pkg < env` (config.py lines 330-340).
- The `env` layer is a hybrid: of its 127 keys on the host, 63 are absent from
  `os.environ` — Portage injects them while building settings
  (`PORTAGE_CONFIGROOT`, `ROOT`, `EPREFIX`, and the merged echoes of
  `USE`/`FEATURES`/`ACCEPT_KEYWORDS`, whose env-layer values are byte-identical
  to the merged values).

## Goals / Non-Goals

**Goals:**

- One tool reporting the host's effective Portage configuration, faithful to
  what `portage.config` computes, with per-variable source attribution.
- A testable core: the scope and attribution rules are pure functions over
  injected plain data, unit-tested without Gentoo (openspec rules).
- The two Portage API surprises this change hit (missing-key reads crash with
  `NameError` inside Portage; the deprecated `mygcfg` crashes the same way)
  recorded in `docs/portage-api-traps.md` where the next reader will find them.

**Non-Goals:**

- Structured repositories (repos.conf) — deferred tool, recorded in TODO.md;
  `PORTAGE_REPOSITORIES` stays out of the report.
- Environment header (Portage version, profile, kernel/gcc) — deferred tool,
  recorded in TODO.md.
- Filters, pagination, progress signalling: the result is one bounded list from
  a fast call (config construction only, no tree scan).
- Caching of settings between calls (breaks the freshness requirement; every
  other read in the project builds per call).
- Redaction of credential-bearing values (decision 7).
- Any write operation.

## Decisions

### 1. The scope rule: file layers + Portage-injected, minus copied environment

A variable is reported when it appears in `settings.keys()` (the merged
config) **and** either:

- **(a)** it appears in a file-based layer — `conf` (make.conf), `globals`
  (make.globals), `defaults` (profile), `features` (profile USE), `env.d`
  (/etc/env.d) — or
- **(b)** it appears in the `env` layer and is **absent from `os.environ`**
  (Portage injected it; mechanical test: env-layer membership without
  process-environment membership).

Excluded, always:

- **Copied environment noise** — in `os.environ`, in no file layer, not
  injected (60 keys on the host: `KITTY_PID`, `INVOCATION_ID`,
  `HL_INITIAL_WORKSPACE_TOKEN`, ...). This is the spec's "process-environment
  noise" requirement, and the reason the cut is per key rather than per layer:
  dropping the whole `env` layer would delete `PORTAGE_CONFIGROOT`, `ROOT`,
  `EPREFIX` — variables that exist **only** via injection (verified: none of
  them appears in any file layer).
- **`PORTAGE_REPOSITORIES`** — an explicit denylist constant in the adapter
  (a 227-line repos.conf blob; the future structured tool owns it). A named
  constant rather than a pattern, so the exclusion is visible and reviewable.
- **Package-context layers** — `repo`, `pkg`, `pkginternal` are populated only
  through `setcpv()`, which this tool never calls (verified: 0 keys without
  it). Excluded by rule rather than by observation, so a future Portage change
  cannot silently turn per-package state into "host configuration".

Counts verified on the target host: 239 merged keys → 159 from file layers →
175 with injection → **174 reported**.

*Alternatives considered:* rule (b) inverted — report everything in the env
layer (rejected: re-exposes the noise, including token-like values); a
hand-maintained allowlist of variable names (rejected: Portage defines dozens
of USE_EXPAND families; the mechanical rule stays correct as the host's config
grows); "diff against profile defaults" (rejected: answers a different
question — what the admin changed — and loses the effective values).

### 2. Sources: every mentioning file layer, merge order; "computed by Portage" only when no file mentions it

Each entry's `sources` lists every file layer that mentions the variable,
deduplicated (`defaults` and `features` both label as `profile`), ordered by
merge precedence, least-significant first (`/etc/env.d` → `profile` →
`make.globals` → `make.conf`). The order is a deterministic display choice —
the spec deliberately claims no "winning source", because per-variable merge
semantics (append vs replace) are not exposed by Portage.

A variable whose only in-scope provenance is injection gets the single source
`computed by portage`. The injected `env` layer is **never** an additional
source for a variable that file layers already mention: the env-layer copies
of `FEATURES`/`USE`/`ACCEPT_KEYWORDS` are byte-identical echoes of the merged
values (verified), so labelling them "computed by portage" would attribute the
merge back to itself. The process environment is never a source label — it can
influence the merged value (which is what Portage uses), but it is not a
configuration origin this tool reports.

*Alternatives considered:* single winning source (rejected: no merge history
exists, and append-semantics variables have no winner); sources as free-form
strings (rejected: a closed `StrEnum` keeps the label set stable and the
handler output type-safe).

### 3. Reading the settings: fresh config per call, under the lock, `.get()`-only

The adapter builds one `portage.config(config_root="/", env=dict(os.environ))`
per call through the existing `_build_settings()` shape, under `_PORTAGE_LOCK`
(trap 7: lazy globals race on cold concurrent starts). No caching: an edit to
make.conf shows up on the next call (spec: freshness). Reads go through
`settings.keys()` membership and `.get()` only — `settings[var]` for a
possibly-absent key raises `NameError` inside Portage's own KeyError-warning
path (verified with `EMERGE_DEFAULT_OPTS`, which is absent on this host), and
the deprecated `settings.mygcfg` crashes the same way. Both facts become
traps 17 and 18 in `docs/portage-api-traps.md`, with the call-site rule:
never index settings for a key you have not seen in `keys()`.

Merged values are strings by the settings contract (verified: 0 non-str values
among the 239 keys); the builder coerces with `str()` as a guard, which is the
identity on every observed value.

*Alternatives considered:* module-level cached settings (rejected: staleness
violates the spec and diverges from every other read); shelling out to
`emerge --info` or `portageq` (rejected: unstructured, and the subprocess path
is out — ADR 0003's API-vs-subprocess split).

### 4. Pure core, thin builder — the established facade pattern

`get_environment()` in `portage_read.py` is the public entry: under the lock it
extracts plain data (merged name→value mapping, per-layer name sets for the
five file layers, the env-layer key set, the process-environment key set) and
hands it to `_assemble_environment()`, which imports nothing from Portage and
applies decisions 1 and 2 — including deriving the injected set (env layer
minus process environment) inside the core, so the whole scope rule is
unit-testable in one place. This mirrors `_collect`/`_resolve_dependencies`:
the whole scope and attribution logic is unit-tested against fake dictionaries
with no Gentoo, and the builder stays a thin verified-shape wrapper.

### 5. Names and types

- Adapter (`portage_read.py`): `EnvironmentSource` (StrEnum: `make.conf`,
  `make.globals`, `profile`, `/etc/env.d`, `computed by portage`),
  `EnvironmentVariable` (frozen slots dataclass: `name`, `value`,
  `sources: tuple[EnvironmentSource, ...]`), `get_environment() ->
  tuple[EnvironmentVariable, ...]` sorted by name.
- Handler module: `src/mcp_gentoo/portage_environment.py` with
  `handle_get_portage_environment()` and `register()`.
- Tool name: `get_portage_environment` — the `verb_noun` convention of
  `get_use_flag_info`/`get_build_dependencies`; the handler docstring is the
  client-facing description (the project's single-source-of-truth pattern).
- The exclusion constant `_EXCLUDED_VARIABLES = frozenset({"PORTAGE_REPOSITORIES"})`
  lives in `portage_read.py` next to the rule it implements.

### 6. Response shape

`{"variables": [{"name": ..., "value": ..., "sources": [...]}, ...]}`, sorted
by name. No `status`, no `total`, no pagination fields: the list is bounded by
the host's configuration (a few hundred entries, tens of kilobytes including
the 6 KB `USE` value), every entry is reachable in one call, and the tool has
no failure statuses of its own (spec: failures surface as call errors). The
shape is documented in the handler docstring; no new mkdocs page (the
shape is trivial — a docs page would restate the docstring).

### 7. Credential-bearing values are reported as-is

Some legitimate configuration values can contain credentials (`FETCHCOMMAND*`
URLs, `PORTAGE_ELOG_MAILURI`, GPG helper commands). The tool reports
configuration as it is — consistent with query-conventions' "output hides
nothing" — and the client is the administrator's own token-authenticated agent
on a loopback bind. Speculative redaction would hide data the administrator
owns and is entitled to see; the decision is recorded here and in the
proposal so it is deliberate.

### 8. No ADR for the scope rule

The rule is capability-local: its contract lives in the spec, its evidence in
this document, and its Portage-API facts in `docs/portage-api-traps.md`. The
existing ADRs (0001-0009) are cross-cutting conventions; a new one would
duplicate the spec. If the deferred repositories tool later needs the same
layering facts, they are already written down here and in the traps doc.

## Risks / Trade-offs

- **`configdict` is Portage-internal, not a published API** → the layer names
  and merge order are pinned as verified facts (3.0.83) in this document and
  the traps doc; `tests/integration` runs against real Portage and fails
  loudly if a future release reshapes the layers. Alternative considered:
  reconstructing layers by parsing the config files directly — rejected, it
  would reimplement Portage's merge and drift from it.
- **A variable exported in the service environment only affects Portage but
  is not reported** (the spec excludes copied-environment keys even when they
  look portage-ish). Accepted consequence of "исключаем os.environ": make.conf
  is the configuration surface; the systemd unit deliberately carries no
  EnvironmentFile. Recorded in the spec scenario, not hidden.
- **Report size** (~174 entries, tens of KB worst case) → one MCP call handles
  it; no pagination by decision 6. If a future host grows a pathological
  config, the bounded-list assumption is re-checked then.
- **Source attribution leans on the env-layer echo behavior** (decision 2) →
  integration tests assert stable source facts (a make.conf-only variable
  reports `make.conf`; `PORTAGE_CONFIGROOT` reports `computed by portage`;
  `PORTAGE_REPOSITORIES` absent), so a semantic change in Portage surfaces as
  a test failure, not silent mislabeling.
- **The NameError trap is live on every settings read** → the `.get()`-only
  rule (decision 3) plus traps 17/18 keep it from resurfacing; the unit suite
  fakes settings as plain dicts, so the rule is reviewable without Portage.

## Migration Plan

None — a new read-only tool behind the existing gate. No deployment,
configuration, or data changes; rollback is a revert (the tool simply stops
being registered).