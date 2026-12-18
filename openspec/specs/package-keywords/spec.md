# package-keywords Specification

## Purpose

Management of the host's per-package keyword (stability) configuration:
accepting and withdrawing keyword tokens such as `amd64`, `~amd64`, and `**`
in `/etc/portage/package.accept_keywords`, keeping one configuration record
per package, consolidating scattered and legacy records, migrating the
single-file form, and listing what is configured.

## Requirements

### Requirement: add_keywords accepts keyword tokens for a package

The server SHALL provide an `add_keywords` tool that takes a list of package
atoms and a list of keyword tokens and writes the tokens into the host's
keyword configuration: one record per package in
`/etc/portage/package.accept_keywords/<category>`, creating the directory and
the file when absent. Tokens a record already carries SHALL be reported as
`already_present` rather than duplicated; tokens newly recorded SHALL be
reported as `added`.

#### Scenario: A package without configuration is recorded

- **WHEN** a client calls `add_keywords` for `category/package` with a token no existing record carries
- **THEN** the canonical category file carries one record for the atom with that token
- **AND** the result reports the token as `added`

#### Scenario: Tokens are appended to the existing record

- **WHEN** the atom already has a record carrying other tokens
- **THEN** the new tokens are appended to that record's line
- **AND** the result reports `added` for the new tokens

#### Scenario: Already-recorded tokens are not duplicated

- **WHEN** a requested token is already recorded for the atom
- **THEN** the result reports it as `already_present`
- **AND** the configuration carries the token exactly once for that atom

### Requirement: remove_keywords withdraws named tokens and preserves the rest

The server SHALL provide a `remove_keywords` tool that removes exactly the
named tokens from the targeted package's configuration records, preserving
every other token on the line. A record left without tokens SHALL be removed,
returning the package to its tree-defined keywords. An atom with no
configured record, or whose records carry none of the requested tokens,
SHALL report `not_found`, its reason naming the case. Removal SHALL apply
partially: one atom's failure SHALL NOT block another.

#### Scenario: Partial removal preserves the remainder

- **WHEN** a record carries `~amd64` and `~x86` and the client removes `~amd64`
- **THEN** the record remains carrying `~x86`
- **AND** the result reports `~amd64` as `removed`

#### Scenario: Last token removes the record

- **WHEN** the removal empties the atom's record
- **THEN** the record is removed from its configuration file
- **AND** the result reports the tokens as `removed`

#### Scenario: Unconfigured atom reports not_found

- **WHEN** the client removes tokens for an atom with no configuration record anywhere
- **THEN** the result reports that atom as `not_found`
- **AND** no file is modified for it

#### Scenario: Records without the tokens report not_found

- **WHEN** the client removes tokens for an atom whose configured records
  exist but carry none of the requested tokens
- **THEN** the result reports that atom as `not_found` with a reason stating
  that the records carry none of the requested tokens
- **AND** no file is modified for it

### Requirement: Keyword tokens are validated call-level before any write

Both write tools SHALL validate every keyword token against the keyword
grammar — `**` or an architecture name with an optional `~` prefix. When any
token is invalid, the entire call SHALL be rejected with `invalid_keyword`
and a reason stating the valid forms, and no configuration file SHALL be
modified.

#### Scenario: An invalid token rejects the whole call

- **WHEN** a client calls `add_keywords` with a token list containing an invalid token
- **THEN** the result reports `invalid_keyword` naming the invalid token
- **AND** the reason states the valid keyword forms
- **AND** no configuration file is modified

### Requirement: An empty packages or keywords parameter is rejected

Both write tools SHALL reject a call whose `packages` or `keywords` list is
empty with `empty_parameter`, naming the empty parameter in the reason, and
no configuration file SHALL be modified.

#### Scenario: An empty packages list is rejected

- **WHEN** a client calls `add_keywords` with an empty packages list
- **THEN** the result reports `empty_parameter` naming `packages`
- **AND** no configuration file is modified

#### Scenario: An empty keywords list is rejected

- **WHEN** a client calls `remove_keywords` with an empty keywords list
- **THEN** the result reports `empty_parameter` naming `keywords`

### Requirement: Package atoms are validated per package with partial application

