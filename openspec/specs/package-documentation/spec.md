# package-documentation Specification

## Purpose

Defines the package-documentation capability: a map that inventories where
a package's documentation lives — installed files, tree metadata, ebuild
artifacts, upstream sources, distfiles — as typed pointers with consuming-
tool hints, and a reader that serves their content in chunks with
transparent decompression and format naming.

## Requirements

### Requirement: The map inventories installed documentation from the installed database

For an installed package, the map SHALL list the package's documentation
files from its installed-database records: man pages, info files, the
package's doc directory, and other entries under `/usr/share` the records
attribute to the package. Each entry SHALL report its path, compression
(e.g. `bz2`, `gz`, or none), size, and existence status. Inventorying
SHALL use the recorded file list, not filesystem name guessing.

#### Scenario: Installed package with compressed docs

- **WHEN** the map is called for an installed package whose docs and man pages are `.bz2`-compressed
- **THEN** each file appears with its path, compression `bz2`, size, and existence status

#### Scenario: Package installs no documentation

- **WHEN** an installed package's records contain no documentation entries
- **THEN** the local-source categories are reported empty with their status, and the result is still returned

### Requirement: The map reports tree metadata and upstream pointers

The map SHALL report the package's homepage, the upstream URLs derivable
from the metadata.xml `<upstream><remote-id>` entries of known types
(github, gitlab, sourceforge), and a pointer to that file itself.
Remote-ids of unknown types SHALL be reported verbatim, not dropped. The map
SHALL NOT inline document text: long descriptions are reachable through the
metadata pointer, not embedded in the result. Maintainer e-mail addresses MAY
appear in a source entry's detail as configuration metadata.

#### Scenario: remote-id yields an upstream URL

- **WHEN** the package's metadata.xml declares a github remote-id
- **THEN** the map lists the derived github URL among its upstream sources

#### Scenario: Unknown remote-id type

- **WHEN** metadata.xml carries a remote-id type the tool does not map
- **THEN** the entry is reported verbatim with its type, not dropped

### Requirement: The map reports ebuild artifacts and live-repository hints

The map SHALL report the ebuild copy in the installed database, the
repository ebuild path, the package's `files/` directory in its repository,
and the repository ChangeLog where they exist. For a live ebuild, the map
SHALL additionally report `*_REPO_URI` values found in the ebuild text as
hints, each naming the ebuild line it came from. The map SHALL NOT source
or execute the ebuild.

#### Scenario: Live ebuild hint

- **WHEN** the map is called for a live ebuild that sets a git repository URI
- **THEN** the URI appears as an upstream hint with its source line, and the ebuild itself was only read as text

#### Scenario: Artifacts of an installed package

- **WHEN** the map is called for an installed package
- **THEN** the vdb ebuild copy path and the repository ebuild path are both listed

### Requirement: The map lists distfiles with their download status

The map SHALL list the package's SRC_URI distfile entries with their
existence status in DISTDIR, resolved through the Portage configuration.
USE-gated entries SHALL be reported as skipped with their condition text.

#### Scenario: Distfile present and missing

- **WHEN** one SRC_URI entry exists in DISTDIR and another does not
- **THEN** both appear with their respective existence statuses

### Requirement: Every map entry is a typed pointer with a consuming-tool hint

Every source entry SHALL carry its kind, its location (path or URL), and a
`read_with` hint naming the tool that consumes it: the documentation reader
for local files, the fetch tool for URLs, the extraction tool for distfiles.
Entries SHALL be ordered deterministically, and the source list SHALL
paginate with offset, limit, and total per the query conventions.

#### Scenario: Entry hints the consuming tool

- **WHEN** the map returns a man-page entry and an upstream URL entry
- **THEN** the man entry's hint names the documentation reader and the URL entry's hint names the fetch tool

#### Scenario: Large source list

- **WHEN** a package's sources exceed one page
- **THEN** the result paginates with offset, limit, and total reported

