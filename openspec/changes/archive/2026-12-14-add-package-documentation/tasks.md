# Tasks

## 1. Shared components extracted from earlier changes

- [x] 1.1 Extract the HTML converter chain (detection, stdin-fed subprocesses, timeout/output caps, converter naming, `missing_html_converter`) from `url_fetch.py` into a shared module used by both `fetch_url` and the new reader; verify: the `add-url-fetch` unit suite passes unchanged against the extracted module.
- [x] 1.2 Extract the line-mode slicing core (full/head/tail/range, position and beyond flags, 4096-char line truncation) from `file_tools.py` into a shared helper; verify: existing `read_file` tests pass and new unit tests cover the helper standalone.

## 2. Portage facade extensions

- [x] 2.1 Extend the metadata.xml reader beside `<use>`: remote-ids, longdescription, maintainers (stdlib ElementTree, missing file is normal); verify: unit tests over fixture XML files assert each field, including a package without metadata.xml.
- [x] 2.2 Implement source classification from vdb CONTENTS entries by path-prefix rules (`/usr/share/man/**` → man, `/usr/share/info/*.info*` → info, doc family `<pf>`/`<P>`/`<P>-*` → doc, other `/usr/share` → data); verify: unit tests over fixture CONTENTS entries cover every class and the unmatched fallback.
- [x] 2.3 Implement the live-ebuild `*_REPO_URI` text scan (vdb copy first, repository ebuild as fallback) returning the value plus its source line; verify: unit tests over fixture ebuild texts — hint found, no false positives on non-live ebuilds, never sources or executes the ebuild.
- [x] 2.4 Implement the remote-id → URL mapping (github, gitlab, sourceforge) with verbatim passthrough for unknown types and non-URL ids; verify: unit tests map the three known types and pass `cpe` through unchanged.

## 3. Map tool (`get_package_documentation`)

- [x] 3.1 Implement `handle_get_package_documentation`: atom validation (`invalid_atom`), `package_not_found`, `guard_during_sync`, installed-inventory + metadata + ebuild-artifacts + distfile categories (reusing the source-extraction DISTDIR/SRC_URI accessors), tree-only packages with honest not-installed local categories, `read_with` hints per entry, deterministic order, pagination with default limit 100; verify: unit tests with a stubbed facade cover each category, the tree-only case, and pagination totals.
- [x] 3.2 Register the tool in `server.py` `build_server()` read-only with the docstring documenting every response field; verify: `tests/unit/test_server.py` canonical-set test passes and asserts the annotation.

## 4. Reader tool (`read_package_documentation`)

- [x] 4.1 Implement `handle_read_package_documentation`: `validate_path` (absolute only), content-based format detection (man-roff, info, html, text) with extension as tie-breaker, in-memory decompression (gzip/bz2/lzma stdlib; zstd via external tool or `missing_dependency` naming `app-arch/zstd`), local HTML through the shared converter chain or `missing_html_converter`, binary and `invalid_encoding` statuses, response fields naming format and compression; verify: unit tests over fixture files for every format × compression combination, including a zst fixture with and without the tool on PATH.
- [x] 4.2 Wire the reader's delivery modes to the shared slicing helper (same flags and caps as `read_file`); verify: unit tests assert range positions, beyond-flags, and line truncation on a decompressed fixture larger than the caps.
- [x] 4.3 Register the tool read-only with the docstring documenting every response field; verify: canonical-set test passes and asserts the annotation.

## 5. Documentation and prompts

- [x] 5.1 Write `docs/package-documentation.md` (map entry schema and `read_with` hints, reader formats and decompression, CONTENTS-first trade-off, pagination default) and add it to the mkdocs nav; verify: `make doc` builds without warnings.
- [x] 5.2 Add rows for `get_package_documentation` and `read_package_documentation` to the README tool table between the marker comments; verify: rows match the registered names (`grep` + registration tests from 3.2/4.3).
- [x] 5.3 Review and update `tests/prompts/` — Covers blocks and prompt text exercising the map → read two-step flow and the cleanup-free read-only contract; verify: `tests/unit/test_prompt_coverage.py` passes.

## 6. Integration verification

- [x] 6.1 Smoke-test on the Gentoo host: map `net-ssh/openssh` (host evidence: all docs and man pages are `.bz2`), read `sshd.8.bz2` in head mode and `README.platform.bz2` in range mode, map a tree-only package; verify: formats/compressions are named in responses, bz2 content is served as text, tree-only result carries not-installed local categories.
- [x] 6.2 Run the full suite: `make check`; verify: ruff, mypy strict, and all unit tests pass with no new warnings.

## Workflow follow-up

- Archive the change after the project's review requirements are satisfied.
- Verify the archived result.