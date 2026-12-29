# Spec Delta

## MODIFIED Requirements

### Requirement: depclean_status reports the depclean run

`depclean_status` SHALL report `idle` before any depclean run, then the
current or most recent depclean run with one of: `running` with the elapsed
time; `completed` with the removal list (planner) or the `unmerged` list
(executor); `failed` with a reason from the emerge output and a problem class
— `lock` when the database is locked, `unknown` otherwise; `cancelled` after
an operator-gated cancellation; `orphaned` with the surviving pid; or
`interrupted` — a run the previous daemon's shutdown terminated, reported from
the journal until a new run replaces it. The tool SHALL be strictly read-only.

#### Scenario: Idle before any run

- **WHEN** the caller polls `depclean_status` with no depclean run since daemon start
- **THEN** the response reports `idle`

#### Scenario: The executor run completes

- **GIVEN** a depclean unmerge run completed
- **WHEN** the caller polls the status
- **THEN** the report carries `completed` with the unmerged package list

#### Scenario: Cancellation goes through the kind-agnostic cancel tool

- **GIVEN** a depclean run is active
- **WHEN** the operator commands cancellation via `cancel_install`
- **THEN** the run reports `cancelled` and the status reason directs re-checking and restarting for the remainder

#### Scenario: Orphan detection after a daemon death

- **GIVEN** the daemon died while a depclean run was active
- **WHEN** the restarted daemon's status is polled
- **THEN** the report names the surviving pid as `orphaned`

#### Scenario: An interrupted run is reported after the restart

- **GIVEN** the previous daemon's shutdown interrupted a depclean run and no
  new run has started since
- **WHEN** the caller polls `depclean_status`
- **THEN** the report carries `interrupted` with the recovery line

### Requirement: The executor journal record is finalized exactly once

The depclean run's journal record SHALL be written unfinished at start and
finalized exactly once with its outcome by the runner when the run ends — or
with the `interrupted` result by the shutdown interrupt when a controlled stop
ended the run — whether or not `depclean_status` was polled; the status tool is
strictly read-only and SHALL NOT finalize. A daemon death without running the
interrupt leaves the record unfinished, per session-history.

#### Scenario: Finalization without a poll

- **GIVEN** a depclean run whose status was never polled
- **WHEN** the run ends
- **THEN** the journal entry carries `finished` true with the terminal result

#### Scenario: The interrupt finalizes on a controlled stop

- **GIVEN** a depclean run is active when the service receives the shutdown
  signal
- **WHEN** the shutdown interrupt runs
- **THEN** the journal entry reads `finished` true with the `interrupted` result

#### Scenario: The daemon dies mid-unmerge

- **GIVEN** the daemon dies before the run ends and without running the
  shutdown interrupt
- **WHEN** the journal is read after restart
- **THEN** the record still reads unfinished — the outcome is unknown