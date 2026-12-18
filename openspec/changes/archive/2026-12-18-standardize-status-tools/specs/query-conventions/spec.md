# Spec Delta

## ADDED Requirements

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

## MODIFIED Requirements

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