# package-removal Specification

## Purpose

The two-phase removal lifecycle: a read-only check resolves removal targets
to concrete installed packages and snapshots their files into the session
journal, a gated asynchronous unmerge removes them, and status reports what
was unmerged and which files survive on disk. Safe by construction; every
dangerous path requires explicit operator approval.

## Requirements

### Requirement: The check call requires an active session

`uninstall_packages_check` reads the package tree and writes its decision
snapshot into the session journal, so it SHALL refuse with a
`no_active_session` status and a reason when no session is active.

#### Scenario: Check without a session

- **WHEN** a caller runs `uninstall_packages_check` with no session active
- **THEN** the call reports `no_active_session` and resolves nothing

### Requirement: Check and uninstall starts are refused while a sync runs

While a repository synchronization is in progress, `uninstall_packages_check`
and `uninstall_packages` SHALL refuse with `sync_in_progress`, because the
package tree is being modified.

#### Scenario: Check during a sync

- **GIVEN** a synchronization is running
- **WHEN** the caller runs `uninstall_packages_check`
- **THEN** the response reports `sync_in_progress` and nothing is resolved

#### Scenario: Uninstall start during a sync

- **GIVEN** a synchronization is running
- **WHEN** the caller starts `uninstall_packages`
- **THEN** the response reports `sync_in_progress` and no run is started

### Requirement: The check call accepts exactly one target mode

`uninstall_packages_check` SHALL accept package `atoms`, a user `set`, or the
`orphans` scope, and exactly one of the three. Zero modes or several at once
SHALL report `invalid_target` with a reason naming the accepted modes.

#### Scenario: Atoms only

- **WHEN** the caller passes `atoms` and neither `set` nor `orphans`
- **THEN** the check proceeds in atom mode

#### Scenario: Two modes at once

- **WHEN** the caller passes `atoms` together with `orphans: true`
- **THEN** the response reports `invalid_target` and nothing is resolved

#### Scenario: No mode

- **WHEN** the caller passes neither mode
- **THEN** the response reports `invalid_target`

### Requirement: The check resolves atoms to installed packages

Each atom SHALL be validated per the query-conventions atom grammar — a
rejected atom reports `invalid_atom` — and resolved to every installed match,
every version and every slot, reported as a concrete removal target with its
cpv and slot. A package installed in several slots SHALL mark the active
slot. An atom with no installed version SHALL report `not_installed`.

#### Scenario: A versionless atom with several slots

- **GIVEN** a package is installed in two slots
- **WHEN** the check resolves the versionless atom
- **THEN** both installed slots are reported as targets and the active one is marked

#### Scenario: An atom that is not installed

- **WHEN** the check resolves an atom with no installed version
- **THEN** the report carries a `not_installed` entry for it

#### Scenario: An invalid atom

- **WHEN** the caller passes `category/*`
- **THEN** the response reports `invalid_atom`

### Requirement: The check resolves a user set to its installed members

The `set` mode SHALL accept a user set name with the optional `@` prefix. An
unknown set SHALL report `invalid_set`; a system or built-in set SHALL report
`system_set`, because system sets are read-only and no removal target.
Members SHALL resolve like atom-mode targets, including the active-slot mark
and `not_installed` for members with nothing installed.

#### Scenario: A user set

- **WHEN** the check resolves a user set from `/etc/portage/sets`
- **THEN** its installed members are reported as concrete targets

#### Scenario: The world set

- **WHEN** the caller passes `set: world`
- **THEN** the response reports `system_set` and resolves nothing

#### Scenario: An unknown set

- **WHEN** the caller passes a set the host does not carry
- **THEN** the response reports `invalid_set`

### Requirement: The check resolves the orphan scope

The `orphans` mode SHALL list the installed versions absent from every
configured tree — the same definition `search_packages` uses — as concrete
removal targets. A package carrying both orphan and non-orphan versions
SHALL list only its orphan versions.

#### Scenario: Orphans listed

- **WHEN** the caller passes `orphans: true`
- **THEN** every orphan version is reported as a target

#### Scenario: A partially orphan package

- **GIVEN** a package is installed in an orphan version and a tree version
- **WHEN** the check resolves the orphan scope
- **THEN** only the orphan version is reported

### Requirement: The check report flags risky targets

The check SHALL flag, without refusing, each target that is a member of the
`system` set and each target other still-installed packages depend on
(reverse dependencies), so the operator sees what removal would break.

#### Scenario: A system member is flagged

- **GIVEN** the caller asked for a package that is in the `system` set
- **WHEN** the check resolves it
- **THEN** the report flags it as a system-set member

#### Scenario: A depended-on orphan is flagged

- **GIVEN** an orphan package is a dependency of an installed package
- **WHEN** the check resolves the orphan scope
- **THEN** the report flags the reverse dependency

#### Scenario: An ordinary package is not flagged

- **WHEN** the check resolves a package outside `system` that nothing depends on
- **THEN** the report carries no flag for it

### Requirement: The check records the full file snapshot in the journal

For every resolved package the check SHALL record in the active session's
journal the package's full file list — the database contents plus the files
that appeared at runtime, via the package-files adapter — per session-history
with the full payload, never capped, independently of any pagination the tool
response applies. The snapshot SHALL remain readable after the unmerge
destroys the database entry.

#### Scenario: The snapshot is recorded

