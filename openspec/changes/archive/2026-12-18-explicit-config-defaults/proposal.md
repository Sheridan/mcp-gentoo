# Proposal

## Why

Roughly twenty production defaults — timeouts, resource caps, the pagination page size, the news language — live as module constants scattered across `src/`, invisible to operators and unchangeable without a code edit; the same default (`HEAD_TAIL_DEFAULT_LINES = 20`) exists in three independent copies. The configuration file today follows an "optional sections, code defaults" philosophy, so two sources of truth define the served values. No release exists yet, so the config surface can be made strict and complete now, at zero migration cost.

This change introduces spec-level behavior (strict config loading, value notation, config-driven tool defaults); `skip_specs` does not apply.

## What Changes

- **BREAKING** — the configuration file becomes the single source of server settings: every section and key is required, a missing section or key fails startup with a `ConfigError` naming it, and code defaults leave the serving path. Only validation rules (types, ranges) remain in code.
- 22 new config keys (~39 total) across new and existing sections (`[query]`, `[search]`, `[timeouts]`, `[news]`, `[sessions]`, extensions of `[read_limits]` and `[protected_paths]`): pagination default, head/tail default lines, full-read/line/mountinfo/diff caps, search job caps, the descendant-report limit, the session liveness window, every cross-domain timeout, the news language. The accepted section map lives in design.md.
- Value notation: byte-count values accept plain integers (bytes) or strings with case-sensitive suffixes `k`/`M`/`G`/`T` (1024-based); time values accept plain integers (seconds) or `s`/`m`/`h`/`d`/`w`/`y` (w = 7d, y = 365d); counters stay plain integers. A wrong-family, unknown, or wrongly-cased suffix fails startup naming the key. The loader normalizes to plain integers at load time; runtime and bridges are unchanged.
- **BREAKING** — tool argument defaults that become config-driven turn sentinel-based (`limit` and `lines`: `int | None = None`, and `read_news`'s `language`: `str | None = None`, all resolved from the configuration at call time). Verified against the installed SDK: MCP 2.x `MCPServer.add_tool` derives the input schema only from the function signature and offers no explicit-schema parameter, so a configured default cannot be shown in the schema; every paginated response already echoes the effective `limit`, read responses carry the served line count, and the news response carries the language actually served.
- `HEAD_TAIL_DEFAULT_LINES` collapses from three copies (`text_modes`, `file_tools`, `session_history`) into one configuration key with one code anchor.
- Every supported key is explicit and commented in the shipped example configuration (`deployment/config.example.toml`, which the ebuild installs as the production file); `docs/deployment.md` mirrors it; a reconciliation test pins the loader's key set against the example so the two cannot drift.
- The five `MCP_GENTOO_*` environment seams are deliberately untouched: `REPOS_BASE` stays a transport bridge, `DATA_DIR` keeps its override, the PID-file and `PORTAGE_CONFIG_ROOT` seams keep their env-only code defaults. These are documented exceptions to single-source.
- No migration path is needed: no release exists; the ebuild ships the example config as `/etc/portage/mcp-gentoo.toml` and its logic is unchanged.
- A load-bearing ADR (next number, 0033) records the single-source decision and the suffix notation.

## Capabilities

### New Capabilities

- `server-configuration`: the configuration file as the single source of server settings — the strict loader (every section and key required, missing → startup refusal naming it), the unit-suffix value notation, and the documentation obligation that every supported key is explicit and commented in the shipped example.

### Modified Capabilities

- `query-conventions`: the pagination requirement's pinned "default limit 64" becomes the server-configured default (64 in the shipped configuration).
- `package-files`: the pagination restatement "(default 64)" becomes the server-configured default.
- `package-history`: the pagination restatement "`limit` defaulting to 64" becomes the server-configured default.
- `package-removal`: the pagination restatement "`limit` default 64" becomes the server-configured default.
- `filesystem-tools`: the read requirement's pinned "head and tail, default 20" becomes the server-configured default line count.
- `package-documentation`: the read-window requirement's pinned "head (default 20 lines)" becomes the server-configured default.
- `url-fetch`: the content-modes requirement's pinned "head (first N lines, default 20)" becomes the server-configured default.
- `session-history`: "A session lives a day past its last write" — the 24-hour liveness window becomes the server-configured window.
- `news`: `read_news`'s language parameter "defaulting to English" defaults to the configured language; the English fallback when a requested language file is absent is unchanged.

Timeouts need no spec deltas: the specs deliberately promise statuses, not numbers ("under a timeout", "the configured timeout") — verified by grep across `openspec/specs/`. The concrete numbers in the pagination scenarios of `package-files`, `package-history`, and `package-removal` stay as they are — they describe behavior under the shipped configuration; only the requirement restatements change, pointing at the configured default, as the archived `tune-default-page-size` change did for the 512 → 64 tuning.

## Impact

- **Config loading**: `src/mcp_gentoo/config.py` — strict loader for all sections, new sections and keys, the suffix parser, removal of serving-path `DEFAULT_*` constants; `src/mcp_gentoo/__main__.py` — extended bridges.
- **Tool modules** (~27 argument signatures across ~20 modules, plus handler resolution and bridge globals): `query_args`, `text_modes`, `fs_io`, `file_tools`, `file_search`, `path_protection`, `session_journal`, `session_history`, `news`, `portage_news`, `host_info`, `toolchains`, `profiles`, `portage_files`, `package_documentation`, `host_info_network`, `repo_vcs`, `repo_catalog`, `source_extraction`.
- **Tool contracts**: the `limit`, `lines`, and `read_news`'s `language` arguments become nullable-optional in tool schemas — a change to tool arguments, so `tests/prompts/` needs a review task; no tool is added, renamed, or removed, so the README tools section needs no regeneration.
- **Tests**: unit tests lose the "sane before bridge" code defaults and move to a fixture configuration TOML; a new reconciliation test pins loader keys ↔ example config; integration conftest keeps its env seams (untouched).
- **Docs**: `docs/deployment.md` updated; new ADR in `docs/adr/`; `deployment/config.example.toml` grows every key with a comment and a value-notation preamble.
- **Conventions touched**: deployment (config file shape and docs), logging (the bootstrap level stays a forced code exception — it runs before the file is read), packaging (the ebuild ships the enlarged example automatically; no ebuild logic change), Portage access (the `MCP_GENTOO_PORTAGE_CONFIG_ROOT` seam is untouched), secrets (untouched).
- **Environment constraints verified during exploration** (not assumed): MCP 2.x `MCPServer.add_tool` signature-only schema derivation (inspected in `.venv`); signature defaults bind at import time, so post-import rebinding cannot change schemas or defaults; the env seams are used by ~15 unit and integration test files (hence untouched); the six pinned-number requirements above were located by grep and full reads of the affected specs.