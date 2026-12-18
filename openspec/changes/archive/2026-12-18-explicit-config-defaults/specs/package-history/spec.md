# Spec Delta

## MODIFIED Requirements

### Requirement: History results paginate newest-first

Results SHALL paginate per query-conventions: `offset` at least 0, `limit` defaulting to the server-configured page size (64 in the shipped configuration), and `total` — the number of all matching entries, successes and failures alike. Entries SHALL be sorted by time, newest first, with a deterministic tie order so pages are stable; each call reflects the log as of that call.

#### Scenario: Paging reaches every entry

- **WHEN** a client pages through the results advancing the offset
- **THEN** every matching entry is reachable exactly once and `total` stays the count of all matching entries

#### Scenario: An offset past the end

- **WHEN** the offset exceeds the number of matching entries
- **THEN** the response carries an empty entry list and the unchanged total

#### Scenario: A call during an active build

- **GIVEN** an emerge run is merging a package when the tool is called
- **WHEN** the tool reads the log
- **THEN** that in-progress merge may appear with `failed: true` until its completion line is written — the response is a snapshot of the log as of the call