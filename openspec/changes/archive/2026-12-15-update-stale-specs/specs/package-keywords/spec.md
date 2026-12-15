# Spec Delta

## MODIFIED Requirements

### Requirement: remove_keywords withdraws named tokens and preserves the rest

The server SHALL provide a `remove_keywords` tool that removes exactly the
named tokens from the targeted package's configuration records, preserving
every other token on the line. A record left without tokens SHALL be removed,
returning the package to its tree-defined keywords. An atom with no
configured record, or whose records carry none of the requested tokens,
SHALL report `not_found`, its reason naming the case. Removal SHALL apply
partially: one atom's failure SHALL NOT block another.

#### Scenario: Partial removal preserves the remainder

- **WHEN** a record carries `~amd64` and `~x86` and the client removes `~amd64`
- **THEN** the record remains carrying `~x86`
- **AND** the result reports `~amd64` as `removed`

#### Scenario: Last token removes the record

- **WHEN** the removal empties the atom's record
- **THEN** the record is removed from its configuration file
- **AND** the result reports the tokens as `removed`

#### Scenario: Unconfigured atom reports not_found

- **WHEN** the client removes tokens for an atom with no configuration record anywhere
- **THEN** the result reports that atom as `not_found`
- **AND** no file is modified for it

#### Scenario: Records without the tokens report not_found

- **WHEN** the client removes tokens for an atom whose configured records
  exist but carry none of the requested tokens
- **THEN** the result reports that atom as `not_found` with a reason stating
  that the records carry none of the requested tokens
- **AND** no file is modified for it

## ADDED Requirements

### Requirement: Write tools record mutations in the session journal

Every successful keyword write tool SHALL record its mutation in the session
journal, carrying the request and the resulting payload, consistent with the
other configuration write tools. A write without an active session SHALL be
refused with `no_active_session` and SHALL NOT modify the configuration.

#### Scenario: A write is journaled

- **WHEN** `add_keywords` or `remove_keywords` succeeds within an active
  session
- **THEN** the session journal carries the mutation with its request and
  payload

#### Scenario: A write without a session is refused

- **WHEN** a client calls a keyword write tool with no active session
- **THEN** the result reports `no_active_session`
- **AND** no configuration file is modified