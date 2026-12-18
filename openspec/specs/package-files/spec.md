# package-files Specification


## Purpose

Reports the complete file inventory of an installed Gentoo package: every
file and directory the package installed (from the VDB), every file that
appeared while the package was running (from the filesystem), and per-entry
facts — path, type, permissions, size, owner, group — with a status that
distinguishes the two origins.

## Requirements

### Requirement: Installed files are listed with their facts

For every installed version matching the requested atom, the tool SHALL list
every entry recorded for that version in the installed database — files,
directories, symlinks, devices, and FIFOs alike. Each entry SHALL carry the
full path, the entry type, the permissions mode as it exists on disk, the
size in bytes, the owner and group names, and the status `installed`.

#### Scenario: A package with recorded files

- **GIVEN** a package installed with files, directories, and symlinks recorded in its database entry
- **WHEN** the tool is called for that package
- **THEN** every recorded entry appears in the result with status `installed` and its on-disk mode, size, owner, and group

### Requirement: Recorded but absent files are reported as missing

A database entry whose path cannot be stat'ed on disk SHALL still appear in
the result, with status `missing` and null mode, size, owner, and group.
Entries are never silently dropped.

#### Scenario: A file deleted after installation

- **GIVEN** a package whose database records a file that no longer exists on disk
- **WHEN** the tool is called for that package
- **THEN** the result contains an entry for that path with status `missing` and null facts

### Requirement: Files that appeared at runtime are detected under the package's runtime directories

A file or directory found under a runtime directory of the package, and not
recorded for the queried version, SHALL appear with status `runtime` and its
on-disk facts. Files recorded for the queried version always take precedence
and keep status `installed`.

#### Scenario: A service creates its state file

- **GIVEN** a package whose runtime directory contains a file created by the running service, not recorded in the database
- **WHEN** the tool is called for that package
- **THEN** the file appears with status `runtime`, its path, mode, size, owner, and group

### Requirement: Runtime directories include the name-convention locations

The directories `/var/lib/<package>`, `/var/log/<package>`,
`/var/cache/<package>`, and `/var/spool/<package>` SHALL each count as a
runtime directory when it exists on disk. A convention directory that does
not exist contributes nothing and is never an error.

#### Scenario: Convention directory with unrecorded content

- **GIVEN** a package named `foo` with `/var/lib/foo` containing a file not recorded in its database entry
- **WHEN** the tool is called for `category/foo`
- **THEN** that file appears with status `runtime`

#### Scenario: No convention directory exists

- **GIVEN** a package with none of the four convention directories on disk
- **WHEN** the tool is called for that package
- **THEN** the result contains no `runtime` entries originating from convention directories, and the call succeeds

### Requirement: Directories owned by a service user count as runtime directories

A top-level entry of `/var/lib`, `/var/log`, `/var/cache`, or `/var/spool`
owned by any of the package's service users SHALL count as a runtime
directory, and its unrecorded content SHALL be reported with status
`runtime`. Directories outside these four roots are never scanned for
ownership.

#### Scenario: A runtime directory whose name does not match the package

- **GIVEN** a package whose service user is `polkitd`, and `/var/lib/polkit-1` owned by `polkitd` containing a file not recorded in the package's database entry
- **WHEN** the tool is called for that package
- **THEN** that file appears with status `runtime`

### Requirement: An explicit runtime-paths parameter extends the sources

The tool SHALL accept a caller-provided list of additional runtime
directories, unioned with the discovered sources. A path that is not
absolute SHALL be rejected with a structured tool error and a reason, never
interpreted relative to anything.

#### Scenario: Caller names a runtime directory

- **GIVEN** a package with a runtime directory outside the four standard roots, named by the caller in the runtime-paths parameter
- **WHEN** the tool is called with that parameter
- **THEN** unrecorded content of that directory appears with status `runtime`

#### Scenario: A relative runtime path is rejected

- **WHEN** the tool is called with a relative path in the runtime-paths parameter
- **THEN** the result is a structured rejection with a reason, and no scan is performed

### Requirement: Service users are resolved from units, dependencies, and naming conventions

The package's service users SHALL be the union of: non-root `User=` values
from the `.service` units the package's own database entry records (template
specifiers resolved through the unit template's active or enabled
instances); `acct-user/*` packages named in the installed version's
dependency records; and an installed `acct-user/<package>` or
`acct-user/_<package>` package. Resolved users that do not exist on the host
SHALL be discarded.

#### Scenario: A plain unit user

