# package-sets Specification

## Purpose

Enumeration and management of the host's Portage package sets: every set is
listed with its system/user classification, any set's membership is shown,
user sets can be created, deleted, and have atoms added to or removed from
them, and system sets stay strictly read-only.

## Requirements

### Requirement: list_sets enumerates every set with its kind

The server SHALL provide a `list_sets` tool that enumerates every package set
known to the host's Portage configuration, sorted by name. Each entry SHALL
carry the set's name and its kind: `user` when the set comes from Portage's
user-sets mechanism — the file-backed sets in the user-sets directory
(`/etc/portage/sets/` by convention) — and `system` otherwise, including sets
defined by system configuration and repository-provided file-backed sets.

#### Scenario: A host with system and user sets

- **WHEN** a client calls `list_sets` on a host carrying both kinds
- **THEN** the result lists every set with its name and kind
- **AND** sets from the user-sets directory are reported `user`
- **AND** configuration-defined sets such as `world`, `system`, and `security` are reported `system`

#### Scenario: A repository-provided set is system

- **WHEN** a repository contributes file-backed sets through its own configuration
- **THEN** `list_sets` reports them with kind `system`

#### Scenario: No user sets exist

- **WHEN** the user-sets directory is absent or empty
- **THEN** `list_sets` succeeds and lists only the system sets

### Requirement: get_set shows a set's membership

The server SHALL provide a `get_set` tool that takes a set name and reports
the set's member atoms. Membership SHALL be the set's resolved members —
references to other sets expanded — so a set defined by references reports its
true membership. The result SHALL carry the set's name and kind, and its atoms
SHALL be sorted and paginated with `offset`/`limit` and a `total`. A name
resolving to no set SHALL report `set_not_found` with a reason.

#### Scenario: A set defined by references to other sets

- **WHEN** a client calls `get_set` for a set whose definition references other sets, such as `world`
- **THEN** the result reports the resolved membership — the atoms of the referenced sets
- **AND** not the empty literal body the definition file appears to hold

#### Scenario: A file-backed user set

- **WHEN** a client calls `get_set` for a user set
- **THEN** the result reports that set's member atoms with kind `user`

#### Scenario: A large set paginates

- **WHEN** a set's members exceed the requested limit
- **THEN** the result carries the first page and the `total`
- **AND** advancing the `offset` reaches the remaining members in sorted order

#### Scenario: A system set is readable

- **WHEN** a client calls `get_set` for a system set such as `system` or `installed`
- **THEN** the result reports its members with kind `system` — read-only forbids modification, not listing

#### Scenario: An unknown set

- **WHEN** a client calls `get_set` with a name that resolves to no set
- **THEN** the result reports `set_not_found` with a reason

### Requirement: System sets are read-only

The server SHALL NOT modify or delete a system set. `delete_set`,
`add_to_set`, and `remove_from_set` SHALL reject a name that resolves to a
system set with a `system_set` status and a reason, leaving the set and its
backing configuration exactly as they were.

#### Scenario: Deleting a system set

- **WHEN** a client calls `delete_set` with the name of a system set such as `world`
- **THEN** the result reports `system_set` with a reason
- **AND** a subsequent `list_sets` still lists the set

#### Scenario: Adding a package to a system set

- **WHEN** a client calls `add_to_set` with a system-set name and a valid atom
- **THEN** the result reports `system_set` with a reason
- **AND** no atom is added and the set's membership is unchanged

### Requirement: create_set creates an empty user set

The server SHALL provide a `create_set` tool that creates a user set with no
members. A successful call SHALL report `ok`, and a created set SHALL be
listed by a subsequent `list_sets` with kind `user`.

#### Scenario: Creating a new set

- **WHEN** a client calls `create_set` with a valid, unused name
- **THEN** the result reports `ok` and the set is created
- **AND** a subsequent `list_sets` lists it with kind `user` and no members

### Requirement: create_set rejects names that collide with existing sets

`create_set` SHALL reject a name matching any existing set — system or user —
with a reason status, and SHALL NOT create, shadow, or otherwise modify the
existing set.

#### Scenario: Colliding with a system set

- **WHEN** a client calls `create_set` with the name `world`
- **THEN** the result rejects the name with a reason
- **AND** the system set `world` remains listed as `system` and unmodified

#### Scenario: Colliding with an existing user set

- **WHEN** a client calls `create_set` with the name of an existing user set
- **THEN** the result rejects the name with a reason
- **AND** the existing set's membership is unchanged

### Requirement: create_set validates the set-name grammar

`create_set` SHALL reject a name that is empty, contains a path separator,
begins with `@`, begins with `.`, ends with `~`, or ends with `.metadata`,
reporting `invalid_set_name` with a reason naming the rule. The dot, tilde,
and metadata rules mirror the usersets loader, which never lists such names:
a created set SHALL always be visible to `list_sets`. No set file SHALL be
created for a rejected name.

