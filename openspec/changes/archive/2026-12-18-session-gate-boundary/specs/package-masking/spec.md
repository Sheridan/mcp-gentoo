# Spec Delta

## MODIFIED Requirements

### Requirement: Write tools record mutations in the session journal

Masking write tools SHALL apply the query-conventions session-gate convention — the refusal and journaling duty is shared and not restated here. Their journal entries carry the request and the resulting payload, and a refusal leaves `/etc/portage/package.mask` and `/etc/portage/package.unmask` untouched.

#### Scenario: A write is journaled

- **WHEN** `mask_package` or `unmask_package` succeeds within an active session
- **THEN** the session journal carries the mutation with its request and payload

#### Scenario: A write without a session is refused

- **WHEN** a client calls a masking write tool with no active session
- **THEN** the result reports `no_active_session`
- **AND** no configuration file is modified