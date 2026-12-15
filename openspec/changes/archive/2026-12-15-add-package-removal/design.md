# Design

## Context

See proposal.md — Why. The state that shapes the approach:

- The installation run model (ADR 0024, `openspec/changes/archive` history:
  `install_state.py` single slot + pid file + orphan detection,
  `install_runner.py` RunRequest → emerge argv + verified marker table +
  problem classification, `package_install.py` handler layer with the
  deterministic guard order session → sync → jobs → slot claim).
- `session_journal.py` records `tool + parameters + result` with the result
  "as returned — never capped" (`record_call`), supports deferred records
  (`finished=False`) finalized exactly once on first status observation.
- `portage_files.py` is the typed adapter behind `list_package_files`: vdb
  CONTENTS plus runtime files, with per-entry status. All Portage access goes
  through typed adapters (ADR 0003).
- `portage_read.py` already implements the orphan scope (`orphans`:
  installed versions absent from every configured tree) and atom validation;
  `portage_sets.py` distinguishes user sets from system sets and carries the
  `system_set` / `set_not_found` refusal codes.
- `file_tools.py` `delete_path` deletes literal paths, recursion only on
  request, reports what was removed, under the path-protection model.
- query-conventions: atom grammar, pagination (offset/limit 512/total),
  `sync_in_progress` for tree readers, `no_active_session` for host
  mutations, "output hides nothing".
- Marker sets and host behaviors are verified against a real host in
  `tests/qemu/` before they are trusted (the traps culture of the install
  work); unit tests stay independent of Gentoo and Portage, real-Portage
  coverage lives in `tests/integration`.

## Goals / Non-Goals

**Goals:**

- The two-phase removal contract: a read-only check that resolves targets and
  snapshots their files into the session journal, then a gated asynchronous
  unmerge, then a status window that reports unmerged packages and leftover
  files.
- The safety principle as an architectural axis: read-only by construction
  (check, status); every dangerous path — real unmerge, `@system` removal,
  reverse-dependency breakage, leftover deletion — carries an explicit
  operator-approval gate (structural `check_required`, textual
  operator-command descriptions, destructive annotations, journal audit).
- Reuse of the run model, adapters, journal, and filesystem tools; the only
  new mutation primitive is the unmerge run itself.

**Non-Goals:**

- `emerge --depclean` semantics. The project's orphan definition is tree
  absence (the `search_packages` scope), not dependency-graph pruning; a
  depclean tool, if ever wanted, is a separate capability.
- A new file-deletion tool: leftovers are cleaned with the existing
  `delete_path` after the operator confirms.
- Editing user-set files after a set removal: emerge does not touch them and
  neither does this change; stale atoms are the operator's call via
  `remove_from_set` (the tool descriptions say so).
- `pretend` mode and news snapshots for uninstall runs — the check call is
  the planning mode, and removing packages changes no tree to carry news.

## Decisions

1. **Two phases: synchronous check, asynchronous uninstall.** The check
   resolves each request mode (atoms / user set / orphans) to concrete
   installed targets — every matching version and slot, the active slot
   marked — because an atom without a version is ambiguous exactly where
   removal is dangerous, and the operator must choose. It is synchronous:
   resolution is database and index reads, and its result is a decision
   payload, not a progress report. The uninstall then takes only the chosen
   concrete atoms. *Alternative considered:* one async tool with a pretend
   phase (the install pattern) — rejected: pretend output is ephemeral run
   state, while removal needs a durable, session-scoped record that
   predates the vdb destruction, and an operator choice step between plan
   and execution.

2. **The snapshot lives in the session journal.** `uninstall_packages_check`
   records, per resolved package, the full file list (vdb CONTENTS + runtime
   files via the `portage_files` adapter) as its journal entry — the full
   payload, never capped, independent of the paginated tool response. The
   journal is already the session's durable memory (ADR 0021), survives a
   daemon restart, and is auditable; a separate snapshot file in the data
   directory would duplicate that machinery and lose the session scoping.
   Cost: journal entries grow with package file lists — accepted, the entry
   is on-disk audit data and the tool response stays small (per-package
   file count and size; the file lists never enter the response). The
   session-history delta extends the recording duty to this planning call;
   the spec's Purpose wording ("every successful host mutation") should be
   aligned when the delta is synced at archive time.

