# Spec Delta

## ADDED Requirements

### Requirement: The profile switch refuses while a synchronization runs

While a repository synchronization runs, the profile switch SHALL refuse the
call with a `sync_in_progress` status and a reason: its target validation
reads repository tree data the synchronization is modifying. The refusal
SHALL come after the session gate and before the profile management tool is
spawned, leaving the selected profile unchanged.

#### Scenario: The switch is called during a sync

- **GIVEN** a repository synchronization in progress
- **AND** an active session
- **WHEN** the client calls the profile switch with a target
- **THEN** the result reports `sync_in_progress` with a reason, the selected
  profile is unchanged, and the profile management tool is not spawned

#### Scenario: No session keeps the session refusal first

- **GIVEN** a repository synchronization in progress
- **WHEN** the client calls the profile switch with no session active
- **THEN** the result reports `no_active_session`, because the session gate
  precedes the sync guard