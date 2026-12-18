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
carries `time` (an ISO-8601 timestamp in the host's local time zone,
rendered with its UTC offset) and `cpv`; successful entries carry no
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
`time` (an ISO-8601 timestamp in the host's local time zone, rendered with
its UTC offset) and `cpv`; successful entries carry no `failed` field.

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

### Requirement: The time-window parameters filter the timeline

Both tools SHALL accept optional `since` and `until` ISO-8601 timestamps as
inclusive window bounds, and an optional `last` — a positive integer with a
lowercase unit suffix (`s`, `m`, `h`, or `d`) — whose lower bound SHALL be
the moment of the call minus that duration. A timestamp without a UTC offset
SHALL be read as host-local; a date-only value SHALL mean that day's
host-local midnight. An omitted parameter
SHALL leave that side unbounded; omitting all three SHALL yield the full
history.

#### Scenario: An absolute window

- **GIVEN** the log records events on several days
- **WHEN** the tool is called with a `since` and an `until` bounding two of those days
- **THEN** the response carries exactly the entries at or between the bounds — inclusive — and none outside

#### Scenario: A relative window

- **WHEN** the tool is called with `last` set to a duration of seven days
- **THEN** the response carries the entries from the call moment minus seven days onward, and none earlier

#### Scenario: A date-only bound

- **WHEN** the tool is called with `since` set to a date-only value
- **THEN** the window starts at that date's midnight in the host's local time zone

#### Scenario: The parameters are omitted

- **WHEN** the tool is called without `since`, `until`, or `last`
- **THEN** the response carries the full history, unbounded on both sides

#### Scenario: A failed entry that started before the window

- **GIVEN** the log records a merge start before the window with no recorded completion
- **WHEN** the install tool is called with a window excluding that start
- **THEN** the entry is not reported — membership follows the entry's own recorded time

### Requirement: Invalid time-window arguments report invalid_time

Both tools SHALL refuse a time-window argument they cannot honor with
`invalid_time` and a human- and LLM-readable reason: a `since` or `until`
that is not a valid ISO-8601 timestamp, a `last` that is not a positive
integer with a lowercase `s`/`m`/`h`/`d` suffix, a `since` later than the
`until`, a `since` combined with `last`, or a resolved window bound that
falls outside the range expressible as an ISO-8601 timestamp.

#### Scenario: An unparseable timestamp

- **WHEN** the tool is called with a `since` that is not a valid timestamp
- **THEN** the response reports `invalid_time` with a reason

#### Scenario: A malformed duration

- **WHEN** the tool is called with a `last` outside the grammar — no unit, an unknown unit, zero, or a negative value
- **THEN** the response reports `invalid_time` with a reason naming the accepted grammar

#### Scenario: A window that ends before it starts

- **WHEN** the tool is called with a `since` later than the `until`
- **THEN** the response reports `invalid_time` with a reason

#### Scenario: A relative bound combined with an absolute one

- **WHEN** the tool is called with both `since` and `last`
- **THEN** the response reports `invalid_time` with a reason stating the two cannot be combined

#### Scenario: A resolved bound outside the expressible range

- **WHEN** the tool is called with a `last` whose resolved lower bound precedes the earliest timestamp expressible as an ISO-8601 timestamp, or with a `since`/`until` whose offset pushes the resolved bound past either end of that range
- **THEN** the response reports `invalid_time` with a reason naming the constraint — the tool refuses a bound it cannot express instead of crashing while echoing it

### Requirement: The window applies before pagination and is echoed in the response

The window SHALL apply before pagination: `total` SHALL count the entries
inside it, and the sort and page shape SHALL be unchanged. Each `ok`
response SHALL echo the window actually applied as `window` — its `since`
and `until` bounds as ISO-8601 timestamps in the host's local time zone
with their UTC offsets, `null` for an unbounded side — so a `last` query
reports the resolved timestamps its entries were cut at.

#### Scenario: The total counts the window

- **GIVEN** the log carries events inside and outside a window
- **WHEN** the tool is called with that window
- **THEN** `total` equals the number of in-window entries and paging reaches each exactly once

#### Scenario: The resolved window is echoed

- **WHEN** the tool is called with `last` set to a duration
- **THEN** the response's `window.since` names the resolved lower bound and `window.until` is `null`

#### Scenario: An unbounded window is echoed

- **WHEN** the tool is called without time parameters
- **THEN** the response's `window` carries both bounds as `null`

#### Scenario: The window composes with the atom filter

- **GIVEN** the log records events for several packages across several days
- **WHEN** the tool is called with both a package atom and a window
- **THEN** the entries carry that package's CPVs inside the window only, and `total` counts that intersection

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
