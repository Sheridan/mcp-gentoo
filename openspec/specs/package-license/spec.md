# package-license Specification

## Purpose

Management of the host's license acceptance: accepting and declining
individual licenses and license groups in `/etc/portage/package.license`,
globally or per package, keeping a definite accepted/declined record per
target; listing the licenses and groups the configured repositories carry
with their acceptance status; showing a license's text and a group's
composition; and listing what the license configuration carries.

## Requirements

### Requirement: accept_license records the acceptance of a license

The server SHALL provide an `accept_license` tool that takes a license name
and an optional package atom defaulting to the global atom `*/*`, and records
the license as accepted for that atom in the host's license configuration
(`/etc/portage/package.license`), creating the file or directory when absent.
Accepting SHALL produce a definite accepted record (see the definite-state
requirement). An already-accepted license SHALL be reported as
`already_present` and SHALL NOT be duplicated.

#### Scenario: An undefined license becomes accepted

- **WHEN** a client calls `accept_license` for a license no record mentions
- **THEN** the configuration carries an accepted record for the license at the target atom
- **AND** the result reports the license as `added`

#### Scenario: A declined license is re-accepted

- **WHEN** a client accepts a license that a previous `decline_license` recorded as declined
- **THEN** the negated record is removed and the accepted record is present
- **AND** the configuration carries only the accepted form for that atom and license

#### Scenario: An already-accepted license is not duplicated

- **WHEN** a client accepts a license that is already recorded as accepted for the atom
- **THEN** the result reports it as `already_present`
- **AND** the configuration carries the license exactly once for that atom

### Requirement: decline_license records the rejection of a license

The server SHALL provide a `decline_license` tool that takes a license name
and an optional package atom defaulting to `*/*`, and records the license as
declined for that atom in the license configuration. Declining SHALL produce
a definite negated record (`-<license>`) and SHALL remove any opposite
(accepted) record for the same atom and license, so the two states never
coexist. An already-declined license SHALL be reported as `already_present`
and SHALL NOT be duplicated.

#### Scenario: An undefined license becomes declined

- **WHEN** a client calls `decline_license` for a license no record mentions
- **THEN** the configuration carries a negated record for the license at the target atom
- **AND** the result reports the license as `added`

#### Scenario: An accepted license is declined

- **WHEN** a client declines a license that a previous `accept_license` recorded as accepted
- **THEN** the accepted record is removed and the negated record is present
- **AND** the configuration carries only the negated form for that atom and license

### Requirement: License groups are accepted and declined as units

The server SHALL provide `accept_license_group` and `decline_license_group`
tools that take a license-group name and an optional package atom defaulting
to `*/*`, and record the group as accepted (`@<group>`) or declined
(`-@<group>`) for that atom, under the same definite-state and
already-present rules as the individual-license tools. The recorded token
SHALL carry the `@` group prefix; the server SHALL NOT expand the group into
its member licenses when writing the record.

#### Scenario: A group is accepted as a unit

- **WHEN** a client calls `accept_license_group` for a group no record mentions
- **THEN** the configuration carries an accepted `@<group>` record at the target atom
- **AND** the member licenses are not written individually

#### Scenario: A declined group is re-accepted

- **WHEN** a client accepts a group that a previous decline recorded as `-@<group>`
- **THEN** the negated record is removed and the accepted `@<group>` record is present

### Requirement: A license carries a definite state after any write

After any successful write by the license tools, every license (or group) the
call targeted SHALL carry exactly one definite record at the target atom —
either the accepted form or the negated form, never both and never neither.
The server SHALL NOT leave a targeted license in an implicit undefined state.

#### Scenario: The round trip converges

- **WHEN** a client accepts then declines then accepts the same license for the same atom
- **THEN** after each call the configuration carries exactly one record for that atom and license
- **AND** the final record matches the final call's state

### Requirement: License and group names are validated against the repositories

Before writing or showing, the server SHALL validate the license name against
the `licenses/` directories of the configured repositories, and the group
name against the `license_groups` definitions of those repositories. An
unknown license SHALL be refused with `license_not_found`; an unknown group
SHALL be refused with `group_not_found`. A refused call SHALL NOT modify the
configuration.

