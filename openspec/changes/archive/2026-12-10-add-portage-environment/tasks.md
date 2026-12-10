# Tasks

## 1. Adapter: the environment read in `portage_read.py`

- [x] 1.1 Add the environment types and the pure scope/attribution core to
  `src/mcp_gentoo/portage_read.py`: `EnvironmentSource` StrEnum (labels
  `make.conf`, `make.globals`, `profile`, `/etc/env.d`, `computed by portage`),
  `EnvironmentVariable` frozen slots dataclass, `_EXCLUDED_VARIABLES`
  denylist constant, `_FILE_LAYERS` (the five reportable file layers — never
  `repo`/`pkg`/`pkginternal`), and `_assemble_environment()` applying design
  decisions 1-2 (file layers + injected, minus copied-environment keys, minus
  the denylist; sources deduplicated and in merge order; `computed by portage`
  only when no file layer mentions the variable). Verify: unit tests in
  `tests/unit/test_portage_read.py` cover every rule — file-layer variable
  reported with its layer; injected-only variable reported with the single
  computed source; copied-env key excluded; env+file key reported with the file
  source; `PORTAGE_REPOSITORIES` excluded; empty value reported; `defaults` +
  `features` deduplicate to one `profile` source; source order is
  `/etc/env.d` → `profile` → `make.globals` → `make.conf`; echoed injected key
  gains no computed source; result sorted by name; `_FILE_LAYERS` excludes the
  package-context layers — and `make test-unit` passes.
- [x] 1.2 Add the public `get_environment()` to `portage_read.py`: under
  `_PORTAGE_LOCK`, build settings through the existing `_build_settings()`,
  extract plain data (merged name→value mapping via `keys()` membership +
  `.get()` only — never `settings[var]`, never `mygcfg`; per-layer name sets
  for `_FILE_LAYERS`; the injected key set; the process-environment key set),
  call `_assemble_environment()`, return sorted entries. Verify:
  `make lint typecheck` passes and `make test-unit` stays green (the boundary
  audit test still passes; builder behaviour is exercised by the integration
  group below).
- [x] 1.3 Record the two API facts in `docs/portage-api-traps.md` as traps 17
  and 18: indexing settings for a possibly-absent key raises `NameError`
  inside Portage's KeyError-warning path (example: `EMERGE_DEFAULT_OPTS`,
  absent on the target host), and the deprecated `settings.mygcfg` crashes the
  same way; the call-site rule is `.get()`/`keys()`-only reads. Verify:
  `make doc` builds without errors and the new traps follow the existing
  numbered format.

## 2. Tool module and registration

- [x] 2.1 Create `src/mcp_gentoo/portage_environment.py`:
  `handle_get_portage_environment()` shaping `{"variables": [{"name", "value",
  "sources"}, ...]}` (raw values, empty values passed through, sources as
  strings), `TOOL_NAME = "get_portage_environment"`, and `register()` following
  the `package_sets.py` pattern; the handler docstring is the client-facing
  description. Verify: new `tests/unit/test_portage_environment.py` with a
  faked `get_environment` covers the payload shape, empty-value pass-through,
  sort order, and a debug log line — `make test-unit` passes.
- [x] 2.2 Register the tool in `build_server` (`src/mcp_gentoo/server.py`),
  update the module docstring's tool inventory, and extend
  `tests/unit/test_server.py`: the registered-tools list gains
  `portage_environment.TOOL_NAME`, and the tool schema has no parameters and
  hides no injected context (matching the existing schema tests). Verify:
  `make test-unit` passes with the extended assertions.

## 3. Integration coverage

- [x] 3.1 Add `tests/integration/test_portage_environment.py` against real
  Portage: the report is non-empty with unique, name-sorted entries and every
  entry carries a string value and non-empty sources; building settings
  directly in the test as an independent oracle — `PORTAGE_REPOSITORIES` is in
  the merged settings (on the target host) and absent from the report;
  `PORTAGE_CONFIGROOT` is reported with `computed by portage` among its sources
  when no file layer defines it; an `os.environ` key absent from every file
  layer is absent from the report; two consecutive calls return equal results
  (no caching, stable reads). Verify: `make test-integration` passes.

## 4. Final check

- [x] 4.1 Run `make check` end to end. Expected outcome: install, lint,
  typecheck, test-unit, test-integration, and doctor all pass with the new
  tool registered.

## Workflow follow-up

- Archive the change after the project's review requirements are satisfied.
- Verify the archived result.