# package-use-flags Specification

## Purpose

Management of the host's USE-flag configuration: explicitly enabling
(`flag_on`), disabling (`flag_off`), and removing (`flag_rm`) USE flags per
package in `/etc/portage/package.use` or host-globally in the `USE`
assignment of `/etc/portage/make.conf`, under the configuration-family write
invariants and a sanctioned `make.conf` write boundary.

## Requirements

### Requirement: The three flag tools take a flags list and an optional packages list

The server SHALL provide the `flag_on`, `flag_off`, and `flag_rm` tools. Each
takes a `flags` list and an optional `packages` list of package atoms. With
`packages` omitted the call is global and SHALL write only to the `USE`
assignment of `/etc/portage/make.conf`; with `packages` present the call is
per-package and SHALL write only to `/etc/portage/package.use` and never to
`make.conf`.

#### Scenario: Global mode writes make.conf only

- **WHEN** `flag_on` is called with `flags` and no `packages`
- **THEN** the result reports edits to `/etc/portage/make.conf`
- **AND** no file under `/etc/portage/package.use` is modified

#### Scenario: Per-package mode writes package.use only

- **WHEN** a flag tool is called with `flags` and `packages`
- **THEN** the records land in `/etc/portage/package.use/<category>`
- **AND** `make.conf` is unchanged

### Requirement: flag_on guarantees a positive flag token

`flag_on` SHALL guarantee that every requested flag is carried by the target
configuration as a positive token: it adds the token when absent, replaces a
negated `-flag` token when present (reported as `replaced`), and reports
`already_present` when a positive token is already carried. In per-package
mode the guarantee applies to the atom's consolidated record.

#### Scenario: A new flag is added

- **WHEN** `flag_on` names a flag the target configuration does not mention
- **THEN** the configuration gains the positive token
- **AND** the result reports it as `added`

#### Scenario: A negated token is replaced

- **WHEN** the target configuration carries `-flag` and `flag_on` names `flag`
- **THEN** the configuration carries `flag` and not `-flag`
- **AND** the result reports the flag as `replaced`

#### Scenario: An already-positive flag is not duplicated

- **WHEN** the target configuration already carries `flag`
- **THEN** the result reports `already_present`
- **AND** the configuration carries the token exactly once

### Requirement: flag_off guarantees a negative flag token

`flag_off` SHALL guarantee that every requested flag is negated in the target
configuration: it adds `-flag` when absent, replaces a positive `flag` token
when present (reported as `replaced`), and reports `already_present` when
`-flag` is already carried. The negated token is the only configuration form
that guarantees the flag is off whatever the profile enables.

#### Scenario: A new flag is negated

- **WHEN** `flag_off` names a flag the target configuration does not mention
- **THEN** the configuration gains the `-flag` token
- **AND** the result reports it as `added`

#### Scenario: A positive token is replaced

- **WHEN** the target configuration carries `flag` and `flag_off` names it
- **THEN** the configuration carries `-flag` and not `flag`
- **AND** the result reports the flag as `replaced`

#### Scenario: An already-negated flag is not duplicated

- **WHEN** the target configuration already carries `-flag`
- **THEN** the result reports `already_present`

### Requirement: flag_rm removes a flag in either form

`flag_rm` SHALL remove both the positive and the negated token of every
requested flag from the target configuration, reporting the removed tokens.
In per-package mode a record left without tokens SHALL be removed, returning
the package to its profile-default USE state.

#### Scenario: A positive token is removed

- **WHEN** `flag_rm` names a flag the target configuration carries positively
- **THEN** the positive token is deleted and reported as `removed`

#### Scenario: A negated token is removed

- **WHEN** `flag_rm` names a flag the target configuration carries as `-flag`
- **THEN** the negated token is deleted and reported as `removed`

#### Scenario: An emptied record is removed

- **WHEN** the removal empties an atom's only record in per-package mode
- **THEN** the record is deleted from its configuration file
- **AND** the atom carries no per-package USE configuration afterwards

### Requirement: Flags the configuration does not mention are reported as not_found

`flag_rm` SHALL report `not_found` for a flag the target configuration does
not mention: per-package, the atom has no record or no record carries the
token; globally, no `USE` assignment in `make.conf` carries the token
literally. The global reason SHALL state that the flag's effective state is
set by another configuration layer. `not_found` applies partially: one
atom's outcome SHALL NOT block another.

#### Scenario: An unmentioned atom reports not_found

- **WHEN** `flag_rm` targets an atom whose records carry none of the named flags
- **THEN** the atom is reported `not_found`
- **AND** no file is modified for it

