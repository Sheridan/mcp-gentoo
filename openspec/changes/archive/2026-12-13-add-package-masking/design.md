# Design

## Context

See proposal.md — Why. The constraints below were verified against the target
host (Gentoo, Portage 3.0.83-r1) during exploration, not assumed:

- `MaskManager` (`portage/package/ebuild/_config/MaskManager.py`) loads the
  user's `package.mask` and `package.unmask` through `grabfile_package(
  recursive=1, allow_wildcard=True, allow_repo=True, verify_eapi=False)` —
  the same configuration-entry grammar as the keyword files, so wildcard atoms
  (`cat/*`, `*/*`) and `::repo` suffixes are first-class forms the loader
  accepts (trap 29).
- Mask stacking runs repo profiles → user profiles → user `package.mask` with
  `incremental=1`; only the user's `package.mask` may carry negative `-atom`
  removals (stacked last, cancelling masks from any level). `_getMaskAtom`
  cancels a matching mask whenever **any** unmask atom matches — `package.unmask`
  overrides profile masks and the user's own `package.mask` alike.
- The loader's line grammar is **bare atoms only** — verified empirically, not
  assumed: `grabfile` strips every field from the first `#` on and rejoins, and
  `grabfile_package` hands the whole comment-stripped line to `Atom`, so free
  text after an atom makes the record invalid and Portage ignores it (a probe
  line with a trailing reason drew `--- Invalid atom`; the bare atom parsed).
  A reason can only live in a trailing comment. The repository's own
  `profiles/package.mask` carries zero trailing-text lines (reasons live in
  comment blocks, per its contribution rules), and the host's user files are
  bare atoms.
- Neither family has a legacy name, so no drain is needed (unlike the keyword
  legacy `package.keywords`).
- The host's `/etc/portage/package.mask` is a directory whose file names are
  conventions, not Portage requirements (`haskell-temp` carries
  `=dev-lang/rust-1.95.0` with no reason); `/etc/portage/package.unmask` is a
  directory of six category files carrying bare atoms (hyprland packages —
  pure profile unmask, no matching mask records: the exact case
  `unmask_package` must handle without live evaluation).
- `inspect_package`'s `masked` is `bool(masking_lookup(cpv))`, where the lookup
  is `getmaskingstatus` (trap 3): any reason counts and the mechanism is
  invisible to the client. `_phrase_reasons` in `portage_read.py` already
  phrases these reasons for the dependencies tool's `all_versions_masked`
  report — the vocabulary this change reuses for `masking_reasons`.
- The keyword adapter (`portage_keywords.py`) already separates **pure** file
  logic — the consolidation engine takes an injected validator and never
  imports Portage at the call site (the `portage_sets` decision-4 pattern) —
  from its one Portage touch, the lock-free `Atom` validator bound in
  `build_config_atom_validator`. The boundary audit
  (`tests/unit/test_portage_boundary.py`) sanctions exactly six adapter files
  today.
- Precedents: the `package_sets`/`package_keywords` mutation contract (partial
  application, per-atom `applied`/`rejected` with reasons, module-level
  `_PORTAGE_LOCK`), `repos_conf.py` (atomic tempfile + `os.replace` under
  `/etc/portage`), ADR 0009 (configuration data is written by direct atomic
  file I/O; `emerge` cannot express configuration edits; the loader is the only
  reader).
- The QEMU environment provisions neither mask family yet; integration fixtures
  will create both the directory and single-file forms.

## Goals / Non-Goals

**Goals:**

- The two write tools and the listing, plus the `masking_reasons` field of the
  specs, with statuses written as English instructions for LLM readers that
  name the next call.
- The write invariants (one record per package, consolidation, file→directory
  migration for both families, the wildcard gates) and the symmetric
  cross-family cleanup, each crash-safe or atomic per the spec.
- Reuse the keyword adapter's pure file machinery rather than duplicating it,
  so the two configuration families cannot drift in their crash-safe protocol.
