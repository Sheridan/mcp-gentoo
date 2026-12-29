# package-installation Specification

## Purpose

Defines the package-installation capability: the lifecycle of merge
operations on the host — starting asynchronous installs and set updates
through Portage, the single-slot run model and its guards, pollable run
status with failure classification, operator-gated cancellation, and the
journal and news integration that close a run.

## Requirements

### Requirement: install_packages starts a background merge run over atoms and sets

The tool SHALL accept one or more targets: bare package atoms in the
query-conventions grammar (a rejected atom is reported as `invalid_atom`) and
`@`-prefixed set names validated against the host's configured sets (an
unknown set is reported as `invalid_set`). Mixed target lists are allowed.
The merge itself runs as an `emerge` subprocess and the tool SHALL answer
`started` immediately so the caller polls `install_status`.

#### Scenario: An atom install starts

- **GIVEN** an active session and a valid atom
- **WHEN** the tool is called
- **THEN** the response reports `started` with a reason naming `install_status` as the poll target, and the install runs in the background

#### Scenario: A set update starts

- **GIVEN** an active session, a configured set name, and `update: true`
- **WHEN** the tool is called with the `@`-prefixed set as its only target
- **THEN** the response reports `started` with kind `update`, and the run upgrades the set's members, pulling newer dependency versions as part of the update semantics

#### Scenario: An invalid atom is refused

- **WHEN** the caller passes an atom the Portage parser rejects
- **THEN** the response reports `invalid_atom` with a readable reason and no run is started

#### Scenario: An unknown set is refused

- **WHEN** a target names a set the host does not carry
- **THEN** the response reports `invalid_set` and no run is started

### Requirement: Set targets require an explicit update

A run whose targets include a set SHALL require `update: true`. Without it
the call SHALL be refused with `update_required` and no run started: an
`emerge` against a set without `--update` merges nothing on a healthy host,
so the run would complete with an empty merge list and read as a success.

#### Scenario: A set target without update is refused

- **GIVEN** a configured set name
- **WHEN** the caller starts a run with the set target and no `update`
- **THEN** the response reports `update_required` with a reason naming `update: true`, and no run is started

#### Scenario: An atom target is unaffected

- **WHEN** the caller starts a run with atom targets and no `update`
- **THEN** the run starts as a plain install

### Requirement: Restarted installs skip already-merged atoms unless noreplace is disabled

Install runs SHALL pass `--noreplace` by default so that restarting a failed
install does not rebuild atoms that already merged; `noreplace: false` SHALL
omit the flag, letting already-installed atoms remerge. Under `update`,
emerge implies `--selective`: the runner SHALL omit `--noreplace`, and
installed atoms rebuild only for a newer version or a USE change. The
`add_to_world` parameter SHALL default to true and map `false` to
`--oneshot`.

#### Scenario: Restart skips merged atoms

- **GIVEN** an install of two atoms where the first merged and the second failed
- **WHEN** the caller restarts the same install after fixing the problem
- **THEN** the run builds only the failed atom and the completed result lists only the newly merged packages

#### Scenario: noreplace disabled

- **WHEN** the caller passes `noreplace: false` for an atom that is installed
- **THEN** the run remerges it

#### Scenario: noreplace is moot under update

- **WHEN** the caller starts a run with `update: true` and `noreplace: false`
- **THEN** the emerge command carries `--update` and no `--noreplace`

### Requirement: Scope flags map to emerge options

The typed boolean parameters `update`, `deep`, `newuse`, `changed_use`,
`with_bdeps`, and `emptytree` SHALL each map to the corresponding emerge
flag when true and be absent when false. All SHALL default to false, so the
base run is a plain install of the targets.

#### Scenario: update maps to --update

- **WHEN** the tool is called with `update` true
- **THEN** the background run's emerge command carries `--update`

#### Scenario: newuse maps to --newuse

- **WHEN** the tool is called with `newuse` true
- **THEN** the background run's emerge command carries `--newuse`

#### Scenario: deep maps to --deep

- **WHEN** the tool is called with `deep` true
- **THEN** the background run's emerge command carries `--deep`

#### Scenario: Flags absent by default

- **WHEN** the tool is called with no flags set
- **THEN** the emerge command carries none of `--update`, `--deep`, `--newuse`, `--changed-use`, `--with-bdeps`, or `--emptytree`

#### Scenario: emptytree is operator-gated in the contract

