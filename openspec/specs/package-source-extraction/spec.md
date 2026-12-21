# package-source-extraction Specification

## Purpose

Defines the package-source-extraction capability: resolving a package's
distfiles from SRC_URI, fetching missing ones through Portage, and unpacking
them safely under a scratch root outside protected paths — bounded by
configured limits, idempotent per target, and reporting the caller's cleanup
obligation.

## Requirements

### Requirement: Distfiles are resolved from the package tree

For a named package, the tool SHALL list the distfiles recorded in the
package's SRC_URI for each matched version, resolved through the Portage
configuration. It SHALL work for packages that exist only in the tree — the
installed database is not required. A package that does not exist SHALL be
reported with the `package_not_found` status, and an atom the Portage atom
parser rejects SHALL be reported with `invalid_atom` and a readable reason,
per the query conventions.

#### Scenario: Tree-only package

- **WHEN** the tool is called for a package that exists in the tree but is not installed
- **THEN** the distfile list is returned without a not-installed refusal

#### Scenario: Unknown package

- **WHEN** the tool is called for a package that exists in no configured repository
- **THEN** the response reports `package_not_found`

### Requirement: Without a version, every matched version is processed

When the call names no version, the tool SHALL process every version of the
package, in a deterministic order, each extracted under its own directory.
No version SHALL be silently preferred or skipped.

#### Scenario: Multiple versions

- **WHEN** the tool is called for a package with several versions and no version named
- **THEN** the result reports one entry per version, ordered deterministically, each with its own extraction state

### Requirement: Missing distfiles are fetched through Portage

When a distfile is absent from DISTDIR, the tool SHALL ask Portage to
download it; it SHALL NOT implement its own downloading. Download failures
SHALL be reported with a classified status and a reason carrying the tail of
Portage's output. When another Portage operation holds the lock, the
failure SHALL be reported with that reason, never retried automatically.

#### Scenario: Distfile downloaded on demand

- **WHEN** a distfile is missing from DISTDIR and the download succeeds
- **THEN** the tool proceeds to extract it and the result names the distfile as downloaded

#### Scenario: Download fails

- **WHEN** Portage cannot download a distfile
- **THEN** the response reports a download-failed status for that distfile with Portage's error tail in the reason, and other distfiles are still processed

#### Scenario: Lock contention

- **WHEN** another emerge process holds the Portage lock
- **THEN** the response reports the failure with a reason saying the lock is held, and no automatic retry is made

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

### Requirement: Formats are detected by content and dependencies are requested explicitly

The archive format SHALL be detected from the file's magic bytes, not its
name. tar.gz, tar.bz2, tar.xz, and zip SHALL be supported through the
stdlib. A format requiring an external tool that is not installed (for
example zstd without it) SHALL be reported with a dependency status naming
the tool or package to install; raw data SHALL not be partially extracted.
An unrecognized format SHALL be reported with an unsupported-format status
and a reason.

#### Scenario: zstd archive without the tool

- **WHEN** a zstd-compressed tarball is requested and the external tool is missing
- **THEN** the response asks to install the missing dependency and extracts nothing

#### Scenario: Unknown format

- **WHEN** the distfile's bytes match no known format
- **THEN** the response reports an unsupported format with a reason naming what was detected

### Requirement: Limits bound extraction

The tool SHALL enforce configured caps on total extracted bytes and on the
number of files per call. When a cap is reached, extraction SHALL stop and
the response SHALL report the cap status with the size and file count
reached and what was extracted up to that point; partial extractions SHALL
be flagged as such, never presented as complete.

#### Scenario: Byte cap exceeded

- **WHEN** extraction reaches the configured total-byte cap
- **THEN** the response reports the cap status with the count reached and flags the extraction as partial

### Requirement: Re-extraction is idempotent

When the target directory for a distfile already exists and is non-empty,
the tool SHALL report an already-extracted status with the existing path.
It SHALL NOT silently refresh, overwrite, or delete the existing content.

#### Scenario: Second call for the same distfile

- **WHEN** the tool is called twice for the same package and version
- **THEN** the second call reports the existing extraction path and changes nothing on disk

### Requirement: Every successful extraction reports the cleanup obligation

Every response for a successfully extracted distfile SHALL carry a cleanup
hint: the absolute path, its size, its file count, and the instruction that
when the caller reports the extraction results it should ask the user for
permission and remove the directory with the delete tool (recursively). The
hint SHALL state that the scratch root is under `/tmp`, is also cleared on
reboot, and that leaving the directories in place is harmless.

#### Scenario: Cleanup hint present

- **WHEN** an extraction succeeds
- **THEN** the response contains the path, size, file count, and the
  deletion instruction naming the delete tool, anchored to reporting the
  results and stating that leaving the directories is harmless

### Requirement: The tool refuses during synchronization

Reading the tree while a sync runs yields inconsistent results; the tool
SHALL refuse with the `sync_in_progress` status and an actionable reason,
per the query conventions, before downloading or extracting anything.

#### Scenario: Call during sync

- **WHEN** the tool is called while a synchronization is in progress
- **THEN** the response reports `sync_in_progress` and no download or extraction happens

### Requirement: Extraction requires an active session and journals its result

`extract_package_source` writes to the host — under the scratch root and, through the Portage fetch, to DISTDIR. It SHALL follow the query-conventions session-gate convention: refusing with `no_active_session` when no session is active, and recording each successful extraction in the session journal. The record carries the returned accounting — paths, sizes, and file counts — keeping scratch writes discoverable for cleanup.

#### Scenario: Extraction without a session is refused

- **WHEN** a client calls `extract_package_source` while no session is active
- **THEN** the result reports `no_active_session` and nothing is downloaded or extracted

#### Scenario: An extraction is journaled

- **GIVEN** an active session
- **WHEN** an extraction succeeds
- **THEN** the session journal carries the call record with the per-distfile accounting the response returned

### Requirement: The result accounts for every distfile

The response SHALL list every distfile of every processed version with its
own status — extracted, already extracted, download failed, extraction
failed, unsupported, missing dependency, skipped-with-reason — in a
deterministic order. No distfile SHALL be silently dropped, and the overall
status SHALL reflect partial success when some entries failed.

#### Scenario: Mixed outcomes

- **WHEN** one distfile extracts and another fails its download
- **THEN** the response lists both with their individual statuses and the overall result is flagged partial

### Requirement: The tool never changes the package system

The tool SHALL NOT modify the package tree, the installed database, or any
system configuration. Its writes SHALL be confined to the scratch root and,
when Portage downloads a missing distfile, to DISTDIR — as Portage's own
behavior, not as a separate write of this tool.

#### Scenario: System state unchanged

- **WHEN** an extraction completes
- **THEN** the tree, the installed database, and system configuration are unchanged, and new files exist only under the scratch root and DISTDIR
