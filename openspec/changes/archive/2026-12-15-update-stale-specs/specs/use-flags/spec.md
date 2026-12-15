# Spec Delta

## MODIFIED Requirements

### Requirement: Host state and expand membership are reported

The flag metadata tool SHALL report whether the flag is enabled in the host's
effective USE setting, whether host configuration forces or masks it, and —
when the flag is a documented value of a USE_EXPAND variable (a value some
profile-description tier documents for that variable) — the name of that
USE_EXPAND variable. A value of a known USE_EXPAND variable that no tier
documents SHALL report no expand name.

#### Scenario: The flag is enabled on the host

- **WHEN** the flag appears in the host's effective USE setting
- **THEN** the result reports it as enabled on the host

#### Scenario: The flag is a USE_EXPAND value

- **WHEN** the flag is a documented value of a USE_EXPAND variable
- **THEN** the result names that variable

#### Scenario: An undocumented value of a known USE_EXPAND variable

- **WHEN** the flag is a value of a known USE_EXPAND variable that no
  profile-description tier documents
- **THEN** the result reports the flag without an expand name