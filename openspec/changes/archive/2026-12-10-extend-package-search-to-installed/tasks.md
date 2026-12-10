# Tasks

## 1. Typed facade: types and the installed scan (`src/mcp_gentoo/portage_read.py`)

- [x] 1.1 Add the `InstalledSearchMatch` (`package`, `versions`) and
  `InstalledSearchResult` (`status`, `matches`, `unreadable`, `reason`) frozen
  dataclasses, add `INVALID_SCOPE = "invalid_scope"` to `SearchStatus`, and reuse
  the existing `UnreadablePackage` (`cpv`, `reason`) for the installed/orphans
  unreadable entries. Verify: `make typecheck` passes (mypy strict) and the new
  types import cleanly with no Portage present.
- [x] 1.2 Implement the `_search_vdb` scan core with injected handles (`cpv_all`,
  a fault-tolerant `read_description`, `split_cpv`, `cpv_sort_key`, an optional
  `pattern`, `progress`, `should_abort`): group installed CPVs by package atom;
  with a pattern, match when it hits the atom or any installed version's
  `DESCRIPTION`; with `pattern=None`, skip description reads and list every
  package; list a reported package's installed versions oldest-first; record
  unreadable versions; sort deterministically; set a reason on an empty result;
  honour abort. Verify: new fake-driven tests in `tests/unit/test_portage_read.py`
  cover atom match, description match, list-all with no pattern (no description
  read), multiple versions in order, an orphan package reported with no tree
  handle, unreadable recorded while a name still matches, the empty-result reason,
  and abort stopping early — all pass under `make test-unit`.
- [x] 1.3 Add the `search_installed_packages(pattern, *, progress,
  should_abort)` entry point under `_PORTAGE_LOCK`, wiring `vardb.cpv_all()` and
  a fault-tolerant `vardb.aux_get` `DESCRIPTION` reader that catches
  `KeyError`/`CorruptionKeyError`, reusing `_build_vardb`, `_build_cpv_split`,
  and `_build_cp_sort_key`. Verify: a unit test pins the reader's fault tolerance
  with fakes, `tests/unit/test_portage_boundary.py` still passes (only
  `portage_read` imports `portage`), and `make typecheck` passes.

## 2. Typed facade: the orphans scan and the optional pattern (`src/mcp_gentoo/portage_read.py`)

- [x] 2.1 Implement the `_search_orphans` scan core with injected handles (the
  `_search_vdb` handles plus a `tree_cpvs` set): compute `installed_cpvs −
  tree_cpvs` and group the orphan CPVs by package; a package is reported only
  when it has at least one orphan version and its `versions` are exactly those
  orphan versions; with a pattern, match on the atom or any orphan version's
  `DESCRIPTION` (reading orphan descriptions only); with `pattern=None`, list
  every orphan package with no description reads. Verify: fake-driven tests in
  `tests/unit/test_portage_read.py` cover a package with one orphan version (only
  that version listed), a fully orphan package (all versions listed), a package
  fully present in the trees (not reported), an orphan-description match,
  list-all with no pattern, and abort — all pass under `make test-unit`.
- [x] 2.2 Add the `search_orphan_packages(pattern, *, progress,
  should_abort)` entry point under `_PORTAGE_LOCK`, wiring `vardb.cpv_all()`, the
  tree-CPV set (union of `portdb.cp_list` over `portdb.porttrees`), and the
  fault-tolerant description reader, reusing `_build_vardb`, `_build_portdb`,
  `_build_cpv_split`, and `_build_cp_sort_key`. Verify: unit tests with fakes,
  `make typecheck` passes, and the boundary test still passes.
- [x] 2.3 Extend the tree entry point `search_packages` (and `_search_tree`) to
  accept `pattern: re.Pattern | None`: `None` enumerates every `(repository,
  package)` pair without description reads (list-all), while a compiled pattern
  keeps the existing match path unchanged. Verify: unit tests in
  `tests/unit/test_portage_read.py` cover tree list-all (every pair, no
  description read, empty `unreadable`) and the existing match-path tests still
  pass under `make test-unit`.

## 3. Handler: the `scope` parameter and the optional pattern (`src/mcp_gentoo/package_search.py`)

- [x] 3.1 Add `scope: str = "tree"` to `handle_search_packages` and validate it
  first: a value outside `{tree, installed, orphans}` returns `invalid_scope`
  with a reason, a `valid_scopes` list (`["tree", "installed", "orphans"]`), and
  every key of the response shape, without calling the facade. Update the handler
  docstring (the client-facing tool description) to document `scope`, the
  optional `pattern`, all three result shapes, and `invalid_scope`/`valid_scopes`.
  Verify: unit tests in `tests/unit/test_package_search.py` show an invalid scope
  yields `invalid_scope` + reason + `valid_scopes` + empty `packages`/`unreadable`/
  `total` with no facade call, and the default `tree` path is unchanged.
- [x] 3.2 Make `pattern` optional (`pattern: str | None = None`): omitted → no
  compilation, dispatch to list-all; present → compile (`invalid_pattern` on
  failure) as today. Verify: unit tests show an omitted pattern lists every
  package in the scope and an invalid pattern still yields `invalid_pattern`.
- [x] 3.3 Dispatch `scope` to the right facade function through
  `scan_runner.run_scan` (`tree` → `search_packages`, `installed` →
  `search_installed_packages`, `orphans` → `search_orphan_packages`) and shape
  the responses: installed/orphans entries `{package, versions}`, unreadable
  `{cpv, reason}`, and a `scope` echo on every response path (`found`, empty,
  `invalid_pattern`, `invalid_scope`). Verify: fake-adapter unit tests cover the
  dispatch per scope, the entry shapes, pagination slicing/`total`, the `scope`
  echo across all response paths, and the tree response differing only by the
  added `scope` key — all pass under `make test-unit`.

## 4. Documentation

- [x] 4.1 Update `docs/package-search.md`: the `scope` parameter
  (`tree`/`installed`/`orphans`, default `tree`), the optional `pattern` (omitted
  → list all in scope), the installed and orphans match semantics, the
  `{package, versions}` result unit and why it carries no repository, the orphan
  case (version-level granularity), `invalid_scope` + `valid_scopes` in the
  statuses table, and response examples. Verify: `make doc` builds strict with no
  warnings and the documented arguments/statuses match the handler.

## 5. Integration and final gate

- [x] 5.1 Add integration tests to `tests/integration/test_package_search.py`,
  deriving targets from the test process's own `vardb`/`portdb` handles (not the
  curated list, whose packages are not installed): `scope="installed"` (entry
  shape, `versions` contain the installed CPV, scope echo), `scope="orphans"`
  (derive orphans by differencing the vdb against the tree; assert an orphan
  package is reported with its orphan versions), omitted `pattern` (list-all
  returns a non-empty `total`), an invalid scope (reports `invalid_scope` with
  `valid_scopes`), and read-only behaviour (vdb snapshot unchanged before/after,
  no lock held). Verify: `make test-integration` passes on a Gentoo host with a
  populated vdb.
- [x] 5.2 Run the full gate. Verify: `make check` passes end to end (install,
  lint, typecheck, test-unit, test-integration, doctor).

## Workflow follow-up

- Archive the change once the project's review requirements are satisfied.
- Verify the archived result.