- **WHEN** the tool description is read
- **THEN** the `emptytree` parameter is documented as callable only upon an explicit operator command, with a pretend run recommended first

### Requirement: Run kind follows the update flag

A started run SHALL report kind `update` when `update` is true and kind
`install` otherwise. `install_status`, the `install_in_progress` refusal,
and the journal record SHALL carry that kind.

#### Scenario: An update run reports kind update

- **GIVEN** a run started with `update: true`
- **WHEN** the caller polls `install_status`
- **THEN** the status reports kind `update`

#### Scenario: A plain install reports kind install

- **GIVEN** a run started without `update`
- **WHEN** the caller polls `install_status`
- **THEN** the status reports kind `install`

### Requirement: pretend starts a planning run that merges nothing

The start tool SHALL accept a `pretend` parameter. A pretend run SHALL
resolve the operation and report the plan through `install_status` without
merging anything: the run is asynchronous like a real run, and the host
state SHALL be unchanged when it completes.

#### Scenario: Pretend leaves the host untouched

- **WHEN** a pretend run completes
- **THEN** the status reports the plan (what would merge) and the installed database is unchanged

### Requirement: Planning runs report the enriched merge plan

A completed pretend run's status SHALL report emerge's merge list parsed at
verbosity 3: one entry per merge line with its source (`ebuild` or
`binary`), the verbatim symbol field, the package identity (cpv, slot,
repository), the old installed spec when present, the `VAR="…"` variables
with USE-change markers, and the per-package download size. A line with an
unknown prefix SHALL surface as a raw entry, never dropped.

#### Scenario: A binhost binary entry survives

- **GIVEN** a pretend update whose merge list contains a binary package line (`[binary  N g   ] …`)
- **WHEN** the run completes
- **THEN** the plan carries that entry with source `binary` and the symbol field verbatim

#### Scenario: An update entry carries the change details

- **GIVEN** a merge-list line with an old-version bracket, USE flags, and a size (`[ebuild     U  ] cat/pkg-2:6::gentoo [1:6::gentoo] USE="…" 20021 KiB`)
- **WHEN** the run completes
- **THEN** the entry reports the old cpv and slot, the USE string with its change markers, and the size

#### Scenario: An unknown prefix surfaces raw

- **GIVEN** a merge-list line with a prefix the grammar does not know
- **WHEN** the plan is built
- **THEN** the entry appears as a raw line and nothing is dropped

### Requirement: The plan carries portage's own summary and blocks

The plan SHALL also carry the `[blocks …]` annotation lines verbatim,
portage's own `Total: …` summary counts, the `Conflict: N blocks (…)` line
when the graph contains blocks, and the dependency resolution time — the
tool reports emerge's numbers, never a recomputation.

#### Scenario: The official totals ride the summary

- **GIVEN** a completed pretend run whose output ends with portage's `Total: N packages (…), Size of downloads: X` summary
- **WHEN** the caller reads the status
- **THEN** the totals carry portage's own counts and download size, not a recomputation

#### Scenario: Blocks surface verbatim

- **GIVEN** a merge list containing `[blocks b      ]` annotation lines
- **WHEN** the run completes
- **THEN** the plan lists each block line's text verbatim

### Requirement: One active run at a time

The service SHALL keep a single active run slot shared by install, update,
pretend, uninstall, and depclean runs. A start while the slot is occupied
SHALL be refused with `install_in_progress`, naming the active run in the
reason.

#### Scenario: Second start refused

- **GIVEN** a run is active
- **WHEN** the caller starts another install, update, pretend, uninstall, or depclean run
- **THEN** the response reports `install_in_progress` with the active run identified and no second run is started

#### Scenario: An uninstall start behind an install

- **GIVEN** an install run is active
- **WHEN** the caller starts an uninstall run
- **THEN** the response reports `install_in_progress` naming the install and no uninstall run starts

#### Scenario: A depclean check behind a pretend run

- **GIVEN** a pretend install run is active
- **WHEN** the caller starts a depclean check
- **THEN** the response reports `install_in_progress` naming the pretend run and no depclean check is started

### Requirement: Starts are refused while a repository sync runs

Starting any run while a repository synchronization is in progress SHALL be
refused with `sync_in_progress`, because the package tree is being modified.

#### Scenario: Sync in progress

- **GIVEN** a synchronization is running
- **WHEN** the caller starts an install or update
- **THEN** the response reports `sync_in_progress` with an actionable reason and no run is started

