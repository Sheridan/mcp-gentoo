# Spec Delta

## MODIFIED Requirements

### Requirement: Host mutations require an active session and are journaled

A tool that writes to the host SHALL refuse with a `no_active_session` status and a reason when no session is active, and a successful write SHALL record its call in the active session's journal per session-history. The domain is every host writer: the persistent configuration and lifecycle mutators, the scratch writers (source extraction, config-update drafts), the news read-state marks, and run cancellation. This duty is one shared convention defined here, not restated per tool.

#### Scenario: A mutation is attempted with no active session

- **WHEN** a client calls a mutation tool while no session is active
- **THEN** the tool reports `no_active_session` with a reason directing the caller to start a session, and mutates nothing

#### Scenario: A mutation succeeds inside a session

- **WHEN** a client calls a mutation tool inside an active session and it completes successfully
- **THEN** the mutation is applied and the session journal carries the call record

#### Scenario: Read-only tools are not gated

- **WHEN** a client calls a tool that changes nothing on the host — listing, reading, searching, or the session tools themselves — while no session is active
- **THEN** the tool proceeds normally

#### Scenario: A scratch write is attempted with no active session

- **WHEN** a client calls a scratch writer — the source extraction or the config-update draft — while no session is active
- **THEN** the tool reports `no_active_session` and writes nothing

#### Scenario: A cancellation is journaled

- **GIVEN** an active session and a run in progress
- **WHEN** the cancellation tool stops the run
- **THEN** the session journal carries the call record of the cancellation

## ADDED Requirements

### Requirement: The session gate precedes every other guard

When a tool checks more than one guard, the checks SHALL run in one order: the session gate first, then the sync guard, then the tool's own gates.

#### Scenario: The session gate answers before the sync guard

- **GIVEN** a synchronization is running and no session is active
- **WHEN** a client calls a real run-start tool
- **THEN** the result reports `no_active_session`, not `sync_in_progress`

### Requirement: The session tools never record themselves

The session tools — `start_session`, `close_session`, the journal readers, and `add_session_comment` — are the journal's own interface: a successful call SHALL NOT appear as a record in `tools_called.json`. Their lifecycle rules are unchanged.

#### Scenario: A comment leaves no self-record

- **GIVEN** an active session
- **WHEN** `add_session_comment` succeeds
- **THEN** `tools_called.json` carries no entry for the comment call

#### Scenario: The journal readers leave no records

- **GIVEN** at least one session with recorded calls
- **WHEN** `list_sessions` or `get_session_record` succeeds
- **THEN** no journal entry is created for the read