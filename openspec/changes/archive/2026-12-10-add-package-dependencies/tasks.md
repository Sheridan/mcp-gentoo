# Tasks

Reference: `specs/package-dependencies/spec.md` for what to build, `design.md`
for how. Every task below lands the tests its own work calls for; documentation
lands in group 3; the final group is integration and the whole-suite check only.

## 1. Typed adapter dependency core (`src/mcp_gentoo/portage_read.py`)

- [x] 1.1 Add a `DepType` StrEnum (`BDEPEND`, `DEPEND`, `RDEPEND`, `PDEPEND`,
  `IDEPEND`) and the result dataclasses (resolved version, dependency entries,
  status, reason) alongside the existing `inspect_package` types. Verify:
  `uv run mypy` is strict-clean and the module still imports with no Portage
  present (`uv run pytest tests/unit/test_portage_read.py --collect-only`
  succeeds).
- [x] 1.2 Implement version resolution: a named version (validated against
  `cp_list`, else `version_not_found`) or, when omitted, the newest version whose
  `getmaskingstatus` is empty, descending from the highest; produce
  `package_not_found`, `no_version_for_architecture`, and `all_versions_masked`
  when nothing resolves. Verify: unit tests with fake `portdb`/`settings`/
  masking cover named-version, omitted→newest-unmasked, highest-masked→skip-down,
  and no-unmasked→status, each passing.
- [x] 1.3 Implement dependency extraction for one CPV: read the dep key via
  `aux_get`, evaluate USE conditionals with `portage.dep.use_reduce(...,
  flat=False)` against `settings["USE"]`, and build structured entries
  `{"atom": ...}` / `{"or": [...]}` / `{"blocker": ...}` preserving operators,
  slots, and package-side USE deps. Verify: unit tests with a fake `use_reduce`
  cover a plain atom, an OR group, a blocker, and a USE conditional included and
  excluded, each passing.
- [x] 1.4 Expose `get_dependencies(atom, version, dep_type)` wiring 1.2 and 1.3
  into one result (status, reason, resolved version, dependency list), building a
  single settings/tree snapshot per call. Verify: unit tests assert `found` with
  a non-empty dependency list and each failure status carries a non-empty
  `reason`, all passing.

## 2. MCP tools and registration

- [x] 2.1 Create `src/mcp_gentoo/package_dependencies.py` with five handlers —
  `get_build_dependencies`, `get_target_build_dependencies`,
  `get_runtime_dependencies`, `get_post_dependencies`,
  `get_install_phase_dependencies` — each delegating to `get_dependencies` with
  its `DepType` and shaping the response (`status`, `package`, `version`,
  `dep_type`, `dependencies`, `reason`), plus `register(server)`. Verify: unit
  tests with a fake adapter assert each handler passes the correct `dep_type` and
  returns the documented shape; `tests/unit/test_portage_boundary.py` still
  passes (this module imports no `portage`).
- [x] 2.2 Register the five tools in `build_server` (`src/mcp_gentoo/server.py`)
  on the gated server, next to `package_info.register`. Verify: a unit test
  builds the server and asserts all five tool names are present in its tool list.

## 3. Documentation

- [x] 3.1 Write `docs/package-dependencies.md` — the five tools and their
  dependency types, arguments (`package`, optional `version`), version
  resolution, response shape, structured entries, and the failure statuses — and
  add it to the mkdocs nav if the site requires it. Verify: `make doc` builds
  with `--strict` and the documented argument names match the handler signatures.
- [x] 3.2 Update `docs/portage-api-traps.md` with the newly verified traps:
  `use_reduce(flat=True)` makes OR-group extents ambiguous (use `flat=False`),
  and `dep_getcpv`/`get_operator` are deprecated in favour of `Atom.cpv` /
  `Atom.operator`. Verify: each documented resolution matches the adapter's call
  site in `portage_read.py`.

## 4. Integration and final verification

- [x] 4.1 Add `tests/integration/test_package_dependencies.py` over the curated
  list in `tests/packages_for_tests`: version resolution against the real tree,
  dependency representation for the listed packages (which exercise USE
  conditionals and a blocker), and the read-only guarantee mirroring
  `test_package_inspection.py` (installed database unchanged, no lock held after
  the call). Extend `tests/packages_for_tests` only if a needed dependency shape
  is uncovered, following `docs/test-packages.md`. Verify:
  `uv run pytest tests/integration` passes and the subset guard
  (`tests/package_list.py`) accepts the list.
- [x] 4.2 Run `make check`. Verify: it exits 0 — `install`, `lint`, `typecheck`,
  `test-unit`, `test-integration`, and `doctor` all pass.

## Workflow follow-up

- Archive the change with `openspec archive` once the project's review
  requirements are satisfied.
- Verify the archived result: the `package-dependencies` capability appears
  under `openspec/specs/` and `openspec list --specs` shows it.