- **WHEN** a check completes in an active session
- **THEN** the journal entry carries every resolved package's full file list

#### Scenario: The snapshot survives the unmerge

- **GIVEN** a check recorded a snapshot and its packages were unmerged
- **WHEN** the session record is read back
- **THEN** the full file list is still there although the database entries are gone

#### Scenario: A refused check records nothing

- **WHEN** the check refuses with `invalid_target`
- **THEN** the journal carries no entry for the call

### Requirement: The check result paginates its package list

The check result list is unbounded, so it SHALL paginate per the query-conventions — `offset`, `limit` (server-configured default, 64 in the shipped configuration), `total` — sorted deterministically, and each entry SHALL carry the package identity, the slot with its active mark, the risk flags, and the file count and size summary.

#### Scenario: A large set paginates

- **GIVEN** a user set with 600 installed members
- **WHEN** the check resolves it with the default limit
- **THEN** the first page carries 64 entries and the result reports total 600

#### Scenario: Pages are stable

- **WHEN** the caller advances the offset over an unchanged tree
- **THEN** every resolved package appears exactly once across the pages
### Requirement: The uninstall requires a covering check record

`uninstall_packages` SHALL accept a list of concrete package atoms — the cpvs
or slot-qualified forms chosen from a check report — and refuse with
`check_required`, naming them, when the active session's journal carries no
check record covering every requested package. A requested package that is
not a valid atom SHALL report `invalid_atom`.

#### Scenario: Covered targets start

- **GIVEN** a check record covering the requested packages
- **WHEN** the caller starts `uninstall_packages` with a subset of them
- **THEN** the run starts

#### Scenario: Uncovered targets refuse

- **GIVEN** a check record that covers only part of the request
- **WHEN** the caller starts `uninstall_packages`
- **THEN** the response reports `check_required` naming the uncovered packages

#### Scenario: No check at all

- **WHEN** the caller starts `uninstall_packages` in a session without a check record
- **THEN** the response reports `check_required`

### Requirement: The uninstall revalidates its targets

Targets that are no longer installed when the start passes its guards SHALL
report `not_installed`, naming them, instead of starting a run — the check
record can be stale, and the unmerge of a vanished package is not what the
operator approved.

#### Scenario: A target vanished after the check

- **GIVEN** a check record covering a package that was unmerged by other means
- **WHEN** the caller starts `uninstall_packages`
- **THEN** the response reports `not_installed` and no run is started

### Requirement: The uninstall starts an asynchronous unmerge run

`uninstall_packages` SHALL start `emerge --unmerge` over the requested
packages as a background run and answer `started` immediately. The guards
are the session gate, the sync guard, then the single run slot shared with
install, update, and pretend runs — an `install_in_progress` refusal names
the holding kind. The jobs gate SHALL NOT apply: unmerge compiles nothing.

#### Scenario: Start answers immediately

- **WHEN** a covered uninstall start passes the guards
- **THEN** the response reports `started` and `uninstall_status` carries the run

#### Scenario: Slot busy with an install

- **GIVEN** an install run is active
- **WHEN** the caller starts an uninstall
- **THEN** the response reports `install_in_progress` naming the install and no run starts

#### Scenario: Parallel jobs do not refuse the start

- **GIVEN** `EMERGE_DEFAULT_OPTS` carries `--jobs=8`
- **WHEN** the caller starts an uninstall
- **THEN** the run starts, because unmerge compiles nothing

### Requirement: The uninstall refuses system members without approval

When a requested package is a member of the `system` set, `uninstall_packages`
SHALL refuse with `system_set_protected` unless `allow_system_removal` is
explicitly true. The tool description SHALL state that the override is only
for an explicit operator command.

#### Scenario: System member refused

- **GIVEN** the request includes a `system`-set member
- **WHEN** the caller starts the uninstall without the override
- **THEN** the response reports `system_set_protected` and no run is started

#### Scenario: Override upon operator command

- **GIVEN** the operator explicitly commanded the removal
- **WHEN** the caller starts the uninstall with `allow_system_removal: true`
- **THEN** the run starts

### Requirement: uninstall_status reports the uninstall run

`uninstall_status` SHALL report `idle` before any uninstall run, then the
current or most recent uninstall run with its targets and one of: `running`
with the elapsed time; `completed` with the `unmerged` package list;
`failed` with a reason from the emerge output and a problem class — `lock`
when the database is locked, `unknown` otherwise; `cancelled` after an
operator-gated cancellation; `orphaned` with the surviving pid; or
`interrupted` — a run the previous daemon's shutdown terminated, reported from
the journal until a new run replaces it. The tool SHALL be strictly read-only.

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

### Requirement: Completed status reports the leftover files

When an uninstall run completes, `uninstall_status` SHALL diff the session
journal's file snapshot against the disk and report, per package, the files
that still exist — paginated per the query-conventions with counts and total
size — plus a reason directing the LLM to present them to the operator and
remove them only upon confirmation, with the filesystem tools.

#### Scenario: Runtime files are reported

- **GIVEN** a check snapshotted a package's files and the unmerge completed
- **WHEN** files of that package still exist on disk
- **THEN** the status reports them as leftovers with the reason to ask the operator

#### Scenario: A fully cleaned package

- **GIVEN** every snapshotted file of a package is gone after the unmerge
- **WHEN** the caller polls the status
- **THEN** the leftover report for that package carries zero files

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
