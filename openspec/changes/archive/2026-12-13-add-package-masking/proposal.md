# Proposal

## Why

The server manages keyword acceptance (`add-package-keywords`) but knows
nothing about the host's package masking: an LLM client cannot mask a
package, cannot make a profile-masked package installable again, and cannot
see what is configured in `/etc/portage/package.mask` and
`/etc/portage/package.unmask`. The `emerge` CLI has no command that edits
this configuration — it is hand-written file data, so the gap cannot be
closed by delegating to a subprocess either. The keywords design explicitly
deferred this ("masking observation or interpretation" and "managing
`package.unmask`" were its non-goals), and `inspect_package` already
computes masking reasons per version but exposes only the `masked` boolean.
Masking management is the natural next write capability in the same
configuration family. This change introduces spec-level behavior: a new
capability plus a modification to package-inspection.

## What Changes

- Add three MCP tools — a symmetric write pair plus a read-only listing:
  - `mask_package(packages, reason)` — records a mask entry for each package
    atom in `/etc/portage/package.mask/<category>`, each a bare atom carrying
    the call's free-text reason as a trailing comment (required, shared by
    the batch) — the only line form Portage's loader reads; and removes the
    packages' exact-atom unmask entries from `/etc/portage/package.unmask`,
    so a recorded mask always takes effect instead of being silently
    cancelled. A covering wildcard unmask entry gates the package with
    `covered_by_wildcard` rather than being removed.
  - `unmask_package(packages)` — removes the packages' mask records and
    records an unmask entry for each atom in
    `/etc/portage/package.unmask/<category>`. An unmask entry overrides
    matching masks at any level — repository profiles, user profiles, and
    the user's own mask records — so the tool also makes profile-masked
    packages installable; it succeeds for packages the user configuration
    does not mask, the entry being the override mechanism for masks the
    tool cannot evaluate.
  - `list_configured_masks(atom)` — read-only overview of both families in
    the single-file and directory forms, with an optional atom filter that
    accepts the wildcard forms (`cat/*`, `*/*`); never mutates.
- Each write tool is the inverse of the other and guarantees its own end
  state: a package it applied is masked by exactly one canonical mask record
  with no exact unmask entry (`mask_package`), or carries an unmask entry
  with no mask record (`unmask_package`). Cross-family records are removed
  with file+line provenance; covering wildcard records are never removed or
  moved — they gate.
- Enforce the write invariants mirrored from `package-keywords`: **one
  configuration record per package** in the canonical `<family>/<category>`
  file of each family; records of the targeted atoms scattered across other
  files are consolidated automatically (exact-atom matching only); the
  single-file form is migrated to the directory form on any record-creating
  write, crash-safe (cross-family removals work on both forms and never
  trigger a migration); wildcard lines in the file block the migration
  (`migration_blocked_by_wildcards`, nothing is mutated).
