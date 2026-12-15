# Spec Delta

## MODIFIED Requirements

### Requirement: One active run at a time

The service SHALL keep a single active run slot shared by install, update,
pretend, and uninstall runs. A start while the slot is occupied SHALL be
refused with `install_in_progress`, naming the active run in the reason.

#### Scenario: Second start refused

- **GIVEN** a run is active
- **WHEN** the caller starts another install, update, pretend, or uninstall run
- **THEN** the response reports `install_in_progress` with the active run identified and no second run is started

#### Scenario: An uninstall start behind an install

- **GIVEN** an install run is active
- **WHEN** the caller starts an uninstall run
- **THEN** the response reports `install_in_progress` naming the install and no uninstall run starts

### Requirement: Host emerge-level parallelism refuses the start

Before spawning, the service SHALL inspect `EMERGE_DEFAULT_OPTS` and refuse a
real install or update start with `parallel_jobs_unsupported` when it enables
emerge-level parallelism — `--jobs=N` with N greater than one, or a bare
`--jobs`/`-j` (unbounded). The reason SHALL recommend removing the option or
setting `--jobs=1`, and prompts SHALL direct the LLM to ask the operator
before changing host configuration. MAKEOPTS is package-internal parallelism
and SHALL NOT trigger the refusal.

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
- **THEN** the run starts, because unmerge compiles nothing