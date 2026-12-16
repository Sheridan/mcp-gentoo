# Proposal

## Why

Per-package environment overrides — `/etc/portage/env/<name>` (a make.conf
fragment) mapped from package atoms by `/etc/portage/package.env` — are Portage's
finest-grained build tuning. Before any tooling existed, a client could not see
what the host carries: which env files are defined, which atoms are mapped to
them, which mappings are dangling, and which atoms a given env applies to. This
change adds the read side of the `package-env` capability — visibility only, no
mutation — so a client can answer "what is configured?" and "what does this env
apply to?" before any write tool exists. The write tools, the
`inspect_package` `envs` field, and the `search_packages` `scope='env'` follow
as separate changes; the spike this read side rests on (trap 62) and the
adapter/handler structure it establishes are shared by all of them.

## What Changes

- New capability `package-env` with two read-only tools:
  - `list_configured_envs(atom=None)` — overview of both sides: the env files
    under `/etc/portage/env` (path, referencing atoms, orphan flag) and the
    `package.env` records (atom → env names, provenance file+line), flagging
    dangling records that name a missing env file.
  - `inspect_env(env)` — the exact-match mirror of `inspect_package`: the env
    file path and status, and every config atom referencing it with provenance
    and that atom's full env list.
- New adapter module `portage_env.py` (the sanctioned Portage-access boundary,
  ADR 0028) and handler module `package_env.py` (the `package_keywords`
  pattern: thin handler, decisions in the adapter), registered in `server.py`.
  This change creates both modules and the `config_files`-based read core; the
  write change extends `portage_env.py` with the mutators.
- Boundary sanction: `portage_env.py` joins `ADAPTER_FILES` in
  `test_portage_boundary.py`, plus an env-path write audit (only `portage_env.py`
  references `package.env` / `/etc/portage/env`) — the read side establishes the
  boundary the write change operates inside.
- The validator binds the `package.env` loader grammar less USE brackets
  (design decision, trap 62): the read tools use it to judge the atom filter,
  and the write tools will reuse it.

This change introduces spec-level behavior (a new capability, new read tools).
It is not pure tooling.

## Capabilities

### New Capabilities

- `package-env`: Management of the host's per-package environment overrides.
  This change establishes the capability's read side — listing the env files and
  `package.env` records the configuration carries (with dangling and orphan
  detection) and the exact-match reverse lookup of one env. Follows the
  `package-keywords` / `package-masking` conventions: one configuration record
  per atom, single-file-to-directory migration awareness, read-only listing. The
  write side (assigning and withdrawing env mappings) is a separate change that
  modifies this capability.

### Modified Capabilities

(none — the `inspect_package` `envs` field and the `search_packages`
`scope='env'` are separate changes.)

## Impact

- **New code**: `src/mcp_gentoo/portage_env.py` (adapter read core),
  `src/mcp_gentoo/package_env.py` (handler, read tools), registered in
  `server.py`.
- **Portage access**: the adapter scans `/etc/portage/package.env` and lists
  `/etc/portage/env` through the shared `config_files.py` machinery under
  `MCP_GENTOO_PORTAGE_CONFIG_ROOT`; the validator binds the loader grammar via a
  lazy `portage.dep.Atom` import (ADR 0003).
- **Conventions**: logging through the project's stderr setup; ruff T20; mypy
  strict; unit tests independent of Gentoo (fakes), integration tests with real
  Portage under an isolated config root.
- **Docs**: a new `docs/package-env.md` capability page (read tools) and the
  README tools section between the `tools:start`/`tools:end` markers; the
  `package.env` loader facts are recorded in `docs/portage-api-traps.md` (trap
  62, already landed).
- **Tests**: `tests/prompts/` review task per the project rule (new tools change
  the prompt surface), verified by `tests/unit/test_prompt_coverage.py`; README
  tools-section regeneration task; boundary sanction in
  `tests/unit/test_portage_boundary.py`.
- **Environment constraints**: verified during the change's spike (trap 62) —
  `package.env` loads through `grabdict_package` (which merges a same-atom record
  across files), env names are relative to `/etc/portage/env`, a record naming a
  missing file is only a silent Portage warning, and the loader keeps USE-bracket
  atoms (`allow_use` defaults True).