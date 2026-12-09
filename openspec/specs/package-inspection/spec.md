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

### Requirement: Package inspection never changes the system

Package inspection SHALL be read only. It SHALL NOT install, remove, merge, unmerge, sync, or otherwise modify
the package database, the tree, or the system.

#### Scenario: Inspection is performed

- **WHEN** the tool is called
- **THEN** no package state changes as a result
- **AND** no lock is held on the package database after the call returns
