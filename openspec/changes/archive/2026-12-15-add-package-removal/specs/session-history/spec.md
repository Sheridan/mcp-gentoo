# Spec Delta

## ADDED Requirements

### Requirement: Planning calls are recorded with their full payload

A planning call whose recorded payload feeds a later decision — the uninstall
check — SHALL be recorded in the active session's journal the same way as a
mutation: unique epoch-microsecond id, tool name, call parameters, and the
full decision snapshot, never capped, independently of any pagination the
tool response applies. A refused or failed call SHALL record nothing.

#### Scenario: A planning call records its full snapshot

- **WHEN** `uninstall_packages_check` completes inside an active session
- **THEN** the journal entry carries the full per-package file snapshot, although the tool response paginates

#### Scenario: A refused planning call records nothing

- **WHEN** `uninstall_packages_check` refuses with `invalid_target`
- **THEN** the journal carries no entry for the call