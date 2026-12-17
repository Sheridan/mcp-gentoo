# Design

## Context

See proposal.md — Why. The state that shapes the approach:

- The installation run model (ADR 0024, `add-package-installation` history:
  `install_state.py` single slot + pid file + orphan detection,
  `install_runner.py` RunRequest → emerge argv + verified marker table,
  `RunKind` INSTALL/UPDATE/UNINSTALL, the deferred journal record finalized
  exactly once by the runner).
- The two-phase removal contract (ADR 0025, `add-package-removal`): the
  synchronous check that journals a decision snapshot, the structural
  `check_required` coverage gate, the leftover diff from the journal snapshot
  against the disk, cleanup through `delete_path` — and the explicit scope-out
  of `emerge --depclean` semantics as "a separate capability, if ever wanted".
- `emerge_plan.py`: the merge-list parser, source-verified against
  `_emerge/resolver/output.py` (trap 57) — and this change's stand
  verification proved the depclean pretend never exercises it: the
  depclean output carries no merge-list entries at all, but the classic
  removal block shared with the unmerge output plus depclean's own
  summary block (traps 69–70, fixtures d1–d11).
- `portage_files.py`: the typed adapter (vdb CONTENTS plus runtime files)
  behind the check snapshots. `file_tools.py` `delete_path`: the only
  leftover-cleanup primitive, under path protection.
- The journal: `session_journal.py` `record_call` ("as returned — never
  capped"), deferred records (`finished=False`) finalized exactly once; the
  session-history spec's planning-call recording duty (synced shape: the call
  completes before the record is written).