- Unit coverage with no Portage (tmp directories, injected fakes); real-Portage
  coverage in `tests/integration` and the QEMU run.

**Non-Goals:**

- A neutral "no user record at all" state: each tool leaves its own record
  behind, so a package the tools touched is always explicitly masked or
  explicitly unmasked (product decision — the pair is the complete surface).
- Managing `ACCEPT_KEYWORDS`, profile files, `make.conf`, `package.provided`,
  `use.mask`, or `package.license` — global masking and acceptance stay the
  administrator's job.
- Live Portage evaluation in the write path: no tool asserts masking state it
  has not read from a file; the unconditional unmask entry (decision 5) is how
  the override case is covered without evaluation.
- User-vs-profile attribution for the `package.mask` masking reason — the
  reason names the mechanism, not the source (spec).
- Pagination for `list_configured_masks` — bounded by the host's configuration
  (the `list_configured_keywords` precedent).

## Decisions

### 1. Write boundary: direct atomic file I/O — ADR 0009 applied, no new ADR

Mask and unmask records are configuration data (a bare atom per line, an
optional reason as a trailing comment, Portage's `grabfile_package` the only
reader), and `emerge` has no command that edits them — the ADR 0009 rationale
maps one-to-one, exactly as it did for keywords. Every file edit goes through
tempfile + `os.replace` in the target directory (`repos_conf.py` pattern). No
new ADR: the boundary decision is an existing one applied to two more
configuration families, and the cross-family cleanup commits no invariant
beyond the spec scenarios recorded here.

Alternatives considered:

- **`emerge` subprocess** — rejected: cannot express the operations at all.
- **A Portage write API** — rejected: `MaskManager` is read-only; Portage
  exposes no public writer for mask configuration.

### 2. Module layout: a pure shared module + two adapters + a handler

- `src/mcp_gentoo/config_files.py` (name tentative) — the **pure**, family-agnostic
  machinery lifted out of `portage_keywords.py`: recursive directory scan and
  line parsing with file+line provenance, the loader-flag atom validator
  factory, wildcard/category detection, the per-atom refusal judge, the file
  plan/renderer, atomic writes, and the crash-safe file→directory migration with
  orphan recovery. It imports no Portage: the atom validator arrives **injected**
  (the `portage_sets` decision-4 pattern the keyword engine already uses), so the
  unit suite exercises the real scan/plan/migrate logic with a fake validator and
  no Portage. Because it never imports Portage, it is **not** added to the
  boundary audit's sanctioned set.
- `src/mcp_gentoo/portage_masks.py` — the masking adapter: bare-atom line
  rendering with the mask reason as a trailing comment (decision 4), the
  loader-validity filter, the symmetric cross-family cleanup, and the binding
  of the loader-flag `Atom` validator (its one `from portage.dep import Atom`,
  lazily, as `portage_keywords` does). It imports `config_files` and `portage`;
  the boundary audit sanctions it as the **seventh** file.
- `src/mcp_gentoo/portage_keywords.py` — refactored to import `config_files`
  for the lifted machinery, keeping the keyword-token grammar, token-union
  merge, and the read-side matching that feed `effective_keywords`. Its behavior
  is unchanged; the refactor is a pure move guarded by the existing keyword
  tests.
- `src/mcp_gentoo/package_masks.py` — the thin handler: tool schemas for
  `mask_package`, `unmask_package`, and `list_configured_masks`, `_TOOL_HANDLERS`
  + `register(server)` exactly like `package_keywords`, result shaping to the
  JSON contract, statuses as English instructions. No `portage` import.
- `portage_read.py`/`package_info.py` gain the `masking_reasons` field (decision
  9).

The shared module stays pure and the validator stays injected rather than
living in the shared module, so the Portage-touching code remains concentrated in
the sanctioned adapters and the reusable core stays unit-testable without
Gentoo. Config-root resolution follows the sets/keywords precedent:
`MCP_GENTOO_PORTAGE_CONFIG_ROOT` (default `/`) — integration tests run against an
isolated root, never the real `/etc/portage`.

