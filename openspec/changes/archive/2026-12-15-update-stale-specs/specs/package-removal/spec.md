# Spec Delta

## MODIFIED Requirements

### Requirement: The uninstall journal record is finalized exactly once

The uninstall run's journal record SHALL be written unfinished at start and
finalized exactly once with its outcome by the uninstall runner when the run
ends — whether or not `uninstall_status` was polled; the status tool is
strictly read-only and SHALL NOT finalize. A daemon death before the run
ends leaves the record unfinished, per session-history.

#### Scenario: Finalized on observation

- **GIVEN** an uninstall run completed and its status was polled once
- **WHEN** the caller polls again
- **THEN** the journal entry is finalized — by the runner at the end of the
  run — and the second poll changes nothing

#### Scenario: Daemon dies mid-run

- **GIVEN** the daemon dies before the run ends
- **THEN** the journal entry remains unfinished