### Requirement: Host emerge-level parallelism refuses the start

Before spawning, the service SHALL inspect `EMERGE_DEFAULT_OPTS` and refuse a
real install or update start with `parallel_jobs_unsupported` when it enables
emerge-level parallelism — `--jobs=N` with N greater than one, or a bare
`--jobs`/`-j` (unbounded). The reason SHALL recommend removing the option or
setting `--jobs=1`, and prompts SHALL direct the LLM to ask the operator
before changing host configuration. MAKEOPTS is package-internal parallelism
and SHALL NOT trigger the refusal. Uninstall and depclean runs are exempt
like pretend runs: unmerge compiles nothing.

#### Scenario: Parallel jobs refused

- **GIVEN** `EMERGE_DEFAULT_OPTS` carries `--jobs=8`
- **WHEN** the caller starts a real install
- **THEN** the response reports `parallel_jobs_unsupported` with the recommendation and no run is started

#### Scenario: Bare --jobs is refused too

- **GIVEN** `EMERGE_DEFAULT_OPTS` carries a bare `-j`
- **WHEN** the caller starts a real install
- **THEN** the response reports `parallel_jobs_unsupported`

#### Scenario: MAKEOPTS does not trigger the refusal

- **GIVEN** `EMERGE_DEFAULT_OPTS` is clean and `MAKEOPTS` carries `-j8`
- **WHEN** the caller starts a real install
- **THEN** the run starts, because MAKEOPTS is not emerge-level parallelism

#### Scenario: Uninstall is exempt

- **GIVEN** `EMERGE_DEFAULT_OPTS` carries `--jobs=8`
- **WHEN** the caller starts an uninstall run
- **THEN** the run starts, because nothing is compiled

#### Scenario: Depclean is exempt

- **GIVEN** `EMERGE_DEFAULT_OPTS` carries `--jobs=8`
- **WHEN** the caller starts a depclean check or a depclean run
- **THEN** the run starts, because pretend resolves nothing and unmerge compiles nothing

### Requirement: The runner never overrides the host's parallelism policy

Pretend runs are exempt from the parallelism refusal because nothing merges.
The runner SHALL NOT pass `--ignore-default-opts` and SHALL NOT pass
`--jobs=1` explicitly: a passed check means the host already runs one job.

#### Scenario: Pretend is exempt

- **GIVEN** `EMERGE_DEFAULT_OPTS` carries `--jobs=8`
- **WHEN** the caller starts a pretend run
- **THEN** the run starts, because no merging happens

#### Scenario: No jobs override on the command line

- **GIVEN** a real start passed the parallelism check
- **WHEN** the runner spawns emerge
- **THEN** the command carries neither `--jobs` nor `--ignore-default-opts`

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

### Requirement: Failed status classifies the problem

A failed run's status SHALL carry a `problem_class` from the stable enum
(fetch, digest, mask, unstable, live, blocker, use-change, slot-conflict,
license, compile, configure, sandbox, test, disk, oom, lock,
merge-collision, unknown), the failed package when identifiable (null for
resolution-phase problems), the phase when known, and a reason extracted
from emerge's output markers; unrecognized failures SHALL be class `unknown`.

#### Scenario: Compile failure

- **GIVEN** a run failed in the compile phase of one package
- **WHEN** the caller polls the status
- **THEN** the response reports class `compile`, the failed package, and a reason carrying emerge's error marker for it

#### Scenario: Resolution problem has no package build

- **GIVEN** a run failed during dependency resolution because a package is masked
- **WHEN** the caller polls the status
- **THEN** the response reports class `mask` with a null failed package and the masking marker as the reason

#### Scenario: Unrecognized failure

- **WHEN** emerge fails without a recognized marker
- **THEN** the response reports class `unknown` with the captured reason text

### Requirement: Failed status carries no output tails

The failed status SHALL NOT carry raw output tails: build-log diagnosis lives
in the package-build-diagnostics capability and the filesystem tools.

#### Scenario: Diagnosis goes through the work-directory map

- **GIVEN** a run failed in a package's compile phase
- **WHEN** the caller polls the status
- **THEN** the response carries the class, the failed package, and the marker reason, and no raw output

### Requirement: Completed status carries merged packages and a news snapshot

A completed run's status SHALL list the packages the run merged and SHALL
include an unread GLEP 42 news snapshot taken after the successful merge:
the unread count and a reason pointing at the news tools, because upgrades
often carry post-upgrade instructions in news.

