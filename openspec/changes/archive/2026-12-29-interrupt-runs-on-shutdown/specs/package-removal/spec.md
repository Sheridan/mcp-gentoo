# Spec Delta

## MODIFIED Requirements

### Requirement: uninstall_status reports the uninstall run

`uninstall_status` SHALL report `idle` before any uninstall run, then the
current or most recent uninstall run with its targets and one of: `running`
with the elapsed time; `completed` with the `unmerged` package list; `failed`
with a reason from the emerge output and a problem class — `lock` when the
database is locked, `unknown` otherwise; `cancelled` after an operator-gated
cancellation; `orphaned` with the surviving pid; or `interrupted` — a run the
previous daemon's shutdown terminated, reported from the journal until a new
run replaces it. The tool SHALL be strictly read-only.

#### Scenario: Idle before any run

- **WHEN** the caller polls `uninstall_status` with no uninstall run since the daemon started
- **THEN** the response reports `idle`

#### Scenario: Completed carries the unmerged list

- **GIVEN** an uninstall run finished
- **WHEN** the caller polls `uninstall_status`
- **THEN** the response reports `completed` with every unmerged package

#### Scenario: A locked database fails the run

- **GIVEN** another process holds the Portage database lock
- **WHEN** the unmerge run fails on it
- **THEN** the status reports `failed` with problem class `lock`

#### Scenario: An interrupted run is reported after the restart

- **GIVEN** the previous daemon's shutdown interrupted an uninstall run and no
  new run has started since
- **WHEN** the caller polls `uninstall_status`
- **THEN** the response reports `interrupted` with the run's targets and the
  recovery line

### Requirement: The uninstall journal record is finalized exactly once

The uninstall run's journal record SHALL be written unfinished at start and
finalized exactly once with its outcome by the uninstall runner when the run
ends — or with the `interrupted` result by the shutdown interrupt when a
controlled stop ended the run — whether or not `uninstall_status` was polled;
the status tool is strictly read-only and SHALL NOT finalize. A daemon death
without running the interrupt leaves the record unfinished, per
session-history.

#### Scenario: Finalized on observation

- **GIVEN** an uninstall run completed and its status was polled once
- **WHEN** the caller polls again
- **THEN** the journal entry is finalized — by the runner at the end of the
  run — and the second poll changes nothing

#### Scenario: The interrupt finalizes on a controlled stop

- **GIVEN** an uninstall run is active when the service receives the shutdown
  signal
- **WHEN** the shutdown interrupt runs
- **THEN** the journal entry reads `finished` true with the `interrupted` result

#### Scenario: Daemon dies mid-run

- **GIVEN** the daemon dies before the run ends and without running the
  shutdown interrupt
- **THEN** the journal entry remains unfinished