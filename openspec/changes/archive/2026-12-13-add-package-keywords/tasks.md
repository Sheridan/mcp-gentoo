# Tasks

## 1. Spike: pin the Portage mechanics

- [x] 1.1 Against real Portage 3.0.83 (throwaway script under `trash/`, on
  the host or in the QEMU guest), pin down: (a) the atom forms the
  keyword-config loader accepts (`grabdict_package` with
  `allow_wildcard=True, allow_repo=True, allow_build_id=True` — plain,
  `=pinned`, operator, slot-suffixed, `::repo`, and the wildcard forms) and
  which files a recursive directory read consumes (hidden and backup names);
  (b) the entry→version matching call shape (`portage.dep.ExtendedAtomDict`
  with `_pkg_str` / `ordered_by_atom_specificity`) that avoids
  `KeywordsManager`'s profile constructor; (c) the effective-acceptance
  formula — tree `KEYWORDS` ∩ (`ACCEPT_KEYWORDS` ∪ config tokens) —
  including `**` against empty `KEYWORDS` (live ebuilds), tokenless `~arch`
  records, and whether profile-level `package.keywords` groups must fold in
  (design open question 1). Record the findings as the next free trap
  numbers in `docs/portage-api-traps.md` and mark the design.md open
  questions answered. Verify: the traps doc updated and `make doc` builds
  strict; design.md open questions carry answers; script output preserved
  under `trash/`.

## 2. Adapter: scan, validation, consolidation, migration, matching

- [x] 2.1 Scaffold `src/mcp_gentoo/portage_keywords.py`: the typed result
  dataclasses (status plus per-package detail per design decision 8), config
  root resolution from `MCP_GENTOO_PORTAGE_CONFIG_ROOT` (default `/`, the
  sets-adapter precedent), and the line scanner for both configuration
  forms — single file and directory — with file+line provenance,
  comment/blank-line/tokenless-record handling, and the loader's file
  selection pinned by 1.1(a); append newly discovered traps to
  `docs/portage-api-traps.md`. Unit-test against `tmp_path` with no Portage:
  directory form, single-file form, arbitrary filenames, comments, malformed
  lines, provenance fields. Verify: the new unit tests pass; `uv run mypy`
  clean; `tests/unit/test_portage_boundary.py` still passes (no portage
  import yet).

- [x] 2.2 Validation layer: the keyword-token grammar (`**` or `[~]arch`,
  design decision 7, regex per the spike), config-entry atom validation via
  the lock-free Atom-closure pattern (`portage_sets` decision 4) restricted
  to the loader-accepted forms of 1.1(a) — this lands the module's first
  lazy `portage` import, so `tests/unit/test_portage_boundary.py` sanctions
  `portage_keywords.py` here —, `empty_parameter` rejection naming the
  empty parameter, wildcard detection routing `cat/*` and `*/*` to
  `category_wildcard_unsupported` (never `invalid_atom`), and request-token
  dedup. Unit-test every accepted and rejected form. Verify: the new unit
  tests pass.

- [x] 2.3 Consolidation engine: exact-atom matching; stable-order merge
  (existing tokens first, requested appended, duplicates collapsed); line
  surgery preserving comments, blank lines, and other atoms verbatim;
  sources = every other file in the config directory plus legacy
  `package.keywords` (file or directory), never deleted or restructured even
  when emptied; `consolidated_from` provenance with file and line; one
  atomic tempfile+`os.replace` write per touched file under a single
  module-lock hold; idempotent under retry. Unit-test with `tmp_path` and an
  injected validator: scattered merge, legacy drain, wildcard record
  untouched, token order/dedup, and an injected mid-write failure leaving
  per-file state consistent. Verify: the new unit tests pass.

- [x] 2.4 Migration machinery per design decision 5: the wildcard gate
  before any mutation (`migration_blocked_by_wildcards` naming every
  offending line); hidden-temp rename → mkdir → per-category files plus
  `_unclassified_` (comments attach to the following atom's category,
  orphaned trailing comments and unparseable lines go to `_unclassified_`,
  orphaned blank lines drop) → verify content preservation → fsync → unlink;
  orphan detection with idempotent recovery (complete or restore); reads
  never migrate. Unit-test with failures injected at each step: the backup
  survives, and recovery completes or restores the original. Verify: the new
  unit tests pass.