#### Scenario: An unknown license is refused

- **WHEN** a client calls `accept_license` with a name no repository's `licenses/` directory carries
- **THEN** the result reports `license_not_found`
- **AND** no configuration file is modified

#### Scenario: An unknown group is refused

- **WHEN** a client calls `accept_license_group` with a name no `license_groups` definition carries
- **THEN** the result reports `group_not_found`
- **AND** no configuration file is modified

### Requirement: The target atom defaults to global and supports per-package targeting

The license tools SHALL default the package atom to the global `*/*` and SHALL
accept a per-package atom (`category/package`, or the operator forms
Portage's license loader accepts) so a license can be configured for one
package. The tool description SHALL recommend the global default. A malformed
atom SHALL be refused with `invalid_atom`.

#### Scenario: The default targets every package

- **WHEN** a client calls `accept_license` without an atom
- **THEN** the record is written at the global atom `*/*`

#### Scenario: A per-package atom targets one package

- **WHEN** a client calls `accept_license` with `category/package`
- **THEN** the record is written for that atom only

### Requirement: list_licenses reports every repository license with its status

The server SHALL provide a `list_licenses` tool reporting every license the
configured repositories carry — the merge of each repository's `licenses/`
directory — with its acceptance status on the host. The status SHALL be
binary: `accepted` when the host's effective license configuration accepts
the license, `declined` otherwise (an implicit undefined license is reported
`declined`). The tool SHALL be read-only.

#### Scenario: Licenses from all repositories are merged

- **WHEN** two repositories each carry a `licenses/` directory with overlapping and distinct names
- **THEN** the result lists the union of the names, each once

#### Scenario: An unaccepted license is reported declined

- **WHEN** the host's effective configuration does not accept a listed license
- **THEN** the result reports that license as `declined`

### Requirement: list_license_groups reports the merged license groups

The server SHALL provide a `list_license_groups` tool reporting every license
group the configured repositories define — the merge of each repository's
`profiles/license_groups` definitions and the user's `license_groups` — with
each group's member tokens. Groups defined in more than one location SHALL be
merged into one entry. The tool SHALL be read-only.

#### Scenario: A group defined in two repositories is merged

- **WHEN** two repositories define the same group with different members
- **THEN** the result lists the group once with the union of its members

### Requirement: list_configured_licenses reports the configured records

The server SHALL provide a `list_configured_licenses` tool reporting every
record of `/etc/portage/package.license` — the atom as written plus its
license tokens (accepted and negated forms as recorded) — in both the
single-file and directory forms, returned in full, with an optional atom
filter. An absent or empty configuration SHALL succeed with an empty list.
The tool SHALL be read-only: it SHALL NOT migrate, consolidate, or modify the
configuration.

#### Scenario: All records are listed

- **WHEN** a client calls the tool without a filter
- **THEN** the result lists every configured record with its atom and license tokens

#### Scenario: No configuration is a successful empty result

- **WHEN** the configuration path is absent or empty
- **THEN** the tool succeeds with an empty list

### Requirement: show_license reports the license text

The server SHALL provide a `show_license` tool that returns the text of one
license. The text SHALL be read from the base repository's `licenses/`
directory when it carries the license, and otherwise from the first overlay
repository that carries it. A license no repository carries SHALL be refused
with `license_not_found`. The tool SHALL be read-only.

#### Scenario: The base repository wins

- **WHEN** the base repository and an overlay both carry the license
- **THEN** the result carries the base repository's text

#### Scenario: An overlay supplies a license the base lacks

- **WHEN** the base repository does not carry the license but an overlay does
- **THEN** the result carries the first such overlay's text

### Requirement: show_license_group reports members and the expanded list

The server SHALL provide a `show_license_group` tool that reports one license
group's raw member tokens and its fully expanded list of concrete licenses,
resolving nested group references. A group no repository defines SHALL be
refused with `group_not_found`. The tool SHALL be read-only.

#### Scenario: A nested group is expanded

- **WHEN** a group's members reference another group
- **THEN** the result carries the raw members and the expanded list includes the referenced group's concrete licenses

### Requirement: Configuration records are consolidated automatically

After any successful write, each targeted atom SHALL carry at most one
record in the canonical file `/etc/portage/package.license/<category>`;
records for the same atom in other configuration files SHALL be consolidated
there and removed from their original location, reported under
`consolidated_from` with file and line. Untouched atoms' records SHALL be
left alone. A wildcard record SHALL never be merged or moved unless it is
itself a targeted atom or a single-file migration splits it.

#### Scenario: Scattered records are consolidated

- **WHEN** an atom has records in two configuration files and a write targets it
- **THEN** one merged record remains in the canonical category file
- **AND** the result reports the source files under `consolidated_from`

#### Scenario: Untouched atoms are left alone

- **WHEN** a write targets one atom
- **THEN** records of other atoms in any configuration file remain as they were

#### Scenario: A targeted wildcard record is consolidated

- **WHEN** a write targets a wildcard atom such as `dev-libs/*` and that
  atom has records in more than one configuration file
- **THEN** those records are consolidated into the canonical category file
  like any other atom

### Requirement: Single-file configuration is migrated on write

When `/etc/portage/package.license` is a single file, any write operation
SHALL first convert it to a directory, splitting the atom lines into the files
named after their categories. The conversion is crash-safe: the original is
preserved as a backup until the split content is verified, then removed; a
failed conversion leaves the original untouched. Read operations SHALL NOT
migrate.

#### Scenario: The file is converted on the first write

- **WHEN** the configuration is a single file and a client calls a write tool
- **THEN** the configuration is a directory with the former lines split into per-category files
- **AND** the requested record is present

### Requirement: Write tools record mutations in the session journal

License write tools SHALL apply the query-conventions session-gate convention — the refusal and journaling duty is shared and not restated here. Their journal entries carry the request and the resulting payload, and a refusal leaves `/etc/portage/package.license` and the repositories' `licenses/` directories untouched.

#### Scenario: A write is journaled

- **WHEN** `accept_license` succeeds within an active session
- **THEN** the session journal carries the mutation with its request and payload

#### Scenario: A write without a session is refused

- **WHEN** a client calls a write tool with no active session
- **THEN** the result reports `no_active_session`
- **AND** no configuration file is modified

### Requirement: Read tools never modify the configuration

The `list_licenses`, `list_license_groups`, `list_configured_licenses`,
`show_license`, and `show_license_group` tools SHALL NOT migrate,
consolidate, write, or otherwise modify `/etc/portage/package.license`, the
repositories' `licenses/` directories, or any `license_groups` definition.

#### Scenario: A read leaves everything untouched

- **WHEN** a client calls any read tool
- **THEN** no configuration file and no repository file is created, moved, or modified

### Requirement: License tools that read the tree refuse while a synchronization runs

While a repository synchronization runs, the license tools that read or
validate against the repositories' tree data SHALL refuse the call with a
`sync_in_progress` status and a reason, per the query-conventions sync-guard
rule. The writers refuse after the session gate, before any tree read or
configuration write. `list_configured_licenses` reads only configuration and
SHALL remain callable.

#### Scenario: A license read tool is called during a sync

- **GIVEN** a repository synchronization in progress
- **WHEN** the client calls `list_licenses`, `list_license_groups`,
  `show_license`, or `show_license_group`
- **THEN** the result reports `sync_in_progress` with a reason and reads no
  repository file

#### Scenario: A license write tool is called during a sync

- **GIVEN** a repository synchronization in progress
- **AND** an active session
- **WHEN** the client calls `accept_license`, `decline_license`,
  `accept_license_group`, or `decline_license_group`
- **THEN** the result reports `sync_in_progress` with a reason and modifies no
  configuration file

#### Scenario: The configured listing stays callable during a sync

- **GIVEN** a repository synchronization in progress
- **WHEN** the client calls `list_configured_licenses`
- **THEN** the result proceeds normally and reports the configured records
