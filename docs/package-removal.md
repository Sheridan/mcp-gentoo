# Package removal

The removal capability takes packages off the host — and it is the one
capability whose evidence does not survive its own operation:
`emerge --unmerge` deletes the vdb entry that lists a package's files, and
it leaves behind everything the entry never recorded. So the removal is
two-phase by contract ([ADR 0025](adr/0025-two-phase-package-removal.md)):
a **check** resolves the request and snapshots the files into the session
journal, the operator chooses, and the **uninstall** removes exactly what
was chosen. Three tools do the work (`uninstall_packages_check`,
`uninstall_packages`, `uninstall_status`); cleanup of what survives goes
through the existing [filesystem tools](filesystem-tools.md) (`delete_path`).
The formal requirements live in the `package-removal` capability spec; the
run mechanics (slot, guards, journal, cancellation) are the
[installation run model](package-installation.md) extended by one kind;
the shared conventions live in [Query
conventions](query-conventions.md).

```
uninstall_packages_check (atoms | set | orphans)   synchronous, read-only
        |  resolves to concrete installed CPVs + slots, marks the active
        |  slot, flags @system members and reverse dependencies,
        |  snapshots every target's file list (vdb + runtime)
        v
session journal  <- the snapshot; the coverage gate; the leftover source
        |
        |  the operator chooses concrete targets
        v
uninstall_packages (=cpv | cp:slot, allow_system_removal?)   asynchronous
        |  emerge --unmerge; one slot shared with install/update/pretend
        v
uninstall_status:  idle | running | completed | failed | cancelled | orphaned | interrupted
                    |
                    +-- completed: unmerged + leftover_files (journal
                    |       snapshot diffed against the disk)
                    |       -> present the leftovers to the operator
                    |       -> delete each confirmed path with delete_path
                    +-- failed: lock | unknown + emerge's raw lines
```

## Phase 1 — `uninstall_packages_check`

| Argument | Meaning |
|---|---|
| `atoms` | One or more package atoms in the query-conventions grammar, resolved to **every** installed version and slot. A versionless atom is ambiguous exactly where removal is dangerous, so the report lists every match. |
| `set` | A **user** set (`/etc/portage/sets`, `@` prefix optional). System sets are read-only and report `system_set`. |
| `orphans` | The orphan scope — installed versions absent from every configured tree, the same definition `search_packages` uses. |
| `offset`, `limit` | Pagination of the resolved package list (default limit 64, query-conventions). |

Exactly one mode: zero or several report `invalid_target`. The call requires
an active session (its record is the decision the uninstall gates on) and
refuses during a sync (`sync_in_progress`, tree readers).

Each reported target carries:

| Field | Meaning |
|---|---|
| `cpv`, `slot` | The installed version and its slot, exactly as the vdb records them. |
| `active_slot` | A still-installed package's **runtime** dependencies (`RDEPEND`/`PDEPEND`) reference this slot — the system uses it today. Build-time references are reported and never mark. |
| `in_system_set` | The package is in the `system` set — flagged, never refused: the operator decides. |
| `references` | Every reverse reference behind the mark: source CPV, dependency variable, token verbatim. |
| `file_count`, `file_size` | The snapshot's size — the response carries summaries; the full file lists live in the journal record. |

Atoms or members with nothing installed report `not_installed`; a listing
that fails is a `warning`, never a silent drop.

**The snapshot.** For every resolved package the check records its full
file list — database contents plus runtime files, via the
[package-files](package-files.md) adapter — in the session journal's
`tools_called.json`, uncapped and independent of the response's pagination.
This is the only surviving record of what belonged to the package: the
unmerge destroys the vdb entry, and a daemon restart loses the run record —
the journal survives both.

**Why the active-slot mark is computed.** Portage has no cheap
resolver-level "selected slot" API (verified on 3.0.83). A slot is active
when an installed package's runtime dependencies reference it
slot-compatibly — `vardb.match` semantics, the same matcher `emerge` acts
through. On the verification stand it reproduces `emerge --depclean`'s own
answer exactly (`virtual/jdk` pulls in `openjdk-bin:25`; slot 27 is free).
Trap: `Atom.match` is **not** slot-aware — it is never used for this.

## Phase 2 — `uninstall_packages`

| Argument | Meaning |
|---|---|
| `packages` | One or more **concrete** package atoms — the `=cpv` or slot-qualified forms the check report resolved. |
| `allow_system_removal` | Default false. **Operator-only** — the override for the `system_set_protected` refusal; set it only upon an explicit operator command. |