#### Scenario: A path-like name

- **WHEN** a client calls `create_set` with a name containing `/`, or a name
  that is a parent-directory reference (`..`)
- **THEN** the result reports `invalid_set_name` with a reason
- **AND** no file is created under the user-sets directory

#### Scenario: A set-reference name

- **WHEN** a client calls `create_set` with a name beginning with `@`
- **THEN** the result reports `invalid_set_name` with a reason

#### Scenario: A name the usersets loader skips

- **WHEN** a client calls `create_set` with a name beginning with `.`
  (including `.` and `..`), ending with `~`, or ending with `.metadata`
- **THEN** the result reports `invalid_set_name` naming the rule
- **AND** no set file is created

### Requirement: delete_set deletes a user set

The server SHALL provide a `delete_set` tool that deletes a user set, so a
subsequent `list_sets` no longer lists it; a successful call SHALL report
`ok`. Deleting a name that resolves to no set SHALL report `set_not_found`
with a reason.

#### Scenario: Deleting an existing user set

- **WHEN** a client calls `delete_set` with the name of an existing user set
- **THEN** the result reports `ok` and the set is deleted
- **AND** a subsequent `list_sets` does not list it

#### Scenario: Deleting a missing set

- **WHEN** a client calls `delete_set` with a name no set carries
- **THEN** the result reports `set_not_found` with a reason

### Requirement: add_to_set adds a list of atoms with partial application

The server SHALL provide an `add_to_set` tool taking a user-set name and a
list of atoms conforming to the query-conventions atom grammar. It SHALL add
every valid atom the set does not already carry in one atomic update, and
SHALL report every atom not applied with a reason: `invalid_atom` (the
grammar rejects it) or `already_in_set` (the set already carried it). One
invalid atom SHALL NOT block the others; an unknown set reports
`set_not_found`.

#### Scenario: A mixed list

- **WHEN** a client calls `add_to_set` with valid atoms and at least one invalid atom
- **THEN** the result reports `ok`, lists the applied atoms, and lists every not-applied atom with reason `invalid_atom`
- **AND** the valid atoms are present in the set and the invalid ones are not

#### Scenario: An atom the set already carries

- **WHEN** a client calls `add_to_set` with an atom the user set already carries
- **THEN** the result reports that atom with reason `already_in_set`
- **AND** the set's membership is unchanged

#### Scenario: An entirely invalid list

- **WHEN** every atom of the call is invalid
- **THEN** no atom is applied, every atom is reported with reason `invalid_atom`, and the set file is unchanged

### Requirement: remove_from_set removes a list of atoms with partial application

The server SHALL provide a `remove_from_set` tool taking a user-set name and a
list of atoms conforming to the query-conventions atom grammar. It SHALL
remove every valid atom the set carries in one atomic update, and SHALL
report every atom not removed with a reason: `invalid_atom` (the grammar
rejects it) or `not_in_set` (the set does not carry it). One invalid atom
SHALL NOT block the others; an unknown set reports `set_not_found`.

#### Scenario: A mixed list

- **WHEN** a client calls `remove_from_set` with atoms the set carries, valid atoms it does not carry, and an invalid atom
- **THEN** the result reports `ok`, lists the removed atoms, and lists every not-removed atom with reason `not_in_set` or `invalid_atom`
- **AND** the set no longer carries the removed atoms

#### Scenario: Removing an atom the set does not carry

- **WHEN** a client calls `remove_from_set` with a valid atom absent from the user set
- **THEN** the result reports that atom with reason `not_in_set`
- **AND** the set's membership is unchanged

### Requirement: Write tools record mutations in the session journal

Every successful set write tool SHALL record its mutation in the session
journal, carrying the request and the resulting payload, consistent with the
other configuration write tools. A write without an active session SHALL be
refused with `no_active_session` and SHALL NOT modify set membership.

#### Scenario: A write is journaled

- **WHEN** `create_set`, `delete_set`, `add_to_set`, or `remove_from_set`
  succeeds within an active session
- **THEN** the session journal carries the mutation with its request and
  payload

#### Scenario: A write without a session is refused

- **WHEN** a client calls a set write tool with no active session
- **THEN** the result reports `no_active_session`
- **AND** no set file is modified

### Requirement: Membership reads refuse during a synchronization

`get_set` resolves set membership against the tree and SHALL be refused with
`sync_in_progress` while a repository synchronization runs; `list_sets`
reads configuration only and SHALL remain callable.

#### Scenario: get_set during a sync

- **WHEN** a client calls `get_set` while a repository synchronization runs
- **THEN** the result reports `sync_in_progress`

#### Scenario: list_sets during a sync

- **WHEN** a client calls `list_sets` while a repository synchronization runs
- **THEN** the listing is returned
