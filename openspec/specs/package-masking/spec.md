# package-masking Specification

## Purpose

Management of the host's per-package masking configuration: `mask_package`
records mask entries with reasons in `/etc/portage/package.mask` and removes
the unmask entries that would cancel them; `unmask_package` removes mask
records and records override entries in `/etc/portage/package.unmask`;
`list_configured_masks` reports what is configured — giving an LLM client
control over which packages Portage refuses to install on this host.

## Requirements

### Requirement: mask_package records a mask entry and removes cancelling unmask records

The server SHALL provide a `mask_package` tool taking package atoms and one
shared free-text `reason`, writing a bare-atom entry per package in
`/etc/portage/package.mask/<category>`, created when absent, with the
reason as a trailing comment. For each applied package it SHALL remove the
exact-atom unmask records from `/etc/portage/package.unmask` so the mask
takes effect. A package whose atom already carries a mask record SHALL be
reported `already_masked` with its reason unchanged.

#### Scenario: A package without configuration is recorded

- **WHEN** a client calls `mask_package` for `category/package` with a reason
  and no existing record
- **THEN** the canonical category file carries one record for the atom — a
  bare atom with the reason as a trailing comment
- **AND** the result reports the record as added

#### Scenario: An unmask record is removed to activate the mask

- **WHEN** `mask_package` targets an atom that carries an exact unmask record
- **THEN** the unmask record is removed and its file and line are reported
- **AND** the mask record is written

#### Scenario: An existing record is reported, not duplicated

- **WHEN** the atom already carries a mask record with a different reason
- **THEN** the result reports the atom as `already_masked`
- **AND** the existing reason is preserved exactly once

#### Scenario: already_masked packages get the cleanup too

- **WHEN** the atom already carries a mask record and also an exact unmask record
- **THEN** the result reports `already_masked`
- **AND** the unmask record is removed

#### Scenario: The reason is shared by the batch

- **WHEN** a client masks two packages in one call
- **THEN** both records carry the same reason

### Requirement: unmask_package records an override entry and removes mask records

The server SHALL provide an `unmask_package` tool that takes a list of package
atoms, recording an unmask entry for each in
`/etc/portage/package.unmask/<category>`, creating the directory and file when
absent. It SHALL remove the atoms' mask records from
`/etc/portage/package.mask`. An unmask entry overrides matching masks at any
level, making the package installable. A package whose atom already carries an
exact unmask entry SHALL be reported `already_present`.

#### Scenario: An override entry is recorded

- **WHEN** a client calls `unmask_package` for `category/package` with no existing unmask entry
- **THEN** the canonical unmask category file carries the atom
- **AND** the result reports the entry as added

#### Scenario: A mask record is removed with provenance

- **WHEN** `unmask_package` targets an atom that carries a mask record
- **THEN** the mask record is removed and its file and line are reported
- **AND** the unmask entry is recorded

#### Scenario: A profile-masked package becomes installable

- **WHEN** the package is masked by a repository profile and `unmask_package` records an entry
- **THEN** the entry overrides the profile mask
- **AND** the result reports the entry as added

#### Scenario: An existing entry is not duplicated

- **WHEN** the atom already carries an exact unmask entry
- **THEN** the result reports it as `already_present`

#### Scenario: already_present packages get the cleanup too

- **WHEN** the atom already carries an unmask entry and also a mask record
- **THEN** the result reports `already_present`
- **AND** the mask record is removed

### Requirement: Package atoms are validated per package with partial application

Both write tools SHALL validate each package atom against the atom forms
Portage's mask-configuration loader accepts — plain `category/package`,
version-pinned `=category/package-version`, and operator atoms — and apply the
call partially: every valid atom proceeds, and every invalid atom is reported
as `invalid_atom` with a reason. One invalid atom SHALL NOT block the other
atoms.

#### Scenario: A mixed batch applies partially

- **WHEN** a client calls `mask_package` with one invalid atom and one valid atom
- **THEN** the result applies the valid atom
- **AND** reports the invalid atom as `invalid_atom` with a reason

### Requirement: Wildcard and negative-atom inputs are refused per package

