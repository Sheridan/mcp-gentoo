# Spec Delta

## ADDED Requirements

### Requirement: Scanning list results paginate per query-conventions

The flag-list tool's and the package tool's result lists SHALL paginate with
`offset`, `limit`, and `total` per query-conventions. The flag-list tool
SHALL order names alphabetically; the package tool SHALL order entries
alphabetically by package atom, one entry per package. Orders are
deterministic for an unchanged tree, so pages are stable and every entry is
reachable by advancing the offset.

#### Scenario: The first page of a large result

- **WHEN** the matching entries exceed the limit
- **THEN** the result carries the first page in the tool's deterministic
  order, and the total

#### Scenario: The offset is beyond the end

- **WHEN** the offset reaches or passes the total
- **THEN** the result carries an empty page and the total