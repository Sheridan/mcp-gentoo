# Proposal

## Why

The TODO item «Deep, newuse не только для сетов»: the `--deep`/`--newuse`/
`--changed-use` update semantics exist only for set updates
(`install_updates`), so a caller cannot rebuild or upgrade specific atoms
with them — the classic `-uDN <atom>` workflow has no tool. Exploring the
fix exposed a structural issue: three tools cover one mechanism
(`install_packages`, `install_updates`, `list_packages_updates`), and
`list_packages_updates` is a near-duplicate of `install_updates(pretend=True)`
— its recorded rationale (design decision 18 of `add-package-installation`:
the action tool defaulted narrow, the query tool compensated with canonical
defaults) no longer holds now that the base behavior is a deliberate product
decision: **plain install, flags chosen explicitly by the caller**.

This change introduces spec-level behavior (not `skip_specs`): the delta
spec for `package-installation` accompanies it. The environment constraints
below were verified against the target host (Gentoo, Portage 3.0.83, live
`--pretend` runs plus Portage source reading), not assumed; the evidence
table lives in design.md.

## What Changes

- `install_packages` becomes the single start tool: it accepts **targets** —
  bare atoms (query-conventions grammar, `invalid_atom`) and `@`-prefixed
  sets (host set names, `invalid_set`); mixed lists are allowed. New typed
  flags: `update`, `deep`, `newuse`, `changed_use`, `with_bdeps`,
  `emptytree` (the last operator-gated in the description). The base
  behavior is a plain install — every scope flag defaults false; `pretend`
  remains the planning mode (the runner's `--verbose`-for-pretend invariant
  stands) and its docstring carries the full planning-report contract.
- **BREAKING**: `install_updates` is removed — a set update becomes
  `install_packages(["@world"], update=true, ...)`.
- **BREAKING**: `list_packages_updates` is removed — planning becomes
  `install_packages(..., pretend=true)`. The `read_only_hint=True` planning
  surface goes away with it; `install_status` stays the read-only poll
  window. Migration note for clients is in Impact.
- **BREAKING**: the `atoms` parameter is renamed `targets` (the tool no
  longer accepts atoms only).
- New guard: a set target without `update=true` is refused with
  `update_required` — without it, `emerge --noreplace @set` merges nothing
  and reports a completed run with an empty list, which reads as success.
- Run-kind derivation: `update=true` → `update` kind, otherwise `install`
  kind; the `RunKind` vocabulary and the single-slot model are unchanged.
- `install_status` reports the run's effective flags (the scope used to be
  implicit in the tool's name and defaults).
- New verified Portage traps recorded in `docs/portage-api-traps.md`:
  `--update`/`--newuse`/`--changed-use` imply `--selective`; `--noreplace`
  does not cancel USE-change rebuilds; without `--update` an explicit atom
  resolves to its installed version (`avoid_update`); `--deep` is a no-op
  on the install path; `--newuse` strictly subsumes `--changed-use`.

Out of scope (deferred, recorded in design.md and TODO.md): resolver
diagnostics — `--backtrack=N`, `--verbose-conflicts`, and runner capture
extensions for slot-conflict details and rebuild-cause blocks; any revival
of canonical update defaults.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `package-installation`: the `install_packages` start requirement is
  rewritten for targets, the flag vocabulary, and the plain-install base;
  the `install_updates` start requirement and both `list_packages_updates`
  requirements (start + canonical-scope defaults) are removed; the flag-mapping
  requirement gains `newuse` and covers the single tool; the status
  requirement gains effective-flag reporting; the session requirement's
  «both start tools» wording follows the single start tool.

## Impact

- **Code**: `src/mcp_gentoo/package_install.py` (unified handler; two
  handlers and their registrations removed; `update_required` refusal;
  flag echo in `started`), `src/mcp_gentoo/install_runner.py`
  (`RunRequest` gains `update` and `newuse`; `build_command` flag assembly
  and the `--noreplace`-under-update rule), `src/mcp_gentoo/install_state.py`
  (`InstallRun` carries the run's flags; `try_begin` records them).
- **MCP surface**: five tools become three (`install_packages`,
  `install_status`, `cancel_install`). Clients calling the removed tools
  must switch to `install_packages` with the flags above; session-journal
  history keeps the old tool names verbatim (records are historical).
  `tests/prompts/` (group scenarios 1/6/7, Covers blocks in `read-only.md`
  and `global.md`) and the README tools catalog are updated per the
  `openspec/config.yaml` rules (SHALL tasks).
- **Docs**: `docs/package-installation.md` (tool sections rewritten: one
  start tool, pretend-as-planning mode, flag interaction matrix);
  `docs/portage-api-traps.md` (the new verified traps); `TODO.md` (the
  «Deep, newuse не только для сетов» item closes; a deferred resolver-
  diagnostics section records the postponed flag work with its evidence).
- **Tests**: unit (handler validation/refusals/defaults/echo,
  `build_command` combinations, `install_state` flag carry, server
  annotations and the pinned tool list), integration (the `list_packages_updates`
  lifecycle test becomes an `install_packages` pretend lifecycle), and
  QEMU-stand re-verification of the new traps and the unified lifecycle.
- **Conventions**: the tool catalog (README `tools:start`/`tools:end`) and
  the prompts review rules are affected, per `openspec/config.yaml`.
  Portage access stays subprocess-only (ADR 0003/0024); logging, packaging,
  deployment, and secrets are untouched.
- **ADR 0024** is not amended — the execution model (single slot, typed
  booleans, fail-fast, subprocess merges) stands; its per-kind flag list is
  historical. Design decision 18 of `add-package-installation` is superseded;
  the supersession and its evidence are recorded in design.md.