#### Scenario: The global not_found names the other layer

- **WHEN** global `flag_rm` names a flag no `make.conf` `USE` assignment carries
- **THEN** the result reports `not_found` with a reason stating that another
  configuration layer (profile, `make.globals`, …) sets the effective state
- **AND** `make.conf` is unchanged

### Requirement: An empty flags or packages parameter is rejected

Each tool SHALL reject a call whose `flags` or `packages` list is empty with
`empty_parameter`, naming the empty parameter in the reason, and SHALL NOT
modify any configuration file. An omitted `packages` is the global mode, not
an empty list.

#### Scenario: An empty flags list is rejected

- **WHEN** a flag tool is called with `flags` set to an empty list
- **THEN** the result reports `empty_parameter` naming `flags`
- **AND** no configuration file is modified

#### Scenario: An empty packages list is rejected

- **WHEN** a flag tool is called with `packages` set to an empty list
- **THEN** the result reports `empty_parameter` naming `packages`
- **AND** no configuration file is modified

### Requirement: Flag tokens are validated call-level before any write

Each tool SHALL validate every `flags` element against the PMS flag grammar —
letters, digits, and the characters `+ _ @ -` — and SHALL reject a leading
`-`: the direction is expressed by the tool choice, not the token form. When
any element is invalid, the entire call SHALL be rejected with `invalid_flag`
and a reason stating the valid forms, and no configuration file SHALL be
modified.

#### Scenario: An invalid token rejects the whole call

- **WHEN** `flags` contains an element outside the flag grammar
- **THEN** the result reports `invalid_flag` naming the element
- **AND** the reason states the valid forms
- **AND** no configuration file is modified

#### Scenario: A negated input token is refused

- **WHEN** `flags` contains `-ssl`
- **THEN** the result reports `invalid_flag` with a reason stating that
  `flag_off` expresses negation
- **AND** no configuration file is modified

### Requirement: USE_EXPAND flags follow the write-target policy

A USE_EXPAND value flag (e.g. `python_targets_python3_12`) SHALL be accepted
in per-package mode — the parser's standalone colon-prefix token
(`PYTHON_TARGETS:`) yields the identical token — and SHALL be refused in
global mode with `use_expand_unsupported`, USE_EXPAND in `make.conf` living
in separate variables. A USE_EXPAND variable name SHALL be refused with the
same status in both modes. Such a refusal SHALL reject the entire call
before any write.

#### Scenario: A value flag is recorded per-package

- **WHEN** `flag_on` is called with `packages` and a USE_EXPAND value flag
- **THEN** the atom's record carries the bare token
- **AND** the result reports `ok`

#### Scenario: A value flag is refused globally

- **WHEN** `flag_on` is called without `packages` and a USE_EXPAND value flag
- **THEN** the result reports `use_expand_unsupported`
- **AND** `make.conf` is unchanged

#### Scenario: A variable name is refused in both modes

- **WHEN** `flags` contains a USE_EXPAND variable name such as
  `PYTHON_TARGETS`
- **THEN** the result reports `use_expand_unsupported`
- **AND** no configuration file is modified

### Requirement: Package atoms are validated per package with partial application

Each tool SHALL validate every package atom against the forms the
`package.use` loader accepts — plain `category/package`, exact-version
pinned, and operator atoms; USE-dependency suffixes are not accepted — and
SHALL apply the call partially: every valid atom proceeds, and every invalid
atom is reported as `invalid_atom` with a reason. One invalid atom SHALL NOT
block another.

#### Scenario: An invalid atom does not block the batch

- **WHEN** `packages` contains one invalid atom and valid atoms
- **THEN** the invalid atom is reported `invalid_atom` with a reason
- **AND** the valid atoms are written

#### Scenario: A version-glob atom is refused

- **WHEN** `packages` contains `=category/package-1.*`
- **THEN** the atom is reported `invalid_atom`
- **AND** the reason states that the loader accepts exact versions only

#### Scenario: A USE-dependency suffix is rejected

- **WHEN** `packages` contains an atom with a USE-dependency suffix such as
  `category/package[ssl]`
- **THEN** the atom is reported `invalid_atom`

#### Scenario: Wildcard input is refused with its own status

- **WHEN** `packages` contains `category/*` or `*/*`
- **THEN** the atom is reported `category_wildcard_unsupported` with a reason
  stating that whole-category setup is not supported
- **AND** the refusal does not block the other packages

### Requirement: A covering wildcard record gates the operation

