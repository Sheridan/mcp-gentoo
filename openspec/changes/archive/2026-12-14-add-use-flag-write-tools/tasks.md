# Tasks

Environment guardrail (ADR 0014): the development machine is a live Gentoo
system. The host runs the unit suite (`make check`, no Portage) and read-only
probes only; every test that writes configuration, and the whole integration
suite (`make qemu_test`), runs in the QEMU VM on its disposable overlay —
tests can never corrupt the installed system. Nothing in this change touches
the live `/etc/portage` from the host.

## 1. Spike: pin the Portage mechanics

- [x] 1.1 Host-side, read-only probes against real Portage 3.0.83 (throwaway
  script under `trash/`; fixture files under `trash/`; no write anywhere
  outside `trash/`, never the live `/etc/portage`): (a) the exact atom grammar
  the `package.use` loader accepts (`grabdict_package` with `allow_use=False,
  allow_wildcard=True, allow_repo=True, allow_build_id=True` — plain CPVs,
  `=pinned`, operator forms, slot suffixes, `::repo`, build-id) and which
  lines it ignores; (b) USE_EXPAND classification through `portage_read` —
  variable names from the `USE_EXPAND` setting (a read-only settings snapshot,
  the daemon's per-call pattern) and prefix matching for value flags,
  including undocumented values. Record the findings as the next free trap
  numbers in `docs/portage-api-traps.md`. Verify: the traps doc updated and
  `make doc` builds strict; script output preserved under `trash/`.

- [x] 1.2 QEMU-guest spike for the `make.conf` write mechanics — the half of
  the spike that writes, so it runs only in the VM (disposable overlay,
  reached via `make qemu_ssh`; ADR 0014): a throwaway script under a fixture
  config root appends `USE="${USE} <flag>"` to a `make.conf` without a `USE`
  line and reads back the settings snapshot — the USE keeps the profile flags
  and gains the new one, while a bare `USE="<flag>"` append drops them
  (confirming the destructive case); and a consolidated multi-assignment
  fixture (external reference + `${USE}` accumulation lines) yields a snapshot
  USE equal to the pre-consolidation form. Append the findings to
  `docs/portage-api-traps.md` and mark the design.md open questions they
  answer. Verify: script output preserved under `trash/` (host side); traps
  doc updated and `make doc` builds strict.

## 2. Family adapter: package.use semantics

- [x] 2.1 Scaffold `src/mcp_gentoo/portage_use_flags.py`: typed result
  dataclasses (status vocabulary including `use_expand_unsupported` and
  `make_conf_ambiguous`, per-package applied/rejected detail, consolidation
  provenance) and config-root resolution from `MCP_GENTOO_PORTAGE_CONFIG_ROOT`
  (the `config_files.py` precedent); reuse the shared scanner, input judge,
  and migration; promote the `_FilePlan`/`_render_file`/`_write_atomic`
  pattern out of `config_files.py` private scope for the make.conf writer
  (design decision 10). Unit-test against `tmp_path` with no Portage:
  directory and single-file forms, arbitrary file names (`_llvm_slots`-style),
  comments, provenance fields. Verify: the new unit tests pass;
  `uv run mypy` clean; `tests/unit/test_portage_boundary.py` still passes (no
  portage import yet).

- [x] 2.2 Validation layer: the flag grammar (PMS names; leading `-` refused
  — `invalid_flag` with the direction instruction), USE_EXPAND classification
  reusing `portage_read` (variable names refused in both modes and value flags
  refused in global mode — `use_expand_unsupported`, call-level),
  `empty_parameter` rejection naming the empty parameter, per-package atom
  validation via the lock-free injected-validator pattern bound to the
  loader grammar pinned by 1.1(a) — this lands the module's first lazy
  `portage` import, so `tests/unit/test_portage_boundary.py` sanctions
  `portage_use_flags.py` here —, `category_wildcard_unsupported` routing for
  `cat/*` and `*/*`, and duplicate-flag dedup. Unit-test every accepted and
  refused form. Verify: the new unit tests pass.

- [x] 2.3 Per-package write engine implementing the normalization invariant
  (design decision 11): `flag_on` guarantees `flag` (replacing a `-flag`
  occurrence), `flag_off` guarantees `-flag` (replacing `flag`), `flag_rm`
  removes both forms — an emptied record is removed and an unmentioned atom is
  `not_found`; consolidation of exact-atom records into
  `package.use/<category>` with `consolidated_from` provenance; the
  `covered_by_wildcard` gate when a covering wildcard mentions the flag in
  either form (wildcard records never consolidated or moved); single-file →
  directory migration through `ensure_directory_form` with
  `migration_blocked_by_wildcards`; partial application across atoms; atomic
  writes. Verify: unit tests with `tmp_path` fakes cover every status and the
  invariant that no contradicting token survives a successful call.

- [x] 2.4 Integration coverage (`tests/integration/test_package_use_flags.py`,
  real Portage in the QEMU VM via `make qemu_test` — the single integration
  tier, ADR 0014; never on the host, which is a live system): write with
  `flag_on`/`flag_off`/`flag_rm` and read the tokens back through the
  settings/UseManager path; the wildcard gate against a fixture mirroring the
  host's `dev-qt/* widgets` record; single-file `package.use` migration; a
  USE_EXPAND value-flag record parsing to the identical token as the
  colon-prefixed form; and the make.conf side — a host-shaped multi-assignment
  fixture (section comments, an external reference like `${CPU_FLAGS_X86}`,
  `${USE}` accumulation lines) consolidated by a global write, with the
  settings snapshot's USE proven **equal before and after** consolidation
  (mechanics pinned by 1.2). Verify: `make qemu_test` passes in the VM; any
  grammar or equality mismatch updates the traps doc and the 2.2/3.1
  implementation.

## 3. The make.conf writer and its boundary

- [x] 3.1 Implement `src/mcp_gentoo/portage_make_conf.py` — the single module
  that opens `make.conf` for writing: line-level scanner for flat `USE`
  assignments (`export`-tolerant), refusal of a separate `/etc/make.conf`
  sibling, the conservative value allowlist (`"..."`, `'...'`, bare word;
  `${...}` kept raw), and `source`-statement detection; the consolidation
  engine per design decision 4 — ordered concatenation keeping literal tokens
  and external references (`${CPU_FLAGS_X86}`) verbatim, first-assignment
  `${USE}` kept, later self-references dropped, comments preserved as-is,
  crash-safe hidden-backup-until-verified conversion, and the refusal checks
  (referenced variable assigned between or after the `USE` assignments;
  non-`USE` line between assignments referencing `${USE}`) — every refusal
  `make_conf_ambiguous`, file untouched; in-place editing of the canonical
  assignment; the `USE="${USE} ..."` append only when no assignment exists.
  Unit-test with `tmp_path` fakes on host-shaped fixtures (multi-assignment
  make.conf with section comments and an external reference): byte-preservation
  of untouched lines, consolidation output and token order, external-reference
  and comment survival, self-reference removal, in-place replacement,
  zero-assignment append, every refusal case, and the counterexample fixture
  (variable reassigned between `USE` lines). Verify: the new unit tests pass;
  `uv run ruff` and `uv run mypy` clean.

- [x] 3.2 Wire global mode into the adapter: `packages`-omitted calls route to
  the make.conf writer; `flag_rm` reports `not_found` with the other-layer
  reason (design decision 8); the global response carries the file, the
  per-flag token outcomes, and the resulting `USE` lines. Verify: unit tests
  for the global statuses (`ok`, `empty_parameter`, `invalid_flag`,
  `use_expand_unsupported`, `make_conf_ambiguous`, `not_found`) pass with a
  fake writer; `uv run mypy` clean.

- [x] 3.3 Write `docs/adr/0017-make-conf-write-boundary.md`: the make.conf
  write boundary, the permitted-tool list (initially exactly `flag_on`,
  `flag_off`, `flag_rm` in global mode), the canonical single-`USE`-assignment
  form with its consolidation rules and refusals, the single-writer-module
  rule and its audit test, with the ADR 0009 precedent and the
  `${USE}`-append and consolidation evidence from the proposal. Verify:
  `make doc` builds strict; the ADR is short, numbered, and English per the
  docs conventions.

- [x] 3.4 Extend the boundary audit (`tests/unit/test_portage_boundary.py` or
  a sibling audit test): fail when any module other than `portage_make_conf.py`
  opens `make.conf` for writing, and sanction the new adapter files per the
  design. Verify: the audit passes on the tree and fails on a deliberately
  planted violation (observed during development, not left in the tree).

## 4. Tools and registration

- [x] 4.1 Implement the thin handler module `src/mcp_gentoo/package_use_flags.py`:
  `flag_on`/`flag_off`/`flag_rm` shaping adapter results into the family
  contract (uniform `applied`/`rejected` present even on call-level refusals;
  the global shape per 3.2), debug log entries like the families, and
  docstrings that are the client-facing descriptions — flag grammar and the
  no-leading-`-` rule, on/off/rm semantics, the USE_EXPAND policy, the
  `not_found` layer explanation, the canonical single-`USE`-assignment form
  with the consolidation behavior and refusal statuses (global mode), and the
  force/mask precedence statement (design decision 9). No `portage` import. Verify: unit tests against a fake
  adapter pass for tool names, docstring conventions, and response shapes;
  `tests/unit/test_portage_boundary.py` passes.

- [x] 4.2 Register the three tools in `server.py` following the
  `package_keywords` registration pattern (handler docstrings as descriptions,
  `TOOL_NAMES` exported). Verify: the server tool-listing test shows
  `flag_on`, `flag_off`, `flag_rm`; `make check` is green up to this point.

## 5. Docs and prompts

- [x] 5.1 Add the docs page `docs/package-use-flags.md` (tools table,
  parameters, on/off/rm semantics, USE_EXPAND policy, the make.conf mechanics
  — canonical single-assignment form, consolidation, refusal statuses — the
  documented force/mask boundary, status vocabulary), the mkdocs nav entry,
  and the api-reference entry. The README tool table is deferred to a
  separate change by maintainer decision (the table itself is the TODO.md
  item — it does not exist yet). Verify: `make doc` builds strict; the
  documented names and arguments match the registered tools (cross-check
  against `TOOL_NAMES` and the handler signatures).

- [x] 5.2 Review and update `tests/prompts/` — the Covers blocks and the
  prompt text that exercises the three new tools (required: the change adds
  MCP tools). Verify: `tests/unit/test_prompt_coverage.py` passes.

## 6. Final integration check

- [x] 6.1 Final verification, split per ADR 0014: `make check` (lint, format,
  mypy strict, unit suite) green on the host — no integration or write tests
  on the host, which is a live system; `make qemu_test` green in the QEMU VM,
  including the 2.4 integration pass. Verify: `make check` exits 0 on the
  host; `make qemu_test` exits 0; `make doctor` clean.

## Workflow follow-up

- Archive the change after the project's review requirements are satisfied
  (the lifecycle then runs commit-and-push automatically).
- Record the new tools in TODO.md-adjacent tracking only if the maintainer
  keeps a separate wishlist.