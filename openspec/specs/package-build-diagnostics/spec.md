# package-build-diagnostics Specification

## Purpose

Defines the package-build-diagnostics capability: read-only maps of the
evidence a build leaves behind — the package's build work directory with its
phase markers and artifacts, and the ebuild sources behind a build, including
the snapshot the build actually used. The tools return maps and pointers;
file contents are read with the existing filesystem tools.

## Requirements

### Requirement: package_install_work_files maps the build work directory

For a named package, the tool SHALL report the build work directory of its
most recent build: the location taken from the Portage settings' temporary
directory — never hardcoded, and preferably parsed from the run's own output
— and a status of `missing`, `failed`, `stale`, or `fresh`. The tool SHALL
return this map only — it SHALL NOT inline file contents.

#### Scenario: No work directory

- **WHEN** the tool is called for a package with no build directory
- **THEN** the response reports status `missing`

#### Scenario: Non-default temporary directory

- **GIVEN** the host's Portage temporary directory is not the default location
- **WHEN** the tool is called for a package with a build directory
- **THEN** the reported build directory is the real configured location, resolved from the Portage settings or the run output, never a guessed default

#### Scenario: Contents stay in the filesystem tools

- **GIVEN** a build directory holding a large build log
- **WHEN** the tool is called
- **THEN** the response carries paths and metadata, not file content

### Requirement: The work-directory map carries phases, artifacts, and context

The map SHALL include the completed build phases read from the work
directory's phase markers, an artifact inventory with path, existence, size,
and modification time for the build log, the build environment snapshot, the
`build-info` ebuild snapshot, the unpacked sources, and the `files` symlink
with its target, and context stating whether the package is installed in the
vdb and the date of the last attempt.

#### Scenario: Map after a failed build

- **GIVEN** a package's build failed and left its work directory
- **WHEN** the tool is called for that package
- **THEN** the response reports the build directory, status `failed`, the completed phases from the markers, and each artifact with path, existence, size, and mtime

### Requirement: package_ebuild reports the ebuild path and files inventory

For a named package (version optional per the inspection conventions), the
tool SHALL report the ebuild path resolved through Portage, without assuming
the repository lives at its default location, and the package's `files/`
directory inventory, each entry flagged with whether the ebuild references
it. Unknown packages, unknown versions, and rejected atoms SHALL be reported
with the query-conventions statuses.

#### Scenario: Files referenced by the ebuild

- **GIVEN** a package whose `files/` directory carries patches the ebuild references
- **WHEN** the tool is called
- **THEN** the response lists each file with its reference flag set correctly for referenced and unreferenced entries alike

#### Scenario: Unknown package

- **WHEN** the tool is called for a package that exists in no configured repository
- **THEN** the response reports `package_not_found`

### Requirement: package_ebuild reports the build snapshot and the vdb copy

The tool SHALL also report the `build-info` snapshot path when a build
directory exists — marked as the ebuild the build actually used and therefore
authoritative for diagnosing a failed build whose tree may have changed
since — and the vdb copy of the ebuild for installed packages.

#### Scenario: Snapshot of a failed build

- **GIVEN** a package whose most recent build failed and left a `build-info` snapshot
- **WHEN** the tool is called
- **THEN** the response carries the snapshot path marked as the ebuild the build actually used

#### Scenario: Installed package keeps its ebuild copy

- **GIVEN** an installed package
- **WHEN** the tool is called
- **THEN** the response carries the vdb copy of its ebuild

### Requirement: The diagnostics tools are read-only maps

Both tools SHALL NOT change the host or the journal; they read the work
directory and the package tree only. The daemon's privilege to read build
directories — mode `0700`, owned by the portage user — is a deployment
concern recorded in the deployment documentation, not a tool behavior.

#### Scenario: Reading does not mutate

- **WHEN** either tool is called
- **THEN** no host file and no journal record is changed by the call
