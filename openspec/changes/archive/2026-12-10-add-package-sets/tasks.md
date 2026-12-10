# Tasks

## 1. Boundary audit, ADR, and the adapter read side

- [x] 1.1 Update `tests/unit/test_portage_boundary.py`: replace the single
  `ADAPTER_FILE = "portage_read.py"` pin with a sanctioned set
  `{portage_read.py, portage_sets.py}` and reword the docstring/failure
  message accordingly (design decision 2). Verify:
  `uv run pytest tests/unit/test_portage_boundary.py` — all tests pass
  before the second adapter exists yet.
- [x] 1.2 Write `docs/adr/0009-sets-write-boundary.md`: set-management
  writes go through direct atomic file I/O inside the typed facade and set
  reads through `portage._sets.load_default_config` — not the emerge
  subprocess, which cannot express set creation or deletion, and set files
  are configuration data, not merge orchestration (the ADR 0003/0007
  concern). Add the ADR to the `mkdocs.yml` nav after 0008. Verify:
  `make doc` builds strict and lists ADR 0009.
- [x] 1.3 Create `src/mcp_gentoo/portage_sets.py` — types and enumeration:
  `SetStatus`/`SetKind`/`RejectionReason` enums, `SetEntry` and the
  mutation-result dataclasses (design decision 7); `list_sets()` importing
  `_PORTAGE_LOCK` from `portage_read` and, under it, building
  `portage.create_trees(config_root="/", env=dict(os.environ))`, taking the
  root-level trees (`trees["/"]`), calling `load_default_config`,
  classifying `creator == "usersets"` → `user` else `system` (design
  decision 3), sorting by name, and logging `SetConfig.errors` at WARNING
  (design decision 7). Unit-test the pure classification/assembly with
  fake registry rows — no Portage import in unit tests. Verify: new unit
  tests pass; `uv run mypy` clean on the new module;
  `uv run pytest tests/unit/test_portage_boundary.py` still passes.
- [x] 1.4 Integration test for the read side in
  `tests/integration/test_package_sets.py`: against the real host,
  `list_sets` reports `world`, `system`, and `security` as `system`,
  entries are sorted by name, every kind is `system` or `user`, and the
  call succeeds with no `/etc/portage/sets` directory present. Verify:
  `uv run pytest tests/integration/test_package_sets.py` passes on the
  target host.
- [x] 1.5 Append the read-side Portage traps to
  `docs/portage-api-traps.md` (next free trap numbers):
  `load_default_config` demands the root-level trees dict from
  `create_trees` (`trees["/"]`, keyed `porttree`/`vartree`/`bintree`);
  `creator` is the sets.conf section name; a duplicate set name only lands
  in `SetConfig.errors` and `psets.update()` lets the later definition
  shadow the earlier. Verify: `make doc` builds strict.

## 2. Mutation core (pure file logic, no Portage)

- [x] 2.1 Implement the set-name grammar and collision predicates in
  `portage_sets.py`: reject empty, `/`, `..` components, leading `@`,
  leading `.`, trailing `~`, and `.metadata` suffix as `invalid_set_name`
  with a reason naming the rule; accept dotted names (design decision 6).
  Unit-test every rejection form and the acceptance forms. Verify: the new
  unit tests pass.
- [x] 2.2 Implement the file operations with an injected atom validator:
  create (make the usersets directory when absent, write an empty file,
  refuse when a filesystem entry already exists at the path), delete, add
  (append member lines; `already_in_set` on an exact trimmed match; input
  deduped keeping first occurrence), remove (delete every matching member
  line; `not_in_set` when none); non-member lines — comments, blanks,
  `@`-references, repository atoms, unparseable lines — preserved
  byte-for-byte; no rewrite when nothing applied; atomic write via tempfile
  + `os.replace` in the same directory (design decision 5). Unit-test all
  of it against `tmp_path` with a fake validator. Verify: the new unit
  tests pass, including "rejected name creates no file" and
  "nothing applied leaves the file untouched".
- [x] 2.3 Implement the mutation entry points `create_set`, `delete_set`,
  `add_to_set`, `remove_from_set`: under one `_PORTAGE_LOCK` hold build the
  registry, resolve the name (`set_not_found`, `system_set`, `set_exists` for
  registry or filesystem collisions), and run the file operation; atoms are
  validated through the **lock-free** `portage_read._build_atom_validator()`
  closure (design decision 4 — calling the locking `is_valid_atom` under the
  non-reentrant lock would self-deadlock), returning the typed result with
  `applied`/`rejected` per-atom reasons. Unit-test with the registry builder
  and validator monkeypatched. Verify: unit suite green; the registry builder
  is observed called exactly once per mutation; no deadlock under the real
  lock.
- [x] 2.4 Append the mutation-side traps to `docs/portage-api-traps.md`:
  `EditablePackageSet.add()` silently parks invalid atoms in `_nonatoms`
  instead of raising (why the facade validates first); the `usersets`
  `multiBuilder` skips dotfiles, `~`-suffixed, and `.metadata` files and
  names a set by its full relative filename. Verify: `make doc` builds
  strict.

## 3. MCP tools and documentation

- [x] 3.1 Create `src/mcp_gentoo/package_sets.py` — the handler module:
  five handlers (`list_sets`, `create_set`, `delete_set`, `add_to_set`,
  `remove_from_set`) shaping adapter results into the JSON contract of
  design decision 8, with `_TOOL_HANDLERS`, `TOOL_NAMES`, and
  `register(server)` following the `use_flags.py` pattern (docstrings are
  the client-facing descriptions). Unit-test handlers against a faked
  adapter (the `monkeypatch.setattr` pattern): happy paths plus
  `set_not_found`, `system_set`, `set_exists`, `invalid_set_name`, and a
  partial-application result carrying both `applied` and `rejected`
  reasons. Verify: unit tests pass; `TOOL_NAMES` equals the five spec
  names; `uv run ruff check` and `format --check` clean.
