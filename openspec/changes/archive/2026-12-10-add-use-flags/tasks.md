# Tasks

Reference: `specs/use-flags/spec.md` and `specs/query-conventions/spec.md`
for what to build, `design.md` for how, and the proposal's Impact section for
the verified host facts. Every task below lands the tests its own work calls
for; documentation lands in group 3; the final group is integration and the
whole-suite check only. Tasks are ordered so `make check` passes after the
last one.

## 1. Spikes and facade scan core (`src/mcp_gentoo/portage_read.py`)

- [x] 1.1 Spike: SDK 2.x progress notifications and cancellation (design
  decisions 11, 13). Probe `mcp>=2.3,<3` with a minimal throwaway server under
  `trash/`: how a tool emits progress notifications when the request carries a
  progress token, and how a cancelled request propagates into the handler.
  Verify: findings (exact API calls, or the transport-level fallback surface)
  are recorded in `design.md` under decisions 11 and 13; the spike itself
  stays in `trash/` and is never committed.
- [x] 1.2 Scan core types: the fault-tolerant full-tree scan result types —
  per-package entries (package, repository, per-dimension declared/referenced
  version coverage), `unreadable` entries with reasons, and the status enums
  for the four tools — as frozen dataclasses alongside the existing adapter
  types. Verify: `uv run mypy` is strict-clean and the module still imports
  with no Portage present (`uv run pytest tests/unit/test_portage_read.py
  --collect-only` succeeds).
- [x] 1.3 Implement the fault-tolerant tree scan: enumerate all CPVs, read
  IUSE plus all five dep keys in one `aux_get` per CPV, catch
  `PortageKeyError` per CPV into the `unreadable` list (design decision 2),
  group versions by package, resolve the winning repository for duplicate
  CPVs via `findname2` (design decision 8), and suppress metadata-phase ERROR
  noise at the call site (design decision 14). Verify: unit tests with a fake
  portdb cover a plain package, all-versions vs some-versions granularity, a
  raising CPV landing in `unreadable` and blocking an “all versions” claim,
  and a duplicated CPV yielding one entry with the winning repository — all
  passing.
- [x] 1.4 Implement reference detection (design decision 6): a token scan of
  raw dependency strings finding `flag?` conditionals and `flag` tokens inside
  `[...]` USE-dependencies with any modifier (`+`, `-`, `?`), positionally so
  nested conditionals and OR groups are covered. Verify: unit tests cover a
  plain conditional, each modifier form, a USE-dependency, a reference nested
  in an OR group, and no false positive on a plain atom or a slot-only dep —
  each passing.
- [x] 1.5 Implement the description sources (design decision 4): parse
  `profiles/use.desc` and `profiles/desc/*.desc` across all configured
  repositories into the global and per-repository tiers (disagreement between
  repositories produces per-repository entries), and parse package
  `metadata.xml` files via `portage.xml.metadata.parse_metadata_use` into the
  per-package tier (every package with its own description, `restrict`
  included, missing files skipped). Verify: unit tests with fake repository
  trees under `tmp_path` cover identical descriptions merging to the global
  tier, disagreeing repositories, per-package descriptions with and without
  `restrict`, and a missing file — each passing.
- [x] 1.6 Implement host state, flag existence, and the USE_EXPAND listing
  (design decision 5): effective USE / force / mask lookups from the settings
  snapshot; existence across descriptions ∪ tree flags ∪ host configuration
  with the `used_but_not_found` distinction; the USE_EXPAND variable list with
  documented values, descriptions, and per-value host-enabled state. Verify:
  unit tests with a fake settings cover each status distinction (including a
  flag present only in host USE) and the expand listing — each passing.
- [x] 1.7 Implement atom validation behind the facade: a builder binding
  `portage.dep.Atom` and a validation entry point rejecting name globs and
  bare category names as `invalid_atom` (query-conventions spec). Verify: unit
  tests with a fake validator cover an accepted plain atom and both rejected
  forms — passing; `tests/unit/test_portage_boundary.py` still passes (the new
  code stays inside the sanctioned adapter).

## 2. MCP handlers, registration, and daemon behavior (`src/mcp_gentoo/use_flags.py`, `server.py`)

