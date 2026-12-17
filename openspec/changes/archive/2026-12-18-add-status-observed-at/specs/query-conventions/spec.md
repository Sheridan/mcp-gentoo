# Spec Delta

## ADDED Requirements

### Requirement: Status tools carry the server's observation time

A status tool — one that reports the current or most recent state of a
background run — SHALL carry `observed_at` in every response: the server's wall
clock at the moment the response was produced, rendered as an ISO-8601
timestamp in the host's local time zone with its UTC offset. The field SHALL
be present in every state the tool reports and SHALL be usable as a `since` or
`until` window bound without conversion.

#### Scenario: A running run's status names the observation moment

- **GIVEN** a background run is in progress
- **WHEN** the caller polls the run's status tool
- **THEN** the response carries `observed_at` — the server's clock at the call moment, ISO-8601 in the host's local time zone with its UTC offset — alongside the run's state

#### Scenario: Every status tool and every state carries the field

- **WHEN** a status tool of any kind (`install_status`, `uninstall_status`, `depclean_status`, `sync_status`, `search_status`) responds in any state — idle, running, completed, success, failed, cancelled, orphaned, or not_found
- **THEN** the response carries `observed_at` just as a running response does

#### Scenario: The observation time anchors a history window without conversion

- **GIVEN** a client holds the `observed_at` of a package status poll
- **WHEN** the client passes that value verbatim as `since` to `package_install_history` or `package_uninstall_history`
- **THEN** the history tool accepts the value without conversion and reports the window as starting at that moment, echoing it as the resolved `window.since` bound