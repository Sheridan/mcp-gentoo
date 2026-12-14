# Spec Delta

## ADDED Requirements

### Requirement: The data directory is protected from file-tool mutations

The configured data directory — `[paths] data`, default `/var/lib/mcp-gentoo`
— SHALL join the effective protected set for every file mutation tool:
mutations targeting it or anything beneath SHALL refuse with `protected_path`;
reads, listing, stat, and search remain open. The protection is automatic,
cannot be removed through configuration, and follows the configured directory.

#### Scenario: A journal record is edited through a file tool

- **WHEN** an edit tool targets a file under the journal root
- **THEN** the tool reports `protected_path` and writes nothing

#### Scenario: A session directory is deleted through a file tool

- **WHEN** a recursive delete tool targets a session directory under the data
  directory
- **THEN** the tool reports `protected_path` and removes nothing

#### Scenario: A journal record is read

- **WHEN** a read tool targets a file under the journal root
- **THEN** the content is returned in full

#### Scenario: A comment is added through a session tool

- **WHEN** `add_session_comment` writes a comment under the journal root
- **THEN** the comment is stored — the dedicated tool is not subject to the
  file-tool protection