The refusal ladder, in order: `invalid_atom` (grammar) → `no_active_session`
→ `sync_in_progress` → `not_installed` (a target vanished after the check —
re-run the check) → `check_required` (the session's journal carries no
check record covering the package — no record, no removal) →
`system_set_protected` (a `system`-set member without the override) →
`install_in_progress` (the shared slot is busy; the payload names the
holder's `kind`). The jobs gate does not apply: unmerge compiles nothing.

A bare `category/package` atom removes **every** installed version and slot
of its package (verified: `emerge -pC dev-java/openjdk-bin` selected both
slots) — which is why the check resolves to concrete targets and the
uninstall takes only those. The run journals a deferred record
(`finished: false`) that the runner finalizes with `unmerged` at the
terminal outcome; `cancel_install` cancels it like any run (mid-unmerge
cancellation is best effort — re-check and restart to finish).

## The status window — `uninstall_status`

`idle` before any uninstall run; `running` with the coarse state
(`resolving` through the plan and emerge's built-in 5-second safety
countdown, `unmerging` per package); `completed` with the `unmerged` list
and the leftover report; `failed` with `problem_class` (`lock` when the
database lock killed it, `unknown` otherwise) and emerge's raw lines;
`cancelled`; `orphaned` with the surviving pid; `interrupted` — a run the
previous daemon's shutdown terminated (ADR 0039), reported from its
finalized journal record with the recovery line until a new run replaces
it. Strictly read-only — the install tools' `install_status` reports
install, update, and pretend runs.

Every response carries `observed_at` — the server's clock at the response
moment, in every state. While the run is `running`, the payload carries a
`history_hint`: the interval's history lives in the emerge log and
`package_uninstall_history` reports it. The poll loop reports the current
state **plus the interval**: window the history tool between the previous
poll's `observed_at` and this one, bootstrapping the first window from
`started_at`. Two caveats travel with the recipe: the package being
unmerged may read `failed: true` in the history until its completion line
lands — `uninstall_status` is authoritative for the run's state — and the
log is host-wide, so an operator's direct emerge falls inside the window
too, and its lines may lag slightly. Uninstall runs have no pretend mode,
so every `running` response carries the hint.

The leftover report diffs the journal snapshot against the disk: the files
that survived the unmerge, per package, paginated with counts and total
size. What survive is exactly what CONTENTS never recorded — runtime data,
runtime-created configuration (verified on the stand: every recorded file,
the package's own empty directories, the vdb entry, and the `@world`
reference are removed; synthetic `/var/lib` and `/etc` files are not).
The report's reason directs the client to **present the leftovers to the
operator and ask before removing anything**; each confirmed path goes
through `delete_path`, which carries the protection model and its own
audit entry. Where protection refuses a path, protection wins.

## Refusal vocabulary

| Status | Meaning |
|---|---|
| `invalid_target` | Not exactly one mode (atoms / set / orphans). |
| `invalid_atom` | A package atom violates the query-conventions grammar. |
| `invalid_set` | The host carries no set with that name. |
| `system_set` | The set is a system set — read-only, no removal target. |
| `not_installed` | Nothing installed matches (check: per-atom entries; uninstall: a target vanished). |
| `check_required` | No check record in the session covers the package. |
| `system_set_protected` | A `system`-set member without `allow_system_removal`. |
| `invalid_page` | The pagination arguments (`offset`, `limit`) are outside the query-conventions domain — the call refuses before resolving or reading. |
| `no_active_session`, `sync_in_progress`, `install_in_progress` | The shared conventions (query-conventions, the run model). |

## Host facts verified on the stand

Portage 3.0.83 on the QEMU test host, 2026-12-15 (fixtures
`tests/integration/fixtures/emerge-output/u1–u3`): a bare unmerge atom
selects every installed slot; `:slot` and `=cpv` are exact; the unmerge
prints a warning banner, the `selected:`/`protected:`/`omitted:` block, the
safety countdown, and per-package `>>> Unmerging (N of M) <cpv>...` markers
— with **no completion marker**, the exit code is the outcome; a no-match
atom fails with `--- Couldn't find '<atom>' to unmerge.`; the database-lock
wait is informational (`waiting for lock ... [ ok ]` — the run waits and
continues); the lock file uses `fcntl` record locks, so a `flock(1)` holder
does not contend.