Alternatives considered:

- **Duplicate the machinery into `portage_masks.py`** — rejected: ~600 lines of
  crash-safe scan/migrate/write logic duplicated invites drift between the two
  families' recovery protocol.
- **Import the helpers from `portage_keywords.py` directly** — rejected: a mask
  adapter depending on the keyword adapter is semantically backwards and keeps
  the keyword module's name lying about its scope.
- **Put the validator in the shared module** — rejected: it would make the
  shared module a Portage importer, forcing it into the sanctioned set and
  coupling the reusable core to Gentoo; injection keeps it pure.

### 3. Masking semantics come from `MaskManager`, not a reimplementation

The write path neither hand-rolls matching nor re-parses through
`MaskManager`: consolidation is by **exact atom string** (`cat/pkg` ≠
`=cat/pkg-1.0`), the same limitation the keyword tools accept, and the covering
gate is the `/*`-substring check the keyword tools already use. The spec's
override semantics — an unmask entry cancels a matching mask at any level — are
`_getMaskAtom`'s behavior, stated as the reason `unmask_package` gives and as
the justification for the cross-family cleanup (decision 5); the tools never
instantiate `MaskManager`. Atom validation mirrors the loader's `Atom(...)`
flags (`allow_wildcard=True, allow_repo=True, allow_build_id=True`) so whatever
the loader accepts the tools accept and whatever it rejects they reject (trap
29).

Alternatives considered:

- **Reuse `MaskManager`/`ExtendedAtomDict` for matching** — rejected: the write
  path needs exact-atom consolidation and file+line provenance, which
  `MaskManager` does not expose; the keyword tools already established
  exact-string matching as the product contract.

### 4. The record is a bare atom; the reason rides as a trailing comment

Portage's mask loader reads one bare atom per line: `grabfile` strips every
field from the first `#` on, and `grabfile_package` hands the whole
comment-stripped line to `Atom` — free text after the atom makes the line an
invalid atom that Portage ignores with a warning. So `mask_package` writes
`atom # reason`: the reason the product decision requires — a mask record
documents why — carried in the one place the loader tolerates and the file
preserves verbatim. The integration suite caught the free-text form this
change first assumed: every such record is invisible to Portage, and a tool
whose writes the loader never reads would fail its contract silently.

The same grammar defines what a *record* is: the write engine and the listing
consider only loader-valid lines — a bare atom, optionally with a trailing
comment, whose atom passes the grammar. A line with free text after the atom
is **invisible**: never `already_masked`, never removed or consolidated,
never listed, never a covering wildcard — and it stays in its file
byte-for-byte for the operator to clean up. The invisibility is the honest
reading: counting such a line as a record would claim a masking state
Portage does not apply.

Alternatives considered:

- **Trailing free text as the reason** (the format this change first assumed)
  — rejected: the loader ignores every such record; the tools would write
  masks Portage never sees.
- **Bare atoms only, the reason dropped** — rejected: it loses the confirmed
  product behavior (a mask documents why) for no gain; the comment carries it.
- **Treating invalid lines as records anyway** — rejected: `already_masked`,
  the listing, and the gates would all lie about what the loader does.

### 5. The pair is symmetric: each tool records its own entry and removes the opposite family's records

`mask_package` and `unmask_package` are inverses with guaranteed end states
(product decision — the user-facing shape of this change):

- `mask_package(packages, reason)`: writes the canonical mask record **and
  removes the atoms' exact unmask entries**, because an unmask record cancels
  the mask (`_getMaskAtom`) and the tool would otherwise silently fail its
  stated purpose — the worst outcome for an LLM-readable contract. A covering
  **wildcard** unmask entry is never removed (it covers future packages): it
  gates the package with `covered_by_wildcard` instead, directing the operator
  to resolve it first — the same wildcard policy the keyword tools use.
  `already_masked` packages get the cleanup too, so the end state is always
  "one exact mask record, no exact unmask record."
