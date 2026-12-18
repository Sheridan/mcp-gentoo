# Spec Delta

## MODIFIED Requirements

### Requirement: The file list paginates and reports totals

The result SHALL paginate the full entry list with `offset` and `limit` (server-configured default — 64 in the shipped configuration) and SHALL report `total`, the number of entries across all listed versions. `total_size` SHALL be the sum of the sizes of the existing files — directories and missing entries excluded — computed over the full list, not the page.

#### Scenario: A package with more files than one page

- **GIVEN** a package with 1200 recorded files
- **WHEN** the tool is called with the default limit
- **THEN** the result carries 64 entries, `total` 1200, and a `total_size` covering all 1200 files