# Spec Delta

## MODIFIED Requirements

### Requirement: Unfinished records are finalized exactly once

A mutation returning before its work completes SHALL be recorded with
`finished` false and its immediate result. The entry SHALL be updated in
place — `finished` true with the final result — exactly once, in its
initiating session's journal: the component owning the work finalizes it —
the worker at the run's end, or the first status observation where the
worker does not finalize (repository sync). A daemon death before
finalization leaves `finished` false; a closed session still receives it.

#### Scenario: An asynchronous call is recorded unfinished

- **WHEN** a mutation that returns before its work completes is called in an
  active session
- **THEN** the entry carries `finished` false and the immediate result

#### Scenario: The worker finalizes without a poll

- **GIVEN** an installation or uninstallation run whose status was never
  polled
- **WHEN** the run ends
- **THEN** the journal entry carries `finished` true with the final result

#### Scenario: Completion is observed once

- **WHEN** status reporting first observes the finished work of a run whose
  worker does not finalize, and is polled again afterwards
- **THEN** the first observation finalizes the entry in place and the second
  changes nothing

#### Scenario: A closed session still receives finalization

- **WHEN** the initiating session was closed before the work was finalized
- **THEN** the entry is finalized in its journal and the session does not
  become active

#### Scenario: The daemon dies mid-work

- **WHEN** the daemon dies before the work is finalized
- **THEN** the entry remains `finished` false

### Requirement: list_sessions paginates the journal index

`list_sessions` SHALL list every session — id, local start time, state
(`active`, `closed`, `lapsed`, or `unreadable`), recorded-call count, and
comment count — paginated with `offset`, `limit`, and `total` per
query-conventions, and SHALL identify the active session when one exists. A
session whose directory matches the id grammar but whose record file cannot
be read SHALL be surfaced with state `unreadable` rather than hidden.

#### Scenario: The index paginates

- **WHEN** more sessions exist than the limit
- **THEN** the result carries one page of entries with their counts and the
  total

#### Scenario: The active session is identified

- **WHEN** a session is active
- **THEN** its entry is marked active

#### Scenario: An unreadable session is surfaced

- **WHEN** a session directory matches the id grammar but its record file
  cannot be read
- **THEN** the listing carries that session with state `unreadable`