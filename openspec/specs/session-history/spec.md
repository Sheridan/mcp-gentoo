# session-history Specification

## Purpose

The host's audit journal: session-scoped durable records of every successful
host mutation — and every planning call whose record feeds a later decision —
with its parameters and result, annotated by the LLM with the purpose behind
the changes, readable by humans and LLMs across the host's whole life.

## Requirements

### Requirement: The journal lives under a configurable data directory

The server SHALL load its data directory from the optional `[paths] data`
configuration key, defaulting to `/var/lib/mcp-gentoo`, and SHALL keep the
journal under `<data>/history`. A wrong-typed or non-absolute value SHALL
fail startup naming the key. The server SHALL create the journal root at
startup when it is absent.

#### Scenario: The section is absent

- **WHEN** the configuration carries no `[paths]` section
- **THEN** the server starts and keeps the journal under
  `/var/lib/mcp-gentoo/history`

#### Scenario: A custom data directory is configured

- **WHEN** `[paths] data` names an absolute path
- **THEN** the journal is kept under `<that path>/history`

#### Scenario: An invalid data directory is configured

- **WHEN** `[paths] data` is not a string or is not absolute
- **THEN** startup fails with a configuration error naming the key

### Requirement: start_session opens the session and carries the annotation duty

`start_session` SHALL create the session directory under the journal root
as `<YYYY.MM.DD>/<HH.MM.SS.mmm>`, milliseconds zero-padded so session ids
sort chronologically — record the start time in `session.json`, and return
the session id together with English instruction text: the session spans
the user's whole request; `close_session` comes when the client is about to
report the request's completion, decided once and not re-verified; the
recording is automatic and the client writes no journal files; work
continuing after a close starts a new session; and any change whose purpose
is not evident from the change itself is commented via
`add_session_comment`, comments being accepted after the close as well.

#### Scenario: A session is started

- **WHEN** a client calls `start_session` and no session is active
- **THEN** a session directory `<YYYY.MM.DD>/<HH.MM.SS.mmm>` with
  zero-padded components is created, `session.json` records the start, and
  the result carries the session id `YYYY.MM.DD/HH.MM.SS.mmm` and the
  instruction text

#### Scenario: The date directory is created on demand

- **WHEN** a session starts on a date that has no directory yet
- **THEN** the date directory and the session directory beneath it are both
  created

#### Scenario: Directory names sort chronologically

- **WHEN** sessions are started minutes and hours apart
- **THEN** their session ids — the directories' relative paths — sorted
  lexicographically, are in the order the sessions were started

#### Scenario: The instruction text states a decisive close criterion

- **WHEN** a client calls `start_session` and no session is active
- **THEN** the instruction text states that the session spans the user's
  whole request, that `close_session` comes when reporting the request's
  completion without re-verification, that the recording is automatic and
  the client writes no journal files, and that work continuing after a
  close starts a new session

### Requirement: Only one session is active at a time

While a session is active, `start_session` SHALL refuse with a
`session_already_active` status and a reason, creating nothing.

#### Scenario: A start is attempted while a session is active

- **WHEN** a client calls `start_session` while a session is active
- **THEN** the tool reports `session_already_active` with a reason and no
  session directory is created

### Requirement: close_session closes the session and returns a summary

`close_session` SHALL mark the active session closed in `session.json` and
return a summary carrying the recorded-call count and the comment count.
With no active session it SHALL refuse with a `no_active_session` status.

#### Scenario: A session is closed after work

- **WHEN** a client calls `close_session` on a session that recorded 3 calls
  and 1 comment
- **THEN** the session is marked closed and the summary carries 3 and 1

#### Scenario: A close is attempted with no active session

- **WHEN** a client calls `close_session` and no session is active
- **THEN** the tool reports `no_active_session` and nothing is modified

### Requirement: A session lives a day past its last write

A session SHALL be active only when it is the most recent session directory by path, is not closed, and its newest file was modified within the configured liveness window — one day in the shipped configuration. After a restart the server SHALL adopt the most recent qualifying session as active — liveness keys on session ids and file modification times, never on create time, which the host does not expose reliably. A comment added to an older closed session SHALL NOT make it active.

#### Scenario: A fresh session accepts mutations

- **WHEN** the most recent session is unclosed and its newest file was
  modified an hour ago
- **THEN** the session is active and mutations record into it

#### Scenario: A lapsed session refuses mutations

- **WHEN** the most recent session is unclosed but its newest file was
  modified 25 hours ago
- **THEN** no session is active and a mutation refuses with
  `no_active_session`

#### Scenario: A restart adopts the fresh session

- **WHEN** the server restarts while the most recent session is unclosed and
  its newest file was modified an hour ago
- **THEN** that session is active and further mutations record into it

#### Scenario: A late comment does not revive a closed session

- **WHEN** `add_session_comment` writes into an older closed session
- **THEN** the comment is stored and the session does not become active
### Requirement: Successful mutations are recorded with their full payload

