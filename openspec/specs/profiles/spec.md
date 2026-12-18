# profiles Specification

## Purpose

Lets an LLM administrator discover the settable Portage profiles of every
configured repository, inspect what any profile configures — hierarchy,
variables as written, masks — and switch the host's selected profile, the
foundation layer of the build environment.

## Requirements

### Requirement: The server lists the settable profile targets of every repository

The server SHALL expose a tool that lists the profile targets declared in
`profiles/profiles.desc` of every configured repository, filtered to the
targets declared for the host's architecture. Each entry SHALL carry the
profile name, the declaring repository, and the entry's recorded status. A
repository without a readable `profiles/profiles.desc` SHALL contribute no
entries and SHALL NOT fail the call.

#### Scenario: Entries from main and overlay repositories

- **GIVEN** several configured repositories, at least one of them an overlay
  with its own `profiles/profiles.desc`
- **WHEN** the tool is called
- **THEN** the result lists the declared targets of each such repository,
  every entry carrying its declaring repository

#### Scenario: A repository without profiles.desc is skipped

- **GIVEN** a configured repository whose `profiles/` directory carries no
  `profiles.desc`
- **WHEN** the tool is called
- **THEN** the call succeeds and that repository contributes no entries

#### Scenario: Targets of a foreign architecture are absent

- **GIVEN** a `profiles.desc` entry declared for an architecture other than
  the host's
- **WHEN** the tool is called
- **THEN** that entry does not appear in the result

### Requirement: The listing always reports the selected profile

The listing SHALL identify the host's currently selected profile. The
selected profile SHALL be reported even when it is not a listed declared
target, carrying its name relative to the repository that holds it and that
repository's attribution.

#### Scenario: The selected profile is a listed target

- **WHEN** the tool is called and the selected profile matches a listed entry
- **THEN** that entry is marked as the selected one

#### Scenario: The selected profile is not a declared target

- **GIVEN** the selected profile resolves into a repository that declares no
  `profiles.desc` entry for it
- **WHEN** the tool is called
- **THEN** the result still reports the selected profile with its repository
  attribution

### Requirement: The listing paginates

The listing result SHALL paginate with `offset`, `limit`, and `total` per the
query conventions, and the order SHALL be deterministic for an unchanged set
of repositories.

#### Scenario: A large target set is paged

- **GIVEN** more declared targets for the host's architecture than one page
- **WHEN** the tool is called with `limit` below the total
- **THEN** the result carries the page plus `total`, and advancing `offset`
  reaches the remaining entries in the same order

### Requirement: Profile listing and description refuse during synchronization

While a repository synchronization runs, the listing and the profile
description SHALL refuse the call with a `sync_in_progress` status and a
reason, because both read repository tree data.

#### Scenario: Read refused mid-sync

- **GIVEN** a repository synchronization in progress
- **WHEN** the listing or the description tool is called
- **THEN** the call is refused with `sync_in_progress` and a reason, and no
  partial data is returned

### Requirement: The profile switch refuses while a synchronization runs

While a repository synchronization runs, the profile switch SHALL refuse the
call with a `sync_in_progress` status and a reason: its target validation
reads repository tree data the synchronization is modifying. The refusal
SHALL come after the session gate and before the profile management tool is
spawned, leaving the selected profile unchanged.

#### Scenario: The switch is called during a sync

- **GIVEN** a repository synchronization in progress
- **AND** an active session
- **WHEN** the client calls the profile switch with a target
- **THEN** the result reports `sync_in_progress` with a reason, the selected
  profile is unchanged, and the profile management tool is not spawned

#### Scenario: No session keeps the session refusal first

- **GIVEN** a repository synchronization in progress
- **WHEN** the client calls the profile switch with no session active
- **THEN** the result reports `no_active_session`, because the session gate
  precedes the sync guard

### Requirement: Profile reads are read-only and fresh per call

The listing and the description SHALL be read-only: they SHALL NOT modify
host configuration or Portage state, and each call SHALL reflect the host as
of that call.