- [x] 3.2 Register the module in `server.py`'s `build_server` (with the
  registration list in its docstring updated) and extend
  `tests/unit/test_server.py`'s expected tool list with
  `package_sets.TOOL_NAMES`. Verify: `uv run pytest tests/unit` passes and
  `list_tools()` shows the five new tools alongside the existing ones.
- [x] 3.3 Write `docs/package-sets.md` (tools, parameters, statuses,
  per-atom reasons, the system/user classification, an example session),
  add it to the `mkdocs.yml` nav after "USE flags", and add the five tools
  to `docs/api-reference.md`. Verify: `make doc` builds strict.

## 4. Integration close-out

- [x] 4.1 Spike the isolated user-sets directory (design risk 2): under a
  throwaway script in `trash/`, run `create_trees`/`load_default_config`
  with `PORTAGE_CONFIGROOT` pointed at a tmp directory (trailing-slash
  normalization included) and confirm a set file created there resolves to
  the usersets directory and is classified `user`. Verify: the script
  prints the resolved directory and recognizes the test set; the outcome
  selects the path for 4.2 (isolated root, or fallback F below).
  *Outcome:* `trash/spike_sets_isolation.py` confirmed isolation works at
  the Portage level (`create_trees(config_root=tmp)` normalizes
  `PORTAGE_CONFIGROOT` to a trailing slash and a seeded file is recognized
  as a `user` set under `tmp/etc/portage/sets`). Fallback F was then ruled
  out for real: the integration server runs as a non-root user, so creating
  the real `/etc/portage/sets` raises `PermissionError`. The user chose the
  isolated route — the set adapter now reads its config root from
  `MCP_GENTOO_PORTAGE_CONFIG_ROOT` (default `/`), and 4.2 points it at a tmp
  directory.
- [x] 4.2 Mutation end-to-end integration tests in
  `tests/integration/test_package_sets.py`, following the suite's
  existing pattern: create → `list_sets` shows kind `user` → `add_to_set`
  with a mixed valid/invalid list → membership reflects exactly the valid
  atoms → `remove_from_set` → `delete_set` → gone from `list_sets`;
  system-set mutations rejected `system_set`; collision/grammar refusal;
  missing-set reporting. The tests run against an **isolated config root**:
  an `isolated` fixture sets `MCP_GENTOO_PORTAGE_CONFIG_ROOT` to a tmp
  directory the server subprocess inherits, so the real registry and
  file-edit path are exercised without touching `/etc/portage/sets` (design
  risk 2; fallback F rejected — it needs root). Verify:
  `uv run pytest tests/integration/test_package_sets.py` passes; the real
  `/etc/portage/sets` is never created (confirmed: still absent after a run).
- [x] 4.3 Run the full gate: `make check`. Verify: install, lint,
  typecheck, test-unit, test-integration, and doctor all pass.

## 5. get_set — membership read (added after the mutation core landed)

- [x] 5.1 Implement `get_set()` in `portage_sets.py` (design decision 10):
  a `GetSetStatus` enum (`found`, `set_not_found`) and a
  `SetMembershipResult` dataclass (status, set, kind, `atoms` page, `total`,
  `offset`, `limit`, `reason`); resolve the name in the registry
  (`set_not_found` when absent), read the **resolved** membership through
  `SetConfig.getSetAtoms(name)`, stringify the `Atom` objects (they do not
  order with `<`), sort deterministically, and paginate
  `offset`/`limit`/`total` (default limit 512). Pure page-assembly core
  (sorted list + offset/limit → page + total) plus the Portage wiring.
  Unit-test the page assembly with a fake membership and the wiring with a
  monkeypatched registry — no Portage in unit tests. Verify: unit tests pass;
  `uv run mypy` clean.
- [x] 5.2 Add `handle_get_set(name, offset=0, limit=512)` to
  `package_sets.py` and `("get_set", handle_get_set)` to `_TOOL_HANDLERS` /
  `TOOL_NAMES` (the existing `register` and `server.py` pick it up with no
  further wiring). Update the pinned tool list in
  `tests/integration/test_package_inspection.py` and the package-set schema
  test in `tests/unit/test_server.py` for the sixth tool. Unit-test the
  handler shape (`status`/`set`/`kind`/`atoms`/`total`/`offset`/`limit`) and
  that `offset`/`limit` reach the adapter. Verify: `uv run pytest tests/unit`
  passes; `list_tools()` shows six package-set tools.
- [x] 5.3 Integration tests for `get_set` in
  `tests/integration/test_package_sets.py`: real host — `world` resolves to a
  non-empty membership (not its empty literal body) and `system`/`installed`
  list with kind `system`; isolated user set — membership matches the file,
  pagination slices the sorted list with a correct `total`, and an unknown
  name reports `set_not_found`. Verify:
  `uv run pytest tests/integration/test_package_sets.py` passes.
- [x] 5.4 Add the `get_set` section to `docs/package-sets.md` (tools-table
  row, result shape, statuses, pagination, resolved-membership semantics —
  `world` shows its resolved members, not zero). Verify: `make doc` builds
  strict.
- [x] 5.5 Re-run the full gate: `make check`. Verify: install, lint,
  typecheck, test-unit, test-integration, and doctor all pass.

## Workflow follow-up

- Archive the change after the project's review requirements are satisfied.
- Verify the archived result (`openspec show add-package-sets`, spec sync
  into `openspec/specs/package-sets/`).