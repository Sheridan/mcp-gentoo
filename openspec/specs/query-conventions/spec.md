# query-conventions Specification

## Purpose

Defines the shared request and response conventions every mcp-gentoo tool
follows: the grammars of package-atom, regular-expression, and flag-name
parameters with their invalid-input statuses, pagination of unbounded lists,
progress signalling for long-running calls, and the principle that tool output
hides nothing.

## Requirements

### Requirement: Package-atom parameters accept the PMS atom subset Portage validates

A package-atom parameter SHALL accept the atom forms Portage validates:
`category/package`, `=category/package-version` with a version glob after a
digit, operator forms (`>=`, `<=`, `~`), slot suffixes, and USE-dependency
suffixes. Forms Portage rejects — name globs such as `category/*` and bare
category names — SHALL be reported as `invalid_atom` with a reason, never
silently widened.

#### Scenario: A plain package atom is accepted

- **WHEN** the caller passes `category/package`
- **THEN** the tool proceeds with it as the filter

#### Scenario: A name glob is rejected

- **WHEN** the caller passes a name glob such as `category/*`
- **THEN** the tool reports `invalid_atom` with a reason

#### Scenario: A bare category is rejected

- **WHEN** the caller passes a bare category name
- **THEN** the tool reports `invalid_atom` with a reason

### Requirement: Search-string parameters are case-sensitive regular expressions

A search-string parameter SHALL be interpreted as a case-sensitive regular
expression with search (unanchored substring) semantics. An invalid pattern
SHALL be reported as `invalid_pattern` with a reason.

#### Scenario: A substring pattern matches

- **WHEN** the pattern matches part of a candidate string
- **THEN** candidates containing that substring match

#### Scenario: Case differs

- **WHEN** a candidate differs from the pattern only by case
- **THEN** it does not match

#### Scenario: An invalid pattern is reported

- **WHEN** the caller passes a pattern that cannot compile
- **THEN** the tool reports `invalid_pattern` with a reason

### Requirement: USE-flag names follow the flag-name grammar

A USE-flag parameter SHALL accept names matching the PMS flag grammar —
letters, digits, and the characters `+`, `_`, `@`, `-`. A name violating the
grammar SHALL be reported as `invalid_flag` with a reason.

#### Scenario: A valid flag name is accepted

- **WHEN** the caller passes a name matching the grammar
- **THEN** the tool proceeds with it

#### Scenario: An invalid flag name is rejected

- **WHEN** the name contains a character outside the grammar
- **THEN** the tool reports `invalid_flag` with a reason

### Requirement: Argument misuse refuses with a status and a reason, never as an exception

A tool SHALL refuse an argument it cannot honor from caller-controllable input — a value outside an accepted domain, a combination of mutually exclusive parameters — by returning a failure status and a human- and LLM-readable reason in its ordinary result, never by raising an exception. The `is_error` surface stays bounded to what no tool controls: a schema type failure and an unexpected server fault. A refused call performs no work.

#### Scenario: An out-of-domain value refuses with a status

- **WHEN** a client passes an argument outside the tool's accepted domain
- **THEN** the result is an ordinary result carrying the domain's failure status and a reason naming the offending argument — never an `is_error` result

#### Scenario: A wrongly typed argument stays with the schema layer

- **WHEN** a client passes an argument whose JSON type fails the tool's input schema
- **THEN** the call is reported as an `is_error` result carrying the schema message, and the tool handler never runs

#### Scenario: A server fault is not a refusal

- **WHEN** a tool fails for a reason the caller did not control
- **THEN** the call surfaces as an error and the server logs the fault — a fault never masquerades as a status refusal

### Requirement: Omitted filter parameters yield the full result set

A filter parameter the caller omits SHALL yield the complete result set for
the named subject; no implicit filtering, sampling, or recency bias is applied.

#### Scenario: No filter supplied

- **WHEN** a list tool is called without a filter
- **THEN** the result covers every matching entry, subject to pagination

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
### Requirement: Pagination arguments outside their domain refuse with invalid_page

The pagination domain — `offset` at least 0, `limit` at least 1 — SHALL refuse a violation with `invalid_page` and a reason naming the offending argument and its received value. This refusal is one shared convention defined here, not restated per tool: every tool that paginates refuses alike.

#### Scenario: A negative offset refuses

- **WHEN** a client passes a negative `offset` to a paginated tool
- **THEN** the result carries status `invalid_page` with a reason naming the offset and its value