- `unmask_package(packages)`: writes the canonical unmask entry **and removes
  the atoms' mask records**, so no contradictory record survives. The entry is
  recorded **unconditionally** — the tool cannot see profile masks without
  live evaluation (which this file-faithful shape avoids), and the entry is
  exactly the mechanism that overrides a profile mask (the hyprland case on
  this host). For a package nothing masks, the entry is inert and idempotent;
  that noise is the honest price of never evaluating. A covering **wildcard
  mask** does not gate: the entry legitimately overrides it for that one
  package. `already_present` packages get the cleanup too.

Removing cross-family records is the de facto counterpart of the missing
`remove_unmask`/`remove_mask` tools: the pair is the complete surface, and a
reason replacement is the `unmask_package` → `mask_package` round trip, which
converges because each step's cleanup undoes what the previous step recorded.

Alternatives considered:

- **Four file-faithful tools (`add_mask`/`remove_mask`/`add_unmask`/list)** —
  rejected by the product decision for this change: the surface grew and
  `add_mask` had to double as the unmask removal (no `remove_unmask` existed).
- **`mask_package` refuses when an unmask record covers the atom** — rejected:
  with no removal tool the client would have no way to proceed, a dead end.
- **`unmask_package` evaluates first (only write the entry when a mask
  remains)** — rejected: live Portage evaluation in the write path, plus the
  bare-atom-to-version ambiguity; the unconditional entry is simpler and always
  correct.

### 6. Negative atoms are refused, never written

`-category/package` is a valid user-`package.mask` form (Portage's user-level
mask removal, stacked last), but the tools never write one and refuse it as
input with `negative_atom_unsupported` — a dedicated status, not `invalid_atom`,
because the form parses under the loader's flags and the refusal is policy, the
same distinction as `category_wildcard_unsupported`. The reason directs the
client to the two supported tools.

### 7. Consolidation and migration are family-agnostic; the families migrate independently

The one-record-per-package invariant, the consolidation source reporting
(`consolidated_from`), and the crash-safe file→directory migration (hidden
temporary backup, verification, orphan recovery on the next write) are the
keyword machinery applied per family, lifted into `config_files.py` (decision
2). The mask and unmask families migrate **independently**: an `unmask_package`
call on a file-form `package.unmask` migrates that family and leaves
`package.mask` untouched, and vice versa. Wildcard lines in a file being
migrated block the whole conversion (`migration_blocked_by_wildcards`, nothing
mutated), naming every offending line.

### 8. Covering wildcard gates: three behaviours, one status

`covered_by_wildcard` fires per package, before any file is touched for it,
when a covering wildcard record would make the operation a no-op or leave it
ineffective: a covering wildcard **mask** gates `mask_package` (already masked)
and a covering wildcard **unmask** gates both tools (it cancels a mask that
`mask_package` cannot remove; it makes an `unmask_package` entry redundant). A
covering wildcard mask does NOT gate `unmask_package` — the entry overrides it
for that package, which is the override semantics working as designed. The
reason texts instruct the client to consult the operator before converting
wildcards: a `dev-libs/*` record covers packages a per-package list cannot
enumerate — a human decision (the QEMU fixtures make exactly this trade-off
deliberately, as in the keyword change).

### 9. `masking_reasons` reuses the existing lookup and the promoted phrasing helper

`VersionInfo` gains `masking_reasons: tuple[str, ...]`, filled in the same
version builder that already computes `masked`: the raw `getmaskingstatus`
reasons (trap 3) are phrased through a helper promoted from `portage_read.py`'s
private `_phrase_reasons` (refactored to return a list; the dependencies tool's
joined string becomes a join over it). `masked` stays `bool(raw reasons)` — the
two agree by construction, the list empty exactly when `masked` is false. No new
Portage call: the lookup already runs per version. The phrasing vocabulary is the
existing one (`package.mask`, unaccepted testing keyword, explicitly masked
keyword, no keyword for this host's architecture, LICENSE/PROPERTIES/RESTRICT/EAPI
passed through); the `package.mask` label does not attribute a user or profile
source. The fields are additive; `architectures`, `configured_keywords`,
`effective_keywords`, and `masked` are unchanged. The tool stays read-only — no
migration trigger.

