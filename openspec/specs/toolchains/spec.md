# toolchains Specification

## Purpose

Reports the host's compiler, interpreter, runtime, and build-tool toolchains —
their installed versions and which version is active — and activates a chosen
installed version, so an LLM administrator can inspect and steer the toolchain
layer of the build environment.

## Requirements

### Requirement: The server lists the host's toolchains with their versions and active marker

The server SHALL expose a tool that enumerates the supported toolchains —
compilers, interpreters, runtimes, and build tools. For each toolchain it SHALL
report the toolchain's identity, its installed versions, the active version when
one is set, and an availability status. The listing SHALL be read-only: it
modifies no toolchain state, no configuration file, and no package database.
Each call SHALL reflect the host state as of that call.

#### Scenario: A toolchain with several installed versions

- **GIVEN** a toolchain with versions 14, 15, and 16 installed and 16 active
- **WHEN** the listing tool is called
- **THEN** that toolchain's entry carries installed versions 14, 15, and 16 and
  marks 16 as the active version

#### Scenario: The listing changes nothing

- **WHEN** the listing tool completes
- **THEN** no toolchain state, configuration file, or package database has been
  modified

#### Scenario: An edit between two calls shows up

- **GIVEN** a toolchain version is installed between two calls
- **WHEN** the listing tool is called again
- **THEN** the new version appears among that toolchain's installed versions

### Requirement: A toolchain that cannot be managed carries the package to install

When a supported toolchain's management module is not installed, the listing
SHALL report that toolchain as unavailable for activation, SHALL still report
any installed versions it can read, and SHALL name the Gentoo package that
provides the missing module. An unavailable toolchain SHALL NOT fail the whole
listing; every other toolchain SHALL be reported normally. Absence and failure
SHALL be distinguishable statuses.

#### Scenario: A missing module still reports versions and suggests its package

- **GIVEN** a toolchain whose management module is not installed, while some of
  its versions are present
- **WHEN** the listing tool is called
- **THEN** the toolchain is reported with its installed versions, marked
  unavailable for activation, and carrying a suggestion to install the package
  that provides the module, while every other toolchain is reported normally

#### Scenario: A missing module with no versions

- **GIVEN** a toolchain whose management module and versions are both absent
- **WHEN** the listing tool is called
- **THEN** the toolchain is reported as unavailable with a suggestion to install
  the package needed to manage it

#### Scenario: A managed toolchain with no installed versions

- **GIVEN** a supported toolchain whose management module is installed but which
  has no installed versions
- **WHEN** the listing tool is called
- **THEN** the toolchain is reported with an empty version list and no active
  version, and this is not treated as an error

### Requirement: The server activates one installed version of a toolchain

The server SHALL expose a tool that activates a named version of a named
toolchain by running that toolchain's management tool. On success it SHALL
report the newly active version, and a subsequent listing SHALL reflect it.

#### Scenario: A valid installed version is activated

- **GIVEN** a supported, available toolchain with version V installed
- **WHEN** the activation tool is called naming that toolchain and version V
- **THEN** activation succeeds, the result reports V as the active version, and
  a subsequent listing shows V as the active version for that toolchain

### Requirement: Activation refuses a version that is not installed

Activation SHALL validate the requested version against the toolchain's
installed versions and SHALL refuse with a reason when the version is not
installed, changing nothing.

#### Scenario: An uninstalled version is refused

- **GIVEN** a toolchain that does not have version V installed
- **WHEN** the activation tool is called naming that toolchain and version V
- **THEN** the call is refused with a reason stating that V is not installed and
  the active version is left unchanged

### Requirement: Activation accepts only supported toolchains and validated targets

Activation SHALL accept only toolchain identities present in the supported
registry and SHALL refuse any other identity with a reason. It SHALL invoke the
management tool under a fixed command form with the validated toolchain and
version, and SHALL NOT build a command from unvalidated caller input.

#### Scenario: An unsupported toolchain is refused

- **WHEN** the activation tool is called naming a toolchain outside the supported
  registry
- **THEN** the call is refused with a reason and nothing on the host is changed

### Requirement: A toolchain family the server does not model is reported unsupported

A toolchain family whose state the server deliberately does not model
(php: its active version lives in SAPI configuration, not a switchable
slot) SHALL be listed with status `unsupported`, an empty version list, no
active version, and a reason, and SHALL NOT carry a suggested package.
Activation SHALL refuse an unsupported toolchain with the same status.
Unsupported is distinct from unavailable-for-activation: recognized but
deliberately unmanageable, versus manageable but missing its module.

#### Scenario: An unsupported family is listed

- **WHEN** the listing tool is called
- **THEN** the php entry is reported with status `unsupported`, a reason,
  and no package suggestion, while every supported toolchain is reported
  normally

#### Scenario: Activation refuses an unsupported toolchain

- **WHEN** the caller asks to activate a version of an unsupported toolchain
- **THEN** the result reports `unsupported`
- **AND** no toolchain state or configuration file is modified
