# Spec Delta

## MODIFIED Requirements

### Requirement: The verification itself never crashes

A check that cannot be performed — a missing symbol, an introspection error
— SHALL be recorded as a discrepancy instead of aborting the verification.
The verification SHALL complete every manifest entry before reporting. One
carve-out, as a warning rather than a discrepancy: when the host's own
configuration (for example a `make.conf` the settings loader rejects) breaks
the settings probe, the settings-dependent entries SHALL be skipped and the
gate SHALL pass with the warning logged.

#### Scenario: Introspection failure becomes a discrepancy

- **GIVEN** a Portage symbol whose signature cannot be introspected
- **WHEN** the verification reaches that entry
- **THEN** it records a "could not verify" discrepancy naming the symbol and
  continues with the remaining entries

#### Scenario: A host configuration error skips the settings tier

- **GIVEN** a `make.conf` the Portage settings loader rejects
- **WHEN** the verification reaches the settings-dependent manifest entries
- **THEN** it logs a warning, skips those entries without recording
  discrepancies, and completes the remaining entries