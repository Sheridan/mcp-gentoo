# Spec Delta

## ADDED Requirements

### Requirement: Each version reports the keywords configured for it

Every version in the result SHALL list the keyword tokens that the host's
keyword configuration records for that version — from `package.accept_keywords`
and legacy `package.keywords` alike — matched as Portage itself matches
configuration atoms. A version with no matching record reports an empty list
and is still returned.

#### Scenario: A version-pinned entry applies to its version only

- **WHEN** the configuration carries `=category/package-1.2.3 **` and the result includes version 1.2.3 and other versions
- **THEN** only the 1.2.3 entry lists `**` among its configured keywords
- **AND** the other versions report an empty configured list

#### Scenario: A bare package entry applies to every version

- **WHEN** the configuration carries `category/package ~amd64`
- **THEN** every version's entry lists `~amd64` among its configured keywords

#### Scenario: A category wildcard grants the category

- **WHEN** the configuration carries `dev-ruby/* ~amd64` and the inspected package is in `dev-ruby`
- **THEN** every version's entry lists `~amd64` among its configured keywords

#### Scenario: An unconfigured version is reported with an empty list

- **WHEN** no configuration record matches the version
- **THEN** the entry reports an empty configured-keywords list
- **AND** the entry is still returned

#### Scenario: A legacy record counts as configured

- **WHEN** the only matching record sits in legacy `package.keywords`
- **THEN** the version's entry lists its tokens

### Requirement: Each version reports its effective keywords

Every version in the result SHALL report the keyword tokens by which that
version is accepted on the server host: its tree `KEYWORDS` resolved against
the host's `ACCEPT_KEYWORDS` and the tokens its configuration records carry. A
version no accepted token covers reports an empty list and is still returned.
These fields report keyword acceptance only — masking state remains the
existing `masked` field's, and no new masking behavior is introduced.

#### Scenario: A stable version on a stable host

- **WHEN** the version's tree `KEYWORDS` include `amd64` and the host accepts `amd64`
- **THEN** the entry reports `amd64` among its effective keywords

#### Scenario: A testing-only version without acceptance

- **WHEN** the version's tree `KEYWORDS` carry only `~amd64`, no configuration record accepts it, and the host accepts `amd64`
- **THEN** the entry reports an empty effective-keywords list
- **AND** the entry is still returned

#### Scenario: Configuration acceptance takes effect

- **WHEN** the version's tree `KEYWORDS` carry only `~amd64` and the configuration records `~amd64` for it
- **THEN** the entry reports `~amd64` among its effective keywords