#### Scenario: A zero limit refuses

- **WHEN** a client passes `limit` 0
- **THEN** the result carries status `invalid_page` with a reason naming the limit

#### Scenario: In-domain arguments proceed

- **WHEN** `offset` and `limit` are within the domain
- **THEN** the tool proceeds and paginates as usual

### Requirement: Read-window arguments outside their domain refuse with invalid_chunk

The read-window domain — `mode` one of full, head, tail, range; `lines` at least 1; `start_line` required in range mode, at least 1, and refused with any other mode — SHALL refuse a violation with `invalid_chunk` and a reason naming the offending argument. One shared convention across every tool offering the read tool's content modes, not restated per tool.

#### Scenario: An unknown mode refuses

- **WHEN** a client passes a `mode` outside full, head, tail, and range to a read-window tool
- **THEN** the result carries status `invalid_chunk` naming the mode and the accepted set

#### Scenario: A zero line count refuses

- **WHEN** a client passes `lines` 0 to a read-window tool
- **THEN** the result carries status `invalid_chunk` naming the line count

#### Scenario: A range without a start line refuses

- **WHEN** a client passes `mode` range without `start_line`
- **THEN** the result carries status `invalid_chunk` stating that the range mode requires the 1-based start line

#### Scenario: A start line outside the range mode refuses

- **WHEN** a client passes `start_line` with a mode other than range
- **THEN** the result carries status `invalid_chunk` stating that `start_line` belongs to the range mode only

#### Scenario: A zero start line refuses

- **WHEN** a client passes `start_line` 0 in range mode
- **THEN** the result carries status `invalid_chunk` stating the 1-based bound

### Requirement: Long-running tools signal progress to clients that ask for it

A tool whose execution may take a long time SHALL emit progress notifications
during its work when the request carries a progress token, and SHALL return
the ordinary result when the request carries none.

#### Scenario: A client supplies a progress token

- **WHEN** a long-running tool is called with a progress token
- **THEN** progress notifications are emitted while the work proceeds

#### Scenario: A client supplies no token

- **WHEN** the same tool is called without a token
- **THEN** it returns the ordinary result without progress notifications

### Requirement: Tool output hides nothing

Tool output SHALL surface data it could not read with a reason, SHALL identify
the source of the data it reports, and SHALL truncate a result only through
pagination — never through a silent cap. Failure statuses SHALL carry a
human- and LLM-readable reason.

#### Scenario: A package cannot be read

- **WHEN** a scan encounters a package whose metadata is unreadable
- **THEN** the result lists it explicitly with a reason instead of omitting it

#### Scenario: A reported description has a source

- **WHEN** a description is reported
- **THEN** the result identifies where it was read from

#### Scenario: A large list is not silently capped

- **WHEN** the matching entries exceed what one response carries
- **THEN** the result paginates and reports the total rather than dropping
  entries silently

### Requirement: Tree-reading tools refuse while a synchronization runs

While a repository synchronization is in progress, a tool that reads the
package tree SHALL refuse the call with a `sync_in_progress` status and a
reason, rather than return a view of a tree that is being modified. Reading
the tree to validate input counts as reading it, even when the mutation
target is configuration. A tool that reads only configuration or the network
SHALL remain callable. This refusal is one shared convention defined here,
not restated per tool.

#### Scenario: A tree-reading tool is called during a sync

- **WHEN** a client calls a tool that reads the package tree — package
  inspection, search, dependencies, USE-flag listing, or tree-resolving set
  membership — while a synchronization is running
- **THEN** the tool returns a `sync_in_progress` status with a reason and reads
  no tree data

#### Scenario: A configuration-targeted write validated against the tree is called during a sync

- **WHEN** a client calls a tool whose mutation target is configuration but
  whose input validation reads the package tree — a license write validated
  against the repositories' license inventory, a profile switch validated
  against the tree's declarations — while a synchronization is running
- **THEN** the tool returns a `sync_in_progress` status with a reason and
  mutates nothing

#### Scenario: A configuration-only tool is called during a sync

- **WHEN** a client calls a tool that reads only configuration or the network —
  the host configuration report, the installed-repository list, the
  available-repository catalog, or sync status — while a synchronization is
  running
- **THEN** the tool proceeds normally

### Requirement: Filesystem mutations under the repository base refuse during a synchronization

