# Spec Delta

## MODIFIED Requirements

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

## ADDED Requirements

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