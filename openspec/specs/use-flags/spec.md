# use-flags Specification

## Purpose

Reports USE-flag information for a Gentoo host: what a flag means across all
description tiers, which packages declare or reference it, which flags exist
on the system, and what the USE_EXPAND variables allow. Read only; never
changes the system.

## Requirements

### Requirement: Flag descriptions are reported per tier

The flag metadata tool SHALL report the flag's description in three tiers: the
global description from the repositories' profile description files merged
across all configured repositories, per-repository descriptions when those
repositories disagree, and per-package descriptions — every package whose own
metadata describes the flag, each listed with its own text, without comparison
against the other tiers.

#### Scenario: A globally described flag is reported

- **WHEN** the repositories' profile description files describe the flag
- **THEN** the result reports that text as the global description

#### Scenario: Repositories disagree

- **WHEN** configured repositories describe the same flag with different text
- **THEN** the result reports each differing description under its repository

#### Scenario: Packages carry their own descriptions

- **WHEN** packages describe the flag in their own metadata
- **THEN** the result lists every such package with its own description text

#### Scenario: The flag exists but is described nowhere

- **WHEN** a flag is declared by a package but no tier carries a description
- **THEN** the result reports the flag as found with empty descriptions and a
  reason stating that no description is recorded

### Requirement: Host state and expand membership are reported

The flag metadata tool SHALL report whether the flag is enabled in the host's
effective USE setting, whether host configuration forces or masks it, and —
when the flag is a documented value of a USE_EXPAND variable (a value some
profile-description tier documents for that variable) — the name of that
USE_EXPAND variable. A value of a known USE_EXPAND variable that no tier
documents SHALL report no expand name.

#### Scenario: The flag is enabled on the host

- **WHEN** the flag appears in the host's effective USE setting
- **THEN** the result reports it as enabled on the host

#### Scenario: The flag is a USE_EXPAND value

- **WHEN** the flag is a documented value of a USE_EXPAND variable
- **THEN** the result names that variable

#### Scenario: An undocumented value of a known USE_EXPAND variable

- **WHEN** the flag is a value of a known USE_EXPAND variable that no
  profile-description tier documents
- **THEN** the result reports the flag without an expand name

### Requirement: Flags that do not exist are reported as not found

The metadata tool SHALL report `flag_not_found` when a flag is mentioned
nowhere — no description source, no package's declared flags, no host
configuration — and `used_but_not_found` when it is absent from descriptions
and packages but present in the host's USE setting. The package tool SHALL
report `flag_not_found` when a flag is described, declared, and referenced
nowhere. No status is substituted for another.

#### Scenario: The flag is mentioned nowhere

- **WHEN** a flag appears in no description source, no package's declared
  flags, and no host configuration
- **THEN** the result reports `flag_not_found` with a reason

#### Scenario: The flag is only used by host configuration

- **WHEN** a flag appears only in the host's USE setting and nowhere else
- **THEN** the metadata tool reports `used_but_not_found` with a reason

#### Scenario: The flag name is invalid

- **WHEN** the caller passes a name violating the flag-name grammar
- **THEN** the result reports `invalid_flag` with a reason

### Requirement: Packages using a flag are reported as declaring or referencing

The package tool SHALL report every package that declares the flag in its
declared flags or references it in its dependencies — a `flag?` conditional or
a `pkg[flag]` USE-dependency with any modifier — across all five dependency
types. One entry per package states, per dimension (declared, referenced),
whether every version satisfies it or exactly which versions do. An optional
atom filter (query-conventions) narrows the result; omitted, it covers the
whole tree.

#### Scenario: A package declares the flag in every version

- **WHEN** every version of a package declares the flag
- **THEN** the entry reports the declared dimension as covering all versions

#### Scenario: A package declares the flag in some versions

- **WHEN** only some versions of a package declare the flag
- **THEN** the entry lists exactly those versions for the declared dimension

#### Scenario: A package references the flag

- **WHEN** a version's dependency string contains a flag conditional or a
  USE-dependency on the flag
- **THEN** the entry reports the referenced dimension with the versions in
  which the reference occurs

#### Scenario: The manner of reference is not reported

- **WHEN** a package references the flag through a modified USE-dependency
- **THEN** the entry marks it as referencing the flag without spelling out the
  modifier or the reference form

### Requirement: The reporting repository is named per package