While a repository synchronization runs, a filesystem tool that would mutate
a path under the repository base — the configured location, default
`/var/db/repos` — SHALL refuse with a `sync_in_progress` status and a reason.
A search launched with roots under the repository base SHALL refuse at launch
likewise. A running search SHALL NOT be aborted. Tools outside the repository
base and read-only tools SHALL remain callable.

#### Scenario: A mutation under the repository base is attempted during a sync

- **WHEN** a filesystem mutation tool targets a path under the repository base while a synchronization runs
- **THEN** the tool returns a `sync_in_progress` status with a reason and mutates nothing

#### Scenario: A search is launched under the repository base during a sync

- **WHEN** a search is launched with roots under the repository base while a synchronization runs
- **THEN** the launch returns a `sync_in_progress` status with a reason

#### Scenario: A mutation outside the repository base is attempted during a sync

- **WHEN** a filesystem mutation tool targets a path outside the repository base while a synchronization runs
- **THEN** the tool proceeds normally

#### Scenario: A running search outlives the sync start

- **WHEN** a search is running with roots outside the repository base and a synchronization starts
- **THEN** the search is not aborted and completes normally

### Requirement: Host mutations require an active session and are journaled

A tool that writes to the host SHALL refuse with a `no_active_session` status and a reason when no session is active, and a successful write SHALL record its call in the active session's journal per session-history. The domain is every host writer: the persistent configuration and lifecycle mutators, the scratch writers (source extraction, config-update drafts), the news read-state marks, and run cancellation. This duty is one shared convention defined here, not restated per tool.

#### Scenario: A mutation is attempted with no active session

- **WHEN** a client calls a mutation tool while no session is active
- **THEN** the tool reports `no_active_session` with a reason directing the caller to start a session, and mutates nothing

#### Scenario: A mutation succeeds inside a session

- **WHEN** a client calls a mutation tool inside an active session and it completes successfully
- **THEN** the mutation is applied and the session journal carries the call record

#### Scenario: Read-only tools are not gated

- **WHEN** a client calls a tool that changes nothing on the host — listing, reading, searching, or the session tools themselves — while no session is active
- **THEN** the tool proceeds normally

#### Scenario: A scratch write is attempted with no active session

- **WHEN** a client calls a scratch writer — the source extraction or the config-update draft — while no session is active
- **THEN** the tool reports `no_active_session` and writes nothing

#### Scenario: A cancellation is journaled

- **GIVEN** an active session and a run in progress
- **WHEN** the cancellation tool stops the run
- **THEN** the session journal carries the call record of the cancellation

### Requirement: The session gate precedes every other guard

When a tool checks more than one guard, the checks SHALL run in one order: the session gate first, then the sync guard, then the tool's own gates.

#### Scenario: The session gate answers before the sync guard

- **GIVEN** a synchronization is running and no session is active
- **WHEN** a client calls a real run-start tool
- **THEN** the result reports `no_active_session`, not `sync_in_progress`

### Requirement: The session tools never record themselves

The session tools — `start_session`, `close_session`, the journal readers, and `add_session_comment` — are the journal's own interface: a successful call SHALL NOT appear as a record in `tools_called.json`. Their lifecycle rules are unchanged.

#### Scenario: A comment leaves no self-record

- **GIVEN** an active session
- **WHEN** `add_session_comment` succeeds
- **THEN** `tools_called.json` carries no entry for the comment call

#### Scenario: The journal readers leave no records

- **GIVEN** at least one session with recorded calls
- **WHEN** `list_sessions` or `get_session_record` succeeds
- **THEN** no journal entry is created for the read

### Requirement: Status tools carry the server's observation time

A status tool — one that reports the current or most recent state of a
background run — SHALL carry `observed_at` in every response: the server's wall
clock at the moment the response was produced, rendered as an ISO-8601
timestamp in the host's local time zone with its UTC offset. The field SHALL
be present in every state the tool reports and SHALL be usable as a `since` or
`until` window bound without conversion.

#### Scenario: A running run's status names the observation moment

- **GIVEN** a background run is in progress
- **WHEN** the caller polls the run's status tool
- **THEN** the response carries `observed_at` — the server's clock at the call moment, ISO-8601 in the host's local time zone with its UTC offset — alongside the run's state

#### Scenario: Every status tool and every state carries the field

- **WHEN** a status tool of any kind (`install_status`, `uninstall_status`, `depclean_status`, `sync_status`, `search_status`) responds in any state — idle, running, completed, failed, cancelled, orphaned, or not_found
- **THEN** the response carries `observed_at` just as a running response does

