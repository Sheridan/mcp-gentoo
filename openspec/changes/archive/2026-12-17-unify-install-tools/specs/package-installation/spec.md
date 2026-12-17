# Spec Delta

## ADDED Requirements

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

## MODIFIED Requirements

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

### Requirement: pretend starts a planning run that merges nothing

The start tool SHALL accept a `pretend` parameter. A pretend run SHALL
resolve the operation and report the plan through `install_status` without
merging anything: the run is asynchronous like a real run, and the host
state SHALL be unchanged when it completes.

#### Scenario: Pretend leaves the host untouched

- **WHEN** a pretend run completes
- **THEN** the status reports the plan (what would merge) and the installed database is unchanged

### Requirement: Real starts require an active session

The start tool SHALL refuse without an active session, like every host
mutation; pretend runs are planning operations that change nothing and
SHALL NOT require a session.

#### Scenario: Pretend without a session

- **WHEN** a caller starts a pretend run with no session active
- **THEN** the run starts, because nothing on the host changes

### Requirement: install_status reports the current or most recent run

The status tool SHALL report `idle` when no run has started since daemon
start, and otherwise the current or most recent run with its kind, targets,
effective start flags, and one of these states: `running` (with state
`resolving`, `building`, or `finishing`; the current package and phase when
emerge's output markers are recognized, `unknown` when they are not),
`completed`, `failed`, `cancelled`, or `orphaned`. The tool SHALL be
strictly read-only toward the host and the journal.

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

## REMOVED Requirements

### Requirement: install_packages starts a background install of one or more atoms

**Reason**: The tool is unified — its targets now include `@`-prefixed sets
and it carries the full scope-flag vocabulary (`update`, `deep`, `newuse`,
`changed_use`, `with_bdeps`, `emptytree`), superseded by the ADDED
requirements «install_packages starts a background merge run over atoms and
sets», «Scope flags map to emerge options», and «Run kind follows the update
flag».

**Migration**: An atom install calls the same tool with the same behavior;
the `atoms` parameter is renamed `targets`. A set update moves from
`install_updates` to this tool with the set as a target and `update: true`.

### Requirement: install_updates starts a background update of a selected set

**Reason**: Unified into `install_packages`: a set update is that tool with
a `@`-prefixed set target and `update: true`. The set validation
(`invalid_set`), the single-slot model, and the dependency-upgrade semantics
are preserved there.

**Migration**: `install_updates(set, deep, changed_use, with_bdeps,
emptytree, pretend)` becomes `install_packages(["@" + set], update=true,
deep, newuse, changed_use, with_bdeps, emptytree, pretend)`. The planning
twin `list_packages_updates` becomes `install_packages(..., pretend=true)`.

### Requirement: list_packages_updates starts an update-planning query

**Reason**: Planning is the `pretend` mode of the start tool — the dedicated
query duplicated `install_updates(pretend=True)` once the action tool's
defaults were a deliberate product decision (plain base, explicit flags).
Design decision 18 of `add-package-installation`, whose rationale (narrow
action-tool defaults compensated by a canonical-scope query tool) is
superseded, recorded this removal.

**Migration**: `list_packages_updates(set, ...)` becomes
`install_packages(["@" + set], update=true, ..., pretend=true)` — still no
session, no journal record, jobs gate exempt, slot and sync guards intact,
the plan arriving through `install_status`. The `read_only_hint=True`
planning surface goes away with the tool; `install_status` remains the
read-only poll window.

### Requirement: The planning query defaults to the canonical update scope

**Reason**: Canonical-scope defaults are retired: the base behavior is a
deliberate plain operation and the caller names the scope explicitly. This
removes the permanent duty of keeping a query tool's defaults in sync with
the action tool's.

**Migration**: A planning caller passes the scope flags explicitly — e.g.
`update=true, deep=true, newuse=true` for the canonical `-uDN` scope the
removed query defaulted to.

### Requirement: Update flags map to emerge options

**Reason**: Superseded by the ADDED requirement «Scope flags map to emerge
options»: the mapping now covers the single start tool and the extended
vocabulary (`update`, `newuse` included), with all flags defaulting false.

**Migration**: The same mapping holds; `deep`, `changed_use`, `with_bdeps`,
and `emptytree` map exactly as before, and `update`/`newuse` join them.