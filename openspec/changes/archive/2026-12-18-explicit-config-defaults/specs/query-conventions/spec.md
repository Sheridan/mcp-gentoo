# Spec Delta

## MODIFIED Requirements

### Requirement: Unbounded list results paginate with offset, limit, and total

A tool whose result list is unbounded SHALL accept `offset` and `limit` parameters (offset at least 0, no hard maximum; a call without `limit` carries the server-configured default page size — 64 in the shipped configuration) and SHALL report the total number of matching entries. Results SHALL be sorted deterministically so pages are stable for an unchanged tree, and every entry SHALL be reachable by advancing the offset. Each page reflects the tree as of its own call.

#### Scenario: The first page of a large result

- **WHEN** the matching entries exceed the limit
- **THEN** the result carries the first page and the total

#### Scenario: A call without a limit carries the default page

- **WHEN** a paginated tool is called without a `limit`
- **THEN** the result carries at most the configured default page size — 64 under the shipped configuration — entries and the total

#### Scenario: Advancing the offset

- **WHEN** the caller requests a later offset
- **THEN** the result carries the corresponding page and the same total

#### Scenario: The offset is beyond the end

- **WHEN** the offset reaches or passes the total
- **THEN** the result carries an empty page and the total