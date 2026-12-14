# Tasks

## 1. Spike: pin the Portage license mechanics

- [x] 1.1 Against real Portage 3.0.83 (throwaway script under `trash/`, on
  the host or in the QEMU guest), pin down: (a) the atom forms the
  `package.license` loader accepts (`grabdict_package` with
  `allow_wildcard=True, allow_repo=True` — plain, `=pinned`, operator,
  `cat/*`, `*/*`, `::repo`) and the `*/*` → global `ACCEPT_LICENSE` fold via
  `extract_global_changes`; (b) the host-level license-status call shape —
  how to evaluate whether a license name is accepted from the settings
  snapshot's effective `ACCEPT_LICENSE` (the `*` / `-*` / `-<license>` /
  `<license>` algebra of `get_pruned_accept_license` / `getMissingLicenses`)
  without a concrete cpv; (c) the group-expansion call shape — whether the
  settings snapshot's `_license_manager` (or a constructed `LicenseManager`)
  exposes `_license_groups` and `expandLicenseTokens` for the raw-members and
  expanded-list outputs, including nested `@GROUP` resolution and the
  circular-reference guard; (d) how to resolve the base/first repository and
  the overlay order from the settings snapshot for `show_license` precedence.
  Record the findings as the next free trap numbers in
  `docs/portage-api-traps.md`. Verify: the traps doc updated and `make doc`
  builds strict; script output preserved under `trash/`.

## 2. Adapter: `portage_licenses.py`

- [x] 2.1 Scaffold `src/mcp_gentoo/portage_licenses.py`: the typed result
  dataclasses (status plus per-call detail per design decision 11), config
  root resolution from `MCP_GENTOO_PORTAGE_CONFIG_ROOT` (default `/`, the
  keyword-adapter precedent), and the line scanner for both `package.license`
  forms — single file and directory — with file+line provenance,
  comment/blank-line handling, and the loader's file selection pinned by
  1.1(a). Unit-test against `tmp_path` with no Portage: directory form,
  single-file form, arbitrary filenames, comments, malformed lines,
  provenance fields. Verify: the new unit tests pass; `uv run mypy` clean;
  `tests/unit/test_portage_boundary.py` still passes (no portage import yet).

- [x] 2.2 Validation layer: license-name and group-name validation against
  the discovered inventory (design decision 7) — `license_not_found` /
  `group_not_found` — plus config-entry atom validation via the lock-free
  Atom-closure pattern (`portage_sets` decision 4) restricted to the
  loader-accepted forms of 1.1(a); this lands the module's first lazy
  `portage` import, so `tests/unit/test_portage_boundary.py` sanctions
  `portage_licenses.py` here. Unit-test every accepted and rejected form.
  Verify: the new unit tests pass.

- [x] 2.3 Write engine: the definite two-state rule (design decision 3) —
  accept writes `<license>`/`@GROUP` and removes the opposite `-`-form for
  the same atom; decline writes the `-`-form and removes the accepted form;
  `already_present` when the target state is already recorded; line surgery
  preserving comments, blank lines, and other atoms verbatim; consolidation
  of scattered same-atom records into the canonical
  `package.license/<category>` file with `consolidated_from` provenance; one
  atomic tempfile+`os.replace` write per touched file under a single
  module-lock hold; idempotent under retry. Unit-test with `tmp_path` and an
  injected validator: accept-over-decline flips the record, decline-over-
  accept flips it, the round trip converges, `already_present`, scattered
  merge, and an injected mid-write failure leaving per-file state
  consistent. Verify: the new unit tests pass.

- [x] 2.4 Migration machinery reusing `config_files.py` (design decision 1):
  the file→directory conversion on first write, crash-safe with the hidden
  temporary backup and orphan recovery; reads never migrate. Unit-test with
  failures injected at each step: the backup survives, and recovery completes
  or restores the original. Verify: the new unit tests pass.

- [x] 2.5 Repository discovery: resolve the configured repositories and
  merge each one's `licenses/` directory (license names) and
  `profiles/license_groups` definitions (groups, unioning same-named groups)
  plus the optional `/etc/portage/license_groups`, per design decision 4.
  Plain file I/O; unit-test with `tmp_path` repo fixtures: merge across two
  repos, overlapping group union, an absent `licenses/` dir, an empty
  `license_groups` file. Verify: the new unit tests pass.

- [x] 2.6 Status evaluation and group expansion through Portage's machinery
  per spike 1.1(b)/(c) — a pure core with an injected evaluator (unit-tested
  with fakes, no Portage) plus the wiring that imports `portage`; a license
  not in the accepted set is reported `declined`; `show_license_group`
  returns raw merged members and the fully expanded concrete-license list;
  `show_license` reads base-repo-first then overlays (design decision 8).
  Verify: the unit tests pass; the boundary test passes with the module
  listed; `uv run mypy` clean.

