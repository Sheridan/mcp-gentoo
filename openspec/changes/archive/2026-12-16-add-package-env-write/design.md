# Design

## Context

See proposal.md and the `package-env` spec delta for the required behavior. This
change adds the write side to the `package-env` capability that
`add-package-env-read` created — the `portage_env.py` adapter, the
`config_files.py` machinery, and the ADR 0028 boundary are already in place. The
loader facts are trap 62 in `docs/portage-api-traps.md`:

- `package.env` loads through `grabdict_package`, which merges a same-atom record
  across every file that names it; the merged records land in
  `settings._penvdict`; a `*/*` record is folded into the global conf and never
  reaches `_penvdict`.
- A record naming a missing env file produces only a silent `writemsg` — Portage
  never fails on a dangling reference, so a write that created one would be
  silently broken. Env names are relative to `/etc/portage/env`.
- `config_files.py` provides the loader-view scanner, the injected-validator
  judge, the `_FilePlan` line surgery, the atomic tempfile + `os.replace` writer,
  and the crash-safe file→directory migration with orphan recovery.

## Goals / Non-Goals

**Goals:**

- `add_package_env` and `remove_package_env`, inheriting every family invariant:
  partial application, wildcard and USE-bracket refusal, one-record
  consolidation, single-file→directory migration, atomic writes, session journal.
- The scoped, guarded orphan-env-file deletion ADR 0028 commits to.

**Non-Goals:**

- No env-file content editing (the file tools own it); no `*/*` record creation;
  no per-package USE resolution (the `inspect_package` `envs` field is a separate
  change and does not resolve USE either).

## Decisions

### 1. Wildcards are refused, reusing the shared judge

Both write tools refuse a category wildcard (`cat/*`) and the global wildcard
(`*/*`) with `category_wildcard_unsupported`, via the shared
`config_files.judge_input_atom` unchanged. Env joins keywords/masks/use under the
same "no wildcards in write tools" rule — the maintainer saw no use case for
assigning a whole category at once and wants the policy smooth. The read tools
still report wildcard records the host already carries; the refusal is a write-side
input policy, not a read filter. Alternative considered: allow `cat/*` — rejected
(no concrete use case; it would be the sole exception to a project-wide rule).

### 2. `add` appends and dedupes; the env list order is the application order

New env names append to an atom's existing record list; an env name already
present is `already_present` with no reordering. The stored order is Portage's
application order within a record (env files apply in list order, last wins a
scalar), so the tool preserves what the operator wrote and only grows the tail.
`remove` with `envs` omitted detaches from every env; an emptied record is
removed, never left as an empty line.

### 3. A missing env file is created empty and the result says so

A named env file absent from `/etc/portage/env` is created empty (parents
included), the mapping is written, and the result reports that the file was
created and still needs configuring — turning Portage's silent dangling warning
into an actionable status. An existing file's content is never touched.
Alternative rejected: hard-refusing a missing file (the maintainer chose
create-plus-remind — one call, no failure on a file the operator is about to
write).

### 4. Orphan env-file deletion is scoped, guarded, and reported

`remove_package_env` deletes an env file only when the removal leaves it
referenced by no record — counting every record including hand-written `cat/*`
and `*/*` — and only when this call orphaned it (a file already orphaned before
the call is left for the operator; `list_configured_envs` flags it). Deletion is
confined to regular files under `/etc/portage/env`, resolves no symlink escape,
and every deleted path is reported. This is the first config-family operation
that deletes a file, so ADR 0028 records the single-writer and scoped-deletion
commitments and the boundary audit enforces them. Alternatives rejected:
report-without-delete (the maintainer chose cleanup); an unscoped sweep (would
delete content the operator may reuse).

### 5. Env names are validated for filesystem safety

A refused env name: contains whitespace (the loader is whitespace-delimited, so a
space would split the record), is an absolute path, or carries a `..` component.
A safe name is relative to `/etc/portage/env`, subdirectories allowed. Validation
runs before any file is created or the record written.

### 6. Consolidation, migration, and the journal are inherited

One record per atom is maintained: scattered records for the same atom
consolidate into the canonical `<category>` file, reported under
`consolidated_from`; wildcards are never merged or moved. A single-file
`package.env` migrates crash-safe to the directory form on first write; a
wildcard line blocks the migration (`migration_blocked_by_wildcards`). Every
successful write records its mutation in the session journal; a write without an
active session is refused `no_active_session`. All inherit their
keywords/masking/use-family semantics unchanged.

## Risks / Trade-offs

- [Orphan deletion removes content the operator still wants] → scoped to the
  current call, guarded (regular file, containment, no symlink escape), reported;
  pre-existing orphans are flagged by `list_configured_envs`, never deleted.
- [`add` creates an empty env file the operator forgets to fill] → the result
  reports the file was created and needs configuring; `list_configured_envs`
  keeps dangling/orphan visibility.
- [A write leaves `package.env` and the env directory inconsistent] → the plan
  writes each touched file atomically after the batch is planned; cross-file
  partial success is possible and reported per package; operations are
  idempotent, so a retry converges.
- [Consolidation moves records the operator scattered] → family precedent:
  exact-atom records consolidate with `consolidated_from` provenance; wildcards
  are never touched; the result says where everything went.

## Migration Plan

No data migration ships. A single-file `package.env` converts to the directory
form on first write through the inherited crash-safe mechanism; wildcard lines
block the conversion untouched. Rollback: every edit is an atomic file
replacement of configuration the operator owns; `consolidated_from` provenance
says where a record moved; orphan deletions are reported by path.