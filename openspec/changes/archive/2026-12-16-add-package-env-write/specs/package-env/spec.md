# Spec Delta

## ADDED Requirements

### Requirement: add_package_env assigns env files to package atoms

The server SHALL provide an `add_package_env` tool taking package atoms and env
names, writing the mapping in `/etc/portage/package.env` so each atom's record
lists the named env files. New env names SHALL append to an atom's existing list
without reordering existing entries; an env name already present SHALL be
reported `already_present` and not added twice. The result SHALL report
per-package outcomes.

#### Scenario: A new env is assigned

- **WHEN** `add_package_env` assigns env `X` to an atom with no existing record
- **THEN** the record is written listing `X` and the atom is reported added

#### Scenario: A new env appends to the existing list

- **GIVEN** an atom whose record lists `E1`
- **WHEN** `add_package_env` assigns `E2` to it
- **THEN** the record lists `E1` then `E2`, in that order

#### Scenario: An already-present env is not duplicated

- **GIVEN** an atom whose record lists `E1`
- **WHEN** `add_package_env` assigns `E1` to it again
- **THEN** the atom is reported `already_present` and the list is unchanged

### Requirement: A missing env file is created empty and the result says so

When `add_package_env` names an env file absent from `/etc/portage/env`, it
SHALL create the file empty — including any missing parent directories — write
the mapping, and report that the env file was created and still needs
configuring. An env file that already exists SHALL be left untouched.

#### Scenario: A missing env file is created

- **WHEN** `add_package_env` names env `X` with no `/etc/portage/env/X` file
- **THEN** the file `X` is created empty, the mapping is written, and the result
  reports that `X` was created and needs configuring

#### Scenario: An existing env file is untouched

- **GIVEN** env file `X` exists with content
- **WHEN** `add_package_env` assigns `X` to an atom
- **THEN** the file `X` content is unchanged

#### Scenario: A subdirectory env file is created with its parents

- **WHEN** `add_package_env` names env `sub/X` with no such file
- **THEN** the parent directory and the file `X` are created empty

### Requirement: remove_package_env detaches env from package atoms

The server SHALL provide a `remove_package_env` tool taking package atoms and
optional env names. Given env names it SHALL remove those names from each atom's
record; with `envs` omitted it SHALL detach each atom from every env. An atom
whose record is left with an empty env list SHALL have that record removed.
Removal is idempotent — an atom with no record, or a record not listing a named
env, is reported applied with nothing removed; there is no `not_found` refusal.

#### Scenario: A named env is detached

- **GIVEN** an atom whose record lists `E1` and `E2`
- **WHEN** `remove_package_env` removes `E1` from it
- **THEN** the record lists `E2`

#### Scenario: Omitting envs detaches from every env

- **GIVEN** an atom whose record lists `E1` and `E2`
- **WHEN** `remove_package_env` targets it with `envs` omitted
- **THEN** the atom's records are removed

#### Scenario: An emptied record is removed

- **GIVEN** an atom whose record lists only `E1`
- **WHEN** `remove_package_env` removes `E1` from it
- **THEN** the record is removed entirely, never left empty

#### Scenario: Removing an absent env is an idempotent no-op

- **GIVEN** an atom with no record, or a record not listing env `X`
- **WHEN** `remove_package_env` targets it for `X`
- **THEN** the atom is reported applied with nothing removed and no `not_found`
  refusal is raised

### Requirement: An env file orphaned by a removal is deleted

When a removal leaves an env file referenced by no record — counting every
record including hand-written `category/*` and `*/*` — `remove_package_env`
SHALL delete that file. Only env files orphaned by the current call SHALL be
deleted; a file already orphaned before it SHALL NOT. Deletion SHALL be confined
to regular files under `/etc/portage/env` with no symlink escape, and each
deleted file SHALL be reported.

#### Scenario: An orphaned file is deleted and reported

- **GIVEN** env file `X` referenced only by the record being removed
- **WHEN** `remove_package_env` removes that reference
- **THEN** the file `X` is deleted and reported

#### Scenario: A still-referenced file is kept

- **GIVEN** another record — including a hand-written wildcard — still names env
  `X`
- **WHEN** `remove_package_env` removes one reference to `X`
- **THEN** the file `X` is kept

#### Scenario: A pre-existing orphan is untouched

- **GIVEN** env file `X` already orphaned before the call
- **WHEN** `remove_package_env` runs
- **THEN** the file `X` is not deleted

#### Scenario: A symlink escape is refused

- **GIVEN** env file `X` resolves outside `/etc/portage/env`
- **WHEN** a removal would orphan `X`
- **THEN** `X` is not deleted

### Requirement: Package atoms are validated per package with partial application

Both write tools SHALL validate each package atom against the accepted
`package.env` atom grammar — a USE-bracket atom is refused, per-package env
carrying no USE support — and apply the call partially: every valid atom
proceeds, and every invalid atom is reported `invalid_atom` with a reason. One
invalid atom SHALL NOT block the other atoms. The read tools still report a
USE-bracket record the host already carries, atom as written.

#### Scenario: A mixed batch applies partially

- **WHEN** a client calls `add_package_env` with one invalid atom and one valid
  atom
- **THEN** the valid atom is applied and the invalid atom is reported
  `invalid_atom` with a reason

#### Scenario: A USE-bracket atom is refused

- **WHEN** `add_package_env` receives `dev-libs/openssl[ssl]` among the packages
- **THEN** that entry is reported `invalid_atom` with a reason and the other
  packages of the batch are applied

