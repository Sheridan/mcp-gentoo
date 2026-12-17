# package-inspection Specification

## Purpose

Reports what the package tree and the installed database know about a Gentoo package: the versions available,
the architectures and USE flags each version carries, which of those flags are currently enabled, and whether
the version is installed or masked. It is read only and never changes the system.

## Requirements

### Requirement: All available versions are reported when no version is named

When the caller names a package without a version, the tool SHALL return information for every version of that
package available in the tree. When a version is named, it SHALL return information for that version only.

#### Scenario: Package named without a version

- **WHEN** the caller asks for information about a package and names no version
- **THEN** the result contains an entry for every version of that package available in the tree

#### Scenario: Package named with a version

- **WHEN** the caller asks for information about a package and names a specific version
- **THEN** the result contains an entry for that version only

#### Scenario: Named version is not available

- **WHEN** the caller names a version that does not exist in the tree
- **THEN** the tool reports that the version was not found
- **AND** it does not silently substitute another version

### Requirement: Unknown packages are reported as unknown

When the named package does not exist in the tree, the tool SHALL report that it was not found rather than
returning an empty result that could be mistaken for "no versions".

#### Scenario: Package does not exist

- **WHEN** the caller asks for information about a package that is not in the tree
- **THEN** the tool reports that the package was not found

### Requirement: Each version reports its description

Every version in the result SHALL report the package description as recorded for that version.

#### Scenario: Description is reported

- **WHEN** a version is included in the result
- **THEN** its entry carries the description recorded for that version

#### Scenario: Version carries no description

- **WHEN** a version in the result has no description recorded
- **THEN** its entry reports an empty description
- **AND** the entry is still returned

### Requirement: Each version reports its available architectures

Every version in the result SHALL list the architectures that version supports.

#### Scenario: Architectures are reported

- **WHEN** a version is included in the result
- **THEN** the entry lists the architectures that version supports
- **AND** masked or unstable architectures are reported as they appear in the tree, not filtered out

### Requirement: Each version reports its USE flags split by enabled state

Every version in the result SHALL list the USE flags that version supports, and SHALL separate the flags that
are currently enabled from those that are not.

#### Scenario: USE flags are reported

- **WHEN** a version is included in the result
- **THEN** the entry lists every USE flag that version supports
- **AND** it separates the flags currently enabled from those currently disabled

#### Scenario: Version supports no USE flags

- **WHEN** a version in the result supports no USE flags
- **THEN** the enabled and disabled lists are both empty
- **AND** the entry is still returned

### Requirement: Each version reports whether it is installed

Every version in the result SHALL state whether that version is present in the installed database.

#### Scenario: Version is installed

- **WHEN** a version in the result is present in the installed database
- **THEN** its entry reports it as installed

#### Scenario: Version is not installed

- **WHEN** a version in the result is absent from the installed database
- **THEN** its entry reports it as not installed

### Requirement: Each version reports whether it is masked

Every version in the result SHALL state whether that version is masked.

#### Scenario: Version is masked

- **WHEN** a version in the result is masked
- **THEN** its entry reports it as masked

#### Scenario: Version is not masked

- **WHEN** a version in the result is not masked
- **THEN** its entry reports it as not masked

### Requirement: Each version reports the reasons it is masked

Every version in the result SHALL report the reasons that version is masked on
the server host, phrased for LLM clients — `package.mask` for a mask-configuration
or profile mask, keyword requirements in the dependency tools' vocabulary, and
other mechanisms (LICENSE, PROPERTIES, RESTRICT, EAPI) passed through as
reported. The list is empty exactly when `masked` is false; all existing fields
are unchanged.

#### Scenario: A version masked by mask configuration

- **WHEN** a version is masked through `package.mask` or a repository profile
- **THEN** its entry lists `package.mask` among the masking reasons
- **AND** its `masked` field is true
- **AND** the reason states no user or profile source

#### Scenario: A version masked by a keyword requirement

- **WHEN** a version's tree `KEYWORDS` carry only `~amd64` and no accepted token covers it on the host
- **THEN** its entry reports the phrased keyword requirement among the masking reasons
- **AND** its `masked` field is true

