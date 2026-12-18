# Design

## Context

See proposal.md — Why. The state this design operates on:

- `src/mcp_gentoo/config.py` loads one TOML with eight sections, all optional except `[server]`; defaults are `DEFAULT_*` constants in the module. `__main__.py` bridges values into tool modules through `configure_*` functions at startup, and tool modules serve code defaults until bridged.
- Roughly twenty further defaults are bare module constants: `query_args.DEFAULT_LIMIT = 64` (a deliberate measured value — the archived `tune-default-page-size` change lowered it from 512 on LLM-context measurements), `HEAD_TAIL_DEFAULT_LINES = 20` in three independent copies (`text_modes`, `file_tools`, `session_history`), nine timeouts, the file-search caps, the session liveness window, the news language.
- Tool signatures bind defaults at import time (`limit: int = DEFAULT_LIMIT`). Verified against the installed SDK: MCP 2.x `MCPServer.add_tool` derives the input schema only from the function signature and offers no explicit-schema parameter; rebinding a module constant after import changes neither schemas nor signature defaults.
- Five `MCP_GENTOO_*` environment seams exist; three of them (`DATA_DIR`, `PORTAGE_CONFIG_ROOT`, the PID files) are the backbone of test isolation — ~15 unit and integration test files set them via `monkeypatch.setenv` (grep-verified).
- No release exists. The ebuild installs `deployment/config.example.toml` as `/etc/portage/mcp-gentoo.toml` (`newins`), so the example is the production template; there are no deployed configs to migrate.
- Specs pin concrete numbers in exactly the nine requirements this change's deltas modify; timeouts are deliberately unnumbered in specs ("the spec promises the status, not the number" — the project's own stated pattern).

## Goals / Non-Goals

**Goals:**

- The configuration file as the single source of served values: strict loader, complete explicit example, suffix notation.
- Config-driven defaults for the tool arguments that carry them (pagination `limit`, read-window `lines`) via sentinel arguments.
- Deduplicate `HEAD_TAIL_DEFAULT_LINES` from three copies into one configured value.
- A reconciliation test pinning the loader's key set against the example in both directions.
- ADR 0033 recording the load-bearing decisions.

**Non-Goals:**

- The five `MCP_GENTOO_*` environment seams stay untouched, including their code defaults (documented exceptions).
- Security floors and modes (`BUILTIN_PROTECTED_PATHS`, `PATTERN_MAX_LENGTH`, draft/journal file modes), API grammar defaults (`_ATOM_DEFAULT`, the 0644/0755 creation modes), FHS paths, internal mechanics (`_READ_CHUNK`, progress ticks, the binary probe), and domain constants (`VERIFIED_PORTAGE_VERSION`, `CATALOG_URL`) do not become configurable.
- No migration tooling (no release), no ebuild logic change, no README tools regeneration (no tool added, renamed, or removed).
- The bootstrap log level and the configuration file's own path stay in code — forced exceptions.

## Decisions

### 1. Strict single-source loader

Every section and key is required; a missing or unsupported section or key fails startup naming it. The `DEFAULT_*` constants leave the serving path; code keeps validation rules only (types, ranges, the same domains call-time enforcement uses — a configured `default_limit` must satisfy `limit ≥ 1`, a configured timeout must be positive).

*Evidence:* the user's decision; no release means zero migration cost; the loader already rejects unknown sections and keys, so strictness extends an existing grain rather than inventing one.

*Alternatives:* optional sections with code defaults (the status quo — two sources of truth, the problem this change removes); required keys plus a migration story for deployed configs (unnecessary — none exist).

### 2. Scope selection rule — what becomes configurable

In: values an operator may reasonably tune per deployment — timeouts, resource caps and count bounds, the pagination page size, the news language. Out: security floors and modes (configuration adds protections, it never removes them), API grammar defaults (contract, not tuning), FHS paths, internal mechanics with no operational meaning, domain facts, and env-managed values.

*Evidence:* the classification swept across `src/` during exploration; the user confirmed every borderline item (`LINE_MAX_BYTES`, `DESCENDANT_REPORT_LIMIT`, `LIVENESS_WINDOW_SECONDS` in; PID files and the creation modes out).

