# Spec Delta

## MODIFIED Requirements

### Requirement: The server adds a repository by URL

The server SHALL expose a tool configuring a repository from a sync URI.
The sync type SHALL come from an explicit parameter or be inferred from the
URI scheme. An http(s) URI without an explicit sync type SHALL be refused,
recommending the caller clarify the type. Before writing the tool SHALL
verify the matching VCS tool is present and SHALL probe the URI to confirm
it is a repository — a sync type without a probe (all but git and rsync) is
accepted on the tool check alone.

#### Scenario: A git URI is added

- **WHEN** a client calls add_repository_from_url with a git:// URI whose tool is
  present and whose probe confirms a repository
- **THEN** the repository is configured with sync type git

#### Scenario: An http(s) URI without a sync type is refused

- **WHEN** the URI is http(s) and no explicit sync type is given
- **THEN** the tool reports an unsupported status recommending the caller
  specify the type, possibly git, and writes nothing

#### Scenario: The URI is not a repository

- **WHEN** the probe of a probed URI does not confirm a repository
- **THEN** the tool reports a probe-failure status and writes nothing

#### Scenario: A sync type without a probe is accepted on the tool check

- **WHEN** the URI's sync type has no probe implementation and the matching
  VCS tool is present
- **THEN** the repository is configured without a probe confirmation