# package-depclean Specification

## Purpose

Cleans the host of packages the dependency graph no longer needs: an
asynchronous pretend planner computes the resolver's removal set and journals
it with per-package file snapshots, a gated global `depclean` unmerges exactly
that set, and a status window reports both phases and the files that survived.

## Requirements

### Requirement: The check call requires an active session

`depclean_check` SHALL refuse with a `no_active_session` status and a reason
when no session is active. Unlike an installation pretend run, the check
requires a session: its journal record feeds the `depclean` gate, and without
a session there is nowhere to record the decision.

#### Scenario: The check without a session

- **WHEN** the caller runs `depclean_check` with no active session
- **THEN** the response refuses with `no_active_session` and no run starts

### Requirement: Check and depclean starts are refused while a sync runs

While a repository synchronization is in progress, `depclean_check` and
`depclean` SHALL refuse with `sync_in_progress`, because the package tree is
being modified and the planner's answer would be built on a moving tree.

#### Scenario: Sync in progress

- **GIVEN** a repository synchronization is running
- **WHEN** the caller starts a depclean check or a depclean run
- **THEN** the response refuses with `sync_in_progress` and no run starts

### Requirement: The check starts an asynchronous pretend run that changes nothing

`depclean_check` SHALL start `emerge --depclean --pretend` as a
background run — plus `--with-bdeps=y` when `with_bdeps` is true — under
the standing invariants (`--color=n`, `--keep-going=n`), and SHALL NOT
pass `--verbose`. It answers `started` immediately, directing the caller
to `depclean_status`. The
planner run merges and unmerges nothing: the host is never changed, and the
journal write is the recording duty, not an environment mutation.

#### Scenario: The check starts

- **WHEN** the caller runs `depclean_check` inside an active session
- **THEN** the response answers `started`, the run's command carries `--depclean --pretend`, and the pretend run resolves in the background

#### Scenario: with_bdeps maps to the emerge option

- **WHEN** the caller runs `depclean_check` with `with_bdeps` true
- **THEN** the planner run's command carries `--with-bdeps=y`

### Requirement: The planner report is the resolver's own removal list

`depclean_status` for a completed planner run SHALL report the
resolver's removal list: one entry per removal target with its cpv,
slot, and a file-count and size summary, sorted
deterministically and paginated per the query-conventions — emerge's
removal block carries identity and version only, so slot and the
summary are enriched from the vdb and the snapshot. When the resolver
selects nothing the list SHALL be empty and the reason SHALL say the host
is clean.

#### Scenario: A completed planner with targets

- **GIVEN** a planner run completed with removal targets
- **WHEN** the caller polls `depclean_status`
- **THEN** the report carries the paginated removal list with each target's cpv, slot, repository, and file summary, in a deterministic order across pages

#### Scenario: The resolver selects nothing

- **GIVEN** a planner run whose resolver found no unneeded packages
- **WHEN** the caller polls the status
- **THEN** the removal list is empty and the reason says the host is already clean

### Requirement: The planner report carries portage's own lines verbatim

Portage's own preamble, `!!!` warnings, abort lines, and summary block
(`Packages installed`, `Packages in world`, `Packages in system`,
`Required packages`, `Number to remove`) SHALL surface in the planner
report verbatim — the output hides nothing: the report carries emerge's
numbers, never a recomputation.

#### Scenario: The official totals ride the report

- **GIVEN** a completed planner run whose output ends with portage's `Packages installed`/`Number to remove` summary block
- **WHEN** the caller polls the status
- **THEN** the report carries that block with portage's own counts, not a recomputation

#### Scenario: A warning surfaces verbatim

- **GIVEN** a planner run whose output carries a portage warning line
- **WHEN** the caller polls the status
- **THEN** the warning appears in the report as a raw line, nothing dropped

### Requirement: The check record is finalized by the runner with the full snapshot

When the planner run ends, the runner SHALL finalize the `depclean_check`
journal record in place, exactly once, in the initiating session's journal —
on success with the resolved removal targets and each target's full file list
(database contents plus runtime files, never capped, independent of any
pagination the tool response applies), on failure or cancellation with the
terminal result. A daemon death before finalization SHALL leave the record
unfinished.

#### Scenario: Finalization on success

- **GIVEN** a planner run started in session S completed with removal targets
- **WHEN** the run ends
- **THEN** session S's journal carries the finalized record with the full per-target file snapshot, uncapped

#### Scenario: The daemon dies mid-resolve

- **GIVEN** the daemon dies before the planner run ends
- **WHEN** the journal is read after restart
- **THEN** the check record still reads unfinished and covers nothing