## 3. MCP tools and documentation

- [x] 3.1 Create `src/mcp_gentoo/package_licenses.py`, the handler module:
  the shared call-level pipeline (`no_active_session` → `empty_parameter` →
  `invalid_atom` → name validation → migration gate → write) and the four
  write tools `accept_license`, `decline_license`, `accept_license_group`,
  `decline_license_group` (default atom `*/*`, per design decision 9),
  shaping results per design decision 11 (`added`, `already_present`,
  opposite-form removal with file+line provenance, `consolidated_from`);
  `_TOOL_HANDLERS`/`TOOL_NAMES`/`register(server)` following `package_sets`;
  docstrings carrying the atom grammar, the `@`-group form, the `*`/`-*`
  cases, and the full status vocabulary (the single source for prompt
  review); stderr debug logging per operation. Register the module in
  `server.py` and extend `tests/unit/test_server.py`'s expected tool list.
  Unit-test the handler against a faked adapter: accept records, accept-over-
  decline flips, `already_present`, `license_not_found`, `group_not_found`,
  `invalid_atom`, `no_active_session`. Verify: the tests pass; `list_tools()`
  shows the four write tools; `uv run ruff check` and `format --check` clean.

- [x] 3.2 Add the read handlers `list_licenses` (merged inventory with
  binary status), `list_license_groups` (merged groups with members), and
  `list_configured_licenses` (the `package.license` records with an optional
  atom filter, read-only — no migration, no consolidation). Extend the
  handler tuple and the `test_server.py` list. Unit-test: merge across
  repos, `declined` for an unaccepted license, the atom filter forms, and
  "the single-file form leaves the file untouched". Verify: the tests pass;
  `list_tools()` shows all six tools.

- [x] 3.3 Add the show handlers `show_license` (text, base-repo-first,
  `license_not_found`) and `show_license_group` (raw members + expanded
  list, `group_not_found`). Extend the handler tuple and the `test_server.py`
  list. Unit-test: base wins over overlay, overlay supplies a license the
  base lacks, nested group expansion, unknown name refusal. Verify: the
  tests pass; `list_tools()` shows all nine tools.

- [x] 3.4 Write `docs/package-license.md` (the nine tools, parameters, the
  two-state model, the status vocabulary, provenance fields, the group
  `@`-form and `*`/`-*` cases, migration, and the base-repo precedence), add
  it to the `mkdocs.yml` nav after the package-masking page, and add the nine
  tools to `docs/api-reference.md`. Verify: `make doc` builds strict.

## 4. Prompts

- [x] 4.1 Review and update `tests/prompts/`: add
  `groups/package-license.md` (the existing group format) whose `Covers:`
  block names all nine tools, with prompt text exercising accept, decline,
  the accept/decline round trip, group accept/decline, listing, and showing;
  add the five read-only tools (`list_licenses`, `list_license_groups`,
  `list_configured_licenses`, `show_license`, `show_license_group`) to
  `read-only.md`'s `Covers:` list and keep the four write tools out of it.
  Verify: `uv run pytest tests/unit/test_prompt_coverage.py` — no stale
  names, no gaps.

## 5. Integration close-out

- [x] 5.1 Mutation and read integration tests in
  `tests/integration/test_package_licenses.py`, following the suite's pattern
  against an **isolated config root** (`MCP_GENTOO_PORTAGE_CONFIG_ROOT`; the
  real `/etc/portage` is never touched): accept → file contents;
  decline → negated record; the definite-state round trip; list → records
  and merged inventory; show → text and group expansion; single-file
  migration (seed a file, write, assert the split and the backup removal);
  cross-file consolidation; and the error statuses end to end. Verify:
  `uv run pytest tests/integration/test_package_licenses.py` passes; the real
  configuration directory is unchanged after the run.

- [x] 5.2 Status-evaluation integration check against real Portage: a seeded
  `*/* <license>` record surfaces as `accepted` in `list_licenses`, and a
  declined/undefined license reports `declined`, cross-checked against
  `LicenseManager` on the host. Verify: the integration tests pass.

- [x] 5.3 Run the full gate: `make check`. Verify: install, lint, typecheck,
  test-unit, test-integration, and doctor all pass.

## Workflow follow-up

- Regenerate the README tools section between the `tools:start`/`tools:end`
  markers (the nine tools join the Host configuration domain, or a new
  Licenses block, per the regeneration map); verification: manual review that
  the section equals `build_server(...).list_tools()` and the new module
  links to `docs/package-license.md`.
- Archive the change after the project's review requirements are satisfied
  (the archive lifecycle commits and pushes per `openspec/config.yaml`).
- Verify the archived result (`openspec show add-package-license`, spec sync
  into `openspec/specs/package-license/`).