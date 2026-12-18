# Spec Delta

## MODIFIED Requirements

### Requirement: Write tools record mutations in the session journal

The `add_package_env` and `remove_package_env` tools SHALL apply the query-conventions session-gate convention — the refusal and journaling duty is shared and not restated here. Their journal entries carry the request and the resulting payload, and a refusal leaves `/etc/portage/package.env` and `/etc/portage/env` untouched.

#### Scenario: A write is journaled

- **WHEN** a write tool succeeds within an active session
- **THEN** the session journal carries the mutation with its request and payload

#### Scenario: A write without a session is refused

- **WHEN** a client calls a write tool with no active session
- **THEN** the result reports `no_active_session` and no configuration file is modified