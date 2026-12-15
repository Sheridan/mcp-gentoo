# Spec Delta

## MODIFIED Requirements

### Requirement: Search matches by name and, optionally, by content

A search SHALL take root paths (files or directories) and an optional name
pattern following the query-conventions grammar — case-sensitive unanchored
regex, `invalid_pattern` when it cannot compile. The name pattern SHALL match
each entry's full path; empty matches all. An optional content pattern SHALL
search file contents line by line; empty reads nothing. Missing or unreadable
roots SHALL be surfaced with a reason, not dropped. A root walk SHALL not
follow symlinked directories.

#### Scenario: A name-only search runs

- **WHEN** a search is launched without a content pattern
- **THEN** roots are walked and entries are matched against their full paths
  without reading content

#### Scenario: A content search runs

- **WHEN** a search is launched with a content pattern
- **THEN** regular files whose lines match are returned with their matching lines

#### Scenario: An invalid pattern is passed

- **WHEN** a search is launched with a pattern that cannot compile
- **THEN** the launch reports `invalid_pattern` with a reason

#### Scenario: A root does not exist

- **WHEN** a search is launched with a missing root among valid ones
- **THEN** the missing root is surfaced with a reason and the search proceeds on the rest