# Spec Delta

## ADDED Requirements

### Requirement: A toolchain family the server does not model is reported unsupported

A toolchain family whose state the server deliberately does not model
(php: its active version lives in SAPI configuration, not a switchable
slot) SHALL be listed with status `unsupported`, an empty version list, no
active version, and a reason, and SHALL NOT carry a suggested package.
Activation SHALL refuse an unsupported toolchain with the same status.
Unsupported is distinct from unavailable-for-activation: recognized but
deliberately unmanageable, versus manageable but missing its module.

#### Scenario: An unsupported family is listed

- **WHEN** the listing tool is called
- **THEN** the php entry is reported with status `unsupported`, a reason,
  and no package suggestion, while every supported toolchain is reported
  normally

#### Scenario: Activation refuses an unsupported toolchain

- **WHEN** the caller asks to activate a version of an unsupported toolchain
- **THEN** the result reports `unsupported`
- **AND** no toolchain state or configuration file is modified