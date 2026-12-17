# Proposal

## Why

Direct package management is complete except for dependency cleaning: the
README carries an under-development block that reserves depclean as the last
unlanded piece, and the removal capability explicitly scoped `emerge
--depclean` out as "a separate capability, if ever wanted" (ADR 0025,
`add-package-removal` design). Hosts accumulate packages the dependency
graph no longer needs — superseded slots, orphaned build dependencies — and
without a depclean tool the operator runs `emerge --depclean` by hand:
outside the server, ungated, unjournaled, and invisible to the LLM client.

## What Changes

- New capability `package-depclean` with three tools on the removal
  capability's two-phase contract (ADR 0025): `depclean_check` starts an
  asynchronous `emerge --depclean --pretend` run (the planner); `depclean`
  removes the set the latest check record covers via `emerge --unmerge` (the
  executor — it takes **no package arguments**: depclean is a global
  operation whose target set the resolver computes, not a list the operator
  provides); `depclean_status` is the pollable window for both phases,
  including the leftover-file diff after the unmerge.
- New `RunKind.DEP CLEAN` in the run model: the pretend phase maps to
  `--depclean --pretend` (no `--verbose` — verified on the stand:
  verbosity only adds a keep-reason dump for every installed package,
  trap 70), the real phase to the existing `--unmerge` argv branch and
  its verified marker set.
- New registry module `package_depclean.py` registered in `server.py`; new
  docs page `docs/package-depclean.md` and ADR 0030 recording the contract;
  new prompt group in `tests/prompts/`.
- README: the under-development status block is removed per its own rule
  ("removed once that tool lands"), and the tools catalog section is
  regenerated with the new module's row.
- Spec deltas: `package-installation` (the shared-slot enumeration and the
  jobs-gate exemption cover depclean runs; the pretend session exemption is
  scoped to the installation start tool) and `session-history` (a new
  requirement covering a planning call that returns before its work
  completes: recorded unfinished at start, finalized exactly once by the
  worker at the run's end).

This change introduces spec-level behavior — it is not pure tooling;
`skip_specs` does not apply.

## Capabilities

### New Capabilities

- `package-depclean`: the two-phase dependency-cleaning lifecycle — an
  asynchronous pretend planner that journals the resolver's removal set with
  per-package file snapshots, a gated global `depclean` that unmerges exactly
  that set, and a status window reporting both phases and the leftover files.

### Modified Capabilities

- `package-installation`: "One active run at a time" — the single run slot
  enumeration gains depclean runs; "Host emerge-level parallelism refuses the
  start" — the exemption clause gains depclean runs (unmerge compiles
  nothing, pretend compiles nothing); "Real starts require an active
  session" — the pretend session exemption is scoped to the installation
  start tool, and the depclean check is named as the exception among planner
  runs (its journal record feeds the `depclean` gate).
- `session-history`: new requirement — a planning call that returns before
  its work completes (the depclean check) is recorded unfinished with its
  immediate result, and its worker finalizes the record exactly once at the
  run's end with the full decision snapshot; the synchronous planning-call
  rule is unchanged.

## Impact

- Code: new `src/mcp_gentoo/package_depclean.py`; `install_state.py`
  (`RunKind.DEP CLEAN`); `install_runner.py` (argv mapping for both phases,
  removal-list parsing — the classic block grammar shared with the unmerge
  output plus depclean's own summary block, traps 69–70 — and runner
  finalization carrying the file snapshot); `server.py` (registration).
- Docs: `docs/package-depclean.md`, `docs/adr/0030-*.md`, mkdocs nav entry;
  README status block removed and tools catalog regenerated.
- Prompts: new `tests/prompts/groups/package-depclean.md` with its `Covers:`
  block; verification via `tests/unit/test_prompt_coverage.py`.
- Packaging: no ebuild change — the wheel picks the new module up through
  distutils and `dodoc -r docs` places the new page automatically.
- Conventions touched: Portage access (the runs stay subprocesses per the
  ADR 0003 API-vs-subprocess split — verified: depclean has no typed public
  API, its implementation lives in the private `_emerge` package); logging
  (the new module logs through the existing setup, no new convention);
  packaging and deployment (no change, per above); no secrets, no
  configuration changes.
- Environment constraints verified against the host rather than assumed
  (dev host, Portage 3.0.83): `emerge --depclean` aborts on set-configuration
  errors (observed on this host: a broken user set — `Aborting due to set
  configuration errors`), a refusal class the check must surface raw; full
  depgraph resolution took 5.69 s on the small QEMU VM
  (`timing-vm-world.log` fixture) — minutes are possible on a large host,
  which is why the check is asynchronous; the stand verification
  (tasks 1.1–1.6, fixtures d1–d11, traps 69–74) pinned the planner's
  real shape: depclean pretend prints no merge-list entries at all — the
  classic removal block and depclean's own summary block are the
  contract; two abort classes (set-configuration errors, unresolved
  dependencies after tree drift) exit 1 before any removal list; the
  bdeps default already accounts for build dependencies; and world
  membership beats `package.provided`, contra the preamble's claim.