#### Scenario: An unmasked version reports no reasons

- **WHEN** a version is not masked on the host
- **THEN** its entry reports an empty masking-reasons list
- **AND** its `masked` field is false

#### Scenario: The reasons list and the masked flag agree

- **WHEN** any version's `masked` field is true
- **THEN** its masking-reasons list is non-empty

### Requirement: Package inspection never changes the system

Package inspection SHALL be read only. It SHALL NOT install, remove, merge, unmerge, sync, or otherwise modify
the package database, the tree, or the system.

#### Scenario: Inspection is performed

- **WHEN** the tool is called
- **THEN** no package state changes as a result
- **AND** no lock is held on the package database after the call returns

### Requirement: Each version reports the repositories that carry it

Every version in the result SHALL list every configured repository that carries
that version, sorted by name. The list is the version's full repository
presence: a version carried by an overlay and by the main tree is reported for
both.

#### Scenario: Version carried by a single repository

- **WHEN** a reported version is carried by exactly one configured repository
- **THEN** its entry lists that one repository name

#### Scenario: Version carried by several repositories

- **WHEN** a reported version is carried by more than one configured repository
- **THEN** its entry lists every carrier, sorted by name

### Requirement: Version metadata describes the highest-priority copy

When several configured repositories carry the same version, the version's
reported metadata — description, architectures, USE flags, and masked state —
SHALL describe the copy from the highest-priority repository. The repository
list SHALL still name every carrier, so the resolution is declared behavior,
never a silent fact.

#### Scenario: Duplicated version with differing metadata

- **WHEN** two repositories carry the same version with different recorded keywords
- **THEN** the entry's architectures reflect the highest-priority repository's copy
- **AND** the repository list names both repositories

### Requirement: Each installed version reports the repository it was installed from

Every version present in the installed database SHALL report the repository its
installation came from, as the installed database records it. A version that is
not installed SHALL report no repository. A version whose installed record
names no repository SHALL report none and still be returned.

#### Scenario: Installed version reports its source repository

- **WHEN** a reported version is installed and its installed record names a repository
- **THEN** its entry reports that repository as the installation source

#### Scenario: Version is not installed

- **WHEN** a reported version is absent from the installed database
- **THEN** its entry reports no installation source

#### Scenario: Installed record names no repository

- **WHEN** a reported version is installed but its installed record carries no repository
- **THEN** its entry reports no installation source
- **AND** the entry is still returned

### Requirement: Each installed version reports the USE flags it was built with

Every installed version SHALL report the USE flags recorded for that
installation as the installed database carries them — host-derived flags
included. A version that is not installed SHALL report no flags.

#### Scenario: Installed version reports its build-time flags

- **WHEN** a reported version is installed
- **THEN** its entry reports the USE flags recorded for that installation

#### Scenario: Version is not installed

- **WHEN** a reported version is absent from the installed database
- **THEN** its entry reports no build-time flags

### Requirement: Each installed version reports when it was built

Every installed version SHALL report its build time as an ISO-8601 timestamp
in the host's local time zone, rendered with its UTC offset. A version that
is not installed SHALL report no timestamp.

#### Scenario: Installed version reports its build time

- **WHEN** a reported version is installed
- **THEN** its entry reports the build time as an ISO-8601 timestamp in the host's local time zone

#### Scenario: Version is not installed

- **WHEN** a reported version is absent from the installed database
- **THEN** its entry reports no build time

### Requirement: Each installed version reports the repository revisions it was built from

Every installed version SHALL report the repository-to-revision mapping
recorded for its installation when the installed database carries one. A
version whose record carries no mapping, and a version that is not installed,
SHALL report no mapping and still be returned.

#### Scenario: Build-time revision map is reported

- **WHEN** a reported version is installed and its record carries repository revisions
- **THEN** its entry reports the repository-to-revision mapping as recorded

#### Scenario: No revision map recorded

- **WHEN** a reported version is installed but its record carries no repository revisions
- **THEN** its entry reports no mapping and is still returned

### Requirement: Each installed version reports the eclasses it inherited