### 10. Statuses and response shape follow the mutation contract

The mutation contract follows `package_sets`/`package_keywords`: top-level
`status`/`reason` plus per-package `applied`/`rejected`. Call-level statuses:
`ok`, `empty_parameter`, `migration_blocked_by_wildcards`. Per-package
statuses/reasons: `invalid_atom`, `category_wildcard_unsupported`,
`negative_atom_unsupported`, `covered_by_wildcard`. There is no `not_found`:
each write tool always records its own entry for a valid, un-gated package.
Per-package result detail: `added`, `already_masked`/`already_present`,
`removed_mask`/`removed_unmask` (the cross-family cleanup, with file and line),
`consolidated_from` — every field present, empty where N/A, so clients parse one
shape for every outcome. Every reason is a full English sentence that states
what happened and names the next call; the vocabulary is fixed in the handler
docstrings so prompt review has a single source.

### 11. Concurrency

Scan-modify-write runs under the module lock (one hold per call). No Portage
database lock is taken — configuration files are not the package database. The
cleanup removal and the canonical write are separate atomic `os.replace`s under
the one lock hold; cross-file partial success is possible and reported per
package, and the operations are idempotent, so a retry converges. Concurrent
`emerge` reads see whole files: every write is atomic, never an in-place edit.

## Risks / Trade-offs

- [Extracting `config_files.py` touches shipped keyword code] → the refactor is
  a pure move of already-pure logic; the existing keyword unit and integration
  tests are the safety net and must stay green before the masking adapter lands.
- [`mask_package`/`unmask_package` delete records of the opposite family] →
  the product decision confirmed in exploration; each removal is reported with
  file+line provenance and is reversible by the opposite tool, and the round
  trip converges; wildcards are never deleted, only gated.
- [`unmask_package` writes an inert entry for packages nothing masks] →
  accepted noise (decision 5): the honest price of never evaluating; the entry
  is idempotent and documents intent.
- [Exact-atom matching misses semantic overlap (`cat/pkg` vs `=cat/pkg-1.0`)] →
  accepted limitation (product decision, same as keywords); the covering gate
  handles the category case; the spec pins exact matching.
- [Multiple atomic writes without a cross-file transaction] → per-file
  atomicity plus idempotent operations make retry converge; results report per
  package.
- [Migration crash window — the path briefly exists as neither a complete file
  nor directory] → hidden temporary backup plus orphan recovery on the next
  write, exercised by unit tests with injected failures and the QEMU run; the
  two families migrate independently so a half-migrated `package.mask` never
  blocks `package.unmask`.
- [`masking_reasons` phrasing diverges from Portage internals] → it reuses the
  already-shipped `_phrase_reasons` vocabulary rather than a new formula, so
  the risk is the existing one; the field is additive, so a correction before
  archive changes no other contract.

## Migration Plan

1. Extract `config_files.py` from `portage_keywords.py` (pure move); keyword
   tests green.
2. Masking adapter (`portage_masks.py`) + handler (`package_masks.py`) + the
   `masking_reasons` field; boundary audit sanctions the seventh file; unit
   tests with injected fakes (no Portage).
3. Integration tests in `tests/integration` and QEMU: both families' directory
   and single-file forms, migration, consolidation, the wildcard and
   negative-atom gates, and the cross-family cleanup; QEMU fixtures provision
   `package.mask` and `package.unmask` (a single-file case with a wildcard line
   to exercise `migration_blocked_by_wildcards`).
4. `tests/prompts/` review for the three tools and the altered
   `inspect_package` contract; `make check` green after the last task.

Rollback: the tools are additive and the edits are line-level with recorded
provenance (`consolidated_from`, removed records), so no configuration content
is silently lost; the migration backup is removed only after verified
preservation. The `config_files.py` extraction is a pure move — reverting it
restores the keyword module without behavior change.