Every package entry SHALL name the repository providing it. When a package
exists in more than one configured repository, it SHALL be reported once, with
the data and the name of the repository whose version the system resolves.

#### Scenario: A package exists in one repository

- **WHEN** a matching package is present in a single repository
- **THEN** the entry names that repository

#### Scenario: A package exists in several repositories

- **WHEN** a matching package is present in more than one configured
  repository
- **THEN** the entry appears once and names the winning repository

### Requirement: Unreadable packages are reported, never skipped silently

Packages whose metadata cannot be read SHALL be listed in an explicit
`unreadable` section of the result with a reason, never silently dropped. A
package with an unreadable version SHALL NOT be reported as covering all
versions on the strength of the remaining ones; its readable versions are
reported explicitly and the unreadable versions appear in the section.

#### Scenario: A broken ebuild is encountered

- **WHEN** a scan encounters a package whose metadata cannot be read
- **THEN** the result lists it under `unreadable` with a reason

#### Scenario: An unreadable version blocks an all-versions claim

- **WHEN** some versions of a package are unreadable and the rest satisfy a
  dimension
- **THEN** the entry lists the readable versions explicitly and the unreadable
  versions appear in the `unreadable` section

### Requirement: The available flag set is the union of documented and tree flags

The flag-list tool SHALL return every flag name known from the configured
repositories' profile description files and every flag declared in any version
of any package in any configured repository — names only. An optional
regular-expression filter per query-conventions narrows the names; omitted, it
returns the full set.

#### Scenario: An undocumented tree flag is listed

- **WHEN** a flag is declared in tree flags but described in no profile file
- **THEN** the result includes it

#### Scenario: A documented flag absent from the tree is listed

- **WHEN** a flag is described in a profile file but no package declares it
- **THEN** the result includes it

#### Scenario: A filter narrows the list

- **WHEN** a regular-expression filter is supplied
- **THEN** only matching flag names are returned

### Requirement: USE_EXPAND variables are listed with their values

The expand tool SHALL return every USE_EXPAND variable with its documented
values and descriptions and, for each value, whether the host's effective
configuration enables it. An optional regular-expression filter matches
variable names and value names. A variable whose values are not documented
SHALL be reported with an empty description and an empty value list. The
result is returned in full; it is bounded by the set of USE_EXPAND variables.

#### Scenario: A documented variable is listed

- **WHEN** a USE_EXPAND variable has documented values
- **THEN** the result lists the variable with its values, descriptions, and
  host-enabled states

#### Scenario: A variable without documentation

- **WHEN** a USE_EXPAND variable has no documented values
- **THEN** the result lists it with an empty description and an empty value
  list

#### Scenario: The filter matches a variable name

- **WHEN** the regular-expression filter matches a variable's own name
- **THEN** the result includes that variable with all of its values

#### Scenario: The filter matches a value

- **WHEN** the regular-expression filter matches a value name
- **THEN** the result includes that variable with only the matching values

### Requirement: A known flag with no packages is a successful empty result

When a flag exists but no package declares or references it, the package tool
SHALL report success with an empty package list and a reason. An empty result
is never reported as an error status, and an error status is never reported as
an empty result.

#### Scenario: No package uses the flag

- **WHEN** the flag exists but no package declares or references it
- **THEN** the result is a success with an empty package list and a reason
  stating that no package was found

### Requirement: Flag tools never change the system

Flag tools SHALL be read only. They SHALL NOT install, remove, merge, unmerge,
sync, or otherwise modify the package database, the tree, or the system.

#### Scenario: A flag tool is called

- **WHEN** any flag tool is invoked
- **THEN** no package state changes as a result
- **AND** no lock is held on the package database after the call returns

### Requirement: Scanning list results paginate per query-conventions

The flag-list tool's and the package tool's result lists SHALL paginate with
`offset`, `limit`, and `total` per query-conventions. The flag-list tool
SHALL order names alphabetically; the package tool SHALL order entries
alphabetically by package atom, one entry per package. Orders are
deterministic for an unchanged tree, so pages are stable and every entry is
reachable by advancing the offset.

#### Scenario: The first page of a large result

- **WHEN** the matching entries exceed the limit
- **THEN** the result carries the first page in the tool's deterministic
  order, and the total

#### Scenario: The offset is beyond the end

- **WHEN** the offset reaches or passes the total
- **THEN** the result carries an empty page and the total
