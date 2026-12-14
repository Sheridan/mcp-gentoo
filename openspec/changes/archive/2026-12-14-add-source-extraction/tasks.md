# Tasks

## 1. Portage facade: DISTDIR and distfile listing

- [x] 1.1 Add a DISTDIR accessor to the sanctioned Portage adapters (`portage_make_conf.py` / `portage_read.py`), resolved from the Portage configuration — never hardcoded; verify: integration test on a Gentoo host returns the make.conf DISTDIR (host evidence: non-default `/storage/ceph/gentoo/distfiles`), and unit tests stay free of Portage imports.
- [x] 1.2 Investigate whether the installed Portage exposes already-computed distfiles (a `distfiles` aux key or repository helper) and record the finding at the top of design decision 2; verify: decision 2 names the chosen path with evidence from the installed Portage.
- [x] 1.3 Implement SRC_URI entry parsing: bare entries, `mirror://` resolution through configured repositories, USE-gated entries marked skipped with their condition text; verify: unit tests over fixture SRC_URI strings cover each entry class and the skipped marker.

## 2. Download step

- [x] 2.1 Implement the `emerge --fetchonly` invocation with an exact `=cat/pkg-ver` atom, configurable timeout, and stderr-tail capture into the failure reason; verify: unit tests with a fake `emerge` script on PATH — success, non-zero exit (reason carries the tail, including the lock-contention message), and timeout each produce the specified statuses.

## 3. Extraction engine (`src/mcp_gentoo/package_source_extraction.py`)

- [x] 3.1 Implement magic-byte format sniffing (tar.gz, tar.bz2, tar.xz, zip, zstd-tar, unknown); verify: unit tests over fabricated archives and random bytes classify each correctly.
- [x] 3.2 Implement tar extraction with `filter='data'`; a refused member produces `extract_failed` naming the member, written content stays on disk flagged partial; verify: unit test with a crafted tar containing a `../` member — nothing written outside the scratch root, failure reported by member name.
- [x] 3.3 Implement zip extraction with hand-rolled member-path validation (no absolute paths, no `..`, no symlink escape); verify: unit tests with a crafted zip carrying an absolute-path member and a `..` member — both refused, nothing outside the scratch root.
- [x] 3.4 Implement the zstd path: external-tool detection via the daemon PATH; missing tool reports `missing_dependency` naming the package to install and extracts nothing; verify: unit tests with and without a fake `zstd`/`tar --zstd` on PATH.
- [x] 3.5 Implement limits: distfile size checked before unpacking, total extracted bytes and file count capped per call, `limits_exceeded` reporting the counts reached and flagging partial state; verify: unit tests with lowered caps — extraction stops at the cap, response numbers match what is on disk.
- [x] 3.6 Implement idempotency: non-empty target directory short-circuits to `already_extracted` with the existing path, no writes; verify: unit test — two calls for the same distfile, second changes nothing (directory mtime/contents asserted).

## 4. Tool handler and registration

- [x] 4.1 Implement `handle_extract_package_source`: atom validation (`invalid_atom`), `package_not_found`, all-matched-versions processing in deterministic order when no version is named, `guard_during_sync`, per-distfile statuses, overall `partial` flag, and the `cleanup_hint` (path, size, file count, delete-tool instruction, reboot note) on every success; verify: unit tests with a stubbed facade and fabricated DISTDIR cover each status and the cleanup-hint fields.
- [x] 4.2 Register the tool in `server.py` `build_server()` with the mutating-tool annotations from design decision 7 and the docstring as client-facing description documenting every response field; verify: `tests/unit/test_server.py` canonical-set test passes and asserts the chosen annotations.

## 5. Configuration

- [x] 5.1 Add the `[extraction]` config section (`root` default `/tmp/mcp-gentoo`, `max_total_bytes` default 536870912, `max_files` default 20000, `download_timeout_seconds` default 300) to `src/mcp_gentoo/config.py`; verify: unit test asserts defaults apply when absent and overrides parse.
- [x] 5.2 Document the section in `deployment/config.example.toml`; verify: the example still parses with the config loader in a unit test.

## 6. Documentation and prompts

- [x] 6.1 Write `docs/package-source-extraction.md` (capability overview, scratch-root layout, statuses, limits, cleanup contract, `[extraction]` config, tmpfs/RAM trade-off) and add it to the mkdocs nav; verify: `make doc` builds without warnings.
- [x] 6.2 Add the `extract_package_source` row to the README tool table between the marker comments; verify: the row matches the registered tool name (`grep` + registration test from 4.2).
- [x] 6.3 Review and update `tests/prompts/` — add the Covers block entry and prompt text exercising `extract_package_source` including the cleanup ask; verify: `tests/unit/test_prompt_coverage.py` passes.

## 7. Integration verification

- [x] 7.1 Smoke-test on the Gentoo host: extract a small real package end to end — confirm the tree under `/tmp/mcp-gentoo/<pf>/`, browse it through `list_directory`/`read_file`, then remove it via `delete_path` after the simulated user permission; verify: the `cleanup_hint` named the exact path and the directory is gone afterwards.
- [x] 7.2 Run the full suite: `make check`; verify: ruff, mypy strict, and all unit tests pass with no new warnings.

## Workflow follow-up

- Archive the change after the project's review requirements are satisfied.
- Verify the archived result.