- [x] 2.5 Matching helpers: the entry→version matching and the effective
  formula through Portage's machinery per spike 1.1(b)/(c) — a pure core
  with an injected matcher (unit-tested with fakes, no Portage) plus the
  wiring that imports `portage` (the boundary sanction already landed in
  2.2, where the module's first lazy import landed); append any trap the
  wiring discovers. Verify: the unit tests pass; the boundary test passes
  with the module listed; `uv run mypy` clean.

## 3. MCP tools and documentation

- [x] 3.1 Create `src/mcp_gentoo/package_keywords.py`, the handler module:
  the shared call-level pipeline (`empty_parameter` → `invalid_keyword` →
  migration gate → per-package atom/wildcard/covering-gate validation) and
  `add_keywords`, shaping results per design decision 8 (`added`,
  `already_present`, `consolidated_from` with file and line provenance);
  `_TOOL_HANDLERS`/`TOOL_NAMES`/`register(server)` following `package_sets`;
  docstrings carrying the token grammar and the full status vocabulary (the
  single source for prompt review); stderr debug logging per operation.
  Register the module in `server.py` and extend
  `tests/unit/test_server.py`'s expected tool list. Unit-test the handler
  against a faked adapter: record created, append to an existing record,
  `already_present`, partial application with `invalid_atom`, wildcard
  refusal, covering gate, `empty_parameter`, call-level `invalid_keyword`.
  Verify: the tests pass; `list_tools()` shows `add_keywords`;
  `uv run ruff check` and `format --check` clean.

- [x] 3.2 Add the `remove_keywords` handler: token removal preserving the
  remainder, record removal when a line empties, `not_found` for unconfigured
  atoms, covering-gate symmetry with add. Extend `_TOOL_HANDLERS`,
  `TOOL_NAMES`, and the `test_server.py` list. Unit-test: partial removal,
  record removal, `not_found`, the gate on remove, and a non-overlapping
  wildcard proceeding. Verify: the tests pass; `list_tools()` shows both
  write tools.

- [x] 3.3 Add the `list_configured_keywords` handler: both forms, the filter
  grammar (omitted or `*/*` → all, `cat/*` → category, exact atom → its
  records, anything else → `invalid_atom`), the read-only guarantee (no
  migration, no consolidation), and an absent or empty configuration
  succeeding with an empty list. Extend the handler tuple and the
  `test_server.py` list. Unit-test every scenario including "the single-file
  form leaves the file untouched". Verify: the tests pass; `list_tools()`
  shows all three tools.

- [x] 3.4 Write `docs/package-keywords.md` (tools, parameters, status
  vocabulary, provenance fields, the one-record invariant, the gates,
  migration, and the legacy drain), add it to the `mkdocs.yml` nav after the
  package-sets page, and add the three tools to `docs/api-reference.md`.
  Verify: `make doc` builds strict.

## 4. package_info keyword fields

- [x] 4.1 Extend `portage_read.py`: `VersionInfo` gains
  `configured_keywords` and `effective_keywords`; the inspection wiring does
  one configuration scan per call through the adapter matcher (config root
  honoured per design decision 9) with `ACCEPT_KEYWORDS` from the existing
  settings snapshot and the formula pinned by spike 1.1(c). Unit-test with
  fakes: a pinned entry hits its version only, a bare entry hits every
  version, a category wildcard grants the category, no match yields empty
  lists, and the effective intersection resolves per the formula. Verify:
  the tests pass; the existing inspection unit tests stay green;
  `uv run mypy` clean.

- [x] 4.2 Shape the two fields into the `package_info` version payload and
  update the inspection documentation page and `docs/api-reference.md`
  entry for the additive response. Verify: the payload tests pass;
  `make doc` builds strict.

## 5. Prompts

- [x] 5.1 Review and update `tests/prompts/`: add `groups/package-keywords.md`
  (the existing group format) whose `Covers:` block names `add_keywords`,
  `remove_keywords`, and `list_configured_keywords`, with prompt text
  exercising accept, remove, list, and the operator-escalation flow on the
  wildcard gate; add `list_configured_keywords` to `read-only.md`'s `Covers:`
  list — it is state-neutral — and keep both write tools out of it; update
  the package-inspection group's prompt text for the new
  `configured_keywords`/`effective_keywords` fields. Verify:
  `uv run pytest tests/unit/test_prompt_coverage.py` — no stale names, no
  gaps.

## 6. Integration close-out

- [x] 6.1 Mutation integration tests in
  `tests/integration/test_package_keywords.py`, following the suite's
  pattern against an **isolated config root** (`MCP_GENTOO_PORTAGE_CONFIG_ROOT`;
  the real `/etc/portage` is never touched): add → file contents; remove →
  remainder and record removal; list → records; single-file migration (seed
  a file, write, assert the split and the backup removal); cross-file
  consolidation and the legacy `package.keywords` drain;
  `covered_by_wildcard` on a seeded `cat/*` record;
  `migration_blocked_by_wildcards`; and the error statuses end to end.
  Verify: `uv run pytest tests/integration/test_package_keywords.py` passes;
  the real configuration directory is unchanged after the run.

- [x] 6.2 Extend `tests/integration/test_package_inspection.py`: seeded
  configuration records surface as `configured_keywords`, and
  `effective_keywords` matches the spike-pinned formula on real Portage
  (including a `**`/live case where the tree provides one). Verify: the
  inspection integration tests pass.

- [x] 6.3 Settle the QEMU wildcard fixture (design risk): the guest carries
  a `dev-ruby/*` record — either assert `covered_by_wildcard` gating on it
  or give the fixture per-package records — then run the QEMU integration
  pass per the `tests/qemu` harness. Verify: the QEMU suite is green and the
  fixture behaviour is documented in the test.

- [x] 6.4 Run the full gate: `make check`. Verify: install, lint, typecheck,
  test-unit, test-integration, and doctor all pass.

## Workflow follow-up

- Archive the change after the project's review requirements are satisfied
  (the archive lifecycle commits and pushes per `openspec/config.yaml`).
- Verify the archived result (`openspec show add-package-keywords`, spec
  sync into `openspec/specs/package-keywords/` and
  `openspec/specs/package-inspection/`).