#### Scenario: The observation time anchors a history window without conversion

- **GIVEN** a client holds the `observed_at` of a package status poll
- **WHEN** the client passes that value verbatim as `since` to `package_install_history` or `package_uninstall_history`
- **THEN** the history tool accepts the value without conversion and reports the window as starting at that moment, echoing it as the resolved `window.since` bound

### Requirement: Status tools report a run's state through one vocabulary

A status tool that reports a background run SHALL report its state through one
vocabulary: `idle`, `running`, `completed`, `failed`, `cancelled`, and
`orphaned`. A tool SHALL report only the states that apply to its run; a state
that does not apply SHALL NOT appear in its responses. `success` is not a
state — a run that finished successfully is `completed`.

#### Scenario: A successful run reports completed

- **WHEN** a background run finishes with every targeted unit ok
- **THEN** the run's status tool reports `completed`, never `success`

#### Scenario: A run that cannot be cancelled omits the state

- **GIVEN** a status tool whose run cannot be cancelled and leaves no detectable orphan
- **WHEN** the caller polls the status in any state
- **THEN** the response never carries `cancelled` or `orphaned`

### Requirement: Status tools are pull-style windows that stay callable

A status tool SHALL remain callable while its run is in progress and SHALL
change no package state, so a client can poll it without interrupting or gating
the work it reports. A status tool reads no package tree and SHALL NOT be
refused by the synchronization guard.

#### Scenario: A status tool is polled while its run proceeds

- **GIVEN** a background run is in progress
- **WHEN** the caller polls the run's status tool
- **THEN** the tool reports the running state and changes no package state

#### Scenario: A status tool is not refused during a sync

- **GIVEN** a repository synchronization is running
- **WHEN** the caller polls a status tool
- **THEN** the tool proceeds normally instead of refusing with `sync_in_progress`

### Requirement: A failed status carries a reason

A status tool's `failed` state SHALL carry a human- and LLM-readable `reason`
explaining the failure, per the convention that tool output hides nothing. A
domain whose failures have a stable classification SHALL also carry the problem
class and, when a follow-up action exists, a `next_step` directing the client.

#### Scenario: A failed run reports why

- **GIVEN** a background run finished with failure
- **WHEN** the caller polls the run's status tool
- **THEN** the response carries status `failed` with a `reason` naming the problem

### Requirement: A failed status carries an output tail only when the domain has no other source

A failed status's `reason` SHALL carry a capped tail of the run's output only
when the domain has no other recoverable diagnostic source; where a dedicated
diagnostic path exists, the reason SHALL classify the problem instead of
carrying raw output. A tail carried into a reason SHALL respect the cap and
truncation conventions for tool output, never dropping content silently.

#### Scenario: A build failure classifies instead of dumping

- **GIVEN** a package build failed and its build log is recoverable through the diagnostics capability
- **WHEN** the caller polls the install status
- **THEN** the failed reason carries the problem classification, not a raw output tail

#### Scenario: A sync failure carries its only record

- **GIVEN** a synchronization failed and its subprocess output is the only diagnostic record
- **WHEN** the caller polls the sync status
- **THEN** the failed reason carries a capped tail of the synchronization output

### Requirement: Run status tools carry the run's time bounds

A status tool that reports a background run SHALL carry `started_at` and
`finished_at`, rendered as host-local ISO-8601 with its UTC offset and `null`
while the moment has not happened, and SHALL carry `elapsed` in seconds.

#### Scenario: A running run names its start and not its finish

- **GIVEN** a background run is in progress
- **WHEN** the caller polls the run's status tool
- **THEN** the response carries `started_at`, a null `finished_at`, and `elapsed`

#### Scenario: A finished run names both bounds

- **GIVEN** a background run finished
- **WHEN** the caller polls the run's status tool
- **THEN** the response carries `started_at` and `finished_at`

### Requirement: Job-status tools follow the skeleton, not the run machine

A status tool that tracks an in-memory job rather than a background run —
`search_status` — SHALL carry the pull-style skeleton and `observed_at` and
SHALL report the job's phase (`running`, `completed`, `failed`) and a call
status (`ok`, `not_found`). It is exempt from the run state vocabulary, which
describes background runs rather than in-memory jobs.

#### Scenario: A search job status reports its phase

- **GIVEN** a background search job exists
- **WHEN** the caller polls search_status
- **THEN** the response carries the job's phase and `observed_at`, not the run state vocabulary
