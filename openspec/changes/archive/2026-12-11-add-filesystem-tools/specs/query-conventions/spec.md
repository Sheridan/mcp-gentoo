# Spec Delta

## ADDED Requirements

### Requirement: Filesystem mutations under the repository base refuse during a synchronization

While a repository synchronization runs, a filesystem tool that would mutate
a path under the repository base — the configured location, default
`/var/db/repos` — SHALL refuse with a `sync_in_progress` status and a reason.
A search launched with roots under the repository base SHALL refuse at launch
likewise. A running search SHALL NOT be aborted. Tools outside the repository
base and read-only tools SHALL remain callable.

#### Scenario: A mutation under the repository base is attempted during a sync

- **WHEN** a filesystem mutation tool targets a path under the repository base while a synchronization runs
- **THEN** the tool returns a `sync_in_progress` status with a reason and mutates nothing

#### Scenario: A search is launched under the repository base during a sync

- **WHEN** a search is launched with roots under the repository base while a synchronization runs
- **THEN** the launch returns a `sync_in_progress` status with a reason

#### Scenario: A mutation outside the repository base is attempted during a sync

- **WHEN** a filesystem mutation tool targets a path outside the repository base while a synchronization runs
- **THEN** the tool proceeds normally

#### Scenario: A running search outlives the sync start

- **WHEN** a search is running with roots outside the repository base and a synchronization starts
- **THEN** the search is not aborted and completes normally