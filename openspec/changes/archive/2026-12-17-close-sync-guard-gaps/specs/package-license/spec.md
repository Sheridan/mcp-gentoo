# Spec Delta

## ADDED Requirements

### Requirement: License tools that read the tree refuse while a synchronization runs

While a repository synchronization runs, the license tools that read or
validate against the repositories' tree data SHALL refuse the call with a
`sync_in_progress` status and a reason, per the query-conventions sync-guard
rule. The writers refuse after the session gate, before any tree read or
configuration write. `list_configured_licenses` reads only configuration and
SHALL remain callable.

#### Scenario: A license read tool is called during a sync

- **GIVEN** a repository synchronization in progress
- **WHEN** the client calls `list_licenses`, `list_license_groups`,
  `show_license`, or `show_license_group`
- **THEN** the result reports `sync_in_progress` with a reason and reads no
  repository file

#### Scenario: A license write tool is called during a sync

- **GIVEN** a repository synchronization in progress
- **AND** an active session
- **WHEN** the client calls `accept_license`, `decline_license`,
  `accept_license_group`, or `decline_license_group`
- **THEN** the result reports `sync_in_progress` with a reason and modifies no
  configuration file

#### Scenario: The configured listing stays callable during a sync

- **GIVEN** a repository synchronization in progress
- **WHEN** the client calls `list_configured_licenses`
- **THEN** the result proceeds normally and reports the configured records