- Refuse wildcards as tool input: `cat/*` or `*/*` in `packages` reports
  `category_wildcard_unsupported` per package with per-package guidance.
  Negative atoms (`-category/package`, Portage's user-level mask removals)
  are refused with `negative_atom_unsupported`, directing the client to the
  two supported tools. Invalid atoms report `invalid_atom` with partial
  application, as in `add_keywords`.
- Idempotent semantics: an atom that already carries a mask record is
  reported as `already_masked` and its reason is left untouched — replacing
  a reason is the `unmask_package` then `mask_package` round trip, and both
  tools' cleanup steps undo what the previous step recorded, so the round
  trip converges. An existing unmask entry reports `already_present`.
  Neither write tool has a `not_found` outcome: each always records its own
  entry for a valid, un-gated package.
- Extend `inspect_package` (package-inspection): every version entry gains
  `masking_reasons` — the `getmaskingstatus` reasons for that version,
  phrased for LLM clients through the vocabulary the dependencies tool
  already uses (the existing phrasing helper promoted to a shared
  adapter-level function). This makes the mechanism behind the `masked`
  boolean visible — `package.mask` versus a keyword requirement versus
  LICENSE — and tells the client which masking tool applies. The existing
  `masked`, `architectures`, `configured_keywords`, and
  `effective_keywords` fields are unchanged.
- Every reason text is a full English instruction for the LLM client: what
  happened, the provenance of each removed record, and the next call. The
  write path performs no live Portage evaluation — reasons never assert
  masking state the tools have not read from a file.
- Never touch profiles, `make.conf`, or `ACCEPT_KEYWORDS`: every write
  lands in the two user configuration families; global masking and keyword
  acceptance stay the administrator's job.

## Capabilities

### New Capabilities

- `package-masking`: management of the host's per-package masking
  configuration — `mask_package` records mask entries with required reasons
  and clears the unmask entries that would cancel them; `unmask_package`
  removes mask records and records the profile-override entries in
  `/etc/portage/package.unmask`; `list_configured_masks` reports the
  configured records. Partial application with instruction statuses,
  one-record-per-package consolidation, single-file-to-directory migration
  for both families, and wildcard/negative-atom gates.

### Modified Capabilities

- `package-inspection`: the `inspect_package` version entries gain one new
  field — `masking_reasons` — beside the existing `masked` boolean.
  Additive response field; every existing requirement is unchanged.

## Impact

- **Code**: new handler module `src/mcp_gentoo/package_masks.py` and
  adapter `src/mcp_gentoo/portage_masks.py`, registered in `server.py`
  like the existing capabilities; `tests/unit/test_portage_boundary.py`
  sanctions the adapter as the seventh file. The configuration-file
  machinery of `portage_keywords.py` (line scanner with file+line
  provenance, atom validation, crash-safe file→directory migration with
  orphan recovery, atomic writes, line surgery) is extracted into a shared
  pure module used by both adapters, so the two families cannot drift in
  their crash-safe protocol. `portage_read.py`/`package_info.py` gain the
  `masking_reasons` field, fed from the masking lookup that already runs
  for `masked` — no new Portage call. A `tests/prompts/` review task
  covers the three new tools and the altered `inspect_package` contract.
- **Host state**: the first capability that writes
  `/etc/portage/package.mask` and `/etc/portage/package.unmask`, including
  removing cross-family records the opposite tool would otherwise cancel.
  The daemon runs as root, matching the package-sets and keywords
  precedent; no new credential, scope, or confirmation step is introduced.
- **Conventions touched**: Portage access (ADR 0003 typed-facade boundary —
  the adapter audit test); the write boundary follows the ADR 0009
  precedent (direct atomic file I/O for configuration data, never the
  emerge subprocess) — no new ADR is needed, the change applies the
  existing decision to a new configuration family; logging unchanged
  (stderr-only, debug entries for the write operations); docs gain a page
  (`docs/package-masking.md`) and an api-reference entry; packaging,
  deployment, and secrets unaffected.
- **Environment constraints verified on the target host (Gentoo, Portage
  3.0.83-r1)**:
  - `MaskManager`
    (`portage/package/ebuild/_config/MaskManager.py`) loads the user's
    `package.mask` and `package.unmask` through `grabfile_package(
    recursive=1, allow_wildcard=True, allow_repo=True, verify_eapi=False)`
    — wildcard atoms (`cat/*`, `*/*`) and `::repo` suffixes are
    first-class configuration-entry forms, the same grammar as the keyword
    files;
  - mask stacking runs repo profiles → user profiles → user
    `package.mask` with `incremental=1`; only the user's `package.mask`
    may carry negative `-atom` removals (stacked last, cancelling masks
    from any level); `_getMaskAtom` cancels a matching mask whenever any
    unmask atom matches — `package.unmask` overrides profile masks and the
    user's own `package.mask` alike;
  - the mask loader reads **bare atoms only**: `grabfile` strips every field
    from the first `#` on and `grabfile_package` hands the whole
    comment-stripped line to `Atom`, so free text after an atom makes the
    record invalid and Portage ignores it — a reason can only live in a
    trailing comment (verified empirically on Portage 3.0.83-r1; the
    repository's `profiles/package.mask` carries zero trailing-text lines,
    reasons living in comment blocks per its contribution rules, and the
    host's user files are bare atoms); neither family has a legacy name, so
    no drain is needed;
  - the host's `/etc/portage/package.mask` is a directory whose file names
    are conventions, not Portage requirements (`haskell-temp` carries
    `=dev-lang/rust-1.95.0` with no reason); `/etc/portage/package.unmask`
    is a directory of six category files carrying bare atoms (hyprland
    packages — pure profile unmask, no matching mask records: the exact
    case `unmask_package` must handle without live evaluation);
  - `inspect_package`'s `masked` is `bool(getmaskingstatus reasons)` — any
    reason counts and the mechanism is invisible to the client;
    `_phrase_reasons` in `portage_read.py` already phrases these reasons
    for the dependencies tool's `all_versions_masked` report;
  - the QEMU environment provisions neither family yet — integration
    fixtures will create both forms (directory plus a single-file case
    with a wildcard line to exercise the migration gate).
- **No breaking changes**: the `inspect_package` response only gains a
  field; no dependency, packaging, or deployment changes.