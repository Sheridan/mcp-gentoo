# Spec Delta

## ADDED Requirements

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