3. **The check requires an active session.** Unlike read-only queries, the
   check exists to feed a mutation: its record is only meaningful inside a
   session, and the uninstall gate reads that session's journal. Without a
   session it refuses `no_active_session` and resolves nothing — no
   orphaned snapshots, no ungated path to the uninstall.

4. **Coverage gate: `check_required`, union semantics.** `uninstall_packages`
   refuses unless every requested package is covered by a check record in
   the active session's journal. Coverage is the union over the session's
   check records (an operator may check several modes or re-check after
   changing scope; requiring one specific record would be brittle). The
   requested packages must be concrete atoms — cpv or slot-qualified forms,
   validated per the query grammar (`invalid_atom` first). Stale coverage is
   backstopped by target revalidation at start (decision 6).

5. **Shared physical slot, separate status tool.** Uninstall runs claim the
   same single slot as install, update, and pretend runs: two concurrent
   emarges would contend on the Portage database lock and break the
   serialization the run model exists for. `uninstall_status` is the polling
   window for uninstall runs (states, unmerged list, leftover diff);
   `install_status` is untouched and may surface an uninstall run by its
   `kind` — harmless, and the tool descriptions direct uninstall polling to
   `uninstall_status`. Cancellation reuses `cancel_install` (its spec
   requirement is kind-agnostic); mid-unmerge cancellation is best effort
   and the recovery path is check-again plus restart, mirroring installs.
   *Alternative considered:* a separate slot — rejected: it would legalize
   two emarges at once, which the lock makes worse than a refusal.

6. **Guards and target revalidation.** Guard order mirrors the install
   handlers: session gate → sync guard (the check reads the tree; the run
   spawns emerge against it) → slot claim. The jobs gate does not apply to
   uninstall runs — unmerge compiles nothing, the same rationale as the
   pretend exemption (a `package-installation` delta records it). At start,
   the handler revalidates that every target is still installed and refuses
   `not_installed` otherwise: the check record can be stale, and unmerging a
   package that vanished is not what the operator approved.

