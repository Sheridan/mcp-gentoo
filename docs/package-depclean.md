# Dependency cleaning

The depclean capability cleans the host of packages the dependency graph no
longer needs — superseded slots, orphaned build dependencies — and it is
the one removal whose target set the operator cannot enumerate in advance:
the resolver computes it. So the capability keeps the removal capability's
safety philosophy ([ADR 0025](adr/0025-two-phase-package-removal.md),
extended by [ADR 0030](adr/0030-the-depclean-contract.md)): a **check**
plans the cleaning with the resolver's own answer and snapshots the files
into the session journal, the operator sees the list, and **depclean**
removes exactly that set. Three tools do the work (`depclean_check`,
`depclean`, `depclean_status`); cleanup of what survives goes through the
existing [filesystem tools](filesystem-tools.md) (`delete_path`). The
formal requirements live in the `package-depclean` capability spec; the
run mechanics (slot, guards, journal, cancellation) are the
[installation run model](package-installation.md) extended by one kind;
the shared conventions live in [Query
conventions](query-conventions.md).

```
depclean_check(with_bdeps?)                          asynchronous planner
        |  emerge --depclean --pretend; one slot shared with the
        |  install/update/pretend/uninstall runs
        v
the resolver's own removal list (the classic block — trap 69)
        |  the runner parses the candidates, enriches each with its
        |  vdb slot and file inventory, and finalizes the check record
        v
session journal  <- the check record: targets + full file snapshots;
        |           the latest-record gate; the leftover source
        |
        |  the operator studies the list; a package they keep is
        |  protected by adding it to world (emerge --noreplace) and
        |  checking again — the tools take no exclusion arguments
        v
depclean()  (no arguments)                           asynchronous executor
        |  gate: the latest check record finished and ok; targets
        |  revalidated still-installed; emerge --unmerge <checked cpvs>
        v
depclean_status:  idle | running | completed | failed | cancelled | orphaned | interrupted
                    |
                    +-- completed (planner): removals + summary + notes
                    +-- completed (executor): unmerged + leftover_files
                    |       (journal snapshot diffed against the disk)
                    |       -> present the leftovers to the operator
                    |       -> delete each confirmed path with delete_path
                    +-- failed: lock | unknown + emerge's raw lines
```

## Phase 1 — `depclean_check`

| Argument | Meaning |
|---|---|
| `with_bdeps` | Pass `--with-bdeps=y` to the planner run. The default (false) is portage-as-is: on the verified Portage (3.0.83) the depclean default already accounts for build dependencies, so the flag changes nothing there (trap 72). |

The check takes no pagination — the list arrives through
`depclean_status` when the planner run completes. The call requires an
active session (unlike an installation pretend run: its journal record
feeds the `depclean` gate, and without a session there is nowhere to
record the decision) and refuses during a sync (`sync_in_progress`). The
planner run merges and unmerges nothing: the host is never changed, and
the journal write is the recording duty.

The planner's answer is the classic removal block — `selected:`,
`protected:`, `omitted:` per candidate plus the `All selected packages:
=cat/pkg-ver` line and depclean's own summary block — **not** the resolver
merge list (trap 69). The runner parses the candidates, then enriches each
with what the block does not carry: its `slot` from the vdb, and a
file-count/size summary plus the full file list (vdb CONTENTS plus
runtime files, via the [package-files](package-files.md) adapter) from the
snapshot — the same entry shape the removal check records. The enrichment
lands in the check record the runner finalizes at the run's end; the
record is the decision `depclean` gates on.

Portage's own lines ride along verbatim: the preamble, the `!!!` notes (a
system-profile provider warning; the abort lines), and the summary block
(`Packages installed` … `Number to remove`) — the report carries emerge's
numbers, never a recomputation. When the resolver selects nothing, the
list is empty and the reason says the host is already clean.

## Phase 2 — `depclean`

**The tool takes no package arguments.** Depclean is a global operation:
its target set is the resolver's answer at check time, not a list the
caller provides. The refusal ladder, in order: `no_active_session` →
`sync_in_progress` → `check_required` (the most recent `depclean_check`
record must be finished and successful — the reason names the state: none
yet, still resolving, or failed; an older successful record does **not**
cover a later failed one, because the operator approves the set they saw
last) → `not_installed` (a target vanished after the check — re-run the
check) → `install_in_progress` (the shared slot is busy; the jobs gate
does not apply — unmerge compiles nothing). An empty checked set answers
`noop`: the record exists and succeeded, there is simply nothing to
unmerge.

