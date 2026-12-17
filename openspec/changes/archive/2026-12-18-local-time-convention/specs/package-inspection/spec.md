# Spec Delta

## MODIFIED Requirements

### Requirement: Each installed version reports when it was built

Every installed version SHALL report its build time as an ISO-8601 timestamp
in the host's local time zone, rendered with its UTC offset. A version that
is not installed SHALL report no timestamp.

#### Scenario: Installed version reports its build time

- **WHEN** a reported version is installed
- **THEN** its entry reports the build time as an ISO-8601 timestamp in the host's local time zone

#### Scenario: Version is not installed

- **WHEN** a reported version is absent from the installed database
- **THEN** its entry reports no build time