*Alternatives:* configure everything (dilutes the file with non-tunable constants and would make security floors removable — both rejected by the project's protection model).

### 3. Sentinel arguments for config-driven tool defaults

`limit: int | None = None`, `lines: int | None = None`, and `read_news`'s `language: str | None = None`; handlers resolve an omitted value from the configured default at call time, after which the ordinary domain check (`require_page` / `require_read_window`) runs unchanged. The schema honestly reports "optional, server-configured default"; every paginated response already echoes the effective `limit`, read responses carry the served line count, and the news response carries the language actually served, so the client always sees the value in force.

*Evidence:* MCP 2.x `add_tool` is signature-only (verified in `.venv`); signature defaults bind at import time, so no post-config rebinding can reach them.

*Alternatives:* load the config before importing tool modules and rebind shared constants (fragile import ordering; tests import tool modules directly without any config); keep the code default in the schema while the config overrides it (the schema would lie about the served default); leave tool-argument defaults out of the config (loses the change's headline example — the page size).

### 4. Suffix notation — file notation only, normalized at load time

Byte-count keys accept a plain integer (bytes) or a string with the case-sensitive suffix `k`/`M`/`G`/`T` (1024-based). Time keys accept a plain integer (seconds) or `s`/`m`/`h`/`d`/`w`/`y` (w = 7 days, y = 365 days). Counters accept plain integers only. The suffix family must match the key's type; a wrong-family, unknown, or wrongly-cased suffix fails startup naming the key. One table-driven parser in the loader normalizes everything to plain integers — `ServerConfig`, the bridges, and the tool modules never see strings. `[timeouts]` keys take their unit at section level (seconds), so their names carry none.

*Evidence:* the user's decisions (1024-based; plain integer = the key's canonical unit; strict SI lettering `k,M,G,T`). The systemd and `du -h` precedent: SI letters with 1024 semantics. Current defaults stay exactly expressible (`"8M"` = 8388608).

*Alternatives:* decimal SI (current defaults become inexpressible without fractions: 8388608 = `"8.388608M"`); IEC names `kib/mib/gib` (rejected by the user); runtime suffix support (a second notation surface with no benefit — the loader already fails loudly).

### 5. Section map and key names (accepted in exploration)

```
[server]           host, port, token                          (unchanged, required)
[repositories]     location                                   (unchanged)
[protected_paths]  patterns, descendant_report_limit          (+1)
[read_limits]      range_scan_max_bytes, full_read_max_bytes,
                   line_max_bytes, mountinfo_max_bytes,
                   diff_max_lines, head_tail_lines,
                   read_timeout_seconds                        (+6)
[query]            default_limit                               (new)
[search]           max_stored_matches, max_stored_errors,
                   max_match_lines_per_file, max_tracked_jobs  (new)
[fetch]            max_bytes, timeout_seconds, max_redirects,
                   cache_ttl_seconds, cache_max_bytes          (unchanged)
[extraction]       root, max_total_bytes, max_files,
                   download_timeout_seconds                    (unchanged)
[logging]          level                                       (unchanged)
[paths]            data                                        (unchanged)
[news]             language                                    (new)
[sessions]         liveness_window_seconds                     (new)
[timeouts]         host_info_command, toolchain_activation,
                   profile_switch, systemctl, doc_convert,
                   netlink, vcs_probe, catalog                  (new, seconds)
```

Rationale: domain-tunable values stay in their domain sections (the `[fetch]`/`[extraction]` precedent); the cross-domain timeouts gather in one `[timeouts]` section so a "slow host" tune is one section; pagination gets `[query]`, the query-conventions family. The private `_ZSTD_TIMEOUT_SECONDS` stays a private mechanics constant — `doc_convert` covers the documentation converter family.

### 6. Environment seams untouched

The five `MCP_GENTOO_*` variables stay exactly as they are: `REPOS_BASE` remains the startup bridge transport into tools and child processes; `DATA_DIR` keeps overriding `[paths].data`; the two PID files and `PORTAGE_CONFIG_ROOT` keep env-only code defaults. Their defaults are the documented exceptions to single-source.

*Evidence:* ~15 test files depend on the seams (grep-verified); the user's decision — few seams, unlikely to be changed, and rewriting the test isolation for no operational gain is churn.

*Alternatives:* remove the env inputs and move tests onto fixture configs (rejected: churn without operational benefit).

### 7. No pre-bridge code defaults; tests load a fixture configuration

Bridge globals start unset; the resolver functions the handlers call fail loudly when unconfigured — a programming error surfacing as a server fault, never as a caller refusal (query-conventions: a fault is not a refusal). Unit tests get one session-scoped autouse fixture that loads a complete fixture TOML and runs every `configure_*` bridge once; tests needing different values monkeypatch the specific bridge global (the existing pattern). Integration conftest is untouched — it spawns the server, whose `__main__` bridges everything. The fixture TOML holds inert values, so unit tests stay independent of Gentoo and Portage.

*Evidence:* single-source removes the old "modules stay sane before the bridge" property; the reconciliation test then pins the example's key set against the loader in both directions (a missing key fails the strict loader; an extra key fails the unsupported-key rule), so example and loader cannot drift.

*Alternatives:* pre-filled module anchors carrying the shipped values plus a drift test (the `DEV_PLACEHOLDER_TOKEN` reconciliation pattern) — rejected: that is exactly the duplicated-values problem this change exists to remove; per-test configure calls — rejected: churn across hundreds of handler tests.

### 8. Documentation obligation

Every supported key appears in `deployment/config.example.toml` uncommented, with its value, and carries a comment stating what it controls, its unit, and its accepted range; the file gains a value-notation preamble explaining the suffix grammar (including w = 7d, y = 365d); `docs/deployment.md` mirrors the surface. The ebuild ships the enlarged example automatically — no ebuild change.

*Evidence:* the user's requirement that every option is documented; the example's existing header promise ("every key the server understands is documented here") becomes mechanically checkable through decision 7's reconciliation.

### 9. ADR 0033

The single-source decision and the suffix notation are load-bearing architecture: they change the config contract, the tool schemas, and the test strategy. A short numbered ADR in `docs/adr/` (next free number: 0033) records them during implementation, per the project's design rule.

## Risks / Trade-offs

- **Every paginating, read-window, and news-reading tool schema changes** (`limit`/`lines`/`language` become nullable-optional) → LLM clients lose the numeric default in the schema. Mitigation: responses echo the effective values (the page size, the served line count, the served language); docstrings state the server-configured default and the shipped value; a `tests/prompts/` review task per the project rules.
- **The strict loader refuses partial configs** → anyone running from git with an older partial config fails to start. Mitigation: no release exists; the `ConfigError` names every missing key; the example is complete and reconciled by test.
- **The suffix parser is new loader surface** → a misparse would serve a wrong bound. Mitigation: one table-driven parser, exhaustive unit tests per family including wrong-case and wrong-family refusals; normalization to plain integers means the runtime never sees a string.
- **Configured defaults bypass the call-time domain only if validated wrong** → a configured `default_limit` of 0 would poison every paginated response. Mitigation: decision 1 — the loader enforces the same domains call-time enforcement uses.
- **y = 365d and w = 7d are approximations** → no leap-year or DST nuance. Mitigation: documented in the notation preamble; these are config windows, not calendar arithmetic.
- **The test-fixture refactor is the largest mechanical cost** → risk of half-migrated tests. Mitigation: one session fixture, integration untouched, `make check` green as the final task gate.
- **The config surface grows to ~39 keys** → operator burden. Mitigation: every key commented with unit and range; `[timeouts]` gathers the family most likely to be tuned; the suffix notation keeps values readable (`"8M"`, not `8388608`).

## Migration Plan

No deployed configuration exists (no release), so there is nothing to migrate and rollback is a revert. Implementation order: ADR → suffix parser → loader + example + reconciliation → sentinel arguments and handler resolution → deduplication → test fixture → docs. The tree stays green at every task boundary; `make check` passes after the last one.

## Open Questions

None — the section map, key names, notation semantics, scope, and env handling were all settled in exploration.