Both write tools SHALL refuse category wildcards (`category/*`) and the global
wildcard (`*/*`) in the packages list with `category_wildcard_unsupported`, the
reason directing per-package calls. They SHALL refuse negative atoms
(`-category/package`, Portage's user-level mask removals) with
`negative_atom_unsupported`, the reason directing the client to `mask_package`
and `unmask_package`. A refusal SHALL NOT block the other packages of the batch.

#### Scenario: A category wildcard is refused with guidance

- **WHEN** `mask_package` receives `dev-libs/*` among the packages
- **THEN** the result reports that entry as `category_wildcard_unsupported`
- **AND** the reason directs per-package calls
- **AND** the other packages of the batch are applied

#### Scenario: A negative atom is refused with guidance

- **WHEN** `unmask_package` receives `-dev-libs/openssl` among the packages
- **THEN** the result reports that entry as `negative_atom_unsupported`
- **AND** the reason names `mask_package` and `unmask_package` as the supported ways

### Requirement: An empty packages or reason parameter is rejected

Both write tools SHALL reject a call whose `packages` list is empty with
`empty_parameter` naming `packages`, and `mask_package` SHALL reject an empty or
whitespace-only `reason` with `empty_parameter` naming `reason`. No configuration
file SHALL be modified on such a call.

#### Scenario: An empty packages list is rejected

- **WHEN** a client calls `unmask_package` with an empty packages list
- **THEN** the result reports `empty_parameter` naming `packages`
- **AND** no configuration file is modified

#### Scenario: An empty reason is rejected

- **WHEN** a client calls `mask_package` with an empty reason
- **THEN** the result reports `empty_parameter` naming `reason`
- **AND** no configuration file is modified

### Requirement: Lines the loader does not read are invisible and left untouched

Portage reads both mask families line by line: a line is a record only when
the atom stands alone — a trailing comment is stripped by the loader, free
text after the atom makes the line an invalid atom Portage ignores. The tools
SHALL treat such lines as invisible: never listed, never counted as an
existing record, never removed, consolidated, or rewritten — they stay in
their file byte-for-byte for the operator.

#### Scenario: A trailing-text line is not listed

- **WHEN** a mask file carries `dev-libs/openssl broken by hand` and the listing tool runs
- **THEN** the result does not report that line as a record

#### Scenario: A trailing-text line does not make a package already_masked

- **WHEN** a mask file carries `dev-libs/openssl broken by hand` and `mask_package` targets `dev-libs/openssl`
- **THEN** the result reports the record as added
- **AND** the hand-written line remains in the file, untouched, beside the new valid record

#### Scenario: Cleanup does not touch an invisible line

- **WHEN** `unmask_package` targets an atom whose only mask line carries trailing text
- **THEN** the result reports the unmask entry as added and removes no mask record
- **AND** the invisible line remains in its file

### Requirement: Covering wildcard records gate the operation

A wildcard record matching a targeted atom SHALL gate that package with
`covered_by_wildcard`, naming the record's file, when the operation would be a
no-op or ineffective. `mask_package` gates on a covering wildcard mask or unmask;
`unmask_package` gates on a covering wildcard unmask but NOT a covering wildcard
mask — the recorded entry overrides it. The gate applies before any file is
touched for that package.

#### Scenario: A wildcard mask gates mask_package as redundant

- **WHEN** `package.mask` carries `dev-libs/*` and `mask_package` targets `dev-libs/openssl`
- **THEN** the result reports the atom as `covered_by_wildcard` naming the file
- **AND** no record is written for it

#### Scenario: A wildcard unmask gates mask_package as cancelling

- **WHEN** `package.unmask` carries `dev-libs/*` and `mask_package` targets `dev-libs/openssl`
- **THEN** the result reports `covered_by_wildcard`
- **AND** the reason states the exact mask would be cancelled and the wildcard is never removed

#### Scenario: A wildcard unmask gates unmask_package as redundant

- **WHEN** `package.unmask` carries `dev-libs/*` and `unmask_package` targets `dev-libs/openssl`
- **THEN** the result reports `covered_by_wildcard` naming the file
- **AND** no entry is written for it

#### Scenario: A wildcard mask does not gate unmask_package

- **WHEN** `package.mask` carries `dev-libs/*` and `unmask_package` targets `dev-libs/openssl`
- **THEN** the unmask entry is recorded
- **AND** the result states that the entry overrides the wildcard for that package

### Requirement: One configuration record per package is maintained automatically

After any successful write, each targeted atom SHALL carry at most one
configuration record, in its canonical `<family>/<category>` file. Records for
the same atom in other files of the same family SHALL be consolidated into it and
removed from their location, reported under `consolidated_from` with file and
line. Matching is by exact atom string only — wildcards are never merged or
moved; when several records exist, the first in scan order survives.

#### Scenario: Scattered records are consolidated

- **WHEN** an atom has records in two files of its family and a write targets it
- **THEN** one record remains in the canonical category file
- **AND** the result reports the source files under `consolidated_from`

#### Scenario: A record in an arbitrarily-named file consolidates

- **WHEN** the atom's only record sits in a file not named after its category
- **THEN** the record moves into the canonical category file
- **AND** `consolidated_from` reports the original file and line

#### Scenario: A non-covering wildcard is untouched

- **WHEN** the family carries `dev-libs/*` and a write targets an atom of another category
- **THEN** the wildcard record is neither consolidated nor modified

### Requirement: Single-file configuration is migrated to the directory form on write

When the targeted family's configuration path is a single file, the first write
operation SHALL migrate it into a directory with the lines split into
per-category files, crash-safe: the original is kept as a hidden temporary backup
until the split content is verified, then removed; orphaned comments and
unparseable lines land in `_unclassified_`; an interrupted migration is completed
or rolled back by the next write. Reads never migrate. The two families migrate
independently of each other.

#### Scenario: A single-file mask configuration migrates

- **WHEN** `/etc/portage/package.mask` is a file and `mask_package` is called
- **THEN** the directory form exists carrying the migrated lines
- **AND** every original atom and comment line is preserved

#### Scenario: A failed migration preserves the original

- **WHEN** the migration fails midway
- **THEN** the original file remains readable with its content intact
- **AND** the next write operation completes or rolls back the migration

#### Scenario: The unmask family migrates independently

- **WHEN** `package.unmask` is a file and `unmask_package` is called
- **THEN** the unmask family migrates
- **AND** `package.mask` is untouched

### Requirement: Wildcard records block migration

When the single-file configuration carries `category/*` or `*/*` lines, a write
operation SHALL report `migration_blocked_by_wildcards` naming every offending
line, SHALL NOT migrate or write anything, and SHALL leave the file untouched. The
reason SHALL state that wildcard records are not supported and direct the operator
to replace them with per-package records first.

#### Scenario: Migration is blocked by a wildcard line

- **WHEN** the mask configuration is a single file containing `dev-ruby/* some reason`
  and a client calls `mask_package`
- **THEN** the result reports `migration_blocked_by_wildcards` naming the offending line
- **AND** no file is created, moved, or modified

### Requirement: list_configured_masks reports the configured records

The server SHALL provide a `list_configured_masks` tool reporting every record of
both families — `/etc/portage/package.mask` and `/etc/portage/package.unmask` — in
the single-file and directory forms: each mask entry with its atom and reason —
the trailing comment's text, empty for a bare record — each unmask entry with its
atom, in scan order, in full. Only records the loader reads are listed. An absent
or empty configuration SHALL succeed with empty lists; the tool SHALL be
read-only.

#### Scenario: All records are listed

- **WHEN** a client calls the tool without a filter
- **THEN** the result lists every mask and unmask record with its atom and reason

#### Scenario: The single-file form is listed too

- **WHEN** a family's configuration is a single file
- **THEN** the tool lists its records and leaves the file untouched

#### Scenario: No configuration is a successful empty result

- **WHEN** both family paths are absent
- **THEN** the tool succeeds with empty lists

### Requirement: The listing tool's atom filter accepts configuration-entry forms

The `list_configured_masks` filter SHALL accept the configuration-entry forms:
omitted or `*/*` lists all records, `category/*` lists the records of that
category, and an exact atom lists that atom's records — in both families. A filter
outside the grammar SHALL report `invalid_atom` with a reason.

#### Scenario: A category filter narrows the list

- **WHEN** the filter is `dev-libs/*`
- **THEN** the result lists only records whose atom belongs to `dev-libs`

#### Scenario: An exact atom filter narrows the list

- **WHEN** the filter is a package atom
- **THEN** the result lists only that atom's records

#### Scenario: An invalid filter is rejected

- **WHEN** the filter is not a configuration-entry atom form
- **THEN** the result reports `invalid_atom` with a reason

### Requirement: Global masking configuration is never modified

The write tools SHALL NOT modify global masking — profile files, `make.conf`, or
any Portage configuration outside the two user configuration families. Consolidation
SHALL only remove records from other files within the same family, and each tool's
cleanup SHALL only remove exact-atom records within the opposite family.

#### Scenario: A successful write leaves everything else alone

- **WHEN** `mask_package` succeeds
- **THEN** the only modified files are within `/etc/portage/package.mask` and
  `/etc/portage/package.unmask`

### Requirement: Write tools record mutations in the session journal

Every successful masking write tool SHALL record its mutation in the session
journal, carrying the request and the resulting payload, consistent with the
other configuration write tools. A write without an active session SHALL be
refused with `no_active_session` and SHALL NOT modify the configuration.

#### Scenario: A write is journaled

- **WHEN** `mask_package` or `unmask_package` succeeds within an active
  session
- **THEN** the session journal carries the mutation with its request and
  payload

#### Scenario: A write without a session is refused

- **WHEN** a client calls a masking write tool with no active session
- **THEN** the result reports `no_active_session`
- **AND** no configuration file is modified