When a mutation tool completes successfully, the server SHALL append one
journal entry to the active session's `tools_called.json`: a unique
epoch-microsecond id, the tool name, the call parameters, the tool result as
returned — never capped — and `finished` set true. A refused or failed call
SHALL record nothing. Two calls landing in the same second SHALL carry
distinct ids.

#### Scenario: A successful mutation is recorded

- **WHEN** a mutation tool completes successfully inside an active session
- **THEN** `tools_called.json` carries one entry with a microsecond id, the
  tool name, the parameters, the result, and `finished` true

#### Scenario: A refused mutation records nothing

- **WHEN** a mutation tool refuses with `protected_path`
- **THEN** the journal carries no entry for the call

#### Scenario: Two mutations share a second

- **WHEN** two mutations complete within the same second
- **THEN** both are recorded, under distinct ids

### Requirement: Planning calls are recorded with their full payload

A planning call whose recorded payload feeds a later decision — the uninstall
check — SHALL be recorded in the active session's journal the same way as a
mutation: unique epoch-microsecond id, tool name, call parameters, and the
full decision snapshot, never capped, independently of any pagination the
tool response applies. A refused or failed call SHALL record nothing.

#### Scenario: A planning call records its full snapshot

- **WHEN** `uninstall_packages_check` completes inside an active session
- **THEN** the journal entry carries the full per-package file snapshot, although the tool response paginates

#### Scenario: A refused planning call records nothing

- **WHEN** `uninstall_packages_check` refuses with `invalid_target`
- **THEN** the journal carries no entry for the call

### Requirement: Asynchronous planning calls are finalized by the worker at the run's end

A planning call that returns before its work completes — the depclean check —
SHALL be recorded in the session's journal unfinished with its immediate
result, and its worker SHALL finalize the record in place exactly once at the
run's end with the terminal decision: the full decision snapshot on success,
the failure result on failure. Like every planning call, a refused start
records nothing.

#### Scenario: An asynchronous planner records unfinished at start

- **WHEN** `depclean_check` starts inside an active session
- **THEN** the journal entry carries `finished` false with the immediate started result

#### Scenario: The worker finalizes the planner record with the snapshot

- **GIVEN** a depclean check whose planner run completed with removal targets
- **WHEN** the run ends
- **THEN** the journal entry carries `finished` true with the full per-target file snapshot

#### Scenario: A failed planner run finalizes with its failure

- **GIVEN** a depclean check whose planner run failed
- **WHEN** the run ends
- **THEN** the journal entry carries `finished` true with the failure result

### Requirement: A failed journal write leaves the mutation applied and the gap reported

When a successful mutation cannot be written to the journal, the mutation
SHALL stand, the tool result SHALL report that the audit record is missing,
and the server SHALL log the failure at warning level.

#### Scenario: The journal is unwritable

- **WHEN** a mutation succeeds but its journal write fails
- **THEN** the mutation is applied, the result reports the missing audit
  record, and a warning is logged

### Requirement: Unfinished records are finalized exactly once

A mutation returning before its work completes SHALL be recorded with
`finished` false and its immediate result. The entry SHALL be updated in place —
`finished` true with the final result — exactly once, in its initiating
session's journal: the component owning the work finalizes it — the worker at
the run's end, the first status observation where the worker does not finalize
(repository sync), or the shutdown interrupt when a controlled stop ended the
work. A daemon death without the interrupt leaves `finished` false; a closed
session still receives finalization.

#### Scenario: An asynchronous call is recorded unfinished

- **WHEN** a mutation that returns before its work completes is called in an
  active session
- **THEN** the entry carries `finished` false and the immediate result

#### Scenario: The worker finalizes without a poll

- **GIVEN** an installation or uninstallation run whose status was never
  polled
- **WHEN** the run ends
- **THEN** the journal entry carries `finished` true with the final result

#### Scenario: Completion is observed once

- **WHEN** status reporting first observes the finished work of a run whose
  worker does not finalize, and is polled again afterwards
- **THEN** the first observation finalizes the entry in place and the second
  changes nothing

#### Scenario: A closed session still receives finalization

- **WHEN** the initiating session was closed before the work was finalized
- **THEN** the entry is finalized in its journal and the session does not
  become active

#### Scenario: A controlled stop finalizes the interrupted work

- **GIVEN** a run in flight when the service receives a shutdown signal
- **WHEN** the shutdown interrupt finalizes the work
- **THEN** the entry carries `finished` true with the `interrupted` result

#### Scenario: The first finalization wins

- **GIVEN** the shutdown interrupt finalized an entry
- **WHEN** a later finalization attempt for the same entry arrives
- **THEN** the entry is unchanged

#### Scenario: The daemon dies mid-work

- **WHEN** the daemon dies before the work is finalized and without running
  the shutdown interrupt
- **THEN** the entry remains `finished` false

### Requirement: Comments annotate the whole session

