# Tasks

Reference: `specs/package-search/spec.md` for what to build, `design.md` for
how (decisions 1-4), and the proposal's Impact section for the verified host
facts. Every task below lands the tests its own work calls for; documentation
lands in group 3; the final group is integration and the whole-suite check
only. Tasks are ordered so `make check` passes after the last one. No new ADR
is owed: the architecture is unchanged from ADRs 0003 and 0008 (design,
Non-Goals).

## 1. Facade search core (`src/mcp_gentoo/portage_read.py`)

- [x] 1.1 Search types: the result types of one search — a status enum the
  facade only ever answers with `found` (validation statuses stay at the
  handler layer, the `UseFlagStatus` precedent), a match entry (`repository`,
  `package`), an unreadable record (`repository`, `cpv`, `reason`), and the
  search result (status, matches, unreadable, reason) — as frozen dataclasses
  alongside the existing adapter types. The existing `UnreadablePackage`
  stays untouched. Verify: `uv run mypy` is strict-clean and the module still
  imports with no Portage present
  (`uv run pytest tests/unit/test_portage_read.py --collect-only` succeeds).

- [x] 1.2 Implement the per-repository scan core (design decision 2): for
  every configured repository, enumerate its CPs with `cp_all(trees=[repo])`
  and its versions with `cp_list(cp, mytree=repo)`; read each version's
  `DESCRIPTION` through a fault-tolerant `aux_get(cpv, keys, mytree=repo)`
  builder (`PortageKeyError`/`CorruptionKeyError` become `unreadable` records
  carrying the repository); match the compiled pattern against the atom
  `category/package` or any version's `DESCRIPTION` of that repository's copy
  (design decision 1 — copies evaluated independently, no CPV deduplication);
  order entries by `(package, repository)`; poll `progress`/`should_abort`
  every `_PROGRESS_EVERY` and return the partial result on abort. Verify:
  unit tests with a fake portdb cover — atom match; description match in any
  version; no match yielding empty matches and a reason; the same package in
  two repositories matching by atom yielding one entry per repository; a
  description matching in one repository only yielding that repository's
  entry alone; a raising `aux_get` landing in `unreadable` with its repository
  while an atom match is still reported; the `(package, repository)` order;
  and an abort stopping the scan early — all passing.

- [x] 1.3 Implement the public entry point `search_packages(pattern, *,
  progress, should_abort)`: build the settings snapshot and portdb under
  `_PORTAGE_LOCK`, resolve repository names via `getRepositoryName`, bind the
  `cp_all`/`cp_list`/`aux_get` builders (the `mytree` variants), delegate to
  the scan core, and log the call at debug level like the sibling entry
  points. Verify: `uv run mypy` is strict-clean,
  `tests/unit/test_portage_boundary.py` still passes (the new code stays
  inside the sanctioned adapter), and the entry point's real-tree behaviour is
  covered by task 4.1.

## 2. Tool handler and registration (`src/mcp_gentoo/package_search.py`, `server.py`)

- [x] 2.1 Extract the shared scan runner: move `_ScanControls` and
  `_run_scan` from `use_flags.py` into a shared internal module (e.g.
  `scan_runner.py`) with no behaviour change, and re-point `use_flags.py` at
  it. Verify: `uv run pytest tests/unit/test_use_flags.py` passes unchanged
  and `tests/unit/test_portage_boundary.py` still passes.

- [x] 2.2 Create `src/mcp_gentoo/package_search.py` with the handler
  `handle_search_packages` registered as `search_packages(pattern, offset=0,
  limit=512, *, ctx)`: compile the pattern first — an `re.error` becomes the
  `invalid_pattern` response with a reason and every key of the shape present,
  before any scan starts — validate the page with the existing
  `_require_page` domain, run the facade on the shared runner (worker thread,
  progress forwarding, cooperative abort), and shape the response: `status`,
  the `pattern` echoed back, `reason`, `packages` — the page of
  `{repository, package}` entries ordered by `(package, repository)` —
  `unreadable` (`{repository, cpv, reason}`), `total`, `offset`, and `limit`.
  The handler docstring is what MCP clients see as the tool description (the
  project convention). Verify: unit tests with a fake adapter assert the
  `invalid_pattern` shape, the page-domain rejection, the response shape, the
  pagination arithmetic (default limit, slicing, `total`, offset beyond the
  end), and that a pattern matching nothing returns success with an empty
  list and a reason — all passing; `tests/unit/test_portage_boundary.py`
  still passes (this module imports no `portage`).

- [x] 2.3 Register the tool in `build_server` next to the existing
  registrations and mention it in the `build_server` docstring. Verify:
  `tests/unit/test_server.py` extended — the registered-tool-list test
  includes `search_packages`, and a schema test asserts `pattern` is required,
  `offset`/`limit` carry their defaults, and the injected `ctx` stays out of
  the tool schema (mirroring the use-flags schema test).

## 3. Documentation

- [x] 3.1 Write `docs/package-search.md` — the `search_packages` tool: its
  arguments, the matching semantics (case-sensitive regular expression with
  search semantics per query-conventions, matched against the atom
  `category/package` or the `DESCRIPTION` of any version), the per-repository
  entry shape `{repository, package}` with no version, the independent
  per-copy evaluation and how it diverges from the USE-flag scan's
  winning-repository contract, `unreadable`, pagination (default 512,
  per-page re-scan, no snapshot guarantee), progress notifications, and the
  read-only guarantee; add the page to the mkdocs nav and add
  `::: mcp_gentoo.package_search` to `docs/api-reference.md`. Verify:
  `make doc` builds with `--strict` and the documented argument names match
  the handler signature.

- [x] 3.2 Update `docs/portage-api-traps.md` trap 10 with a cross-reference:
  `package-search` deliberately does not deduplicate CPVs — per-repository
  entries are its result contract (design decision 1). Verify: the documented
  resolution matches the search scan's call site in `portage_read.py`.

## 4. Integration and final verification

- [x] 4.1 Add `tests/integration/test_package_search.py` over the real tree:
  an atom-substring query for a curated package (entries carry `repository`
  and the `category/package` atom, no version), a description-substring query
  (the entry appears when the pattern matches a version `DESCRIPTION`), the
  `invalid_pattern` status for a pattern that cannot compile, pagination
  (`limit=1` yields a one-entry page with a consistent `total`; an offset
  beyond the total yields an empty page and the same `total`), and the
  read-only guarantee mirroring `test_package_inspection.py` (installed
  database unchanged, no lock held after the calls). Extend
  `tests/packages_for_tests` only if a needed package shape is uncovered,
  following `docs/test-packages.md`. Verify:
  `uv run pytest tests/integration` passes and the subset guard
  (`tests/package_list.py`) accepts the list.

- [x] 4.2 Run `make check`. Verify: it exits 0 — `install`, `lint`,
  `typecheck`, `test-unit`, `test-integration`, and `doctor` all pass.

## Workflow follow-up

- Archive the change with `openspec archive` once the project's review
  requirements are satisfied.
- Verify the archived result: the `package-search` capability appears under
  `openspec/specs/` and `openspec list --specs` shows it.