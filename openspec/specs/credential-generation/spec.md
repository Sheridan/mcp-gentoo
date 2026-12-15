# credential-generation Specification

## Purpose

Covers the offline minting and saving of the service's static bearer
credential: the `mcp-gentoo-keygen` utility generates a cryptographically
random token, writes it into the server configuration file's `server.token`
key, and reports success or the reason for failure without ever disclosing
the credential value.

## Requirements

### Requirement: The utility generates a credential and saves it into the configuration

`mcp-gentoo-keygen` SHALL generate a cryptographically secure random bearer
credential and write it into the `server.token` key of the target
configuration file, leaving the rest of the file — including comments and
every other key — unchanged. The target SHALL be selectable with
`-C, --config`, defaulting to `/etc/portage/mcp-gentoo.toml`. The saved
credential SHALL pass the server's configuration validation.

#### Scenario: A credential is generated into the development configuration

- **WHEN** the utility runs against a configuration file whose `server.token`
  holds the development placeholder
- **THEN** the placeholder is replaced with the generated credential
- **AND** the rest of the file is unchanged apart from the replaced value
- **AND** the file still loads as valid server configuration

#### Scenario: The target configuration is selected explicitly

- **WHEN** the utility runs with `-C PATH` naming an existing configuration
  file
- **THEN** the generated credential is written to that file and no other file
  is touched

### Requirement: A missing configuration file is refused

The utility SHALL NOT create a configuration file. When the target file does
not exist, the utility SHALL refuse, reporting that the configuration is
missing and naming the path where it should be, and SHALL exit non-zero.

#### Scenario: The target configuration does not exist

- **WHEN** the utility runs with a `-C` target (or the default) that does not
  exist on disk
- **THEN** the run fails with a message stating the configuration is missing
  and naming the expected path
- **AND** the exit code is non-zero
- **AND** no file is created at the target path

### Requirement: An unusable configuration file is refused

When the target file exists but cannot accept a credential — it is not valid
TOML, or its `[server]` section carries no `token` key — the utility SHALL
refuse, reporting the reason, and SHALL leave the file unchanged with a
non-zero exit code.

#### Scenario: The configuration is not valid TOML

- **WHEN** the target file exists but does not parse as TOML
- **THEN** the run fails naming the file and the parse problem
- **AND** the file is left unchanged and the exit code is non-zero

#### Scenario: The configuration has no token key

- **WHEN** the target file parses as TOML but its `[server]` section carries
  no `token` key
- **THEN** the run fails naming the missing key
- **AND** the file is left unchanged and the exit code is non-zero

### Requirement: Replacing a real credential requires confirmation

When the target configuration carries a credential that is not the
development placeholder, the utility SHALL replace it only after an explicit
confirmation: an interactive prompt when its stdin is a TTY and `--force`
(`-f`) was not given. A declined confirmation SHALL leave the file unchanged.
`-f` SHALL replace without asking. When stdin is not a TTY, the utility SHALL
proceed without asking — it SHALL NOT hang waiting for an answer that can
never come.

#### Scenario: Confirmation accepted

- **WHEN** the utility runs on a TTY against a configuration holding a real
  credential, without `-f`, and the operator confirms
- **THEN** the credential is replaced and the run reports success

#### Scenario: Confirmation declined

- **WHEN** the utility runs on a TTY against a configuration holding a real
  credential, without `-f`, and the operator declines
- **THEN** the file is left unchanged, the run reports that the credential
  was not changed, and the exit code is non-zero

#### Scenario: Force replaces without asking

- **WHEN** the utility runs with `-f` against a configuration holding a real
  credential
- **THEN** the credential is replaced without any prompt and the run reports
  success

#### Scenario: Non-TTY stdin proceeds without asking

- **WHEN** the utility runs with stdin that is not a TTY against a
  configuration holding a real credential, without `-f`
- **THEN** no confirmation is requested and the credential is replaced
- **AND** the run still reports its outcome

### Requirement: The development placeholder is replaced without asking

When the target configuration's credential is the known development
placeholder (`dev-placeholder-not-a-real-token`), the utility SHALL replace
it without confirmation on a TTY as well: the placeholder protects nothing
and must never reach production.

#### Scenario: Placeholder replaced on a TTY

- **WHEN** the utility runs on a TTY against a configuration whose
  `server.token` holds the development placeholder, without `-f`
- **THEN** no prompt is shown and the placeholder is replaced

### Requirement: The utility reports the outcome of the operation

Every run SHALL report its outcome: success, or the reason for failure. The
exit code SHALL be 0 when the credential was saved and non-zero whenever it
was not (a refusal, a declined confirmation, or a failed write).

#### Scenario: Successful generation

- **WHEN** the utility completes and the credential is saved
- **THEN** it reports success naming the configuration file it wrote
- **AND** the exit code is 0

#### Scenario: Failed generation

- **WHEN** the utility cannot complete the operation
- **THEN** it reports the reason
- **AND** the exit code is non-zero

### Requirement: The credential value is never disclosed

The utility SHALL NOT print or log the credential value — not on stdout, not
in its reports, not in any log record. The configuration file it writes is
the only place the credential lands.

#### Scenario: Output is inspected after a successful run

- **WHEN** a successful run's stdout and stderr are searched for the
  generated credential value
- **THEN** no match is found

#### Scenario: Output is inspected after a failed run

- **WHEN** a failed run's stdout and stderr are searched for any credential
  value the run produced or read
- **THEN** no match is found