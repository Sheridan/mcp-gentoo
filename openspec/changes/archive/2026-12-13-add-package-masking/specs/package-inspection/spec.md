# Spec Delta

## ADDED Requirements

### Requirement: Each version reports the reasons it is masked

Every version in the result SHALL report the reasons that version is masked on
the server host, phrased for LLM clients — `package.mask` for a mask-configuration
or profile mask, keyword requirements in the dependency tools' vocabulary, and
other mechanisms (LICENSE, PROPERTIES, RESTRICT, EAPI) passed through as
reported. The list is empty exactly when `masked` is false; all existing fields
are unchanged.

#### Scenario: A version masked by mask configuration

- **WHEN** a version is masked through `package.mask` or a repository profile
- **THEN** its entry lists `package.mask` among the masking reasons
- **AND** its `masked` field is true
- **AND** the reason states no user or profile source

#### Scenario: A version masked by a keyword requirement

- **WHEN** a version's tree `KEYWORDS` carry only `~amd64` and no accepted token covers it on the host
- **THEN** its entry reports the phrased keyword requirement among the masking reasons
- **AND** its `masked` field is true

#### Scenario: An unmasked version reports no reasons

- **WHEN** a version is not masked on the host
- **THEN** its entry reports an empty masking-reasons list
- **AND** its `masked` field is false

#### Scenario: The reasons list and the masked flag agree

- **WHEN** any version's `masked` field is true
- **THEN** its masking-reasons list is non-empty