When a wildcard record (`category/*` or `*/*`) matching a targeted atom
mentions a requested flag in either form, the tool SHALL refuse that package
with `covered_by_wildcard` — no write for it — with a reason naming the
covering record's file and directing the client to resolve the wildcard first
and consult the operator. The gate SHALL NOT block other packages of the
batch and SHALL NOT fire when the covering record mentions none of the
requested flags.

#### Scenario: A mentioning wildcard gates the package

- **WHEN** a `category/*` record carries `ssl` and `flag_on` targets a package
  of that category for `ssl`
- **THEN** the package is refused `covered_by_wildcard` naming the record's file
- **AND** no per-package write happens for it

#### Scenario: A non-mentioning wildcard does not gate

- **WHEN** the covering wildcard record mentions none of the requested flags
- **THEN** the operation proceeds normally

### Requirement: One configuration record per package is maintained automatically

After any successful write, each targeted atom SHALL carry at most one
configuration record, in the canonical file
`/etc/portage/package.use/<category>`. Records for the same atom in other
configuration files — including arbitrarily named ones — SHALL be consolidated
into it and removed from their original locations; the result reports them
under `consolidated_from` with file and line provenance. Matching is by exact
atom string only; wildcard records are never merged or moved.

#### Scenario: Scattered records are consolidated

- **WHEN** the targeted atom has records in two configuration files
- **THEN** both are merged into the canonical category file and removed from
  their original locations
- **AND** the result reports both under `consolidated_from` with file and line

#### Scenario: Wildcard records are never consolidated

- **WHEN** a wildcard record matches a targeted atom
- **THEN** the wildcard record stays untouched in its file

### Requirement: Single-file configuration is migrated on write

When `/etc/portage/package.use` is a single file, a write operation SHALL
first convert it to a directory, splitting the atom lines into the files named
after their categories. The conversion is crash-safe: the original is
preserved as a backup until the split content is verified, then removed; a
failed conversion leaves the original untouched.

#### Scenario: The migration splits records by category

- **WHEN** `package.use` is a single file carrying lines of two categories and
  a write targets either
- **THEN** the file is converted to a directory with per-category files before
  the write lands
- **AND** every original line survives the conversion

### Requirement: Wildcard records block the migration

When the single-file `/etc/portage/package.use` carries wildcard records, a
write operation SHALL report `migration_blocked_by_wildcards` naming every
offending line and SHALL NOT migrate or write anything, leaving the file
untouched.

#### Scenario: Wildcard records block the migration

- **WHEN** the single-file `package.use` carries a `category/*` line
- **THEN** the result reports `migration_blocked_by_wildcards` naming the line
- **AND** the file is untouched

### Requirement: Global writes edit the make.conf USE assignment in place

In global mode the tool SHALL locate the `USE` assignment in
`/etc/portage/make.conf` at line level and replace the edited line **in
place** — outside the gated consolidation of a following requirement, lines
are never moved or deleted. The file SHALL be written atomically (tempfile
plus rename) and every other byte of it preserved.

#### Scenario: An in-place replacement edits the carrying line

- **WHEN** global `flag_off` targets a flag the `USE` assignment carries positively
- **THEN** that line is edited in place to carry `-flag`
- **AND** no line moves and every other byte of `make.conf` is preserved

### Requirement: Multiple USE assignments are consolidated into the canonical form

When a global write would change a `make.conf` carrying multiple `USE`
assignments, the tool SHALL first consolidate them into one assignment at the
first assignment's position: values concatenate in order, keeping every
literal token and external variable reference verbatim; the first assignment's
`${USE}` is kept and later redundant self-references removed; other lines and
comments are preserved as-is; the conversion is crash-safe.

#### Scenario: Assignments merge in order with references kept

- **WHEN** a global write targets a `make.conf` whose `USE` assignments
  include an external reference (`${CPU_FLAGS_X86}`) and `${USE}`
  accumulation lines
- **THEN** the file carries one `USE` assignment whose value keeps every
  token and the external reference, in order

#### Scenario: Self-references are removed and the profile reference kept

- **WHEN** later assignments carry `${USE}` self-references and the first
  assignment carries none
- **THEN** the consolidated value drops the redundant self-references
- **AND** when the first assignment carries `${USE}`, the consolidated value
  keeps it

#### Scenario: Comments survive consolidation

- **WHEN** section comments sit between `USE` assignments
- **THEN** every comment line is preserved verbatim after consolidation

#### Scenario: A failed consolidation leaves the original

- **WHEN** the consolidation cannot complete and verify
- **THEN** the original `make.conf` is restored intact

