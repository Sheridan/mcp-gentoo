# Spec Delta

## Purpose

The read side of the host's per-package environment overrides: listing the env
files under `/etc/portage/env` and the `package.env` records the configuration
carries — with dangling and orphan detection — and the exact-match reverse lookup
of the atoms one env references. This change establishes the `package-env`
capability read-only; the write side (assigning and withdrawing env mappings) is
a separate change that modifies this capability.

## ADDED Requirements

### Requirement: list_configured_envs reports env files and package.env records

The server SHALL provide a `list_configured_envs` tool reporting both sides of
the env configuration in one call: the env files under `/etc/portage/env` — each
with its path, whether it exists, and the atoms referencing it — and the
`package.env` records — each with the atom as written, its env names, and
provenance (file and line). Only records the loader reads are listed. An absent
or empty configuration SHALL succeed with empty lists; the tool SHALL be
read-only.

#### Scenario: Both sides of the configuration are listed

- **WHEN** a client calls the tool without a filter on a host carrying env files
  and `package.env` records
- **THEN** the result lists the env files with their paths and referencing atoms
  and the records with their atoms, env names, and provenance

#### Scenario: No configuration is a successful empty result

- **WHEN** both `/etc/portage/package.env` and `/etc/portage/env` are absent
- **THEN** the tool succeeds with empty lists

#### Scenario: The single-file form is listed too

- **WHEN** `/etc/portage/package.env` is a single file
- **THEN** the tool lists its records and leaves the file untouched

### Requirement: Dangling and orphan env entries are flagged

A `package.env` record naming an env file absent from `/etc/portage/env` SHALL
be reported dangling. An env file under `/etc/portage/env` that no record
references SHALL be reported orphan. Both flags are read-only observations and
SHALL NOT modify the configuration.

#### Scenario: A record naming a missing file is dangling

- **GIVEN** a record names env `X` and no file `/etc/portage/env/X` exists
- **WHEN** the listing tool runs
- **THEN** that record is reported dangling

#### Scenario: An unreferenced env file is orphan

- **GIVEN** an env file that no `package.env` record references
- **WHEN** the listing tool runs
- **THEN** that file is reported orphan

#### Scenario: A referenced existing file is neither

- **GIVEN** a record references an existing env file
- **WHEN** the listing tool runs
- **THEN** the record is not dangling and the file is not orphan

### Requirement: The listing tool's atom filter accepts configuration-entry forms

`list_configured_envs` SHALL accept an optional `atom` filter in the
configuration-entry forms: omitted or `*/*` lists every record, `category/*`
lists that category's records, and an exact atom lists that atom's records. The
read-only listing SHALL report wildcard records the host already carries. A
filter outside the grammar SHALL report `invalid_atom` with a reason.

#### Scenario: An omitted filter lists every record

- **WHEN** the filter is omitted
- **THEN** every `package.env` record is listed

#### Scenario: A category filter narrows the list

- **WHEN** the filter is `dev-libs/*`
- **THEN** only records whose atom belongs to `dev-libs` are listed

#### Scenario: A hand-written wildcard record is reported

- **GIVEN** the configuration carries a `dev-libs/*` record
- **WHEN** the listing tool runs
- **THEN** that wildcard record is listed like any other

#### Scenario: An invalid filter is rejected

- **WHEN** the filter is not a configuration-entry atom form
- **THEN** the result reports `invalid_atom` with a reason

### Requirement: inspect_env reports one env's file and referencing atoms

The server SHALL provide an `inspect_env` tool taking one env name and reporting
the env file's path under `/etc/portage/env` and whether it exists, plus every
config atom referencing it — each with provenance (file and line) and that atom's
full env list for application-order context. The tool SHALL be read-only.

#### Scenario: The referencing atoms are reported

- **GIVEN** config atoms reference env `X`
- **WHEN** `inspect_env` is called for `X`
- **THEN** the result carries the file path and status and each referencing atom
  with its provenance and full env list

#### Scenario: An existing file with no references

- **GIVEN** env file `X` exists and no record names it
- **WHEN** `inspect_env` is called for `X`
- **THEN** the result reports the file with an empty atom list

#### Scenario: A referenced but missing file is dangling

- **GIVEN** a record names env `X` and no file `X` exists
- **WHEN** `inspect_env` is called for `X`
- **THEN** the result reports the file status missing and the referencing atoms

### Requirement: An unknown env is reported without error

When `inspect_env` names an env with no file under `/etc/portage/env` and no
referencing record, it SHALL report a not-found result, never an error.

#### Scenario: An unknown env is reported

- **WHEN** `inspect_env` names an env with no file and no referencing record
- **THEN** the result reports not-found with a successful status