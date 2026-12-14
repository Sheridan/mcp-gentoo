# Spec Delta

## ADDED Requirements

### Requirement: Host mutations require an active session and are journaled

A tool that mutates the host — the filesystem mutation tools, USE-flag
changes, package-set, keyword, and mask edits, profile selection, repository
add, remove, and sync, and toolchain activation — SHALL refuse with a
`no_active_session` status and a reason when no session is active, and a
mutation that completes successfully SHALL record its call in the active
session's journal per session-history. This refusal and recording duty is
one shared convention defined here, not restated per tool.

#### Scenario: A mutation is attempted with no active session

- **WHEN** a client calls a mutation tool while no session is active
- **THEN** the tool reports `no_active_session` with a reason directing the
  caller to start a session, and mutates nothing

#### Scenario: A mutation succeeds inside a session

- **WHEN** a client calls a mutation tool inside an active session and it
  completes successfully
- **THEN** the mutation is applied and the session journal carries the call
  record

#### Scenario: Read-only tools are not gated

- **WHEN** a client calls a tool that changes nothing on the host — listing,
  reading, searching, or the session tools themselves — while no session is
  active
- **THEN** the tool proceeds normally