### Requirement: Wildcard atoms are refused by the write tools

`add_package_env` and `remove_package_env` SHALL refuse a category wildcard
(`category/*`) and the global wildcard (`*/*`) in the packages list with
`category_wildcard_unsupported`, the reason directing per-package calls. A
refusal SHALL NOT block the other packages. The read tools still report wildcard
records the host carries.

#### Scenario: A category wildcard is refused with guidance

- **WHEN** `add_package_env` receives `dev-libs/*` among the packages
- **THEN** that entry is reported `category_wildcard_unsupported` with a reason
  directing per-package calls and the other packages are applied

#### Scenario: The global wildcard is refused

- **WHEN** `add_package_env` receives `*/*` among the packages
- **THEN** that entry is reported `category_wildcard_unsupported`

#### Scenario: Remove refuses wildcards too

- **WHEN** `remove_package_env` receives `dev-libs/*` among the packages
- **THEN** that entry is reported `category_wildcard_unsupported`

### Requirement: Env names are validated for filesystem safety

Both write tools SHALL validate every env name before writing anything: an env
name containing whitespace, an absolute path, or a `..` traversal component is
unsafe. Because `envs` is a list shared across the call, one unsafe name refuses
the whole call — no configuration is written and `envs` is not partially
applied. A safe name is relative to `/etc/portage/env`, with subdirectories
allowed.

#### Scenario: A name with whitespace is rejected

- **WHEN** an env name in `envs` contains a space
- **THEN** the call reports the refusal and no configuration file is modified

#### Scenario: An absolute path is rejected

- **WHEN** an env name is an absolute path
- **THEN** the call reports the refusal and no configuration file is modified

#### Scenario: A traversal component is rejected

- **WHEN** an env name contains `..`
- **THEN** the call reports the refusal and no configuration file is modified

#### Scenario: A subdirectory name is accepted

- **WHEN** an env name is a relative path such as `sub/X`
- **THEN** the name is accepted

### Requirement: An empty packages or envs parameter is rejected

Both write tools SHALL reject a call whose `packages` list is empty with
`empty_parameter` naming `packages`. `add_package_env` SHALL reject an empty
`envs` list with `empty_parameter` naming `envs`; `remove_package_env` SHALL
reject an explicitly empty `envs` list the same way, while omitting `envs`
entirely detaches from every env. No configuration file SHALL be modified on such
a call.

#### Scenario: An empty packages list is rejected

- **WHEN** a client calls a write tool with an empty packages list
- **THEN** the result reports `empty_parameter` naming `packages` and no
  configuration file is modified

#### Scenario: add with an empty envs list is rejected

- **WHEN** `add_package_env` is called with an empty envs list
- **THEN** the result reports `empty_parameter` naming `envs`

#### Scenario: remove with envs omitted detaches from every env

- **GIVEN** an atom with a record
- **WHEN** `remove_package_env` targets it with `envs` omitted
- **THEN** the atom's records are removed

### Requirement: One configuration record per package is maintained automatically

After any successful write, each targeted atom SHALL carry at most one
`package.env` record, in its canonical `<family>/<category>` file. Records for
the same atom in other files of the same family SHALL be consolidated into it and
removed from their location, reported under `consolidated_from` with file and
line. Wildcards are never merged or moved.

#### Scenario: Scattered records are consolidated

- **WHEN** an atom has records in two `package.env` files and a write targets it
- **THEN** one record remains in the canonical category file and the result
  reports the source files under `consolidated_from`

### Requirement: Single-file package.env configuration migrates to the directory form on write

When `/etc/portage/package.env` is a single file, the first write operation
SHALL migrate it crash-safe into a directory with the lines split into
per-category files; reads never migrate. A single-file configuration carrying
wildcard lines SHALL block migration with `migration_blocked_by_wildcards`,
leaving the file untouched.

#### Scenario: A single-file configuration migrates

- **WHEN** `/etc/portage/package.env` is a file and `add_package_env` is called
- **THEN** the directory form exists carrying the migrated lines

#### Scenario: A failed migration preserves the original

- **WHEN** the migration fails midway
- **THEN** the original file remains readable with its content intact and the
  next write completes or rolls back the migration

#### Scenario: A wildcard line blocks migration

- **WHEN** the single-file configuration carries a `*/*` line and a write runs
- **THEN** the result reports `migration_blocked_by_wildcards` and no file is
  created, moved, or modified

### Requirement: Writes change only the env configuration

The write tools SHALL NOT modify any configuration outside
`/etc/portage/package.env` and `/etc/portage/env` — not `make.conf`, profile
files, or the other package configuration families. Consolidation SHALL only
remove records from other files within `package.env`, and orphan deletion SHALL
only remove files under `/etc/portage/env`.

#### Scenario: A successful write leaves everything else alone

- **WHEN** `add_package_env` or `remove_package_env` succeeds
- **THEN** the only modified files are within `/etc/portage/package.env` and
  `/etc/portage/env`

### Requirement: Write tools record mutations in the session journal

Every successful `add_package_env` or `remove_package_env` call SHALL record its
mutation in the session journal, carrying the request and the resulting payload,
consistent with the other configuration write tools. A write without an active
session SHALL be refused with `no_active_session` and SHALL NOT modify the
configuration.

#### Scenario: A write is journaled

- **WHEN** a write tool succeeds within an active session
- **THEN** the session journal carries the mutation with its request and payload

#### Scenario: A write without a session is refused

- **WHEN** a client calls a write tool with no active session
- **THEN** the result reports `no_active_session` and no configuration file is
  modified