#### Scenario: An edit shows up on the next call

- **GIVEN** the host's `profiles.desc` or profile files change between two
  calls
- **WHEN** the tool is called again
- **THEN** the result reflects the new state

### Requirement: A malformed profile argument refuses with invalid_profile

The `profile` argument of `describe_profile` and `set_profile` SHALL be a repository-relative name, optionally qualified as `repository:profile` — inline or through the `repository` parameter, exactly one way. An empty, absolute, `..`-carrying, or otherwise malformed name, and a qualification given both ways, SHALL refuse with `invalid_profile` and a reason naming the violation, changing nothing. A well-formed name that resolves to nothing keeps reporting `profile_not_found`.

#### Scenario: An empty name refuses

- **WHEN** `describe_profile` or `set_profile` is called with an empty `profile`
- **THEN** the result carries `invalid_profile` naming the empty name, and nothing is changed

#### Scenario: An absolute or traversing name refuses

- **WHEN** the `profile` argument is an absolute path or carries a `..` component
- **THEN** the result carries `invalid_profile` stating that profile names are repository-relative paths

#### Scenario: A doubled qualification refuses

- **WHEN** the `profile` argument is qualified inline as `repository:profile` while the `repository` parameter is given too
- **THEN** the result carries `invalid_profile` stating to qualify the profile one way or the other

#### Scenario: A malformed inline qualification refuses

- **WHEN** the inline qualification is missing either side, such as `repo:` or `:profile`
- **THEN** the result carries `invalid_profile` naming the malformed qualification

### Requirement: The server describes one profile with its declared facts

The server SHALL expose a tool that reports one profile — by default the
selected one — identified by profile name and, optionally, repository; a bare
name SHALL resolve against the main repository. The report SHALL carry the
profile's repository, its `profiles.desc` status (or an explicit absence when
undeclared), its EAPI, and — when the profile directory carries a
`deprecated` file — the deprecation marker with the recommended upgrade named
by that file's first line.

#### Scenario: Describing the selected profile by default

- **WHEN** the description tool is called without a target
- **THEN** the report describes the currently selected profile

#### Scenario: An undeclared profile reports no status

- **GIVEN** a profile directory that no `profiles.desc` declares
- **WHEN** the tool describes it
- **THEN** the report carries the profile's facts with an explicit absence of
  status

#### Scenario: An unknown profile is refused

- **WHEN** the tool is called with a profile name that no configured
  repository's `profiles/` directory holds
- **THEN** the call is refused with a reason and reads nothing further

### Requirement: The description resolves the profile hierarchy across repositories

The description SHALL report the profile's resolved parent hierarchy — the
ordered chain of profile directories the profile resolves through its
`parent` references — resolving references that name another repository per
the repository layout's declared profile formats. When the hierarchy cannot
be resolved, the report SHALL say so with a reason instead of failing the
whole call.

#### Scenario: An overlay profile with cross-repository parents

- **GIVEN** an overlay profile whose `parent` file references profiles of
  another repository by `repository:profile` form, and that repository
  declares the profile-formats for it
- **WHEN** the tool describes the overlay profile
- **THEN** the reported hierarchy includes the resolved profiles of the
  referenced repository, ending with the described profile

#### Scenario: A broken parent chain degrades the section

- **GIVEN** a profile whose `parent` reference cannot be resolved
- **WHEN** the tool describes it
- **THEN** the report carries the hierarchy section as a failure with a
  reason while the other sections are still reported

### Requirement: make.defaults variables are reported as written, per file

For every member of the described profile's hierarchy, the report SHALL list
the variables its `make.defaults` assigns, with each value exactly as written
— quotes removed, `${...}` references left intact and never expanded. A
`make.defaults` that cannot be parsed SHALL be reported as a failure with a
reason for that file, without dropping the other files.

#### Scenario: Variable references stay visible

