# package-dependencies Specification

## Purpose

Reports the declared dependencies of a Gentoo package, one tool per dependency
type (BDEPEND, DEPEND, RDEPEND, PDEPEND, IDEPEND). It resolves which version to
report, evaluates USE conditionals against the server host, and represents OR
groups and blockers structurally. It is read only and never changes the system.

## Requirements

### Requirement: Dependencies are reported per type

The system SHALL provide a dedicated read-only tool for each of the five Gentoo
dependency types — BDEPEND, DEPEND, RDEPEND, PDEPEND, and IDEPEND. Invoking a
tool SHALL report the dependencies of that tool's own type for the named package
and the resolved version, and SHALL NOT report dependencies of other types.

#### Scenario: Runtime dependencies are reported

- **WHEN** the caller invokes the runtime-dependency tool for a package
- **THEN** the result reports that package's RDEPEND entries
- **AND** it does not mix in entries of other dependency types

#### Scenario: Build dependencies are reported

- **WHEN** the caller invokes the build-dependency tool for a package
- **THEN** the result reports that package's BDEPEND entries

### Requirement: Declared atoms are returned, not resolved versions

The tool SHALL return dependency atoms as the package declares them, preserving
version operators and slots. It SHALL NOT resolve an atom to the concrete version
that would be installed; resolving dependencies is out of scope for this
capability.

#### Scenario: A versioned dependency is reported as declared

- **WHEN** a dependency is declared with a version operator, such as
  `>=dev-libs/libbsd-0.7.0`
- **THEN** the result reports that declared atom
- **AND** it does not substitute the concrete version that the tree would select

### Requirement: USE conditionals are evaluated against the host

The tool SHALL evaluate USE conditionals in a dependency string against the
server host's effective USE setting. A dependency gated by a flag that is not
enabled on the host SHALL be excluded; a dependency gated by a flag that is
enabled on the host SHALL be included.

#### Scenario: Conditional gated by an enabled flag is included

- **WHEN** a dependency is gated by a USE flag that is enabled on the host
- **THEN** the result includes that dependency

#### Scenario: Conditional gated by a disabled flag is excluded

- **WHEN** a dependency is gated by a USE flag that is not enabled on the host
- **THEN** the result excludes that dependency

### Requirement: OR groups and blockers are structured

The tool SHALL represent an OR group as a structured object listing its
alternative atoms, and SHALL represent a blocker as a structured object. It SHALL
NOT flatten an OR group into a plain list that could be read as "all alternatives
are required".

#### Scenario: An OR group is reported as alternatives

- **WHEN** a dependency contains an OR group, such as `|| ( a b )`
- **THEN** the result represents it as a group of alternatives, not as two
  separately required dependencies

#### Scenario: A blocker is marked as a blocker

- **WHEN** a dependency contains a blocker, such as `!net-misc/ipcalc`
- **THEN** the result marks that entry as a blocker

### Requirement: The reported version is the named version or the current unmasked version

When a version is named, the tool SHALL report the dependencies of that version.
When no version is named, the tool SHALL select the newest version that is
unmasked for the host architecture, considering versions from the highest down
toward stable, and SHALL report that version's dependencies. A live ebuild SHALL
be selected only when it is unmasked.

#### Scenario: A named version is reported

- **WHEN** the caller names a version that exists in the tree
- **THEN** the result reports the dependencies of that version

#### Scenario: No version named and unmasked versions exist

- **WHEN** the caller names no version and the package has at least one version
  unmasked for the host architecture
- **THEN** the result reports the dependencies of the newest such version

#### Scenario: The highest version is masked

- **WHEN** the caller names no version and the newest version is masked for the
  host architecture, such as a masked live ebuild
- **THEN** the tool selects the newest lower version that is unmasked
- **AND** it does not report the masked version

### Requirement: Unresolvable cases report a concrete status and a reason

When the dependencies of the requested package cannot be resolved, the tool SHALL
report a concrete status together with a human- and LLM-readable reason that
explains the outcome. The statuses SHALL distinguish a package absent from the
tree, a package with no version for the host architecture, a package whose
versions are all masked, and a named version that does not exist.

#### Scenario: Package is absent from the tree

- **WHEN** the named package is not in the tree
- **THEN** the result reports status `package_not_found` with a reason

#### Scenario: No version exists for the host architecture

- **WHEN** the package is in the tree but no version is available for the host
  architecture
- **THEN** the result reports status `no_version_for_architecture` with a reason

#### Scenario: All versions are masked

- **WHEN** versions exist for the host architecture but every one is masked
- **THEN** the result reports status `all_versions_masked` with a reason that
  states why, such as an unaccepted testing keyword or a package mask

#### Scenario: Named version does not exist

- **WHEN** the caller names a version that the tree does not carry
- **THEN** the result reports status `version_not_found` with a reason
- **AND** it does not silently substitute another version

### Requirement: Dependency reporting never changes the system

Dependency reporting SHALL be read only. It SHALL NOT install, remove, merge,
unmerge, sync, or otherwise modify the package database, the tree, or the system.

#### Scenario: A dependency query is performed

- **WHEN** a dependency tool is called
- **THEN** no package state changes as a result
- **AND** no lock is held on the package database after the call returns