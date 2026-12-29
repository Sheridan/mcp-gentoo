# Spec Delta

## MODIFIED Requirements

### Requirement: The server reports synchronization status

The server SHALL expose a tool that reports the current or most recent
synchronization: whether one is running, which repositories, elapsed time, and
the result when finished. The result SHALL carry an explicit `status` of
`idle` (no synchronization yet), `running`, `completed` (the most recent
synchronization finished with every targeted repository ok), `failed`, or
`interrupted` — a synchronization the previous daemon's shutdown terminated,
reported from the journal until a new synchronization replaces it — alongside
the per-repository results. A result SHALL carry `started_at` and
`finished_at` — host-local ISO-8601 with its UTC offset, `finished_at` null
while a synchronization runs — and a `failed` result SHALL carry a `reason`
shaped from a capped tail of the synchronization subprocess's output. The tool
modifies no package state and SHALL remain callable while a synchronization
runs; its one side effect is finalizing the session journal record per 'The
server finalizes the session record when a synchronization completes'.

#### Scenario: Status during a sync

- **WHEN** a client calls sync_status while a synchronization is running
- **THEN** the result reports status `running`, the repository being
  synchronized, elapsed time, and a null `finished_at`

#### Scenario: Status after a sync

- **WHEN** sync_status is called after a synchronization finishes and every
  targeted repository succeeded
- **THEN** the result reports status `completed` and a per-repository result

#### Scenario: Status after a failed sync

- **WHEN** sync_status is called after a synchronization finishes with at
  least one targeted repository failed
- **THEN** the result reports status `failed`, the per-repository results
  carrying each repository's outcome, and a `reason` carrying a capped tail of
  the synchronization output

#### Scenario: Status before any sync

- **WHEN** sync_status is called and no synchronization has run since the
  server started
- **THEN** the result reports status `idle` and stays callable

#### Scenario: An interrupted sync is reported after the restart

- **GIVEN** the previous daemon's shutdown interrupted a synchronization and no
  new synchronization has started since
- **WHEN** a client calls sync_status
- **THEN** the result reports status `interrupted` with the targeted
  repositories and the recovery line — restart the synchronization

### Requirement: The server finalizes the session record when a synchronization completes

When `sync_status` first observes that a synchronization has finished —
success or failure — the server SHALL update, in place, the journal record
of the `sync_repository` call that initiated it: `finished` true with the
final per-repository result and, on failure, the `reason`. The initiating
session is the one active when
`sync_repository` was called; finalization SHALL happen exactly once per
synchronization and SHALL proceed even when that session has since closed.
When a controlled stop interrupts a running synchronization, the shutdown
interrupt SHALL finalize the record the same way — `finished` true with the
`interrupted` result — and no later observation SHALL change it.

#### Scenario: A successful sync finalizes the record

- **WHEN** `sync_status` is called after a successful synchronization and
  the initiating session's journal carries the unfinished record of that
  `sync_repository` call
- **THEN** the record is updated in place to `finished` true carrying the
  per-repository result

#### Scenario: A failed sync finalizes the record

- **WHEN** `sync_status` first observes a synchronization that finished with
  a failed repository
- **THEN** the record is finalized with `finished` true and the result
  carrying the failure and its `reason` — finished means concluded, not
  succeeded

#### Scenario: Finalization happens once

- **WHEN** `sync_status` is polled again after the record was finalized
- **THEN** the record is unchanged and no duplicate entry appears

#### Scenario: A closed session still receives finalization

- **WHEN** the initiating session was closed before completion was observed
- **THEN** the closed session's journal receives the update and the session
  does not become active

#### Scenario: The interrupt finalizes on a controlled stop

- **GIVEN** a synchronization is in flight when the service receives the
  shutdown signal
- **WHEN** the shutdown interrupt runs
- **THEN** the record reads `finished` true with the `interrupted` result