### Requirement: A token the assignment lacks is edited in place; a missing assignment is appended once

A token the canonical `USE` assignment does not carry SHALL be edited into
that assignment in place — the tool SHALL NOT create a second `USE`
assignment. A `make.conf` without any `USE` assignment SHALL receive a single
appended `USE="${USE} ..."` assignment, whose form keeps the profile USE
effective.

#### Scenario: A new token is edited into the assignment

- **WHEN** global `flag_on` names a flag the `USE` assignment does not carry
- **THEN** the assignment's value gains the token in place
- **AND** no additional `USE` assignment is created

#### Scenario: The zero-assignment append keeps the profile USE effective

- **WHEN** `make.conf` has no `USE` assignment and a global call runs
- **THEN** a single `USE="${USE} ..."` assignment is appended so the profile
  USE flags remain in effect

### Requirement: An opaque make.conf is refused without changes

In global mode, a `make.conf` carrying `source` statements, a separate
`/etc/make.conf` sibling — Portage reads both — or a `USE` value the tool
cannot tokenize and re-render conservatively (exotic quoting or escaping),
SHALL make the call fail with `make_conf_ambiguous` and a reason naming the
offending content, and `make.conf` SHALL NOT be modified.

#### Scenario: A sourcing make.conf is refused

- **WHEN** the global call runs against a `make.conf` with a `source` statement
- **THEN** the result reports `make_conf_ambiguous` naming the statement
- **AND** the file is unchanged

#### Scenario: A sibling make.conf is refused

- **WHEN** both `/etc/make.conf` and `/etc/portage/make.conf` exist as
  separate files
- **THEN** the result reports `make_conf_ambiguous` naming the sibling
- **AND** neither file is modified

#### Scenario: An untokenizable USE value is refused

- **WHEN** a `USE` value carries quoting or escaping the tool cannot
  conservatively re-render
- **THEN** the result reports `make_conf_ambiguous` naming the value
- **AND** the file is unchanged

### Requirement: Consolidation-unsafe make.conf is refused without changes

A global call SHALL be refused with `make_conf_ambiguous`, leaving the file
untouched, when consolidating the `USE` assignments would change what the
file expands to: a variable referenced inside a `USE` value that `make.conf`
assigns between the `USE` assignments, or a non-`USE` line between `USE`
assignments referencing `${USE}`. A variable assigned before the first or
after the last `USE` assignment is position-independent and does not block
consolidation.

#### Scenario: A position-dependent reference blocks consolidation

- **WHEN** a `USE` value references a variable that `make.conf` assigns
  between the `USE` assignments
- **THEN** the result reports `make_conf_ambiguous` naming the reference
- **AND** the file is unchanged

#### Scenario: A reference after the last USE does not block

- **WHEN** a `USE` value references a variable that `make.conf` assigns only
  after the last `USE` assignment
- **THEN** the reference does not block consolidation and the write proceeds

#### Scenario: An interleaved USE reference blocks consolidation

- **WHEN** a non-`USE` line between `USE` assignments references `${USE}`
- **THEN** the result reports `make_conf_ambiguous` naming the line
- **AND** the file is unchanged

### Requirement: The write scope is confined to the USE configuration

The tools SHALL NOT write anywhere beyond the `package.use` family and the
`USE` assignments of `make.conf` — never profiles, `make.globals`,
`use.force`/`use.mask` or their `package.use` variants, other `make.conf`
variables, or the package database and tree. Because force/mask configuration
is applied over everything these tools write, the tools' descriptions and the
docs SHALL state that forced and masked configuration takes precedence over
their results.

#### Scenario: A forced flag leaves the force configuration untouched

- **WHEN** global `flag_off` targets a flag `use.force` forces on
- **THEN** the `USE` configuration is written and the `use.force` file is
  unchanged

#### Scenario: Other make.conf variables are untouched

- **WHEN** a global call edits the `USE` assignment
- **THEN** every other line of `make.conf` is preserved byte-for-byte

### Requirement: make.conf is written only through the sanctioned boundary

`make.conf` SHALL be modified only by the global mode of the three flag tools,
and every such modification SHALL go through a single sanctioned writer module.
The permitted-tool list and the boundary SHALL be recorded in an ADR, and an
audit test SHALL enforce that no other module in the source tree opens
`make.conf` for writing.

#### Scenario: The audit enforces the boundary

- **WHEN** the boundary audit runs over the source tree
- **THEN** it fails when any module other than the sanctioned writer opens
  `make.conf` for writing