### Requirement: Tree-only packages and failures are reported honestly

The map SHALL work for packages that exist only in the tree: metadata and
distfile sources are returned, and local-source categories SHALL be
reported with a not-installed status rather than omitted. A package in no
repository SHALL be reported with `package_not_found`; an invalid atom
SHALL be reported with `invalid_atom` and a readable reason; during a
synchronization the tool SHALL refuse with `sync_in_progress`.

#### Scenario: Tree-only package

- **WHEN** the map is called for a package that is in the tree but not installed
- **THEN** upstream and distfile entries are returned and the local categories say not-installed

#### Scenario: Call during sync

- **WHEN** the map is called while a synchronization is in progress
- **THEN** the response reports `sync_in_progress`

### Requirement: The reader decompresses transparently and names the format

The documentation reader SHALL decompress gz, bz2, and xz content in
memory and report, for every successful read, the content format (man
roff, info, html, or text) and the compression that was removed. The
format SHALL be detected from content, not only from the file name. A
zstd file without the external tool installed SHALL be reported with a
dependency status naming the package to install, and no content.

#### Scenario: Compressed man page

- **WHEN** the reader is called on a `.8.bz2` man page
- **THEN** the response contains the decompressed text with format `man-roff` and compression `bz2` named

#### Scenario: zstd without the tool

- **WHEN** the reader is called on a `.zst` file and no zstd tool is installed
- **THEN** the response asks to install the missing dependency and returns no content

### Requirement: The reader converts local HTML through the shared converter chain

HTML content read by the reader SHALL be converted to text through the
same converter chain the fetch tool uses (html2text, then w3m, then lynx),
and the response SHALL name the converter used. When no converter is
installed, the reader SHALL report the missing-converter status naming the
package to install, and SHALL NOT return raw HTML.

#### Scenario: Local HTML doc

- **WHEN** the reader is called on an HTML file inside a package's doc directory
- **THEN** the response contains converted text naming the converter

#### Scenario: No converter installed

- **WHEN** the reader is called on an HTML file and no converter exists on PATH
- **THEN** the response reports the missing-converter status with the install hint and no content

### Requirement: The reader delivers text in the read tool's modes

The reader SHALL deliver content in the same modes the read tool defines — `full`, `head` (defaulting to the server-configured line count — 20 in the shipped configuration), `tail`, and `range` (1-based `start_line` plus `lines`) — with the same position fields, beyond-flags, per-line truncation, and size caps as the read tool's contract. Content that is binary after decompression SHALL be reported with a binary status; content that cannot be decoded SHALL be reported with an encoding status.

#### Scenario: Range read of a large changelog

- **WHEN** the reader is called with `mode=range`, `start_line=100`, `lines=50` on a large decompressed ChangeLog
- **THEN** the response contains exactly those lines with positions and beyond-flags

#### Scenario: Binary content after decompression

- **WHEN** a decompressed file's content is not decodable text
- **THEN** the response reports the binary status without content
### Requirement: The reader accepts any absolute path and never writes

The reader SHALL accept any absolute path — map paths are pointers, not a
whitelist — and SHALL refuse relative paths with a readable reason. Reads
SHALL remain available on protected paths, since protection covers
mutations only. The reader SHALL be read only: decompression happens in
memory and no file is created, modified, or deleted.

#### Scenario: Path outside the map

- **WHEN** the reader is called on a valid absolute path no map entry mentioned
- **THEN** the content is served like any other read

#### Scenario: Relative path

- **WHEN** the reader is called with a relative path
- **THEN** the response rejects it with a readable reason

### Requirement: The map never returns content and the tools stay read only

The map SHALL inventory sources without returning document content — every
entry carries metadata and pointers only. Both tools SHALL be read only:
no file is created, modified, or deleted, and no URL is fetched by the map.

#### Scenario: Map call performs no fetch and no write

- **WHEN** the map is called for a package with upstream sources
- **THEN** no network request is made and no file on disk changes during the call
