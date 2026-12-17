# Spec Delta

## MODIFIED Requirements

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