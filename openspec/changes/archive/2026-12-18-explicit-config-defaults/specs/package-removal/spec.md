# Spec Delta

## MODIFIED Requirements

### Requirement: The check result paginates its package list

The check result list is unbounded, so it SHALL paginate per the query-conventions — `offset`, `limit` (server-configured default, 64 in the shipped configuration), `total` — sorted deterministically, and each entry SHALL carry the package identity, the slot with its active mark, the risk flags, and the file count and size summary.

#### Scenario: A large set paginates

- **GIVEN** a user set with 600 installed members
- **WHEN** the check resolves it with the default limit
- **THEN** the first page carries 64 entries and the result reports total 600

#### Scenario: Pages are stable

- **WHEN** the caller advances the offset over an unchanged tree
- **THEN** every resolved package appears exactly once across the pages