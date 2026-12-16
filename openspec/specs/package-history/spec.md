# package-history Specification

## Purpose

The host's package-event timeline: when packages were installed, updated,
and removed, read from the emerge log — with failed or incomplete attempts
marked — so a client can answer what happened to a package without leaving
the server.

## Requirements

### Requirement: The history tools read the emerge log at its configured location

`package_install_history` and `package_uninstall_history` SHALL read the
host's emerge log, resolved from the Portage `EMERGE_LOG_DIR` setting and
defaulting to `/var/log/emerge.log` — never a hardcoded guess. The response
SHALL identify the log path actually read as its source.

#### Scenario: The default location

- **WHEN** the host sets no `EMERGE_LOG_DIR`
- **THEN** the tools read `/var/log/emerge.log` and the response names that path as its source

#### Scenario: A configured location

- **GIVEN** the host's Portage configuration sets `EMERGE_LOG_DIR` to another directory
- **WHEN** either tool is called
- **THEN** the tools read that directory's `emerge.log` and name the real path as their source

### Requirement: package_install_history reports the merge timeline

`package_install_history` SHALL report one entry per merge event: every
completed merge at its completion time, and every merge start with no
recorded completion with `failed: true` at its start time. Each entry
carries `time` (ISO-8601 UTC) and `cpv`; successful entries carry no
`failed` field. The log records no build-failure reason, so a `failed`
entry states the fact — no completion recorded — and no guessed cause.

#### Scenario: A completed merge

- **GIVEN** the log records a completed merge of a package version
- **WHEN** the tool is called for that package
- **THEN** the response carries an entry with the completion time and CPV and no `failed` field

#### Scenario: A merge start with no completion

- **GIVEN** the log records a merge start whose completion never appears
- **WHEN** the tool is called for that package
- **THEN** the response carries an entry with `failed: true` and the start time

#### Scenario: A retry after an incomplete attempt

- **GIVEN** the log records, for the same CPV, an earlier merge start with no completion and a later merge start followed by its completion
- **WHEN** the tool is called for that package
- **THEN** the response carries the earlier start with `failed: true` and the later start as a successful entry

### Requirement: package_uninstall_history reports the unmerge timeline

`package_uninstall_history` SHALL report one entry per unmerge event:
every successful unmerge, and every unmerge the log explicitly marks as
failed with `failed: true` at its recorded time. An unmerge start carrying
neither a success nor a failure marker is not reported. Entries carry
`time` (ISO-8601 UTC) and `cpv`; successful entries carry no `failed`
field.

#### Scenario: A successful unmerge

- **GIVEN** the log records a successful unmerge of a package version
- **WHEN** the tool is called for that package
- **THEN** the response carries an entry with the unmerge time and CPV and no `failed` field

#### Scenario: An explicitly failed unmerge

- **GIVEN** the log records an unmerge failure line for a package version
- **WHEN** the tool is called for that package
- **THEN** the response carries an entry with `failed: true` and the failure line's time

#### Scenario: An unmerge start with no marker

- **GIVEN** the log records an unmerge start with neither a success nor a failure line
- **WHEN** the tool is called for that package
- **THEN** the response carries no entry for that start

### Requirement: The package parameter filters by atom and is optional

Both tools SHALL accept an optional `package` atom parameter in the
query-conventions atom grammar; an invalid atom reports `invalid_atom`
with a reason. An omitted parameter yields the full history. Matching
SHALL test each entry CPV against the parsed atom — so a package removed
from every tree still reports its history — and slot and USE suffixes
SHALL be accepted by the grammar but ignored when matching.

#### Scenario: An atom filter

- **GIVEN** the log records events for several packages
- **WHEN** the tool is called with one package's atom
- **THEN** the response carries entries only for that package's CPVs

#### Scenario: The parameter is omitted

- **WHEN** the tool is called without a package parameter
- **THEN** the response carries the full history for all packages

#### Scenario: An invalid atom

- **WHEN** the tool is called with a form Portage rejects, such as `dev-libs/*`
- **THEN** the response reports `invalid_atom` with a reason

#### Scenario: A package no tree carries

- **GIVEN** a package in the log exists in no configured repository
- **WHEN** the tool is called with that package's atom
- **THEN** the response carries its history — reading history does not depend on the tree

### Requirement: History results paginate newest-first

Results SHALL paginate per query-conventions: `offset` at least 0, `limit`
defaulting to 512, and `total` — the number of all matching entries,
successes and failures alike. Entries SHALL be sorted by time, newest
first, with a deterministic tie order so pages are stable; each call
reflects the log as of that call.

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

### Requirement: A missing or unreadable log reports log_unavailable

When the emerge log is absent or cannot be read, both tools SHALL report
`log_unavailable` with a reason naming the path and the error — not an
empty success that would be indistinguishable from "no history". An
existing but empty log is a success: `ok` with zero entries and zero total.

#### Scenario: No log file

- **WHEN** either tool is called and no log exists at the resolved path
- **THEN** the response reports `log_unavailable` with a reason naming the path

#### Scenario: An empty log

- **GIVEN** the log exists but records no events
- **WHEN** either tool is called
- **THEN** the response reports `ok` with an empty entry list and total 0

### Requirement: The parser accepts both marker generations and tolerates log noise

Merge starts SHALL be recognized in both the Portage 3.x form
(`>>> emerge (i of N) <cpv> to /`) and the 2.x form (`>>> Emerging ...`);
completion and unmerge markers are format-stable. Lines matching no known
marker SHALL be skipped, and a completion whose start is absent — a rotated
log head — SHALL be tolerated rather than fatal.

#### Scenario: An older-format start

- **GIVEN** the log records a merge start in the Portage 2.x form
- **WHEN** the install tool is called
- **THEN** that attempt is reported like any other merge event

#### Scenario: Unknown log lines

- **GIVEN** the log carries lines matching no known marker
- **WHEN** either tool is called
- **THEN** the call succeeds and reports the recognized events