# Spec Delta

## ADDED Requirements

### Requirement: Write tools record mutations in the session journal

Every successful masking write tool SHALL record its mutation in the session
journal, carrying the request and the resulting payload, consistent with the
other configuration write tools. A write without an active session SHALL be
refused with `no_active_session` and SHALL NOT modify the configuration.

#### Scenario: A write is journaled

- **WHEN** `mask_package` or `unmask_package` succeeds within an active
  session
- **THEN** the session journal carries the mutation with its request and
  payload

#### Scenario: A write without a session is refused

- **WHEN** a client calls a masking write tool with no active session
- **THEN** the result reports `no_active_session`
- **AND** no configuration file is modified