- Verified on the host (dev machine, Portage 3.0.83 — the same version as the
  QEMU stand): depclean has no typed public API — the implementation lives in
  the private `_emerge` package (`depgraph.py`, `actions.py`,
  `create_depgraph_params.py`); `emerge --depclean` aborts on
  set-configuration errors (observed: a broken user set — "Aborting due to
  set configuration errors"); full depgraph resolution took 5.69 s on the
  small QEMU VM (`timing-vm-world.log`), minutes are possible on a large
  host.
- Stand verification for this change (tasks 1.1–1.6, 2026-12-17,
  fixtures d1–d11, traps 69–74) pinned the planner's real shape: the
  classic removal block plus the depclean summary block — no merge-list
  entries at any verbosity; `--verbose` only adds a keep-reason dump for
  every installed package (5182 lines vs 39) and prints no slot,
  repository, or size either way; two abort classes exit 1 before any
  removal list (set-configuration errors via `world_sets`, unresolved
  dependencies after tree drift); the bdeps default already accounts for
  build dependencies (byte-identical with and without `--with-bdeps=y`);
  `--ask` and `--jobs` are inert on the pretend run; world membership
  beats `package.provided` (contra the preamble's claim); and the
  `>>> Unmerging (i of N)` markers scale to a 25-atom batch unmerge.

## Goals / Non-Goals

**Goals:**

- The two-phase depclean contract on the removal capability's safety
  philosophy: an asynchronous pretend planner that journals the resolver's
  removal set with file snapshots, a gated global `depclean` that unmerges
  exactly that set, and a status window reporting both phases and the
  leftover files.
- Structural operator approval, continued from ADR 0025: the list the
  operator saw (the latest check record) is the list that is removed — no
  path to the unmerge without a finished, successful check record.
- Reuse of the run model, the journal machinery, the merge-list parser, the
  file adapters, and `delete_path`; the new primitives are the planner-run
  shape and the latest-record gate, nothing else.

**Non-Goals:**

- A native `emerge --depclean` executor (decision 1) and the in-process
  resolver (same decision): the depclean semantics stay upstream's, reached
  through the pretend answer.
- Package selection or exclusion arguments on `depclean` (decision 2):
  protecting a package from cleaning is the native world-set operation
  (`emerge --noreplace`), not a tool argument.
- Distfiles cleanup (`eclean`): an adjacent domain this project does not
  have (`url_fetch` fetches documentation, not distfiles); depclean removes
  packages, not the files they were built from.
- Changes to the uninstall tools: the depclean gate reads only
  `depclean_check` records; `uninstall_packages` coverage does not cross
  over, and the two capabilities stay auditable apart.

## Decisions

1. **Planner plus the existing executor: check computes, `depclean`
   unmerges.** `depclean_check` starts `emerge --depclean --pretend --verbose`
   (the resolver's own answer, with every upstream protection — world,
   system, bdeps defaults — already baked into the list); `depclean` runs
   `emerge --unmerge` over exactly the checked cpvs. The approval is
   structural, per ADR 0025's principle. *Alternatives considered:* a native
   `emerge --depclean` executor — rejected: the set would be recomputed at
   run time, so the operator could approve list X and remove list Y; that is
   textual approval and a new marker set for no structural gain. An
   in-process resolver — rejected: depclean's implementation lives in the
   private `_emerge` package (ADR 0003's API-vs-subprocess split), and
   recreating its protection would be the "different capability" ADR 0025
   warned about.

2. **`depclean` takes no target arguments.** Depclean is a global operation:
   its target set is the resolver's answer, not a caller-provided list. An
   earlier sketch gave the tool an optional `packages` selection — rejected:
   it would make the tool a flavored `uninstall_packages`, contradict the
   operator's mental model of `emerge --depclean`, and duplicate the
   world-set workflow (protect a package with `emerge --noreplace`, re-check)
   that native depclean already relies on. The check record *is* the target
   list; the tool description says so.

3. **The gate: the latest check record, finished and successful — never
   union.** `depclean` refuses `check_required` unless the most recent
   `depclean_check` record in the session's journal is finished with a
   successful result; its targets are the run's targets. An older successful
   record does not cover a later failed one: the operator approves the set
   they saw *last*, and a failed re-check means the tree behind it is
   suspect. *Alternative considered:* uninstall's union coverage — rejected:
   uninstall unions several *scopes the operator chose* (atoms/set/orphans);
   depclean has a single scope (the resolver's fixed point), so re-checking
   supersedes rather than adds.

4. **The check is asynchronous — a pretend run, not a blocking call.** The
   planner's answer costs a full depgraph resolve: seconds on the small VM
   (5.69 s fixture), minutes possible on a large host. The run machinery —
   slot, pid file, orphan detection — is the safety net for long
   subprocesses: a synchronous call that dies mid-resolve (client timeout,
   daemon restart) would orphan `emerge` with no pid to find it. The client
   flow is start → poll `depclean_status` → the parsed list. *Alternative
   considered:* a synchronous call with progress notifications (the
   `host_info` pattern) — rejected: that convention covers bounded waits;
   minutes of held request time is poor citizenship, and the orphan problem
   has no synchronous answer. **Session required, unlike the install-pretend
   pattern:** the depclean check *requires* an active session — its journal
   record feeds the gate, and without a session there is nowhere to record
   the decision. The package-installation delta scopes its pretend-session
   exemption to the installation start tool and names the check as the
   documented exception, so the synced specs do not contradict.

5. **One `RunKind.DEP CLEAN`, two argv shapes keyed on `pretend`.** The
   pretend shape: `emerge --color=n --keep-going=n --pretend --depclean`
   plus `--with-bdeps=y` when the flag is set, no targets, and **no
   `--verbose`** — verified: verbosity only adds the keep-reason dump for
   every installed package (trap 70) and prints nothing the removal block
   lacks. The
   real shape: the existing `--unmerge` argv branch over the checked cpvs —
   the unmerge marker set (fixtures u1–u3) is reused verbatim. Status,
   cancellation (`cancel_install` is kind-agnostic), pid-file naming, and
   orphan detection key on the kind, so one kind serves both phases;
   `pretend` is a flag, not a kind, in the existing model (the install
   family). *Alternative considered:* two kinds — rejected: it would fork
   the state machinery for no observable gain.

6. **Two journal records, both runner-finalized.** The check record
   (`tool=depclean_check`): written unfinished at start with the immediate
   `started` result; the runner finalizes it exactly once at the planner
   run's end — on success with the parsed removal targets (cpv from the
   removal block; slot, repository, and the file-count/size summary from
   the vdb and the snapshot — the block carries identity and version only,
   traps 69–70) and each target's
   full file list (the `portage_files` adapter, vdb contents plus runtime
   files, uncapped), on failure or cancellation with the terminal result.
   The snapshot is taken at planner completion because the vdb is intact
   there; the gate reads finished-and-successful records only, so a failed
   or unfinished record covers nothing. The executor record (`tool=depclean`)
   mirrors the uninstall run record: unfinished at start, finalized exactly
   once by the runner, daemon death leaves it unfinished. The session-history
   delta adds the asynchronous planning-call duty as a new requirement; the
   synchronous rule is untouched.

7. **The leftover diff mirrors the uninstall computation over this
   capability's records.** `depclean_status` diffs the check record's
   snapshot against the disk per package when a completed executor run is
   first observed — the same computation as the removal capability's,
   mirrored in the new module over `depclean_check` records (the modules
   stay self-contained per the house pattern; both sides are unit-tested
   against synthetic snapshots), cached per run like the uninstall
   leftover cache. The reason directs the LLM to present the leftovers and
   remove confirmed paths with `delete_path` — cleanup stays behind the
   path-protection model, no new deletion primitive (ADR 0025
   decision 10's reasoning applies unchanged).

8. **Failure classification stays minimal: `lock`, `unknown`.** Depclean
   pretends fetch and build nothing, so the install classes do not apply;
   the uninstall pattern (lock vs unknown) covers both phases. Both abort
   classes are now verified on the stand (traps 69–71, fixtures d3/d4):
   the set-configuration abort and the unresolved-dependencies abort both
   exit 1 before any removal list, and both classify as `unknown` with
   the raw lines as the reason — no distinct class is warranted, and the
   contract does not change with the answer: unrecognized markers and
   reasons surface raw, never dropped (query-conventions).

9. **Guard order and vocabulary.** `depclean_check`: session gate → sync
   guard → slot claim (the jobs gate does not apply — pretend compiles
   nothing; the session gate does apply, per decision 4). `depclean`:
   session gate → sync guard → `check_required` (decision 3) →
   `not_installed` revalidation → `noop` when the checked set is empty →
   slot claim (the jobs gate does not apply — unmerge compiles nothing).
   Vocabulary is reused — `no_active_session`, `sync_in_progress`,
   `check_required`, `not_installed`, `install_in_progress` — with one new
   payload state: `noop`, for an empty checked set (an answer, not a refusal:
   the record exists and succeeded; there is simply nothing to unmerge).
   The depclean starts do **not** reuse `package_install._start`/
   `_prelaunch`: the shared body skips the session gate for pretend runs,
   while the depclean check is a pretend run that must pass it. The new
   module carries its own guard chain and start body; what it reuses is
   `install_state.try_begin`, the runner, and the journal machinery.

10. **Tool surface, annotations, and the ADR.** `depclean_check(with_bdeps:
    bool = False)` — `read_only_hint=True`: the host is never changed and
    the journal write is the recording duty (the description says so
    explicitly, mirroring the uninstall check). `depclean()` —
    `destructive_hint=True`. `depclean_status(offset=0, limit=512)` —
    `read_only_hint=True`, strictly read-only; pagination per the
    query-conventions. The descriptions carry the operator contract (global
    removal, the drift window and re-check, world-set protection — the spec
    requires it). The load-bearing contract gets a short ADR:
    `docs/adr/0030-the-depclean-contract.md` — planner plus existing
    executor, the global no-argument operation, the latest-record gate, the
    accepted drift window.

11. **Catalog placement.** The README under-development block is removed per
    its own rule ("removed once that tool lands"), and the tools catalog
    gains a row in the existing **Package removal** domain:
    `package_depclean` / Dependency cleaning / `docs/package-depclean.md`.
    Domains group by user intent and already hold several modules (Package
    installation carries three); depclean is removal-adjacent — it removes
    packages — so it joins that domain rather than founding a one-module
    one. The mkdocs nav gains the docs page and ADR 0030.

12. **Tests follow the project's split.** Unit tests stay independent of
    Gentoo and Portage: argv mapping for both shapes, guard order, the
    latest-record gate semantics (including failed-latest and unfinished
    cases), removal-list parsing against the captured depclean fixtures
    (d1–d11), the leftover diff against synthetic snapshots, the `noop`
    answer. Real Portage coverage lives in `tests/integration` and the
    QEMU stand — tasks 1.1–1.6 verified the marker shapes, the bdeps
    default, both abort classes, the injection behavior, and the
    `package.provided` dynamics there (fixtures d1–d11, traps 69–74)
    before the parser and the docs trust them.

## Risks / Trade-offs

- [The depclean-pretend output grammar is source-verified but never
  exercised on real output; the parser has not seen `uninstall` operation
  lines] → QEMU capture task before the parser is trusted; unknown lines
  surface raw, never dropped.
- [The drift window: between check and run a checked package can become
  needed (a new install depending on it)] → revalidation catches vanished
  targets (`not_installed`); "became needed" is accepted staleness — the
  same policy ADR 0025 adopted for check records — documented in the tool
  description and the ADR; re-checking is cheap.
- [`EMERGE_DEFAULT_OPTS` injection: the runner deliberately passes no
  `--ignore-default-opts`, so host defaults reach the depclean runs —
  `--ask` could prompt where no stdin exists] → QEMU task pins the behavior
  under injected defaults; a hang shows as a failed run with raw output,
  never a silent one.
- [A tree-changing sync between check and run leaves the checked set
  computed on a moving tree] → the sync guard refuses starts *during* a
  sync; a completed sync before the start is the accepted-staleness case
  above — revalidation plus re-check.
- [The planner run holds the single slot for the resolve duration, blocking
  installs] → inherent to the serialization the run model exists for;
  `install_in_progress` names the holder and `depclean_status` reports the
  progress. Same trade-off as pretend install runs, accepted.
- [Journal entries grow with large removal lists (thousands of file paths)]
  → accepted, as in ADR 0025: on-disk audit payload by design; tool
  responses stay paginated; "output hides nothing" holds because the full
  lists remain readable via the session record.
- [The bdeps default changes depclean's answer across Portage versions] →
  the QEMU task pins the current behavior; the tool exposes `with_bdeps`
  and its default is portage-as-is (no flag passed), so the server never
  silently overrides the host's resolver semantics.

## Migration Plan

Purely additive: three new tools, one new `RunKind`; no configuration
changes, no data migrations, no behavior changes to existing tools beyond
the two spec deltas (the slot enumeration and the jobs-gate exemption
wording). Rollback is unregistering the three tools; journal records written
by the checks remain valid audit data. The README block removal and catalog
regeneration ship with the landing.

## Open Questions

None — both were resolved by the task 1.x verification: the
pretend-failure classification stays `lock`/`unknown` (both abort classes
surface raw reasons under `unknown`, trap 71), and the `package.provided`
warning overstates removal — world membership wins (trap 73), so the docs
page describes protection in world-set terms and surfaces portage's own
lines verbatim without endorsing the preamble's claim.