Both write tools SHALL validate each package atom against the atom forms
Portage's keyword-configuration loader accepts — plain `category/package`,
version-pinned `=category/package-version`, and operator atoms — and apply the
call partially: every valid atom proceeds, and every invalid atom is reported
as `invalid_atom` with a reason. Category and global wildcards carry the
dedicated status of the requirement below, never `invalid_atom`. One invalid
atom SHALL NOT block the other atoms.

#### Scenario: A mixed batch applies partially

- **WHEN** a client calls `add_keywords` with one invalid atom and one valid atom
- **THEN** the result applies the valid atom
- **AND** reports the invalid atom as `invalid_atom` with a reason

### Requirement: Category and global wildcards are refused as tool input

Both write tools SHALL refuse category wildcards (`category/*`) and the global
wildcard (`*/*`) in the packages list with `category_wildcard_unsupported`,
reported per package with a reason stating that whole-category setup is not
supported and directing the client to call the tool once per package. The
refusal SHALL NOT block the other packages of the batch.

#### Scenario: A category wildcard is refused with guidance

- **WHEN** a client calls `add_keywords` with `dev-libs/*` among the packages
- **THEN** the result reports that entry as `category_wildcard_unsupported`
- **AND** the reason directs the client to per-package calls
- **AND** the other packages of the batch are applied

#### Scenario: The global wildcard is refused likewise

- **WHEN** the packages list contains `*/*`
- **THEN** the result reports that entry as `category_wildcard_unsupported`

### Requirement: One configuration record per package is maintained automatically

After any successful write, each targeted atom SHALL carry at most one
configuration record, in the canonical file
`/etc/portage/package.accept_keywords/<category>`. Records for the same atom
in other configuration files — including legacy `package.keywords` — SHALL
be consolidated into it and removed from their original location; the result
reports them under `consolidated_from` with file and line. Matching is by
exact atom string only — wildcard records are never merged or moved.

#### Scenario: Scattered records are consolidated

- **WHEN** an atom has records in two different configuration files and a write targets it
- **THEN** one merged record remains in the canonical category file
- **AND** the result reports the source files under `consolidated_from`

#### Scenario: Legacy records are drained into the canonical file

- **WHEN** an atom's record sits in legacy `package.keywords`
- **THEN** the record moves into the canonical category file and is removed from the legacy file
- **AND** the legacy file itself is neither deleted nor restructured

#### Scenario: Untouched atoms are left alone

- **WHEN** a write targets one atom
- **THEN** records of other atoms in any configuration file, including legacy, remain as they were

#### Scenario: Wildcard records are never consolidated

- **WHEN** a write targets `dev-libs/openssl` and a `dev-libs/*` record exists
- **THEN** the wildcard record is neither merged, moved, nor rewritten

### Requirement: A covering wildcard record gates the operation

When a wildcard record (`category/*` or `*/*`) matching a targeted atom grants
one or more of the requested tokens, the tool SHALL refuse that package with
`covered_by_wildcard` — no write for it — with a reason naming the covering
record's file and directing the client to resolve the wildcard first and
consult the operator. The gate applies identically to both write tools, SHALL
NOT block other packages of the batch, and SHALL NOT fire when the record
grants none of the requested tokens.

#### Scenario: Adding under a covering wildcard is gated

- **WHEN** a `dev-ruby/*` record carries `~amd64` and a client adds `~amd64` for `dev-ruby/foo`
- **THEN** the result refuses that package as `covered_by_wildcard`
- **AND** the reason names the file carrying the wildcard record
- **AND** no configuration is modified for that package

#### Scenario: Removing under a covering wildcard is gated

- **WHEN** a `dev-ruby/*` record carries `~amd64` and a client removes `~amd64` for `dev-ruby/foo`
- **THEN** the result refuses that package as `covered_by_wildcard`

#### Scenario: A non-overlapping wildcard does not gate

- **WHEN** a `dev-ruby/*` record carries `~x86` and a client adds `~amd64` for `dev-ruby/foo`
- **THEN** the add proceeds normally

### Requirement: Single-file configuration is migrated on write

When `/etc/portage/package.accept_keywords` is a single file, any write
operation SHALL first convert it to a directory, splitting the atom lines
into the files named after their categories. The conversion is crash-safe:
the original is preserved as a backup until the split content is verified,
then removed; a failed conversion leaves the original untouched. Read
operations SHALL NOT migrate.