- [x] 2.1 Create `src/mcp_gentoo/use_flags.py` with the four handlers —
  `get_use_flag_info`, `find_packages_using_use_flag`, `list_use_flags`,
  `list_use_expand_flags` — each validating its parameters per
  query-conventions (atom, regex, flag-name grammars with `invalid_atom` /
  `invalid_pattern` / `invalid_flag` statuses), delegating to the facade, and
  shaping the documented response (statuses with reasons, per-dimension
  version coverage, repository names, `unreadable`, pagination with default
  limit 512, `offset` ≥ 0, `total`, deterministic order). Verify: unit tests
  with a fake adapter assert each handler's response shape, correct delegation,
  every invalid-parameter status, the pagination arithmetic (default, slicing,
  total, offset beyond end), and that a known flag with no packages returns
  success with an empty list — all passing; `tests/unit/test_portage_boundary.py`
  still passes (this module imports no `portage`).
- [x] 2.2 Register the four tools in `build_server` next to the existing
  registrations. Verify: a unit test builds the server and asserts all four
  tool names are present in its tool list.
- [x] 2.3 Emit progress notifications from the long-running handlers using the
  surface confirmed in task 1.1 (or the recorded fallback), per design
  decision 11. Verify: an integration test calls a scanning tool with a
  progress token and observes at least one progress notification before the
  result, and the same call without a token succeeds normally.
- [x] 2.4 Add the startup warm-up (design decision 12): a background thread
  started with the server that plain-reads every md5-cache and metadata.xml
  file of the configured repositories, logs to stderr, skips missing files,
  and never propagates failures. Verify: a unit test with fake repository
  paths shows the thread completing, a read failure logged without killing the
  caller, and no Portage import in the warm-up module (boundary test passes).
- [x] 2.5 Handle request cancellation: a cancelled long-running scan aborts
  and releases `_PORTAGE_LOCK` instead of running to completion (design
  decision 13). Verify: a unit test with a fake long scan and a cancelled
  scope shows the scan aborting and the lock acquirable again afterwards.

## 3. Documentation

- [x] 3.1 Write `docs/use-flags.md` — the four tools, their arguments, the
  three-tier description model, declaring/referencing semantics and version
  granularity, repository resolution, `unreadable`, pagination (default 512,
  per-page re-scan, no snapshot guarantee), progress notifications, and the
  warm-up — plus a query-conventions page or section covering the atom, regex,
  and flag-name grammars; add both to the mkdocs nav. Verify: `make doc`
  builds with `--strict` and the documented argument names match the handler
  signatures.
- [x] 3.2 Update `docs/portage-api-traps.md` with the newly verified traps:
  `aux_get` raising `PortageKeyError` via the metadata-phase fallback on
  broken ebuilds (and the per-instance `_broken_ebuilds` repeat cost); Portage
  not loading USE descriptions at all; `use.local.desc` as the deprecated
  GLEP 56 egencache mirror; `cpv_all` returning duplicate CPVs across
  repositories; overlays carrying no md5-cache. Verify: each documented
  resolution matches the adapter's call site in `portage_read.py`.
- [x] 3.3 Write ADR 0008 recording the load-bearing scan-strategy decision
  (design decision 1): per-call full scan + startup warm-up + per-page
  re-scan pagination, with the measured cold/warm evidence and the rejected
  alternatives. Verify: `make doc` builds and the ADR follows the existing
  short/numbered/English convention in `docs/adr/`.

## 4. Integration and final verification

- [x] 4.1 Add `tests/integration/test_use_flags.py` over the real tree: flag
  metadata for a described flag (tiers and host state present), a
  `find_packages_using_use_flag` query for a flag the curated packages declare
  (granularity and repository name asserted), `list_use_flags` returning both
  a documented and a tree-only flag plus a working regex filter, the expand
  listing non-empty, and the read-only guarantee mirroring
  `test_package_inspection.py` (installed database unchanged, no lock held
  after the calls). Extend `tests/packages_for_tests` only if a needed flag
  shape is uncovered, following `docs/test-packages.md`. Verify:
  `uv run pytest tests/integration` passes and the subset guard
  (`tests/package_list.py`) accepts the list.
- [x] 4.2 Run `make check`. Verify: it exits 0 — `install`, `lint`,
  `typecheck`, `test-unit`, `test-integration`, and `doctor` all pass.

## Workflow follow-up

- Archive the change with `openspec archive` once the project's review
  requirements are satisfied.
- Verify the archived result: the `use-flags` and `query-conventions`
  capabilities appear under `openspec/specs/` and `openspec list --specs`
  shows them.
