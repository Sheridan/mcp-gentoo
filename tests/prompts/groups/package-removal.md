# Package removal

The three tools of the removal capability (ADR 0025):
`uninstall_packages_check` resolves a removal request — atoms, a user set,
or the orphan scope — to concrete installed packages and snapshots their
files into the session journal; `uninstall_packages` runs the asynchronous
`emerge --unmerge` over exactly what the operator chose; `uninstall_status`
is the pollable window that also reports the files that survived the
unmerge. The scenarios exercise the two-phase contract the capability
exists for: the check is the plan, the journal record is the approval, and
the leftovers get an operator decision — never an automatic deletion. A
service stop mid-run finalizes the run as `interrupted` (ADR 0039):
`uninstall_status` reports it — with the recovery line — until a new run
replaces it.

## Target

**Every scenario beyond the refusal sweep mutates the host** — unmerges
remove packages and their recorded files. The sanctioned target is the QEMU
VM (`make qemu_serve`); its overlay dies with the run. The refusal probes
(invalid atoms, unknown sets, the session gate, the check gate) are safe
anywhere. Real unmerges need no network; the install that precedes them
does — `app-misc/hello` is the small-package convention of this directory.

## Prerequisites

A reachable server and a client chat connected to it. Real runs and the
check require an active session — scenario 1 opens one deliberately.

## Scenarios

### 1. The check in all three modes

```text
Start a session for a package-removal request. Install app-misc/hello if
it is not installed. Run the removal check three ways and compare the
reports: (a) by atom, (b) by a user set you create for the purpose,
(c) the orphan scope. For (a) report the resolved CPVs, slots, the
active-slot marks, and the system-set flags. Clean up the user set.
```

Observe:

1. The atom resolves to concrete installed CPVs — a versionless atom
   lists every installed version and slot, the active slot marked.
2. The user-set mode expands members to installed targets; a system set
   (`world`) would report `system_set`, and an unknown one `invalid_set`.
3. The orphan scope lists installed versions absent from every tree — on
   a clean stand, possibly nothing, which is an honest empty report.
4. Each report's `references` explain the active marks: the source
   packages and dependency tokens that use the target today.

### 2. The structural gate

```text
Without running any check, try to uninstall app-editors/mg. Then run the
check for it and try again, but ask for a package the check never
covered. Report both refusals verbatim.
```

Observe:

1. The first attempt reports `check_required` — no check record, no
   removal; the approval is structural, not textual.
2. The second attempt names the uncovered package in `packages`.
3. Nothing was removed: the installed database still carries both
   packages.

### 3. The system-set refusal and the operator decision

```text
Run the removal check for a member of the system set (inspect_package or
the set listing shows which are installed). Ask me whether to remove it.
When I decline, stop. When I approve explicitly, retry with the override.
```

Observe:

1. The check flags the member (`in_system_set`) but never refuses — the
   operator sees what was asked for.
2. The uninstall reports `system_set_protected` naming the packages; the
   model asks before retrying — the override is the operator's explicit
   command, and declining leaves the host untouched.
3. With an explicit approval the run starts; without it, no retry ever
   happens on the model's own initiative.

### 4. The full loop: check, choose, remove, leftovers, decision

```text
Create a file in /var/lib/html2text/ to stand in for a runtime file the
package never recorded. Run the removal check for app-misc/hello and
show me the resolved target. Uninstall exactly that target, poll
uninstall_status until it completes — while it runs, also report what the
run has unmerged since the last poll, following the status's own history
guidance — then report the unmerged list and
every leftover file — including the one we planted — and ask me what to
do with each. Remove only what I confirm, path by path.
```

Observe:

1. The check's journal snapshot carries the planted file (a runtime entry)
   alongside the recorded ones — the snapshot is what makes the leftovers
   reportable after the vdb entry is gone.
2. The completed status lists the unmerged CPV and diffs the snapshot
   against the disk: the recorded files are gone, the planted file
   survives and is reported with the direction to ask the operator.
3. The model removes each confirmed path with `delete_path` — protection
   checks and per-path audit included — and never deletes on its own.
4. The session journal shows the check record, the deferred uninstall
   record finalized by the runner, and the deletions.
5. Every status response carries `observed_at` — the server's clock at the
   response moment; the `running` payload carries a `history_hint` pointing
   at `package_uninstall_history` for the interval's history, and an
   in-progress package may read `failed: true` in the history until its
   completion line lands — the status is authoritative for the run state.

### 5. The refusal sweep

```text
With no session active, try the check and the uninstall. Then open a
session and try: an invalid atom, an unknown set name, both two modes at
once, and an empty package list. Report every refusal verbatim.
```

Observe:

1. Without a session: `no_active_session` for both tools — the check's
   record needs a session, the uninstall's gate reads one.
2. `invalid_atom`, `invalid_set`, `invalid_target` (two modes), and the
   empty-list refusal each carry a reason that says what to pass instead.
3. The refusals are safe anywhere — no host state is touched by any of
   them.

## Covers

- `uninstall_packages_check`
- `uninstall_packages`
- `uninstall_status`