# Design

## Context

See proposal.md — Why. The current surface: three installation tools
(`install_packages`, `install_updates`, `list_packages_updates`) over one
run model (ADR 0024: single slot, `emerge` subprocess, fail-fast, typed
boolean flags, runner-side journal finalization). `build_command` maps
`RunKind.INSTALL` to bare atoms and `RunKind.UPDATE` to `--update @set`;
`RunRequest` already carries `deep`/`changed_use`/`with_bdeps`/`emptytree`,
consumed only by the UPDATE branch. `install_status` reports kind, targets,
and pretend — flags are implicit in the tool's name.

Environment constraints, verified against the target host (Gentoo,
Portage 3.0.83 — the version the QEMU stand pins) through live `--pretend`
runs and Portage source reading, not assumed:

| Fact | Evidence |
|---|---|
| `--update`, `--newuse`, `--changed-use` each imply `--selective` (= `--noreplace`) | `_emerge/create_depgraph_params.py:146-155`; man page |
| Without `--update`, an explicit atom resolves to its **installed** version — no upgrade | `avoid_update`, `_emerge/depgraph.py:8503-8507`; live: plain pretend of an installed atom plans `R` of the installed cpv (trap 48 family) |
| `--noreplace` does **not** cancel a USE-change rebuild | live A/B: `--changed-use` and `--noreplace --changed-use` with a forced USE change both plan `R` for the atom and its USE-changed dependencies |
| `--deep` is a no-op on the install path (no `--update`) | live A/B: identical plans with and without it; `--deep` only deepens *update* decisions |
| `--newuse` strictly subsumes `--changed-use` | `_emerge/depgraph.py:3160-3176`: the `newuse` branch computes the IUSE-XOR **unioned with** the same enabled-flags XOR the `changed_use` branch computes; the `elif` is unreachable when `--newuse` is set — both flags together behave as `--newuse` alone |
| USE changes detected among merge nodes switch the resolver to complete-graph mode | `--complete-graph-if-new-use=y` default, `_emerge/depgraph.py:8624-8713` |
| `--verbose-missing-ebuilds` and `--verbose-slot-rebuilds` default **y** | man page; `depgraph.py:5562`, `depgraph.py:11288` |
| The missing-ebuilds warning is already captured: its `!!!` lines and atom-list continuation ride the notes grammar | `emerge_plan.py:329-343` — the continuation rule was written for exactly the «…are either all masked or don't exist:» format |
| The slot-rebuilds block («The following packages are causing rebuilds:») has no capture grammar and is dropped | `depgraph.py:1146-1158` vs `emerge_plan.PlanCapture` |
| `--verbose-conflicts` expands slot-conflict parents («(and N more with the same problem)» → full list, «may output hundreds of packages»); only the `!!!` headers of a conflict reach notes | `_emerge/resolver/slot_collision.py:248`, `:708` |
| `--backtrack=N` defaults to 20; the configured cap is visible in the captured resolution line (`max_backtrack`) | man page; `emerge_plan._RESOLUTION_RE` |
| Pretend runs already force `--verbose` (verbosity 3 — the only level printing the enriched merge list) | `build_command`; trap 57, design decision 17 of `add-package-installation` |

## Goals / Non-Goals

**Goals**: one start tool covering atoms and sets with the full scope-flag
vocabulary; plain install as the deliberate base; planning as the `pretend`
mode; the run's flags visible through `install_status`; the verified
emerge interactions documented as traps.

**Non-Goals**: resolver diagnostics (deferred below); reviving canonical
update defaults; any change to the run model, guards, journal, or uninstall;
amending ADR 0024; extending `PlanCapture`.

## Decisions

1. **One start tool; base = plain install; scope flags explicit.** The two
   operations wanted opposite bases (plain install vs canonical `-uDN`
   update), and one tool has one default set — the operator chose the plain
   base and explicit flags, with the LLM shaping the call from the operator's
   request. The evidence that this is a real fork, not a detail: `--newuse`
   changes install-path behavior for installed atoms (USE-drift rebuild
   instead of skip), so canonical defaults would silently redefine «just
   install». Alternatives considered: two start tools (encodes both bases in
   the API shape — recommended during exploration, declined); one tool with
   canonical defaults (kills the plain base); tri-state defaults
   (`None` = branch-dependent — magic, and incoherent for mixed target
   lists, where one emerge invocation carries one flag set).

