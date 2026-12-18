# url-fetch Specification

## Purpose

Defines the url-fetch capability: retrieving remote documentation over http,
https, and ftp — converting HTML to text through explicitly reported external
converters, delivering text in chunks, refusing binary content, and serving
repeat reads from a bounded in-memory cache.

## Requirements

### Requirement: Only http, https, and ftp schemes are fetched

The fetch tool SHALL fetch URLs whose scheme is `http`, `https`, or `ftp`.
Any other scheme SHALL be rejected with a classified status and a readable
reason without a connection attempt. A redirect to a disallowed scheme SHALL
be rejected the same way, never followed.

#### Scenario: Allowed scheme

- **WHEN** the tool is called with an `https://` URL
- **THEN** the fetch proceeds like any other allowed request

#### Scenario: Disallowed scheme

- **WHEN** the tool is called with a `file://` URL
- **THEN** the response reports the scheme-rejected status with a reason and returns no content

#### Scenario: Redirect to a disallowed scheme

- **WHEN** an allowed URL redirects to a `file://` URL
- **THEN** the response reports the scheme-rejected status and no content from the redirect target is returned

### Requirement: Malformed URLs are rejected

The tool SHALL validate the URL before connecting; a URL that cannot be
parsed SHALL be reported with an `invalid_url` status and a readable reason.

#### Scenario: Unparseable URL

- **WHEN** the tool is called with a string that is not a valid URL
- **THEN** the response reports `invalid_url` and no network request is made

### Requirement: Transport limits and failures are classified

The tool SHALL enforce a connect/read timeout and a maximum redirect count.
Every limit or transport failure SHALL be reported as a classified status —
`timeout`, `too_many_redirects`, or `fetch_failed` — with a reason naming the
underlying HTTP status code or error.

#### Scenario: HTTP error status

- **WHEN** the remote server responds 404
- **THEN** the response reports `fetch_failed` with a reason naming the status code

#### Scenario: Redirect cap exceeded

- **WHEN** a URL keeps redirecting beyond the configured maximum
- **THEN** the response reports `too_many_redirects`

#### Scenario: Timeout

- **WHEN** the server does not respond within the configured timeout
- **THEN** the response reports `timeout`

### Requirement: Transfers are bounded by a size cap

The tool SHALL stop transferring when the response exceeds the configured
maximum size and report a `too_large` status naming the cap. Content SHALL
not be partially served when the cap is exceeded.

#### Scenario: Response over the cap

- **WHEN** the remote content grows beyond the configured maximum size
- **THEN** the response reports `too_large` naming the cap and returns no content

### Requirement: HTML documents are converted to text before delivery

When the fetched content is HTML, the tool SHALL convert it to plain text
with an installed external converter, tried in the order html2text, w3m,
lynx. The response SHALL name the converter that produced the text. Raw HTML
SHALL not be returned as content.

#### Scenario: First converter available

- **WHEN** an HTML page is fetched and html2text is installed
- **THEN** the returned content is the converted text and names html2text as the converter

#### Scenario: Fallback chain

- **WHEN** html2text is absent and w3m is installed
- **THEN** the conversion uses w3m and names it in the response

### Requirement: Missing converters are reported as an install request

When the content is HTML and none of html2text, w3m, or lynx is installed,
the tool SHALL report a `missing_html_converter` status whose reason names
the package to install (`app-text/html2text`). It SHALL not fall back to raw
HTML.

#### Scenario: No converter installed

- **WHEN** an HTML page is fetched and no converter is found
- **THEN** the response reports `missing_html_converter` with the install hint and returns no content

### Requirement: Text documents are returned as-is with charset handling

Non-HTML text content SHALL be returned as text. The charset SHALL come from
the response metadata when present, otherwise the content SHALL be decoded
as UTF-8; content that cannot be decoded SHALL be reported with an
`invalid_encoding` status rather than silently mangled.

#### Scenario: Markdown document

- **WHEN** a URL serves `text/markdown`
- **THEN** the content is returned as text without conversion

#### Scenario: Undecodable content

- **WHEN** a text response cannot be decoded as UTF-8
- **THEN** the response reports `invalid_encoding`

### Requirement: Binary content is refused

When the fetched content is binary — by declared content type or by magic
bytes — the tool SHALL report a `binary_content` status with the content type
and size, and SHALL not return content.

#### Scenario: PDF over http

- **WHEN** a URL serves `application/pdf`
- **THEN** the response reports `binary_content` naming the content type and size

### Requirement: ftp content type is determined from the URL and magic bytes

For ftp URLs, which carry no content type, the tool SHALL decide text versus
binary from the URL's file extension and, when that is inconclusive, from
magic bytes at the start of the data.

#### Scenario: ftp text by extension

- **WHEN** an ftp URL ends in `.txt`
- **THEN** the content is treated as text and delivered

#### Scenario: ftp binary by magic bytes

- **WHEN** an ftp URL has an unknown extension but its bytes begin with a known binary signature
- **THEN** the response reports `binary_content`

### Requirement: Text is delivered in full, head, tail, and range modes

The tool SHALL deliver text in the same modes the read tool defines — `full`, `head` (first N lines, defaulting to the server-configured count — 20 in the shipped configuration), `tail` (last N lines), and `range` (1-based `start_line` plus `lines`) — reporting the lines returned, their positions, whether more content exists beyond them, and per-line truncation, with the same caps and flags as the read tool's contract.

#### Scenario: Head mode

- **WHEN** the tool is called with `mode=head` and `lines=5` on a page of 100 lines
- **THEN** the response contains the first 5 lines with `lines_returned=5` and `more_exists=true`

#### Scenario: Range mode

- **WHEN** the tool is called with `mode=range`, `start_line=10`, and `lines=10`
- **THEN** the response contains lines 10–19 with their positions and beyond-flags
### Requirement: Responses state whether content was cached

Every successful text response SHALL report whether the content was served
from cache or freshly fetched, together with the fetch timestamp as an
ISO-8601 value in the host's local time zone, rendered with its UTC offset.

#### Scenario: Cache hit

- **WHEN** the same URL is fetched twice within the cache TTL
- **THEN** the second response reports cached content and the server makes no second network request

### Requirement: Converted text is cached in memory under bounds

The tool SHALL keep recently fetched converted text in process memory keyed
by URL, bounded by a time-to-live and a total byte cap with deterministic
eviction. The cache SHALL not be written to disk and SHALL not survive a
server restart; a cold cache is a normal state, not an error.

#### Scenario: TTL expiry

- **WHEN** a cached URL is fetched again after the TTL has passed
- **THEN** the tool fetches it from the network again

#### Scenario: Cap eviction

- **WHEN** cached content would exceed the byte cap
- **THEN** the least recently used entries are evicted until the cache fits

### Requirement: The tool never writes to disk

The fetch tool SHALL be read only: it SHALL not create, modify, or delete
files, and its cache SHALL live in process memory only.

#### Scenario: Fetch cycle leaves no files

- **WHEN** several fetches and cache hits complete
- **THEN** no file on disk has been created or modified by the tool

### Requirement: Pages that appear to require JavaScript are flagged

When the converted text of an HTML page is disproportionately small relative
to the fetched HTML, the response SHALL carry a flag suggesting the page may
require JavaScript, phrased as a hint rather than a certainty. The tool SHALL
not execute JavaScript and SHALL not run a browser.

#### Scenario: Script-heavy shell page

- **WHEN** a page's HTML is dominated by script content while its converted text is near-empty
- **THEN** the response carries the JavaScript-hint flag alongside the (empty) text