7. **`@system` members: flag in check, refuse in uninstall without
   approval.** The check flags system-set members (existing `portage_sets`
   membership) but never refuses — the operator must see exactly what was
   requested. `uninstall_packages` refuses those targets with
   `system_set_protected` unless `allow_system_removal: true`, documented as
   "only upon an explicit operator command" — the `emptytree` /
   `cancel_install` textual-gate pattern, since the authorization spec
   leaves operator gates textual. For multi-slot packages the check marks
   the active slot and targets are slot-qualified, so the operator's choice
   cannot silently hit the wrong slot. The Portage 3.x entry point that
   reveals the selected/active slot is unverified — a spike task confirms it
   against the host before the resolution code is written (the contract —
   mark the active slot — is fixed in the spec either way).
   *Verified on the QEMU host (task 1.1, Portage 3.0.83):* a bare unmerge
   atom selects **every** installed slot (`emerge -pC dev-java/openjdk-bin`
   selected 25 and 27); `:slot` and `=cpv` are exact. There is no
   resolver-level "selected slot" API to query cheaply, so the mark is
   computed: a
   slot is active when a still-installed package's runtime dependencies
   (RDEPEND/PDEPEND) reference the package slot-compatibly. The machinery —
   all already manifest entries or the facade's own evaluators: `use_reduce
   (flat=False)` for the USE conditionals (the `_extract_dependencies`
   evaluator), `Atom.without_use` (a property, not a method) to strip
   package-side brackets, and `vardbapi.match` as the slot-aware
   atom-to-installed matcher — reproduces depclean's own answer exactly
   (`virtual/jdk-25-r1` pulls in slot 25; slot 27 free). Trap: `Atom.match`
   is **not** slot-aware (`:25` "matches" a 27 cpv) — never use it for this.
   World membership is reported as context but does not disambiguate slots
   (the world file carries bare atoms).

8. **Reverse dependencies: flag, never protect.** `emerge --unmerge` does
   not check what depends on a package. The check flags orphans and other
   targets that still-installed packages depend on (reusing the dependency
   data behind `package-dependencies`), so the breakage is visible before
   the operator chooses; removal proceeds as chosen. Silently protecting
   them would recreate `depclean` semantics, which this capability
   explicitly does not implement.

9. **Leftover diff computed by `uninstall_status`, sourced from the
   journal.** When a completed run is first observed, the status handler
   diffs the journal snapshot against the disk per package and reports the
   surviving files — paginated per query-conventions, with counts and total
   size — plus the reason directing the LLM to present them to the operator.
   The journal is the source of truth, so the diff survives a daemon restart
   (the in-memory run record does not); the computed result is cached in the
   run record to avoid re-statting thousands of paths per poll. *Alternative
   considered:* the runner computes leftovers at completion — rejected: it
   would bind the diff to the run's lifetime and duplicate the journal
   read. *Verified on the QEMU host (task 1.2):* the unmerge removes every
   CONTENTS file, the package's own empty directories, the vdb entry, and
   the `@world` reference; what survives is exactly what CONTENTS never
   recorded — runtime data and runtime-created configuration (confirmed with
   synthetic `/var/lib` and `/etc` files). The diff discovers the surviving
   classes instead of predicting them, so the mechanism is independent of
   package behavior.

10. **Cleanup goes through `delete_path`** (operator decision): no new
    mutation tool. The status reason tells the LLM to ask the operator
    before deleting; each deletion then carries the path-protection checks
    and its own audit entry. Trade-off accepted: N calls and per-call
    reports instead of one batch operation, in exchange for zero new
    mutation surface. Where protection refuses a leftover path, protection
    wins and the operator handles it manually.

11. **Unmerge marker set and failure classes are verified, not assumed.**
    The runner gains an unmerge argv mapping (`--unmerge` plus the concrete
    atoms, `--color=n --keep-going=n` invariants unchanged) and a marker
    set for unmerge output; the exact markers, the file classes that survive
    an unmerge on this system, and the lock failure text are verified on the
    QEMU host (traps process) before the parser is trusted. Unmerge failure
    classification stays minimal — `lock` and `unknown` — the build-phase
    classes do not apply.

12. **Tool surface and annotations.** `uninstall_packages_check(atoms?, set?,
    orphans?, offset, limit)` — `read_only_hint=True`: the host is never
    changed and the journal write is the recording duty, not an environment
    mutation (the description says so explicitly). `uninstall_packages(packages,
    allow_system_removal=False)` — `destructive_hint=True`. `uninstall_status()`
    — `read_only_hint=True`, strictly read-only. New refusal vocabulary:
    `invalid_target`, `check_required`, `system_set_protected`; `invalid_atom`,
    `invalid_set`, `system_set`, `not_installed`, `sync_in_progress`,
    `no_active_session`, `install_in_progress` are reused per existing
    conventions. The load-bearing contract — two-phase, journal snapshot,
    operator gates — gets a short ADR:
    `docs/adr/0025-two-phase-package-removal.md`.

## Risks / Trade-offs

- [The active/selected-slot API on Portage 3.x is unverified; `portage.repo`
  and `portage.portdb` are gone and tutorials are stale] → spike task first
  against the host, through the typed facade; if no entry point reveals the
  selection, escalate to the user before writing resolution code — the spec
  requires the mark, so this is not a silent fallback.
- [Unmerge output markers vary across Portage versions; the install marker
  table was only trustworthy after QEMU verification] → verify in
  `tests/qemu/` before trusting; unrecognized markers surface raw, never
  dropped (query-conventions).
- [Journal entries grow large for big sets (file lists of thousands of
  paths)] → accepted: on-disk audit payload by design; tool responses stay
  paginated summaries; "output hides nothing" is preserved because the full
  list remains readable via the session record.
- [A check record can go stale between check and uninstall] → target
  revalidation at start refuses `not_installed`; union coverage is accepted
  over per-record strictness because rechecking is cheap and refusal
  fatigue is worse.
- [Cancel mid-unmerge leaves a partial removal] → same recovery path as
  installs: check again, restart the same run over the remainder.
- [Leftover cleanup may hit protected paths] → protection wins; the operator
  decides manually. The status reports each refusal source through
  `delete_path`'s own classified failures.

## Migration Plan

Purely additive: no configuration changes, no data migrations, no behavior
changes to existing tools beyond the slot enumeration and jobs-gate exemption
deltas. Rollback is unregistering the three tools; journal entries written by
the check remain valid audit data.

## Open Questions

- The exact Portage 3.x facade entry for the selected/active slot (decision
  7) — resolved by the spike task; the contract does not change with the
  answer.
- Whether the check's orphan mode ever wants a pattern filter (today: list
  all, and narrow via atoms taken from `search_packages`) — deferred; the
  spec stays list-all.