# Spec Delta

## MODIFIED Requirements

### Requirement: install_status reports the current or most recent run

The status tool SHALL report the current or most recent run with its kind,
targets, effective start flags, and one of these states: `running` (with state
`resolving`, `building`, or `finishing`; the current package and phase when
emerge's output markers are recognized, `unknown` when they are not),
`completed`, `failed`, `cancelled`, `orphaned`, or `interrupted` — a run the
previous daemon's shutdown terminated, reported from the journal until a new
run replaces it. With no run to report and no interruption to recall, the tool
SHALL report `idle`. The tool SHALL be strictly read-only toward the host and
the journal.

#### Scenario: Running with a recognized package

- **GIVEN** a run is building and emerge's output names the current package
- **WHEN** the caller polls the status
- **THEN** the response reports state `building` with the current package and its phase

#### Scenario: Unrecognized markers degrade honestly

- **GIVEN** a run is building and no marker is recognized
- **WHEN** the caller polls the status
- **THEN** the response reports state `running` with current package `unknown`, and the run is not failed

#### Scenario: The status reports the run's flags

- **GIVEN** a run started with `update`, `deep`, and `newuse` enabled
- **WHEN** the caller polls the status
- **THEN** the response reports kind `update` and the flags showing update, deep, and newuse in effect

#### Scenario: Last run persists

- **GIVEN** a run completed
- **WHEN** the caller polls the status later
- **THEN** the completed result is still reported until a new run replaces it

#### Scenario: An interrupted run is reported after the restart

- **GIVEN** the previous daemon's shutdown interrupted a run and no new run
  has started since
- **WHEN** the caller polls the status
- **THEN** the response reports `interrupted` with the run's kind, targets,
  and the recovery line — restart the run, already-merged packages are skipped

### Requirement: A restarted daemon detects an orphaned run

The runner SHALL record the spawned subprocess's pid so that after a daemon
restart a still-alive run is detected and reported as `orphaned` rather than
silently lost. A run whose process died with the daemon under a controlled stop
leaves its journal record `interrupted`; a daemon that died without running the
interrupt leaves the record unfinished.

#### Scenario: Orphan detected after restart

- **GIVEN** a run's emerge process is alive after the daemon restarted
- **WHEN** the caller polls the status
- **THEN** the response reports the run as `orphaned` with the process information

### Requirement: The journal record is finalized by the runner

Each real start SHALL journal a deferred record (`finished` false) carrying
the immediate result. The record SHALL be finalized in place, exactly once,
with the terminal result — completed, failed, or cancelled by the runner, or
`interrupted` by the shutdown interrupt when a controlled stop ended the run —
targeting the initiating session's journal even when that session has closed,
and never reactivating it; the first finalization wins over any later report.
An unfinished record SHALL mean exactly one thing: the outcome is unknown
because the daemon died without running the interrupt.

#### Scenario: Finalization on success

- **GIVEN** a run started in session S
- **WHEN** the run completes
- **THEN** the journal record for the start call is finalized with the terminal result and `finished` true

#### Scenario: Finalization after session close

- **GIVEN** the initiating session closed while the run was active
- **WHEN** the run completes
- **THEN** the record is still finalized in the closed session's journal and the session is not reactivated

#### Scenario: The interrupt finalizes on a controlled stop

- **GIVEN** a run is active when the service receives the shutdown signal
- **WHEN** the shutdown interrupt runs
- **THEN** the journal record reads `finished` true with the `interrupted` result

#### Scenario: Daemon death leaves the record unfinished

- **GIVEN** a daemon dies before any run conclusion and without running the
  shutdown interrupt
- **WHEN** the journal is read after restart
- **THEN** the start record still reads `finished` false — the visible signal that the work never concluded