# Spec Delta

## ADDED Requirements

### Requirement: The session_already_active refusal recalls the active session

When `start_session` refuses with `session_already_active`, the refusal SHALL
carry a bounded recall digest of the active session: its recent recorded calls
(tool, local time, `finished` flag), the total record count, and, when the
newest finished record carries an interrupted run result, that run's identity
and recovery line. The refusal SHALL name `get_session_record` and
`get_session_meta` for the full picture and state the choice: continue under
the session, or close it and start a new one.

#### Scenario: The refusal recalls what the session did

- **GIVEN** an active session holding recorded calls
- **WHEN** a client calls `start_session` and the refusal fires
- **THEN** the refusal lists the session's recent recorded calls with their
  tools, times, and `finished` flags, plus the total record count
- **AND** it states that work can continue under the session or that
  `close_session` followed by a new start begins fresh

#### Scenario: An interrupted run is recalled inline

- **GIVEN** the active session's newest finished record carries an interrupted
  run result
- **WHEN** `start_session` refuses
- **THEN** the refusal carries that run's kind, targets, and recovery line

#### Scenario: The digest stays bounded

- **GIVEN** an active session holding more recorded calls than the digest bound
- **WHEN** `start_session` refuses
- **THEN** the refusal carries the most recent entries within the bound and the
  total count, pointing at `get_session_record` for the full list

## MODIFIED Requirements

### Requirement: Unfinished records are finalized exactly once

A mutation returning before its work completes SHALL be recorded with
`finished` false and its immediate result. The entry SHALL be updated in place —
`finished` true with the final result — exactly once, in its initiating
session's journal: the component owning the work finalizes it — the worker at
the run's end, the first status observation where the worker does not finalize
(repository sync), or the shutdown interrupt when a controlled stop ended the
work. A daemon death without the interrupt leaves `finished` false; a closed
session still receives finalization.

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

#### Scenario: A controlled stop finalizes the interrupted work

- **GIVEN** a run in flight when the service receives a shutdown signal
- **WHEN** the shutdown interrupt finalizes the work
- **THEN** the entry carries `finished` true with the `interrupted` result

#### Scenario: The first finalization wins

- **GIVEN** the shutdown interrupt finalized an entry
- **WHEN** a later finalization attempt for the same entry arrives
- **THEN** the entry is unchanged

#### Scenario: The daemon dies mid-work

- **WHEN** the daemon dies before the work is finalized and without running
  the shutdown interrupt
- **THEN** the entry remains `finished` false