2. **`list_packages_updates` is removed; planning is the `pretend` mode.**
   Its recorded rationale (decision 18 of `add-package-installation`: the
   action tool defaulted narrow, the query compensated with canonical
   defaults) no longer holds — the base decision makes every caller name the
   scope, so the query tool is a duplicate of `install_packages(...,
   pretend=true)`. Cost accepted: the `read_only_hint=True` planning surface
   goes away (plan queries lose client auto-approval eligibility);
   `install_status` stays the read-only window. Alternatives: keep it as a
   thin alias (permanent duty to sync its defaults with the action tool's);
   keep all three tools (the redundancy that prompted this change).

3. **`@`-prefix is the set convention; a set target requires `update=true`
   (`update_required` refusal).** The prefix is emerge's own disambiguation,
   so validation is deterministic (no name-sniffing): `@`-prefixed →
   `set_exists`/`invalid_set`, bare → `is_valid_atom`/`invalid_atom`. The
   guard exists because `emerge --noreplace @world` merges nothing on a
   healthy host and completes with an empty list — a run that reads as a
   success but did nothing. Alternatives: sniffing known set names (magic);
   allowing set-without-update with a warning (the trap stays live).

4. **Run kind derives from `update`: `update=true` → `RunKind.UPDATE`,
   else `INSTALL`.** The kind vocabulary (`install`/`update`/`uninstall`)
   flows into status, the busy refusal, journal records, and prompts — a new
   kind or a new derivation axis would ripple through all of them for no
   behavioral gain. The `RunKind.UPDATE` docstring («update a set») is
   corrected to «update a set or atoms». Alternatives: always `INSTALL`
   (status would understate what an upgrading run does); a fourth kind
   (vocabulary churn).

5. **Targets reach `build_command` in final emerge form; the runner stops
   prefixing `@`.** The handler normalizes (`@name` for sets, atoms verbatim)
   after validation, so journal/status show exactly what runs and the pure
   command builder cannot double-prefix. `RunRequest` gains `update` and
   `newuse` (`deep`/`changed_use` already exist); both branches share the
   scope-flag assembly; `--noreplace` is omitted when `update` is set
   (selective implied — the existing «ignored for updates» note in
   `RunRequest` becomes a mapping rule). Alternatives: sniffing `@` in the
   builder (magic in a pure function); storing both raw and normalized forms.

6. **`install_status` reports the run's effective start flags.** With one
   tool and no canonical defaults, the scope varies run to run, and the
   status is the only window clients poll (the journal carries the full
   parameters but the status tool does not read it). `InstallRun` gains a
   flags mapping; `try_begin` records it; the payload carries it in every
   reported state. Shape: flat boolean keys, in both the `started` echo and
   the status payload — one style, additive to the existing keys (the echo
   is flat today; a nested object would give the two payloads divergent
   shapes). Alternative: echo only in `started` (polling loses the scope —
   the half-specified-update risk).

7. **The planning-report contract lives in the `install_packages`
   docstring.** Tool descriptions are the client-facing contract (the
   registration convention); with the query tool gone, the start tool's
   docstring must carry the full report shape (plan entries, blocks, totals,
   resolution, issues, notes, news notices). Descriptive duplication across
   tool docstrings is the established pattern (the report is described in
   both `install_status` and the removed query tool today); the docs page
   keeps one DRY section.

8. **No new ADR.** ADR 0024's commitments — single slot, subprocess merges,
   fail-fast, typed booleans never raw argv, runner-side journal
   finalization — all stand; this change evolves the tool surface inside
   that model, and the base-behavior decision is a product choice recorded
   here and in the proposal. The ADR's per-kind flag list is historical.
   Decision 18 of `add-package-installation` is superseded by decision 2
   above. An ADR would be warranted only if a future change alters the run
   model itself.

9. **Test placement follows the project rule.** Unit tests stay independent
   of Gentoo and Portage: handlers exercise validation/refusals/echo against
   the existing portage-facade seams (mocked, as `tests/unit/test_package_install.py`
   does today); `build_command` is pure and tested directly for every flag
   combination. Real-emerge behavior — the flag mappings, the guard, the
   traps — is verified in `tests/integration` on the QEMU stand, which pins
   Portage 3.0.83.

## Deferred: resolver diagnostics (recorded for a future change)

Postponed by the operator during exploration; the evidence above is the
head start for that change:

- `--backtrack=N` (int, host default 20): a real knob whose effect is
  already visible (`resolution.max_backtrack`); validation precedent:
  `_require_page` (ValueError → tool error, never silent correction).
- `--verbose-conflicts` (bool, default off): expands slot-conflict parents;
  meaningful only paired with a capture extension, since conflict detail
  lines have no grammar today.
- Capture extensions: slot-conflict details and the «causing rebuilds»
  block (`depgraph.py:1146-1158`) into bounded report fields — new
  grammars, each needing stand captures first (traps 48-57 culture).
- `--verbose-missing-ebuilds` / `--verbose-slot-rebuilds` as parameters:
  **no value** — both default y; the missing-ebuilds output is already
  captured, the slot-rebuilds output is dropped regardless of the flag.
  Revisit only together with the capture extension.

## Risks / Trade-offs

- [A half-specified update runs silently narrower (e.g. `update` without
  `newuse`)] → the docstring names the canonical `-uDN` scope explicitly;
  prompts exercise flag selection; `started` echoes the effective flags and
  `install_status` reports them (decision 6), so the scope is inspectable
  before and during the run.
- [Plan queries lose `read_only_hint` — stricter clients may prompt for
  approval] → accepted cost, recorded in the proposal's migration note;
  `install_status` remains READ_ONLY; revisit only if client UX proves the
  pain.
- [Breaking surface change (two tools removed, `atoms` renamed
  `targets`)] → migration notes in the proposal and in every REMOVED
  requirement; journal history keeps old tool names verbatim; prompts and
  README are updated in the same change (SHALL tasks).
- [`update_required` surprises a caller that expected set-without-update to
  mean something] → the refusal reason names `update: true` explicitly; the
  alternative behavior (silent empty success) is the trap the guard exists
  to prevent.
- [`RunKind.UPDATE` semantics widen (sets → sets or atoms)] → docstring,
  spec, and prompts updated together; the busy payload and status consumers
  read kind as a string and are unaffected structurally.
- [Portage behavior drift across versions] → every interaction in the
  evidence table is pinned to 3.0.83 (the stand's version) and recorded in
  `docs/portage-api-traps.md`; the unit suite never depends on emerge.

## Migration Plan

No deployment or data migration: run state is in-memory (plus the PID
file), and `InstallRun`'s new flags field is additive. Code, docs, prompts,
and tests ship together in this change. Rollback is a revert — the removed
tools re-register and no persisted state changes shape. Clients (the prompt
suite is the in-repo client) switch per the migration notes; historical
journal records keep the old tool names and remain readable.