The tree can change between check and run: the revalidation catches
vanished targets, and a package that *became* needed in between is the
accepted staleness — check again when the tree moved. **To protect a
package from the cleaning, add it to the world set (`emerge --noreplace
<atom>`) and check again** — that is the native workflow, not a tool
argument.

The run is `emerge --unmerge` over the checked cpvs — the removal
capability's executor branch, marker set, and slot unchanged. The run
journals a deferred record (`finished: false`) that the runner finalizes
with `unmerged` at the terminal outcome; `cancel_install` cancels it like
any run (cancellation is best effort — re-check and restart to finish).

## The status window — `depclean_status`

`idle` before any depclean run; `running` with the coarse state
(`resolving` through the planner — the removal list appears on completion
— `unmerging` per package on the executor, through emerge's built-in
5-second safety countdown); `completed` — on the planner run, the
paginated removal list (cpv, slot, file summary; the full file lists stay
in the journal) with portage's summary block, notes, and raw lines; on
the executor run, the `unmerged` list and the leftover report; `failed`
with `problem_class` (`lock` when the database lock killed it, `unknown`
otherwise — the reason carries emerge's raw lines); `cancelled`;
`orphaned` with the surviving pid; `interrupted` — a run the previous
daemon's shutdown terminated (ADR 0039), reported from its finalized
journal record with the recovery line until a new run replaces it. Strictly
read-only — the status tool never finalizes; `install_status` may surface a
depclean run by kind, and `uninstall_status` never does. Arguments outside
the pagination domain refuse with `invalid_page` (query-conventions) before
any state is read.

Every response carries `observed_at` — the server's clock at the response
moment, in every state. While the executor run is `running`, the payload
carries a `history_hint`: the interval's history lives in the emerge log
and `package_uninstall_history` reports it. The poll loop reports the
current state **plus the interval**: window the history tool between the
previous poll's `observed_at` and this one, bootstrapping the first
window from `started_at`. Two caveats travel with the recipe: the package
being unmerged may read `failed: true` in the history until its
completion line lands — `depclean_status` is authoritative for the run's
state — and the log is host-wide, so an operator's direct emerge falls
inside the window too, and its lines may lag slightly. The planner run
unmerges nothing, so its `running` payload carries no hint.

The leftover report is the removal capability's diff, over this
capability's records: the check's journal snapshot against the disk, per
package, paginated with counts and total size. What survives is exactly
what CONTENTS never recorded. The report's reason directs the client to
**present the leftovers to the operator and ask before removing
anything**; each confirmed path goes through `delete_path`, which carries
the protection model and its own audit entry.

## Refusal vocabulary

| Status | Meaning |
|---|---|
| `check_required` | The most recent check record is missing, unfinished, or failed — no record, no removal. |
| `not_installed` | A checked target is no longer installed — the record can be stale; re-run the check. |
| `no_active_session`, `sync_in_progress`, `install_in_progress` | The shared conventions (query-conventions, the run model). |

`noop` is not a refusal: it is the answer when the checked set is empty —
the host is already clean and no run starts.

## Host facts verified on the stand

Portage 3.0.83 on the QEMU test host, 2026-12-17 (fixtures
`tests/integration/fixtures/emerge-output/d1–d11`, traps 69–74): the
depclean pretend prints the classic removal block and the summary block —
no merge-list entries at any verbosity; `--verbose` only adds a
keep-reason dump for every installed package (5182 lines vs 39) and
prints no slot, repository, or size either way; the empty case is
`>>> No packages selected for removal by depclean` plus the summary with
`Number to remove: 0`; two abort classes exit 1 before any removal list —
set-configuration errors (`!!! Aborting due to set configuration errors`)
and unresolved dependencies after tree drift — both surfacing raw under
`unknown`; `--with-bdeps=y` is byte-identical to the default; `--ask` and
`--jobs` are inert on the pretend run; a candidate in both world and
`package.provided` is **kept** — world membership beats provided, contra
the preamble's claim; and `>>> Unmerging (N of M)` markers scale to a
25-atom batch unmerge.