- **GIVEN** a package whose recorded `.service` unit contains `User=ollama`
- **WHEN** the tool resolves service users
- **THEN** `ollama` is among them, and content of directories owned by `ollama` is reported as `runtime`

#### Scenario: A template unit user resolved through instances

- **GIVEN** a package whose recorded unit template contains `User=c-%i`, with an active instance of that template for instance `project`
- **WHEN** the tool resolves service users
- **THEN** `c-project` is among them

#### Scenario: A root user is ignored

- **GIVEN** a package whose recorded `.service` unit contains `User=root`
- **WHEN** the tool resolves service users
- **THEN** `root` is not among them

#### Scenario: A resolved user that does not exist is discarded

- **GIVEN** a unit template whose only instance would resolve to a user name absent from the host
- **WHEN** the tool resolves service users
- **THEN** that name is not among them

### Requirement: An explicit service-user parameter overrides automatic resolution

When the caller supplies a service-user parameter, the tool SHALL use
exactly the named users and SHALL NOT perform automatic resolution. When
the parameter is omitted, automatic resolution runs.

#### Scenario: The caller names the service user

- **GIVEN** a package with no discoverable unit user, and a caller-supplied service user `ghost`
- **WHEN** the tool is called with that service user
- **THEN** directories owned by `ghost` contribute `runtime` entries

### Requirement: systemd unavailability degrades gracefully

A failure to query systemd — the command missing, a failing or timing-out
query, or no instances found for a template — SHALL remove only that
contribution. The tool SHALL still return its full result from the remaining
sources and SHALL report the degraded service-user resolution when it
matters to the outcome.

#### Scenario: systemctl is unavailable

- **GIVEN** a host where the systemd query command fails
- **WHEN** the tool is called for a package whose only unit user came from a template specifier
- **THEN** the call succeeds with the remaining sources' contributions and without the unresolved template user

### Requirement: Multiple installed versions are listed per CPV

When the atom matches several installed versions, the result SHALL list the
entries of each version, every entry tagged with the CPV it belongs to, in
a deterministic order — by CPV, then by path. Versions are listed per CPV
because slot installations own overlapping paths.

#### Scenario: Two installed slots

- **GIVEN** a package with two installed versions in different slots
- **WHEN** the tool is called for the package atom
- **THEN** the result contains entry groups for both CPVs, each entry carrying its CPV

### Requirement: An atom with no installed versions is reported as not_installed

An atom that matches no installed version SHALL produce the status
`not_installed` with an empty file list — the installed database is the only
source of file records, so a tree-only package has no files to list.

#### Scenario: A package that exists in the tree but is not installed

- **WHEN** the tool is called for an atom that no installed version matches
- **THEN** the result reports `not_installed` with an empty list

### Requirement: Invalid atoms are rejected per the query conventions

An atom the Portage atom parser rejects SHALL be reported with the
`invalid_atom` status and a human- and LLM-readable reason, per the project's
query conventions — never silently widened.

#### Scenario: A bare category

- **WHEN** the tool is called with a bare category as the package atom
- **THEN** the result reports `invalid_atom` with a reason

### Requirement: The file list paginates and reports totals

The result SHALL paginate the full entry list with `offset` and `limit` (server-configured default — 64 in the shipped configuration) and SHALL report `total`, the number of entries across all listed versions. `total_size` SHALL be the sum of the sizes of the existing files — directories and missing entries excluded — computed over the full list, not the page.

#### Scenario: A package with more files than one page

- **GIVEN** a package with 1200 recorded files
- **WHEN** the tool is called with the default limit
- **THEN** the result carries 64 entries, `total` 1200, and a `total_size` covering all 1200 files
### Requirement: The tool never changes the system

The tool SHALL be read only: it SHALL NOT create, modify, or delete any file,
SHALL NOT touch the installed database, and SHALL limit itself to read-only
queries against systemd.

#### Scenario: Calling the tool leaves the system untouched

- **GIVEN** a package installed with recorded files and runtime content
- **WHEN** the tool is called for that package
- **THEN** no file is created, modified, or deleted, and the installed database is unchanged

### Requirement: The tool description guides cross-package verification

Entries are classified only against the queried package's own records; a
`runtime` entry could belong to another package. The tool's client-facing
description SHALL state this and SHALL tell the caller how to check — list
the files of the candidate packages and look for the path among their
recorded entries.

#### Scenario: The client reads the tool description

- **WHEN** an MCP client lists the tool
- **THEN** its description contains the caveat about `runtime` entries and the instruction to verify against candidate packages' file lists
