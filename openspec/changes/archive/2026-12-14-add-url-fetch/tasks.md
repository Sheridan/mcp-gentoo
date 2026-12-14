# Tasks

## 1. Configuration

- [x] 1.1 Add the `[fetch]` config section (defaults: `max_bytes=4194304`, `timeout_seconds=15`, `max_redirects=10`, `cache_ttl_seconds=300`, `cache_max_bytes=33554432`) to `src/mcp_gentoo/config.py`; verify: unit test asserts every default applies when the section is absent and overrides parse when present.
- [x] 1.2 Document the new section in `deployment/config.example.toml`; verify: the example file still parses with the config loader in a unit test.

## 2. Fetch client core (`src/mcp_gentoo/url_fetch.py`)

- [x] 2.1 Implement URL validation and the http/https/ftp scheme allowlist, including a custom redirect handler that re-checks the scheme on every hop; verify: unit tests — `file://` input reports the scheme-rejected status, an http→file redirect is rejected and not followed, an unparseable URL reports `invalid_url` with no request made (local HTTP fixture).
- [x] 2.2 Implement transport with timeout, redirect cap, and a wire-level size cap counted on decoded bytes; verify: unit tests against the local HTTP fixture — 404 reports `fetch_failed` naming the code, a redirect loop reports `too_many_redirects`, a stalled response reports `timeout`, an oversized body reports `too_large` naming the cap with no content.
- [x] 2.3 Implement the content-type decision matrix: HTTP `Content-Type` (with charset), ftp extension map, magic-byte sniffing, and HTML sniffing for `text/*`; verify: unit tests cover http text/html, ftp `.txt` treated as text, ftp unknown extension with `%PDF` magic reported as binary.

## 3. HTML conversion chain

- [x] 3.1 Implement the converter chain (html2text → w3m → lynx) as stdin-fed subprocesses with per-converter timeout and output cap; the response names the converter used; verify: unit tests with fake converter executables on a controlled `PATH` — chain order is respected (first installed wins) and the `converter` field matches.
- [x] 3.2 Implement the `missing_html_converter` refusal when no converter is installed; verify: unit test with an empty converter `PATH` — status reported, reason names `app-text/html2text`, no raw HTML in the response.

## 4. In-memory cache

- [x] 4.1 Implement the converted-text cache keyed by exact URL with TTL, total byte cap, and LRU eviction; memory-only, cold cache is normal; verify: unit tests — a second fetch within TTL serves from cache with no second request counted by the fixture server, an expired TTL refetches, exceeding the byte cap evicts least-recently-used entries.

## 5. Tool handler and delivery modes

- [x] 5.1 Implement `handle_fetch_url` mirroring the `read_file` mode contract (`full`/`head`/`tail`/`range`, `lines` default 20, 1-based `start_line`, position fields, 4096-char line truncation) plus `binary_content`, `invalid_encoding`, `cached` freshness, `fetched_at` ISO-8601 UTC, and the `may_require_js` hint (4 KiB HTML floor, 2% ratio); verify: unit tests cover head/range positions and beyond-flags, binary refusal with content type and size, undecodable content reports `invalid_encoding`, and a script-heavy fixture carries the JS hint.
- [x] 5.2 Register the tool in `server.py` `build_server()` with `ToolAnnotations(read_only_hint=True)` and the docstring as client-facing description documenting every response field; verify: `tests/unit/test_server.py` canonical-set registration test passes and asserts the read-only annotation.

## 6. Documentation and prompts

- [x] 6.1 Write `docs/url-fetch.md` (capability overview, response fields, statuses, `[fetch]` config) and add it to the mkdocs nav; verify: `make doc` builds without warnings.
- [x] 6.2 Add the `fetch_url` row to the README tool table between the marker comments; verify: the row exists and matches the registered tool name (`grep` + registration test from 5.2).
- [x] 6.3 Add an egress note to `docs/deployment.md`: the daemon fetches arbitrary http/https/ftp URLs; target-host policy is an administration concern; verify: the note is present and `make doc` builds.
- [x] 6.4 Review and update `tests/prompts/` — add the Covers block entry and prompt text exercising `fetch_url`; verify: `tests/unit/test_prompt_coverage.py` passes.

## 7. Integration verification

- [x] 7.1 Run the full suite: `make check`; verify: ruff, mypy strict, and all unit tests pass with no new warnings.
- [x] 7.2 Smoke-test against a real host: call `fetch_url` on a live documentation URL and on an ftp URL if reachable; verify: converted text is returned with `cached=false`, and an immediate second call returns `cached=true`.

## Workflow follow-up

- Archive the change after the project's review requirements are satisfied.
- Verify the archived result.