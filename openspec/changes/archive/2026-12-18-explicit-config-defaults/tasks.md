# Tasks

## 1. ADR

- [x] 1.1 Write ADR 0033 in `docs/adr/` recording the two load-bearing decisions: the configuration file as the single source of served values (strict loader, missing key = startup refusal, the documented code exceptions) and the unit-suffix value notation (case-sensitive `k/M/G/T` 1024-based for bytes, `s/m/h/d/w/y` for time, plain integer = the key's canonical unit). Verification: `docs/adr/0033-*.md` exists, is numbered after 0032, is short and English like its neighbours, and `make doc` builds with it in the tree.

## 2. Suffix parser

- [x] 2.1 Add the table-driven suffix parser to `src/mcp_gentoo/config.py`: byte strings `k`/`M`/`G`/`T` (1024-based, case-sensitive), time strings `s`/`m`/`h`/`d`/`w`/`y` (w = 7 days, y = 365 days), plain integers pass through as the canonical unit (bytes / seconds); a wrong-family suffix, an unknown suffix, a wrong case, or a non-integer body raises `ConfigError` naming the key; everything normalizes to a plain `int` at load time. Verification: unit tests cover both families' happy paths, plain integers, and each error class (wrong case, unknown suffix, wrong family, fractional body); `uv run pytest tests/unit` is green (additive task).

## 3. Config schema rebuild

- [x] 3.1 Rework `src/mcp_gentoo/config.py`: add `[query]` (`default_limit`), `[search]` (`max_stored_matches`, `max_stored_errors`, `max_match_lines_per_file`, `max_tracked_jobs`), `[timeouts]` (`host_info_command`, `toolchain_activation`, `profile_switch`, `systemctl`, `doc_convert`, `netlink`, `vcs_probe`, `catalog` — seconds, section-level unit), `[news]` (`language`), `[sessions]` (`liveness_window_seconds`); extend `[read_limits]` (`full_read_max_bytes`, `line_max_bytes`, `mountinfo_max_bytes`, `diff_max_lines`, `head_tail_lines`, `read_timeout_seconds`) and `[protected_paths]` (`descendant_report_limit`). Every section and key of every supported section is required — a missing or unsupported one fails startup naming it — and the loader enforces the same domains call-time enforcement uses (`default_limit` ≥ 1, counts ≥ 1, times positive, byte values through the suffix parser). `ServerConfig` carries every value. Verification: `uv run pytest tests/unit` green — loader tests cover each new section, missing-section and missing-key refusals naming the key, domain refusals, and suffix refusals; `uv run mypy` is strict-green.
- [x] 3.2 Update `deployment/config.example.toml`: every supported section and key appears uncommented with its value, every key carries a comment stating what it controls, its unit, and its accepted range, and the file gains a value-notation preamble explaining the suffix grammar (letters, case sensitivity, 1024-based bytes, w = 7d, y = 365d, plain integer = canonical unit). The `[server]` credential stays the dev placeholder. Verification: `uv run python -c "from pathlib import Path; from mcp_gentoo.config import load_config; load_config(Path('deployment/config.example.toml'))"` succeeds, and a manual review confirms every key is uncommented, valued, and commented.
- [x] 3.3 Add the reconciliation test: the example configuration passes the strict loader, and the loader's supported section/key set equals the example's in both directions (a supported key missing from the example fails; an example key the loader does not support fails). Verification: the new test passes; `uv run pytest tests/unit` is green.

## 4. Test fixture and the pagination default (`[query]`)

- [x] 4.1 Add the session-scoped autouse fixture to `tests/unit/conftest.py`: write a complete fixture TOML mirroring the example's values, load it through `load_config`, and run every existing `configure_*` bridge (read limits, fetch, extraction, protection, journal). Expand `tests/integration/conftest.py`: the `start_server` factory's default generated body is `[server]`-only and would fail the strict loader — make the default body a complete valid configuration with test-sane values, and inventory every `config_text=` usage across `tests/integration/` so failure-mode tests still fail for their intended reason (a body that is a complete configuration minus the defective key, not a partial configuration). Verification: `uv run pytest tests/unit` is green with the fixture active; a grep of `tests/integration/` for generated or verbatim config bodies shows each one is complete or intentionally defective on the key it tests.
- [x] 4.2 Switch the pagination default: replace `query_args.DEFAULT_LIMIT` with a bridge global plus a resolving function that fails loudly when unconfigured; change every paginating signature (~18 modules) from `limit: int = DEFAULT_LIMIT` to `limit: int | None = None`; handlers resolve an omitted `limit` from the configured default before `require_page` runs, unchanged; `__main__.py` bridges `[query].default_limit`; handler docstrings say the default is server-configured (64 in the shipped configuration). Verification: `uv run pytest tests/unit` is green; `grep -rn "DEFAULT_LIMIT" src/mcp_gentoo` is empty — the constant and every signature default are gone; a spot check of `build_server(...).list_tools()` shows `limit` as nullable-optional with no numeric default; schema-default assertions and test imports of the constant are updated.

## 5. The read-window default (`head_tail_lines`)

- [x] 5.1 Collapse the three `HEAD_TAIL_DEFAULT_LINES = 20` copies (`text_modes`, `file_tools`, `session_history`) into one configured value: a single resolving function in `text_modes` backed by a bridge global from `[read_limits].head_tail_lines`; switch the `lines` argument of the read-window handlers in `file_tools`, `package_documentation`, `url_fetch`, and `session_history` to `lines: int | None = None` resolved before `require_read_window` runs; `__main__.py` bridges the key; docstrings updated. Verification: `uv run pytest tests/unit` is green; `grep -rn "HEAD_TAIL_DEFAULT_LINES" src/mcp_gentoo` is empty; a bridge test proves a non-default configured line count is served when `lines` is omitted.

## 6. The read-limits family

- [x] 6.1 Bridge `[read_limits]`'s remaining keys into their modules: `full_read_max_bytes`, `line_max_bytes`, and `read_timeout_seconds` into `fs_io` as bridge globals (the existing importers — `file_tools`, `file_search`, `package_documentation`, `config_updates` — read the globals and switch over untouched); `mountinfo_max_bytes` and `diff_max_lines` into `file_tools`; remove the pre-bridge anchor literals of those three `fs_io` constants and the `file_tools.RANGE_SCAN_MAX_BYTES` anchor initialization — `BINARY_PROBE_BYTES` and `_READ_CHUNK` stay mechanics constants; make `fs_io.read_bounded`'s `max_bytes`/`timeout` parameters required (its import-time parameter defaults face the same binding problem as tool signatures) and update the one caller relying on them (`config_updates.py`, which calls `read_bounded(path)` bare) to pass the bridged globals explicitly; extend the unit fixture and `__main__.py` accordingly. Verification: `uv run pytest tests/unit` is green; a bridge test proves configured bounds are honored (e.g. a small `full_read_max_bytes` makes `file_too_large` fire early, a small `read_timeout_seconds` surfaces `read_timeout`).

## 7. The search caps family

- [x] 7.1 Bridge `[search]`'s four caps into `file_search` module globals, removing the anchor literals; extend the unit fixture and `__main__.py`. Verification: `uv run pytest tests/unit` is green; a bridge test proves a configured `max_stored_matches` (or `max_match_lines_per_file`) bounds the served result where the anchor previously did.

## 8. The timeouts family

- [x] 8.1 Bridge the eight `[timeouts]` keys into their module globals: `host_info_command` → `host_info`, `toolchain_activation` → `toolchains`, `profile_switch` → `profiles`, `systemctl` → `portage_files`, `doc_convert` → `package_documentation` (the private `_ZSTD_TIMEOUT_SECONDS` stays a mechanics constant), `netlink` → `host_info_network`, `vcs_probe` → `repo_vcs`, `catalog` → `repo_catalog`; remove the anchor literals; extend the unit fixture and `__main__.py`. Verification: `uv run pytest tests/unit` is green; a parametrized bridge test proves each module reads its configured value.

## 9. The scalar family

- [x] 9.1 Bridge the three scalars: `descendant_report_limit` → `path_protection`; `liveness_window_seconds` → `session_journal` (the spec scenario "modified 25 hours ago" stays true under the shipped one-day window); `[news].language` → news reading: switch the `read_news` language argument to a sentinel resolved from the configured value at both layers — `news.handle_read_news` and `portage_news.read_news` — and update their docstrings (the 「default ``en``」 wording becomes the server-configured default); `DEFAULT_LANGUAGE = "en"` stays in code as the canonical English fallback the news spec pins — the `_english_text` path and the fallback reporting are unchanged; extend the unit fixture and `__main__.py`. Verification: `uv run pytest tests/unit` is green; bridge tests prove each value is served from the configuration; the news tests cover a non-English configured default.

## 10. Anchor cleanup

- [x] 10.1 Remove the remaining serving-path defaults and pre-bridge anchor initializations: the `DEFAULT_*` constants in `config.py` that the loader no longer uses (`DEFAULT_FETCH_*`, `DEFAULT_EXTRACTION_*`, `DEFAULT_RANGE_SCAN_MAX_BYTES`, `DEFAULT_REPOS_BASE`-as-loader-default, `DEFAULT_DATA_DIR`-as-loader-default, `DEFAULT_LOG_LEVEL`-as-loader-default), the anchor initializations of `url_fetch.FETCH_LIMITS` and `package_source_extraction.EXTRACTION`, and every resolver's unconfigured path raising a loud fault (a server fault, never a caller refusal). The documented exceptions stay: the bootstrap log level, `PRODUCTION_CONFIG_PATH`/`DEVELOPMENT_CONFIG_PATH`, `DEV_PLACEHOLDER_TOKEN`, the security skeleton (built-in protection minimum, `PATTERN_MAX_LENGTH`, draft/journal modes), and the env-seam fallbacks (`DEFAULT_REPOS_BASE` and `DEFAULT_CONFIG_ROOT` as env fallbacks, the PID-file defaults, the `MCP_GENTOO_DATA_DIR` override). Verification: a grep audit of `DEFAULT_` in `src/mcp_gentoo` matches only the exception list; `uv run pytest tests/unit` is green; a unit test proves an unconfigured resolver surfaces a server fault, not an `invalid_page`-style refusal.

## 11. Docs

- [x] 11.1 Mirror the full configuration surface in `docs/deployment.md`: every section and key with its unit, accepted range, and the value-notation preamble. Verification: `make doc` builds and the rendered page lists every key of the example configuration.
- [x] 11.2 Update the pagination table in `docs/query-conventions.md`: the default limit becomes the server-configured default (64 in the shipped configuration). Verification: `make doc` builds and the table reads the configured default.

## 12. Contract text and prompts

- [x] 12.1 Review `tests/prompts/` for stale default text: grep the prompt groups for page-size, line-count, and news-language mentions ("default limit", "64", "default 20", "default en") and update the text that exercises the changed arguments (`limit`, `lines`, `language`). Verification: `tests/unit/test_prompt_coverage.py` passes and the grep carries no stale default mention.
- [x] 12.2 Review the README tools section between the `tools:start`/`tools:end` markers: tool descriptions changed (the `limit`/`lines` argument docs), so confirm the section still equals `build_server(...).list_tools()` summaries and every module links to its docs page; regenerate any drift. Verification: manual review of the section against `list_tools()` output.

## 13. Final gate

- [x] 13.1 Run the full gate. Verification: `make check` (ruff, mypy strict, unit tests) passes and `make doc` builds cleanly.

## Workflow follow-up

- After implementation, review the delta specs against the built behavior and archive the change; the `commit-and-push` lifecycle action runs automatically on archive (openspec/config.yaml).