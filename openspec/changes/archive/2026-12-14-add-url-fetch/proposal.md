# Proposal

## Why

The server can tell an LLM client about a package's homepage and upstream
remote-ids, but it cannot read anything from the network — those URLs are
dead ends for clients that ship no web tools of their own. A `fetch_url`
tool gives the LLM first-hand access to upstream documentation, using the
project's response conventions (classified statuses, structured output) and
the same chunked reading model as `read_file`.

This is the first of three planned changes for package documentation
discovery: `fetch_url` (this change), then `extract_package_source`
(source-extraction), then `get_package_documentation` /
`read_package_documentation` (package-documentation), which will hand URLs
and paths to the tools built here.

## What Changes

- New read-only MCP tool `fetch_url`:
  - Fetches `http://`, `https://`, and `ftp://` URLs. Any other scheme is
    rejected with a classified status.
  - HTML content is converted to plain text through an external converter
    chain (`app-text/html2text` → `www-client/w3m` → `net-misc/lynx`).
    When no converter is installed, the tool reports `missing_html_converter`
    with an install hint — it never silently returns raw HTML.
  - Non-HTML text (plain, markdown, rst, …) is returned as-is after
    charset handling; binary content (PDF, images, archives) is reported
    as `binary_content` with content type and size, never as content.
  - Text is delivered in the modes `read_file` already defines — `full`,
    `head`, `tail`, and `range` (1-based `start_line` + `lines`) — with
    line-position info and explicit truncation flags.
  - Recently fetched converted text is kept in a bounded in-memory cache
    (TTL + byte cap) so range reads of the same URL do not refetch. The
    cache lives in process memory only; nothing is written to disk.
  - Size caps, timeouts, and a redirect cap are configurable through a new
    `[fetch]` configuration section.
  - A page whose converted text is suspiciously small relative to its HTML
    is reported with a flag suggesting the page requires JavaScript; the
    server never runs a browser.
- README tool table entry, `tests/prompts/` coverage, and a docs page.

## Capabilities

### New Capabilities

- `url-fetch`: retrieving remote documentation over http/https/ftp —
  scheme allowlist, HTML-to-text conversion with explicit missing-dependency
  status, chunked text delivery (full/head/tail/range), binary refusal,
  bounded in-memory cache, and classified failure statuses.

### Modified Capabilities

- None. `query-conventions` is followed (status vocabulary, reasons,
  structured responses), not changed; `fetch_url` mirrors the existing
  `read_file` mode contract without altering it.

## Impact

- New module `src/mcp_gentoo/url_fetch.py` (client, converter chain, cache),
  registered in `server.py`'s `build_server()`; handler docstring is the
  client-facing tool description (existing rule).
- Configuration: new `[fetch]` section — `deployment/config.example.toml`
  and the config loader in `src/mcp_gentoo/config.py`.
- Docs: new capability page under `docs/` (mkdocs nav), README tool table
  (enforced by the planned `test_readme_tools.py` gate).
- Tests: unit tests run without Gentoo or Portage — a local HTTP server
  fixture plus fake converter executables on a controlled `PATH`; real
  network behavior is not exercised in unit tests.
- Conventions touched:
  - Logging: the module logs through the existing logger only; the
    stderr-only rule (ADR 0002) is unchanged.
  - Deployment: the daemon now makes outbound HTTP(S)/FTP requests. Which
    hosts are reachable is an administration concern — the project enforces
    no target policy beyond the scheme allowlist; this is stated explicitly
    in `docs/deployment.md`.
  - Portage access, secrets, packaging: untouched.
- Environment constraints (verified on the development host, 2026-12-14,
  not assumed): `w3m` is installed; `html2text`, `lynx`, and `pandoc` are
  not. The converter chain must treat "no `html2text`" as a normal state
  and degrade to `w3m` or report `missing_html_converter`. Python is 3.14;
  the stdlib HTTP client is sufficient — no new runtime dependencies.