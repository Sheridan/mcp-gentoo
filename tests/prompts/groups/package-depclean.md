# Dependency cleaning

The three tools of the depclean capability (ADR 0030):
`depclean_check` starts the asynchronous `emerge --depclean --pretend`
planner run — the resolver's own removal list, with every upstream
protection (world, system, bdeps defaults) baked in; `depclean` takes **no
package arguments** and unmerges exactly the set the latest finished,
successful check record covers; `depclean_status` is the pollable window
for both phases, including the leftover-file diff after the executor. The
scenarios exercise the two-phase contract the capability exists for: the
check is the plan, the journal record is the approval, and the operator
decides on the list and on the leftovers — never an automatic removal. A
service stop mid-run finalizes the run as `interrupted` (ADR 0039):
`depclean_status` reports it — with the recovery line — until a new run
replaces it.

## Target

**Every scenario beyond the refusal sweep mutates the host** — the
depclean run unmerges packages and their recorded files. The sanctioned
target is the QEMU VM (`make qemu_serve`); its overlay dies with the run.
The refusal probes (no session, no check record) are safe anywhere.

## Prerequisites

A reachable server and a client chat connected to it. The check and the
executor require an active session — scenario 1 opens one deliberately.

## Scenarios

### 1. The planner loop

```text
Open a session. Run depclean_check and poll depclean_status until the
planner run completes. Report the removal list — every candidate with its
cpv, slot, and file summary — plus portage's own summary block and any
`!!!` notes, verbatim. Present the list to me and wait; remove nothing
without my explicit approval.
```

Observe:

1. The completion carries the parsed removal list (paginated, in
   depclean's own removal order) — the resolver's answer — with the
   summary block (`Packages installed` … `Number to remove`) and the raw
   lines; the full file lists stay in the journal record, never in the
   response.
2. The journal carries the check record the runner finalized with the
   full per-target snapshots — the record `depclean` gates on, and it
   survives the unmerge and a daemon restart.
3. An empty list is a real answer: the host is already clean, and
   `depclean` would start nothing (`noop`).

### 2. The executor and the leftovers

```text
I approve the list (or name the packages I keep — a kept package is
protected by adding it to the world set, `emerge --noreplace <atom>`, and
re-checking; the tools take no exclusion arguments). Run depclean and
poll depclean_status — while the executor runs, also report what it has
unmerged since the last poll, following the status's own history guidance.
When it completes, present the unmerged packages
and the leftover files — remove nothing without my explicit approval —
and close the loop according to my decision.
```

Observe:

1. `depclean` refuses with `check_required` when the most recent check
   record is missing, unfinished, or failed — the approval is structural,
   enforced by the server, not by the prompt, and an older successful
   record does not cover a later failed check.
2. The run unmerges exactly the checked set — the list the operator saw
   is the list that is removed — and revalidates that every target is
   still installed (`not_installed` otherwise).
3. The completed status reports the unmerged packages and diffs the
   check's journal snapshot against the disk: whatever CONTENTS never
   recorded survives, and each confirmed path goes through `delete_path`
   — protection checks and per-path audit included.
4. The journal shows the check record, the deferred executor record
   finalized by the runner, and any deletions.
5. Every status response carries `observed_at` — the server's clock at the
   response moment; the executor's `running` payload carries a
   `history_hint` pointing at `package_uninstall_history` for the
   interval's history, while the planner's `running` carries none — the
   check unmerges nothing. An in-progress package may read `failed: true`
   in the history until its completion line lands — the status is
   authoritative for the run state.

### 3. The refusal sweep

```text
With no session active, try the check and depclean. Then open a session
and try depclean with no check record yet. Report every refusal verbatim.
```

Observe:

1. Without a session: `no_active_session` for both tools — the check's
   journal record feeds the gate, and without a session there is nowhere
   to record the decision.
2. Inside a session with no check record: `check_required` naming
   `depclean_check` — no record, no removal.
3. The refusals are safe anywhere — no host state is touched by any of
   them.

## Covers

- `depclean_check`
- `depclean`
- `depclean_status`