# Spec Delta

## ADDED Requirements

### Requirement: A shutdown interrupt interrupts the tracked active runs

On a shutdown signal, when the service tracks an active run — a package run
or a repository synchronization — it SHALL interrupt it before exiting: the
run's journal record SHALL be finalized with an `interrupted` result, and the
run's whole process group SHALL be terminated before the process exits,
bounded by a short grace period. When no run is tracked, the service SHALL
exit per the idle rule.

#### Scenario: Stop during a package run

- **GIVEN** a package run is in flight
- **WHEN** the service receives SIGTERM
- **THEN** the run's journal record carries `finished` true with the
  `interrupted` result
- **AND** the run's process group is dead before the service process exits

#### Scenario: Stop during a synchronization

- **GIVEN** a repository synchronization is in flight
- **WHEN** the service receives SIGTERM
- **THEN** the sync's journal record carries the `interrupted` result and the
  sync process group is dead before the process exits

#### Scenario: The stop stays fast during a long run

- **GIVEN** a run that would take far longer than the stop timeout to finish
  is in flight
- **WHEN** `systemctl stop` is issued
- **THEN** the service exits within the kill grace plus a short confirmation —
  well inside systemd's stop timeout — without waiting for the run

#### Scenario: Stop with no run tracked

- **WHEN** the service receives SIGTERM with no run tracked
- **THEN** it exits per the idle-exit requirement without interrupt work

#### Scenario: An unwritable journal does not hold the interrupt

- **GIVEN** the journal cannot be written at stop time
- **WHEN** the shutdown interrupt runs
- **THEN** the failure is logged at warning level, the run's process group is
  still terminated, and the service still exits