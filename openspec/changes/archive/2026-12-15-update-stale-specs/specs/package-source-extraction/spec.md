# Spec Delta

## MODIFIED Requirements

### Requirement: Extraction is confined to the scratch root and uses safe unpacking

Each archive SHALL be unpacked under the configured scratch root (default
`/tmp/mcp-gentoo/`), in a per-package directory named after the flattened
CPV (`<category>-<package>-<version>`), within a subdirectory named after the
distfile. Extraction SHALL use the stdlib safe filter for tar (`filter='data'`)
and an equivalent traversal guard for zip: members with absolute paths, parent
traversal, or links escaping the target SHALL be refused, and no file SHALL be
written outside the scratch root.

#### Scenario: Traversal attack refused

- **WHEN** an archive contains a member whose path escapes the target directory
- **THEN** the member is refused, the response reports the extraction failure with the member name, and nothing was written outside the scratch root

#### Scenario: Successful extraction path

- **WHEN** a valid archive is extracted
- **THEN** the response names the exact directory it was unpacked into, under the scratch root