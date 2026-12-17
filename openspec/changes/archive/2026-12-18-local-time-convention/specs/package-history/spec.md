# Spec Delta

## MODIFIED Requirements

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