Every installed version SHALL report the eclasses recorded as inherited for
its installation. A version that is not installed SHALL report none.

#### Scenario: Installed version reports its inherited eclasses

- **WHEN** a reported version is installed
- **THEN** its entry reports the eclasses recorded for that installation

#### Scenario: Version is not installed

- **WHEN** a reported version is absent from the installed database
- **THEN** its entry reports no inherited eclasses

### Requirement: Each version reports its license, homepage, and slot

Every version in the result SHALL report the license, the homepage, and the
slot as the tree records them, verbatim. A field the tree records nothing for
SHALL be reported empty and the entry is still returned.

#### Scenario: Tree metadata is reported

- **WHEN** a version is included in the result
- **THEN** its entry carries the recorded license, homepage, and slot verbatim

#### Scenario: A field is not recorded

- **WHEN** the tree records no value for one of the three fields
- **THEN** that field is reported empty
- **AND** the entry is still returned

### Requirement: Each version reports whether it is a live ebuild

Every version in the result SHALL state whether the tree records it as a live
ebuild.

#### Scenario: Live ebuild

- **WHEN** a reported version's tree record marks it live
- **THEN** its entry reports it as a live ebuild

#### Scenario: Not live

- **WHEN** a reported version is not marked live
- **THEN** its entry reports it as not live

### Requirement: Each version reports its restrict tokens

Every version in the result SHALL report the restrict tokens the tree records
for it. A version with no recorded tokens SHALL report an empty list.

#### Scenario: Restrict tokens are reported

- **WHEN** a reported version records restrict tokens
- **THEN** its entry lists them as recorded

#### Scenario: No restrict tokens

- **WHEN** a reported version records no restrict tokens
- **THEN** its entry reports an empty list

### Requirement: Free-form tree strings are reported as recorded

Every version in the result SHALL report its required-use constraints and its
source URIs as recorded strings, unparsed and unrewritten. Fields the tree
records nothing for SHALL be reported empty and the entry is still returned.

#### Scenario: Raw strings are reported verbatim

- **WHEN** a reported version records required-use constraints or source URIs
- **THEN** its entry carries them exactly as recorded

#### Scenario: Nothing recorded

- **WHEN** the tree records neither field for a version
- **THEN** both are reported empty and the entry is still returned

### Requirement: The tool reports the sets a package belongs to

A found result SHALL carry the package's set membership: the sorted names of
every resolved set the package belongs to. Membership is judged at package
level — an atom in a set that names the package counts, whether or not it pins
a version or a slot. A package belonging to none of the resolved sets SHALL be
reported with an empty list.

#### Scenario: Package belongs to a set

- **WHEN** the package belongs to a set the tool resolves
- **THEN** the result names that set among the package's sets

#### Scenario: Membership judged by package name

- **WHEN** a resolved set carries an operator-form or slot-form atom naming the package
- **THEN** the package is reported as a member of that set

#### Scenario: No membership

- **WHEN** the package belongs to none of the resolved sets
- **THEN** the result reports an empty set list

### Requirement: Only whitelisted sets are resolved for membership

The tool SHALL resolve set membership only for Portage-implemented sets from
this list: user sets, repository file-based sets, the world set, the system
set, every set whose name ends in "-rebuild" except "module-rebuild", and
the security set. A set whose membership is computed by code outside the
Portage package SHALL NOT be resolved, whatever its name.

#### Scenario: Whitelisted membership is reported

- **WHEN** the package belongs to a whitelisted set implemented by Portage
- **THEN** the result reports that membership

#### Scenario: Non-whitelisted membership is not reported

- **WHEN** the package belongs only to sets outside the whitelist
- **THEN** the result reports no membership for them

#### Scenario: Third-party set code is never resolved

- **WHEN** a host configures a set whose membership is computed by code outside the Portage package
- **THEN** that set is never resolved, whatever its name, and no package state changes as a result

#### Scenario: Resolution stays read-only

- **WHEN** the tool resolves set membership on a host carrying a set that would run privileged work
- **THEN** that set is never resolved and no package state changes as a result

### Requirement: Each version reports the keywords configured for it