`add_session_comment` SHALL append a comment to the session: a markdown file
named with its own epoch-microsecond id, carrying a header with the local
date and time and the given text below. Comments SHALL accumulate, and the
tool SHALL accept comments for closed sessions — it is not gated by session
liveness. Empty text SHALL be refused with an `invalid_comment` status; an
unknown session SHALL report `not_found`.

#### Scenario: A comment is added

- **WHEN** a client calls `add_session_comment` with text for a session
- **THEN** a file named with a microsecond id is created in the session
  directory, headed with the local date and time and carrying the text

#### Scenario: Comments accumulate

- **WHEN** two comments are added to one session
- **THEN** both files exist and the first is unchanged

#### Scenario: Empty text is refused

- **WHEN** a client calls `add_session_comment` with empty text
- **THEN** the tool reports `invalid_comment` and writes nothing

#### Scenario: An unknown session is reported

- **WHEN** a client calls `add_session_comment` for a session id that does
  not exist
- **THEN** the tool reports `not_found`

### Requirement: list_sessions paginates the journal index

`list_sessions` SHALL list every session — id, local start time, state
(`active`, `closed`, `lapsed`, or `unreadable`), recorded-call count, and
comment count — paginated with `offset`, `limit`, and `total` per
query-conventions, and SHALL identify the active session when one exists. A
session whose directory matches the id grammar but whose record file cannot
be read SHALL be surfaced with state `unreadable` rather than hidden.

#### Scenario: The index paginates

- **WHEN** more sessions exist than the limit
- **THEN** the result carries one page of entries with their counts and the
  total

#### Scenario: The active session is identified

- **WHEN** a session is active
- **THEN** its entry is marked active

#### Scenario: An unreadable session is surfaced

- **WHEN** a session directory matches the id grammar but its record file
  cannot be read
- **THEN** the listing carries that session with state `unreadable`

### Requirement: get_session_record is a session's entry point

`get_session_record` SHALL report the session's lifecycle — start and close
times, or open state — its call records with ids, tool names, local times,
and `finished` flags, and its comments with ids and local times. An unknown
session id SHALL report `not_found`.

#### Scenario: A session with calls and comments is reported

- **WHEN** a client calls `get_session_record` for a session holding 2 call
  records and 1 comment
- **THEN** the result carries the lifecycle state, both record ids with
  tool names and times, and the comment id with its time

#### Scenario: An unknown session is reported

- **WHEN** a client calls `get_session_record` for a nonexistent session id
- **THEN** the tool reports `not_found`

### Requirement: get_session_meta returns one record in full

`get_session_meta` SHALL return the stored record for one of the session's
call-record ids — tool, parameters, and result exactly as recorded, with
nothing hidden — and SHALL report `not_found` for an unknown id.

#### Scenario: A record is returned uncapped

- **WHEN** a client calls `get_session_meta` with a valid record id
- **THEN** the result carries the full stored payload, uncapped

#### Scenario: An unknown record is reported

- **WHEN** a client calls `get_session_meta` with an id the session does not
  carry
- **THEN** the tool reports `not_found`

### Requirement: get_session_comment returns one comment with read modes

`get_session_comment` SHALL return the comment text for one of the
session's comment ids, supporting the read tool's content modes — whole
content, head and tail lines, and a middle range — and SHALL report
`not_found` for an unknown id.

#### Scenario: The whole comment is returned

- **WHEN** a client calls `get_session_comment` with a valid comment id
- **THEN** the result carries the full comment text

#### Scenario: Head lines are returned

- **WHEN** a client calls `get_session_comment` in head mode for N lines
- **THEN** the result carries the first N lines of the comment

#### Scenario: An unknown comment is reported

- **WHEN** a client calls `get_session_comment` with an id the session does
  not carry
- **THEN** the tool reports `not_found`

### Requirement: The session_already_active refusal recalls the active session

When `start_session` refuses with `session_already_active`, the refusal SHALL
carry a bounded recall digest of the active session: its recent recorded calls
(tool, local time, `finished` flag), the total record count, and, when the
newest finished record carries an interrupted run result, that run's identity
and recovery line. The refusal SHALL name `get_session_record` and
`get_session_meta` for the full picture and state the choice: continue under
the session, or close it and start a new one.

#### Scenario: The refusal recalls what the session did

- **GIVEN** an active session holding recorded calls
- **WHEN** a client calls `start_session` and the refusal fires
- **THEN** the refusal lists the session's recent recorded calls with their
  tools, times, and `finished` flags, plus the total record count
- **AND** it states that work can continue under the session or that
  `close_session` followed by a new start begins fresh

#### Scenario: An interrupted run is recalled inline

- **GIVEN** the active session's newest finished record carries an interrupted
  run result
- **WHEN** `start_session` refuses
- **THEN** the refusal carries that run's kind, targets, and recovery line

#### Scenario: The digest stays bounded

- **GIVEN** an active session holding more recorded calls than the digest bound
- **WHEN** `start_session` refuses
- **THEN** the refusal carries the most recent entries within the bound and the
  total count, pointing at `get_session_record` for the full list