### Requirement: depclean takes no target arguments

`depclean` SHALL take no package arguments. Depclean is a global operation:
its removal set is the resolver's answer at check time, not a list the caller
provides. The run's targets SHALL be the concrete packages of the most recent
`depclean_check` record — the set the operator last saw — which the gate
requires to be finished and successful.

#### Scenario: The global start

- **GIVEN** a session whose most recent check record is finished and successful with removal targets
- **WHEN** the caller runs `depclean`
- **THEN** the response starts an unmerge run over exactly the checked set's cpvs

### Requirement: depclean requires a current check record

`depclean` SHALL refuse with `check_required`, naming the state, unless the
active session's journal carries a most recent `depclean_check` record that is
finished with a successful result: none yet (run the check first), the latest
failed (fix the problem and check again), or unfinished (the check is still
resolving — poll `depclean_status`). An older successful record does not
cover: the operator approves the set they saw last.

#### Scenario: No check yet

- **WHEN** the caller runs `depclean` in a session carrying no check record
- **THEN** the response refuses with `check_required` directing the caller to `depclean_check` first

#### Scenario: The latest check failed

- **GIVEN** an earlier successful check record and a later failed one
- **WHEN** the caller runs `depclean`
- **THEN** the response refuses with `check_required` naming the failed check

#### Scenario: The check is still resolving

- **GIVEN** a planner run in flight whose record is unfinished
- **WHEN** the caller runs `depclean`
- **THEN** the response refuses with `check_required` naming the in-flight check

### Requirement: The depclean start revalidates its targets

Targets that are no longer installed when the start passes its guards SHALL
report `not_installed`, naming them, instead of starting a run — the check
record can be stale, and the unmerge of a vanished package is not what the
operator approved.

#### Scenario: A target vanished after the check

- **GIVEN** a checked target that was unmerged after the check completed
- **WHEN** the caller runs `depclean`
- **THEN** the response reports `not_installed` naming the package and no run starts

### Requirement: The depclean start is an asynchronous unmerge run

`depclean` SHALL start `emerge --unmerge` over the checked set's concrete
packages as a background run and answer `started` immediately. The guards are
the session gate, the sync guard, then the single run slot shared with
install, update, pretend, and uninstall runs — an `install_in_progress`
refusal names the holder's kind. The jobs gate SHALL NOT apply: unmerge
compiles nothing.

#### Scenario: The unmerge starts

- **WHEN** the caller runs `depclean` with a current successful check record
- **THEN** the response answers `started` and the unmerge runs in the background

#### Scenario: The slot is busy

- **GIVEN** an install run is active
- **WHEN** the caller runs `depclean`
- **THEN** the response refuses with `install_in_progress` naming the install and no run starts

### Requirement: An empty checked set starts nothing

When the most recent successful check record resolved no targets, `depclean`
SHALL answer a non-started payload with status `noop` and a reason that the
check found nothing to remove — no run starts, because there is nothing to
unmerge.

#### Scenario: The check found nothing

- **GIVEN** a successful check record with an empty removal list
- **WHEN** the caller runs `depclean`
- **THEN** the response reports `noop` with the reason and no run starts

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

### Requirement: A completed executor run reports the leftover files

When an executor run completes, `depclean_status` SHALL diff the check
record's file snapshot against the disk and report, per package, the files
that still exist — paginated per the query-conventions with counts and total
size — plus a reason directing the LLM to present them to the operator and
remove them only upon confirmation, with `delete_path`. When the snapshot is
unavailable, the reason SHALL say the leftovers cannot be reported.

#### Scenario: Leftovers survive

- **GIVEN** a completed executor run whose snapshotted files include runtime-created paths
- **WHEN** the caller polls the status after completion
- **THEN** the report carries the paginated leftover files with counts and total size, and the reason directs operator confirmation before `delete_path`

#### Scenario: The snapshot is unavailable

- **GIVEN** a completed executor run whose session's journal carries no snapshot
- **WHEN** the caller polls the status
- **THEN** the reason says the leftovers cannot be reported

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

### Requirement: The tool descriptions carry the operator contract

The `depclean` description SHALL state that the removal is global — the latest
checked set, no package arguments — that the tree can change between check and
run (check again when it did), and that protecting a package from cleaning is
a world-set operation (`emerge --noreplace <atom>`), not a tool argument. The
`depclean_check` description SHALL state that the host is never changed and
the journal record is the recording duty feeding the `depclean` gate.

#### Scenario: The client reads the contract

- **WHEN** the client lists the depclean tools
- **THEN** the `depclean` description carries the global-removal, re-check, and world-set-protection statements, and the check description carries the recording-duty statement