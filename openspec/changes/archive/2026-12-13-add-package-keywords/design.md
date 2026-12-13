# Design

## Context

See proposal.md — Why. The constraints below were verified against the target
host (Gentoo, Portage 3.0.83) during exploration, not assumed:

- `KeywordsManager` (`portage/package/ebuild/_config/KeywordsManager.py`)
  loads user configuration through `grabdict_package(path, recursive=1,
  allow_wildcard=True, allow_repo=True, verify_eapi=False,
  allow_build_id=True, allow_use=False)` — for **both** `package.keywords`
  (legacy; it warns deprecation only for `portage._internal_caller`) and
  `package.accept_keywords`. Wildcard atoms (`cat/*`, `*/*`) and `::repo`
  suffixes are first-class configuration-entry forms.
- A configuration entry with no keyword tokens defaults to `~` plus each host
  `ACCEPT_KEYWORDS` token — a bare `cat/pkg` line means "~arch".
- Acceptance flows through `ExtendedAtomDict` and `ordered_by_atom_specificity`:
  the ebuild's `KEYWORDS` (plus profile-level keyword groups) intersect the
  accepted set (`ACCEPT_KEYWORDS` plus the user's configuration tokens).
  `getMissingKeywords` documents the `**` rule: a version with empty
  `KEYWORDS` reports `**` as the keyword that must be accepted.
- The task 1.1 spike (`.venv/bin/python trash/spike_keywords.py`, output in
  `trash/spike_keywords_output.txt`) pinned the rest empirically on the real
  host: the loader-accepted atom grammar (bare CPVs and glob versions
  rejected), the recursive file selection, the `pkeywordsdict` +
  `ordered_by_atom_specificity` matching shape, the tokenless `~arch`
  materialisation, and the acceptance formula cross-checked against
  `settings._getMissingKeywords` (all probes consistent) — recorded as
  traps 29–34 in `docs/portage-api-traps.md`.
- The host's `/etc/portage/package.accept_keywords` is a directory with 56
  files, some carrying arbitrary non-category names (`numpy`, `aimerge-test`,
  `acct-strata`) — filenames are convention, not a Portage requirement, and
  the loader reads the directory recursively.
- `grabdict` skips `#` lines and normalizes whitespace but returns no line
  provenance — consolidation and migration need file+line reporting, so the
  implementation parses lines itself.
- Precedents in the codebase: the `package_sets` mutation contract (partial
  application, per-atom `applied`/`rejected` with reasons, `_PORTAGE_LOCK`),
  `repos_conf.py` (atomic tempfile + `os.replace` writes under `/etc/portage`,
  backup-suffix awareness), and ADR 0009 (configuration data is written by
  direct atomic file I/O; `emerge` cannot express configuration edits; the
  loader is the only reader). ADR 0003's boundary audit
  (`tests/unit/test_portage_boundary.py`) sanctions exactly five adapter
  files today.
- The QEMU environment already provisions `package.accept_keywords` in
  directory form, and `tests/qemu/install.sh` writes a `dev-ruby/* ~amd64`
  wildcard record — integration fixtures will exercise the wildcard gate.

## Goals / Non-Goals

**Goals:**

- The three tools and the two `inspect_package` fields of the specs, with
  statuses written as English instructions for LLM readers.
- The write invariant (one record per package), the wildcard gates, the
  file→directory migration, and the legacy drain, each crash-safe or
  atomic per the spec.
- Reuse Portage's own configuration-parsing and atom-matching machinery
  rather than reimplementing its semantics.
- Unit coverage with no Portage (tmp directories, injected fakes); real
  Portage coverage in `tests/integration` and the QEMU spike.

**Non-Goals:**

- Masking observation or interpretation — the existing `masked` field stays
  as it is; `effective_keywords` reports keyword acceptance only.
- Managing `package.unmask`, `ACCEPT_KEYWORDS` in `make.conf`, or any
  profile file — global acceptance stays the administrator's job.
- A keyword-vocabulary tool: the token grammar lives in the write tools'
  docstrings and `invalid_keyword` reasons (product decision).
- Pagination for `list_configured_keywords` — the result is bounded by the
  host's keyword configuration (the `list_sets` precedent).
- "Which version emerge would merge" resolution in the read tools — the
  per-version fields answer acceptance for every version.
- Renaming, merging, or reorganizing pre-existing arbitrarily-named
  configuration files — only targeted atoms' lines ever move.

## Decisions

### 1. Write boundary: direct atomic file I/O — ADR 0009 applied, no new ADR

Keyword records are configuration data (atom + tokens per line, Portage's
`grabdict_package` the only reader), and `emerge` has no command that edits
keyword configuration — the ADR 0009 rationale maps one-to-one. Every file
edit goes through tempfile + `os.replace` in the target directory
(`repos_conf.py` pattern). No new ADR: the boundary decision is an existing
one applied to a new configuration family, and the migration machinery
(decision 5) commits no cross-capability invariant — it is fully specified by
the spec scenarios and recorded here.

Alternatives considered:

- **`emerge` subprocess** — rejected: cannot express the operations at all
  (same fact that rejected it for sets).
- **A Portage write API** — rejected: `KeywordsManager` is read-only; Portage
  exposes no public writer for keyword configuration.

### 2. Module layout: handler `package_keywords.py` + adapter `portage_keywords.py`

- `src/mcp_gentoo/portage_keywords.py` — the adapter: configuration scan and
  line-level parsing (both forms, with file+line provenance), atom validation
  (the lock-free `Atom`-closure pattern of `portage_sets`), the Portage
  matching helpers (decision 3), and the file-editing/migration machinery.
  Only this file and the existing adapters may import `portage`;
  `tests/unit/test_portage_boundary.py` sanctions it as the sixth file.
- `src/mcp_gentoo/package_keywords.py` — the thin handler module: tool
  schemas, `_TOOL_HANDLERS` + `register(server)` exactly like `package_sets`,
  result shaping to the JSON contract. No `portage` import.
- `portage_read.py`/`package_info.py` gain the two per-version fields, fed by
  the adapter's matcher through the existing settings snapshot.

Alternatives considered:

- **One module** — rejected: breaks the ADR 0003 handler/adapter split and
  the audit test's reviewability.
- **Writes inside `portage_read.py`** — rejected: its contract says read-only
  in every entry point's docstring; host-mutating writes belong in a module
  whose name says so.

Config-root resolution follows the sets-adapter precedent:
`MCP_GENTOO_PORTAGE_CONFIG_ROOT` (default `/`) — integration tests run as a
non-root user against an isolated root, so the real `/etc/portage` is never a
test target.

### 3. Atom→version matching reuses Portage's machinery

The read fields neither hand-roll matching nor re-parse the files:
`settings.pkeywordsdict` already exposes the merged user configuration —
`{cp: {Atom: tokens}}` from both keyword files, with the tokenless `~arch`
defaults materialised — and per-version matching is
`ordered_by_atom_specificity(pkeywordsdict[cp], _pkg_str(cpv, slot=...,
repo=...))`, ascending by specificity with the most specific atom last
(trap 33). The adapter's own line scanner exists only where file+line
provenance is required: the write tools' reports, consolidation, and
migration. `KeywordsManager` is never instantiated by the adapter — the
settings snapshot carries a wired instance, and the constructor demands
profile objects the server has no use for. Input validation mirrors the
loader's `Atom(...)` flags so whatever the loader rejects the tools reject
(trap 29).

Alternatives considered:

- **Hand-rolled matching** — rejected: divergence risk on pinned atoms,
  operators, slot suffixes, `::repo`, wildcards, and specificity ordering —
  semantics Portage itself defines and evolves.

### 4. Consolidation: exact-atom matching, line surgery, stable token order

- Canonical record: one line `atom token...` in
  `/etc/portage/package.accept_keywords/<category>`, the category taken from
  the atom; the directory and file are created when absent.
- Matching is by exact atom string (`cat/pkg` ≠ `=cat/pkg-9999`); wildcard
  records are never merged, moved, or rewritten.
- Merging takes the union of tokens: existing tokens keep their order,
  requested tokens append, duplicates collapse (dedup reported once).
- Edits are line surgery on the affected files — comments, blank lines, and
  other atoms' lines are preserved verbatim (the ADR 0009 rejection of
  `EditablePackageSet.write()`'s sorted rewrite applies with equal force).
- Sources of consolidation: every other file in the `package.accept_keywords`
  directory (whatever its name) and the legacy `package.keywords` (file or
  directory). A source file loses only the moved lines; no configuration file
  is ever deleted or restructured, even when it empties.
- One lock hold per call (module-level lock, the `_PORTAGE_LOCK` precedent);
  one atomic write per touched file. Cross-file partial success is possible
  and reported per package — consolidation is idempotent, so a retry
  converges.

Alternatives considered:

- **Rewrite the whole directory canonically** — rejected: destroys arbitrary
  filenames and comments the host actually carries (`numpy`, `aimerge-test`).
- **Refuse scattered records instead of consolidating** — rejected: product
  decision — the tools maintain "one record per package" automatically.

### 5. Migration: crash-safe file→directory with a hidden temporary backup

Sequence on the first write when the path is a file:

1. Parse and validate the content; the wildcard gate (decision 6) runs
   **before** anything is touched — `migration_blocked_by_wildcards` names
   every offending line and mutates nothing.
2. Rename the original to a hidden sibling,
   `.package.accept_keywords.mcp-gentoo-migrating` (same filesystem, atomic).
3. `mkdir` the directory; write the per-category files, `_unclassified_`, and
   attach comments to the following atom's category file; orphaned trailing
   comments and unparseable lines go to `_unclassified_`; orphaned blank
   lines drop.
4. Verify content preservation — every original atom and comment line exists
   in the new files.
5. `fsync`, then unlink the temporary backup.

A failure at any step leaves the backup in place; the next write operation
detects the orphan and either completes the migration or restores the
original (rename back). Recovery is idempotent. Reads never migrate — they
parse whichever form exists.

Alternatives considered:

- **Copy, then delete-then-mkdir** — rejected: no atomicity gain and a wider
  exposure window than the rename.
- **Keep a permanent `.bak`** — rejected (product decision): the backup is a
  crash artifact, deleted after verification; clutter in `/etc/portage` only.
- **Refuse to operate on the file form** — rejected: the product decision is
  to migrate.

### 6. Wildcard semantics: three distinct behaviours, three distinct statuses

- **Input refusal** — `cat/*` or `*/*` in `packages` reports
  `category_wildcard_unsupported` per package, with a reason directing
  per-package calls. This is deliberately not `invalid_atom`: the atom
  parameter of these tools follows the configuration-entry grammar the loader
  accepts (decision 3's parsing), in which wildcards are valid *forms* that
  the tool policy refuses — a query-conventions collision recorded here, not
  resolved by silently widening or rejecting as generic grammar failure.
- **Covering gate** — a wildcard record matching the targeted atom that
  grants at least one requested token refuses that package
  (`covered_by_wildcard`, naming the record's file), symmetric for add and
  remove; non-overlapping wildcards and other atoms' wildcards never gate.
- **Migration gate** — wildcard lines in the file being migrated block the
  whole conversion (`migration_blocked_by_wildcards`).

The reason texts instruct the client to consult the operator before
converting wildcards: a `dev-ruby/*` record covers future versions a
per-package list cannot enumerate — a human decision (the QEMU fixtures made
exactly this trade-off deliberately).

### 7. Keyword tokens: grammar validation, no vocabulary list

Tokens are validated call-level against `**` or `[~]<architecture-name>`
(regex details an implementation choice; the spec states the grammar
observably). No token is checked against a known-architecture list —
Portage has none, and a hardcoded list would be a maintenance burden
(product decision). The grammar and examples live in the tool docstrings.
Request-internal duplicates collapse. Bare atoms (no tokens) are never
written; a tokenless existing record means Portage's "~arch" default and is
handled per the spike's finding (open questions). An empty `packages` or
`keywords` list reports `empty_parameter` naming the parameter.

### 8. Statuses and response shape

The mutation contract follows `package_sets`: top-level `status`/`reason`
plus per-package `applied`/`rejected`. Call-level statuses: `ok`,
`empty_parameter`, `invalid_keyword`, `migration_blocked_by_wildcards`.
Per-package statuses/reasons: `invalid_atom`, `category_wildcard_unsupported`,
`covered_by_wildcard`, `not_found`. Per-package result detail: `added`,
`already_present`, `removed`, `consolidated_from` — each carrying file and
line provenance (the only place entries and wildcard details are reported;
the read side stays flat). Every reason is a full English sentence that
states what happened and what to do next; the vocabulary is fixed in the
handler docstrings so prompt review has a single source.

### 9. `package_info` wiring

`VersionInfo` gains `configured_keywords` and `effective_keywords`, filled
per version from the settings snapshot: `configured_keywords` are the
materialised tokens of `settings.pkeywordsdict` matched per version
(trap 33); `effective_keywords` follows `getmaskingstatus`'s keyword model —
`["**"]` when `**` is in `ACCEPT_KEYWORDS` ∪ config tokens, otherwise the
intersection of `settings._getKeywords` (tree `KEYWORDS` with `-*` stripped,
profile keyword groups folded in) with that accepted set, otherwise empty
(traps 31/34). The fields are additive; `architectures` and `masked` are
untouched. The tool stays read only — no migration trigger, both forms
parsed. The settings snapshot's config root comes from
`MCP_GENTOO_PORTAGE_CONFIG_ROOT` (default `/`, the decision-2 precedent), so
isolated-root integration exercises the real code path.

### 10. Concurrency

Scan-modify-write runs under the module lock (one hold per call). No Portage
database lock is taken — configuration files are not the package database.
Concurrent `emerge` reads see whole files: every write is an atomic
`os.replace`, never an in-place edit.

## Risks / Trade-offs

- [Exact-atom matching misses semantic overlap (`cat/pkg` vs
  `=cat/pkg-9999`)] → accepted limitation (product decision); the covering
  gate handles the category-level case; the spec pins exact matching.
- [Multiple atomic writes without a cross-file transaction] → per-file
  atomicity plus idempotent consolidation make retry converge; results are
  reported per package.
- [Migration crash window — the path briefly exists as neither a complete
  file nor directory] → hidden temporary backup plus orphan recovery on the
  next write; exercised by unit tests with injected failures and by the QEMU
  integration run.
- [`effective_keywords` formula diverges from Portage internals] → the spike
  runs first and pins the formula against real Portage; the fields are
  additive, so a correction before archive changes no other contract.
- [Tokenless ("~arch" default) records interact with consolidation and
  matching] → never written by the tools; spike pins the handling; the spec
  does not depend on the outcome.
- [QEMU fixtures carry a `dev-ruby/*` wildcard record] → integration tests
  assert `covered_by_wildcard` gating on it, or the fixture grows per-package
  records; decided in tasks, either way the wildcard path gets real coverage.
- [Legacy deprecation warnings polluting stderr] → the implementation parses
  configuration files directly and never through `KeywordsManager`;
  `portage._internal_caller` is not set.

## Migration Plan

1. QEMU spike (first task): pin loader-accepted atom forms, the matching
   call shapes, and the `effective_keywords` formula (`**`, slots, tokenless
   records, profile keyword groups) against real Portage 3.0.83.
2. Adapter + handler + `package_info` fields; unit tests with injected
   fakes (no Portage).
3. Integration tests in `tests/integration` and QEMU, including migration,
   consolidation, gates, and drain scenarios.
4. `tests/prompts/` review for the three tools and the altered
   `inspect_package` contract; `make check` green after the last task.

Rollback: the tools are additive and the edits are line-level with recorded
provenance (`consolidated_from`), so no configuration content is ever lost;
the migration backup is removed only after verified preservation.