#### Scenario: News after a successful update

- **GIVEN** unread news items are relevant when the run completes
- **WHEN** the caller polls the status
- **THEN** the completed result lists the merged packages and reports the unread news count with guidance to read the news

#### Scenario: No news

- **WHEN** a run completes with no unread news
- **THEN** the completed result reports an unread news count of zero

### Requirement: cancel_install stops the active run and is operator-gated

`cancel_install` SHALL terminate the active run's whole process group — not
only the emerge process, so no compiler orphans survive — transition the run
to `cancelled`, and be documented as callable only upon an explicit operator
command. With no active run it SHALL report `no_active_run`. Cancellation
during a merge is best effort: the restart loop, skipping merged atoms by
default, is the recovery path.

#### Scenario: Cancel a building run

- **GIVEN** a run is active
- **WHEN** the operator commands the cancellation and the tool is called
- **THEN** the run's process group is terminated and the status reports `cancelled`

#### Scenario: No active run

- **WHEN** the tool is called while no run is active
- **THEN** the response reports `no_active_run`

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

### Requirement: Real starts require an active session

The start tool SHALL refuse without an active session, like every host
mutation; the installation start tool's pretend runs are planning
operations that change nothing and SHALL NOT require a session. The
depclean check is the documented exception among planner runs: its
journal record feeds the `depclean` gate, so it requires an active
session (package-depclean), and the installation-side exemption does
not extend to it.

#### Scenario: Pretend without a session

- **WHEN** a caller starts an installation pretend run with no session active
- **THEN** the run starts, because nothing on the host changes

#### Scenario: A depclean check without a session

- **WHEN** a caller starts a depclean check with no session active
- **THEN** the check refuses with `no_active_session` and no run starts, because the check's journal record feeds the `depclean` gate

### Requirement: Cancellations require a session and are journaled

`cancel_install` terminates the active run's process group and transitions the run's state — a host mutation in its own right. It SHALL follow the query-conventions session-gate convention: refusing with `no_active_session` when no session is active, and recording each successful cancellation in the session journal. A `no_active_run` response records nothing.

#### Scenario: A cancellation without a session is refused

- **WHEN** `cancel_install` is called while no session is active
- **THEN** the result reports `no_active_session` and the run is untouched

#### Scenario: A cancellation is journaled

- **GIVEN** an active session and a run in progress
- **WHEN** `cancel_install` cancels the run
- **THEN** the session journal carries the call record with the cancelled status and the terminated pid

#### Scenario: Cancelling a pretend run leaves a trace

- **GIVEN** an active session and a running pretend run, which carries no run record of its own
- **WHEN** `cancel_install` cancels it
- **THEN** the session journal carries the call record of the cancellation

### Requirement: Completed runs carry a post-merge config-updates snapshot

A completed real install or update run's status SHALL carry a config-updates snapshot
taken once at completion — a state-based scan of the CONFIG_PROTECT directories, not an
emerge-output parse. It SHALL report `updates_pending` (one row per conflicted live path
with its pending count), `no_updates_pending`, or `unavailable` with a reason; a scan
failure SHALL NOT fail the run. The pending reason SHALL name `list_config_files_updates`
and carry the values-vs-format rule.

#### Scenario: Conflicts ride the completed status

- **GIVEN** an update run merged a package whose config conflicted
- **WHEN** the caller polls `install_status` at completion
- **THEN** the status carries `updates_pending` naming the conflicted path and pointing at `list_config_files_updates`

#### Scenario: A quiet host

- **GIVEN** an update run completed with no pending config updates
- **WHEN** the status is polled
- **THEN** the snapshot reports `no_updates_pending`

#### Scenario: The scan cannot be taken

- **WHEN** the completion scan fails
- **THEN** the snapshot reports `unavailable` with a reason and the run still reports completed

### Requirement: The config-updates snapshot is scoped to completed install and update runs

Only completed real install and update runs SHALL carry the config-updates snapshot:
pretend runs merge nothing, uninstall runs change no tree, and failed or cancelled runs
leave discovery to `list_config_files_updates`.

#### Scenario: Planning and removal runs carry no snapshot

- **WHEN** a pretend or uninstall run completes
- **THEN** the status carries no config-updates snapshot

#### Scenario: A failed or cancelled run

- **WHEN** a run's terminal state is failed or cancelled
- **THEN** the status carries no config-updates snapshot, and `list_config_files_updates` remains the discovery path