- **WHEN** the tool describes a profile whose hierarchy contains a
  `make.defaults` line of the form `VAR="${OTHER} token"`
- **THEN** the report shows the value with `${OTHER}` intact, not expanded or
  emptied

#### Scenario: One unparseable file does not sink the report

- **GIVEN** a hierarchy member whose `make.defaults` violates the flat
  assignment grammar
- **WHEN** the tool describes the profile
- **THEN** that file is reported as unparseable with a reason and the
  remaining files' variables are still reported

### Requirement: The description reports the profile's other configuration files

The report SHALL list, for each of the profile's mask and configuration
family files that exist (`package.mask`, `package.use.mask`, `use.mask`, and
the rest of the family), their non-blank lines, and SHALL name every other
file in the profile directory, so the report hides nothing.

#### Scenario: Mask lines are reported

- **WHEN** the tool describes a profile whose directory carries
  `package.mask` and `use.mask`
- **THEN** the report carries the lines of each such file

#### Scenario: Unknown files are named

- **GIVEN** a profile directory holding a file outside the known families
- **WHEN** the tool describes the profile
- **THEN** the report names that file

### Requirement: Switching applies only a validated target

The server SHALL expose a tool that switches the host's selected profile to a
named target in a configured repository. Before changing anything it SHALL
validate that the target's profile directory exists and that the target is
declared in that repository's `profiles/profiles.desc` for the host's
architecture; anything else SHALL be refused with a reason and SHALL change
nothing. The tool SHALL NOT offer a force override.

#### Scenario: A declared target switches

- **GIVEN** a target declared for the host's architecture whose profile
  directory exists
- **WHEN** the tool is called with it
- **THEN** the call succeeds and the host's selected profile becomes that
  target

#### Scenario: An undeclared target is refused

- **GIVEN** a profile directory that no `profiles.desc` declares for the
  host's architecture
- **WHEN** the tool is called with it
- **THEN** the call is refused with a reason and the selected profile is
  unchanged

#### Scenario: An overlay target switches

- **GIVEN** a target declared by an overlay repository for the host's
  architecture
- **WHEN** the tool is called with that repository qualification
- **THEN** the call succeeds and the selected profile resolves into the
  overlay repository

### Requirement: The switch is confirmed by re-reading the selection

On success the result SHALL carry the selected profile re-read after the
switch. When the re-read selection does not match the requested target, the
result SHALL report failure rather than success.

#### Scenario: Success reports the re-read selection

- **WHEN** the switch succeeds
- **THEN** the result carries the selected profile as re-read from the host,
  matching the requested target

#### Scenario: A silent failure is caught

- **GIVEN** the profile manager exits successfully but the selection did not
  change
- **WHEN** the tool re-reads the selection
- **THEN** the result reports failure with the actually selected profile

### Requirement: The switch result surfaces experimental and deprecated warnings

When the newly selected target is recorded as experimental in
`profiles.desc`, or its profile directory carries a `deprecated` file, the
result SHALL carry a warning stating the fact — and, for a deprecated target,
the recommended upgrade — from the server's own data. Warnings SHALL NOT be
derived by parsing the profile manager's output.

#### Scenario: An experimental target warns

- **WHEN** the switch succeeds for a target recorded as experimental
- **THEN** the result carries an experimental warning

#### Scenario: A deprecated target names the upgrade

- **GIVEN** the target's profile directory carries a `deprecated` file whose
  first line names a replacement
- **WHEN** the switch succeeds
- **THEN** the result carries the deprecation warning with the named
  replacement

### Requirement: The switch applies the protected-path rules to the profile link

Before running the profile manager, the switch SHALL apply the server's
protected-path rules to the profile link path it is about to replace; a
protected path SHALL be refused with `protected_path` and SHALL change
nothing.

#### Scenario: A protected profile link refuses the switch

- **GIVEN** a configured protection pattern matching the host's profile link
  path
- **WHEN** the switch tool is called
- **THEN** the call is refused with `protected_path` and the selection is
  unchanged