#### Scenario: The file is converted on the first write

- **WHEN** the configuration is a single file and a client calls `add_keywords`
- **THEN** the configuration is a directory with the former lines split into per-category files
- **AND** the requested record is present

#### Scenario: Comments follow their atom line

- **WHEN** a comment line precedes an atom line in the migrated file
- **THEN** the comment moves into that atom's category file, above the record

#### Scenario: Orphaned content lands in _unclassified_

- **WHEN** the migrated file carries a trailing orphaned comment or an unparseable line
- **THEN** that content moves into the `_unclassified_` file

#### Scenario: A failed conversion preserves the original

- **WHEN** the conversion fails midway
- **THEN** the original file remains readable with its content intact
- **AND** the next write operation completes or retries the conversion

### Requirement: Wildcard records block migration

When the single-file configuration carries `category/*` or `*/*` lines, a
write operation SHALL report `migration_blocked_by_wildcards` naming every
offending line, SHALL NOT migrate or write anything, and SHALL leave the file
untouched. The reason SHALL state that wildcard records are not supported and
direct the operator to replace them with per-package records first.

#### Scenario: Migration is blocked by a wildcard line

- **WHEN** the configuration is a single file containing `dev-ruby/* ~amd64` and a client calls `add_keywords`
- **THEN** the result reports `migration_blocked_by_wildcards` naming the offending line
- **AND** no file is created, moved, or modified

### Requirement: list_configured_keywords reports the configured records

The server SHALL provide a `list_configured_keywords` tool reporting every
record of `/etc/portage/package.accept_keywords` — the atom as written plus
its keyword tokens — in both the single-file and directory forms, returned in
full. An absent or empty configuration SHALL succeed with an empty list. The
tool SHALL be read-only: it SHALL NOT migrate, consolidate, or otherwise
modify the configuration.

#### Scenario: All records are listed

- **WHEN** a client calls the tool without a filter
- **THEN** the result lists every configured record with its atom and tokens

#### Scenario: The single-file form is listed too

- **WHEN** the configuration is a single file
- **THEN** the tool lists its records and leaves the file untouched

#### Scenario: No configuration is a successful empty result

- **WHEN** the configuration path is absent or empty
- **THEN** the tool succeeds with an empty list

### Requirement: The listing tool's atom filter accepts configuration-entry forms

The `list_configured_keywords` filter SHALL accept the configuration-entry
forms: omitted or `*/*` lists all records, `category/*` lists the records of
that category, and an exact atom lists that atom's records. A filter outside
the grammar SHALL report `invalid_atom` with a reason.

#### Scenario: A category filter narrows the list

- **WHEN** the filter is `dev-libs/*`
- **THEN** the result lists only records whose atom belongs to `dev-libs`

#### Scenario: An exact atom filter narrows the list

- **WHEN** the filter is a package atom
- **THEN** the result lists only that atom's records

#### Scenario: An invalid filter is rejected

- **WHEN** the filter is not a configuration-entry atom form
- **THEN** the result reports `invalid_atom` with a reason

### Requirement: Global acceptance configuration is never modified

The write tools SHALL NOT modify global keyword acceptance — profile files,
`make.conf`, or any Portage configuration outside the keyword configuration
files. Consolidation SHALL only remove records from other files within
`/etc/portage/package.accept_keywords` and from legacy `package.keywords`.

#### Scenario: A successful write leaves everything else alone

- **WHEN** `add_keywords` succeeds
- **THEN** the only modified files are within `/etc/portage/package.accept_keywords` and legacy `package.keywords`

### Requirement: Write tools record mutations in the session journal

Keyword write tools SHALL apply the query-conventions session-gate convention — the refusal and journaling duty is shared and not restated here. Their journal entries carry the request and the resulting payload, and a refusal leaves `/etc/portage/package.accept_keywords` and the legacy `package.keywords` untouched.

#### Scenario: A write is journaled

- **WHEN** `add_keywords` or `remove_keywords` succeeds within an active session
- **THEN** the session journal carries the mutation with its request and payload

#### Scenario: A write without a session is refused

- **WHEN** a client calls a keyword write tool with no active session
- **THEN** the result reports `no_active_session`
- **AND** no configuration file is modified