Every version in the result SHALL list the keyword tokens that the host's
keyword configuration records for that version — from `package.accept_keywords`
and legacy `package.keywords` alike — matched as Portage itself matches
configuration atoms. A version with no matching record reports an empty list
and is still returned.

#### Scenario: A version-pinned entry applies to its version only

- **WHEN** the configuration carries `=category/package-1.2.3 **` and the result includes version 1.2.3 and other versions
- **THEN** only the 1.2.3 entry lists `**` among its configured keywords
- **AND** the other versions report an empty configured list

#### Scenario: A bare package entry applies to every version

- **WHEN** the configuration carries `category/package ~amd64`
- **THEN** every version's entry lists `~amd64` among its configured keywords

#### Scenario: A category wildcard grants the category

- **WHEN** the configuration carries `dev-ruby/* ~amd64` and the inspected package is in `dev-ruby`
- **THEN** every version's entry lists `~amd64` among its configured keywords

#### Scenario: An unconfigured version is reported with an empty list

- **WHEN** no configuration record matches the version
- **THEN** the entry reports an empty configured-keywords list
- **AND** the entry is still returned

#### Scenario: A legacy record counts as configured

- **WHEN** the only matching record sits in legacy `package.keywords`
- **THEN** the version's entry lists its tokens

### Requirement: Each version reports its effective keywords

Every version in the result SHALL report the keyword tokens by which that
version is accepted on the server host: its tree `KEYWORDS` resolved against
the host's `ACCEPT_KEYWORDS` and the tokens its configuration records carry. A
version no accepted token covers reports an empty list and is still returned.
These fields report keyword acceptance only — masking state remains the
existing `masked` field's, and no new masking behavior is introduced.

#### Scenario: A stable version on a stable host

- **WHEN** the version's tree `KEYWORDS` include `amd64` and the host accepts `amd64`
- **THEN** the entry reports `amd64` among its effective keywords

#### Scenario: A testing-only version without acceptance

- **WHEN** the version's tree `KEYWORDS` carry only `~amd64`, no configuration record accepts it, and the host accepts `amd64`
- **THEN** the entry reports an empty effective-keywords list
- **AND** the entry is still returned

#### Scenario: Configuration acceptance takes effect

- **WHEN** the version's tree `KEYWORDS` carry only `~amd64` and the configuration records `~amd64` for it
- **THEN** the entry reports `~amd64` among its effective keywords

### Requirement: Each version reports the env files that apply to it

Every version in the result SHALL report the env files that apply to that version
on the server host — the env names of every `package.env` record matching it, in
cumulative application order — matched as Portage itself matches configuration
atoms to versions. A version no env applies to SHALL report an empty list and is
still returned. These fields report which env files apply; the enabled and
disabled USE-flag fields remain the host baseline and no per-package USE
resolution is introduced.

#### Scenario: A version-pinned env applies to its version only

- **GIVEN** the configuration carries `=category/package-1.2 X` and the result
  includes version 1.2 and other versions
- **WHEN** the tool runs
- **THEN** only the 1.2 entry lists `X` among its env files
- **AND** the other versions report an empty env list

#### Scenario: A bare package env applies to every version

- **GIVEN** the configuration carries `category/package X`
- **WHEN** the tool runs
- **THEN** every version's entry lists `X` among its env files

#### Scenario: A category wildcard env applies to the category

- **GIVEN** the configuration carries `dev-libs/* X` and the inspected package is
  in `dev-libs`
- **WHEN** the tool runs
- **THEN** every version's entry lists `X` among its env files

#### Scenario: A global env applies to every version

- **GIVEN** the configuration carries `*/* X`
- **WHEN** the tool runs
- **THEN** every version's entry lists `X` among its env files

#### Scenario: Multiple matching records apply cumulatively in order

- **GIVEN** the configuration carries `=category/package-1.2 A`,
  `category/package B`, and `*/* C`
- **WHEN** the tool inspects version 1.2
- **THEN** that version's entry lists the env files A, B, C in cumulative
  application order

#### Scenario: A version no env applies to reports an empty list

- **WHEN** no configuration record matches the version
- **THEN** the entry reports an empty env list
- **AND** the entry is still returned
