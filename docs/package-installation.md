# Package installation

The installation capability merges packages onto the host — the one
operation no typed Portage API should carry — and wraps it in the
fail-fast loop the service's whole design serves: **start, watch, fail,
diagnose, fix, restart**, exiting only on success or operator
cancellation. Three tools do the work (`install_packages`,
`install_status`, `cancel_install`); two read-only maps finish the
diagnosis leg
([Build diagnostics](package-build-diagnostics.md)). The set-update and
planning-query tools that once existed were unified into `install_packages`
(change `unify-install-tools`). The formal requirements live in the
`package-installation` capability spec; the execution model lives in
[ADR 0024](adr/0024-installation-run-model.md); the shared request/response
conventions live in [Query conventions](query-conventions.md); the emerge
behaviors every marker and gate here was verified against live are in
[the traps page](portage-api-traps.md) (traps 48–57 and 63–68, Portage
3.0.83).

```
install_packages                              (start; one slot, all kinds)
        |
        v
install_status:  idle | running | completed | failed | cancelled | orphaned | interrupted
                    |                    |
                    |                    +-- failed: class + package + reason
                    |                         -> package_install_work_files
                    |                         -> read_file on temp/build.log
                    |                         -> fix with the layer-B tools
                    |                         -> restart the same call
                    +-- completed: merged + news snapshot -> read the news
```

Everything runs as an `emerge` subprocess (ADR 0003): `--color=n`, an
explicit `--keep-going=n` (the fail-fast invariant — a run dies at the
first problem, and the command-line flag beats `EMERGE_DEFAULT_OPTS`'
implied `-k`), `LC_ALL=C`, output captured line by line. The runner never
passes `--jobs` and never passes `--ignore-default-opts`: the host's
parallelism policy is judged by the pre-launch gate, not overridden.
Pretend runs always carry `--verbose` (trap 57: verbosity 3 is the only
level that prints the merge list the planning report is parsed from).

## Starting a run: `install_packages`

The single start tool: it installs **or upgrades** the targets by starting
an asynchronous emerge run and answering `started` immediately.

### Targets

A target is a bare package atom (the query-conventions grammar; a rejected
atom reports `invalid_atom`) or an `@`-prefixed set name (`@world`,
`@selected`, `@system`, or a user set — `list_sets` shows what the host
carries; an unknown set reports `invalid_set`). The `@` is what identifies
a set; a bare `world` follows the atom grammar and is rejected as one.
Mixed target lists are allowed — one emerge invocation carries one flag
set.

A set target requires `update: true`: without it the call refuses with
`update_required`. The guard exists because `emerge` against a set without
`--update` merges nothing on a healthy host — the run would complete with
an empty merge list that reads as a success.

### Scope flags

The base run is a **plain install** of the targets — every scope flag
defaults false, and false means the flag is absent and the host default
applies. The canonical deep update is `update`+`deep`+`newuse` (emerge's
`-uDN`); name the scope explicitly, and plan with `pretend` first.

| Argument | Meaning |
|---|---|
| `update` | `--update`: upgrade the targets to the best available version. Implies `--selective`, so `noreplace` is moot: installed atoms rebuild only for a newer version or a USE-change rebuild. Dependency upgrades are not obstructed — pulling newer dependency versions is the update's semantics, and the plan reports them. |
| `deep` | `--deep`: consider the entire dependency tree, catching updates in libraries no package lists directly. Meaningful with `update`; a no-op without it (trap 66: the install path resolves dependencies transitively anyway). |
| `newuse` | `--newuse`: rebuild installed members whose USE flags changed since compilation — IUSE changes and toggled disabled flags included. Strictly subsumes `changed_use` (trap 67): passing both behaves as `newuse` alone. |
| `changed_use` | `--changed-use`: the narrower rebuild — enabled-flag changes only. |
| `with_bdeps` | `--with-bdeps=y`: account for build-time dependencies in the calculation. |
| `emptytree` | `--emptytree`: rebuild the targets and their deep dependency tree as though nothing were installed. **Operator-only** — the description says so, and a pretend run should come first. |
| `noreplace` | Default true — already-installed atoms are skipped instead of remerged (`--noreplace`; emerge's default *would* remerge them — trap 48), which is what makes the restart of a failed run cheap. False restores remerge — unless `update`, `newuse`, or `changed_use` is set: all three imply `--selective` (traps 63–64), so with a rebuild flag, false skips up-to-date atoms instead of remerging. Moot under `update` (the runner omits the flag). |
| `add_to_world` | Default true — atom targets join `@world`. False installs oneshot (`--oneshot`), leaving them outside `@world`. |
| `pretend` | Planning mode — see below. |

The verified interaction of the rebuild flags with the install defaults
(all checked against Portage 3.0.83, traps 63–65):

| Call shape (installed atom) | USE unchanged | USE changed |
|---|---|---|
| Default (`noreplace: true`) | skip | skip — unless `changed_use`/`newuse`, which **rebuild** (`--noreplace` does not cancel it) |
| `noreplace: false` | **remerge** (trap 48); with `changed_use`/`newuse`: **skip** (`--selective` implied) | **remerge**, or a USE-marked rebuild with `changed_use`/`newuse` |
| `update: true` (`noreplace` moot) | skip when up to date; upgrade when newer exists | rebuild via `changed_use`/`newuse`; otherwise skip unless a newer version exists |

### What a start returns

`started` with `kind`, `targets`, `pretend`, and the eight scope booleans
echoed flat — plus the run proceeding on a background thread. Only **one
run is active at a time**; the slot is shared by install, update, and
pretend (design decision 2 of ADR 0024). Real runs require an active
session and journal a deferred record (`finished: false`) that the runner
finalizes at the terminal outcome — or that the shutdown interrupt
finalizes with the `interrupted` result when a controlled stop ended the
run (ADR 0039) — even when the initiating session has closed, so
`finished: false` in the journal means exactly one thing: the outcome is
unknown because the daemon died without running the interrupt. A restarted
daemon detects a live orphan through the PID file
(`/run/mcp-gentoo/install.pid`) and refuses new starts until it is stopped;
`install_status` reports it as `orphaned`.

## Watching a run: `install_status`

Strictly read-only (the journal finalization is runner-side, unlike
`sync_status`). It reports the current or most recent run:

| State | Carries |
|---|---|
| `idle` | No run since the daemon started. |
| `running` | `state` (`resolving` → `building` → `finishing`), `current_package`, `phase` (`unpack`…`merge`) — parsed from emerge's own output markers, degrading honestly to `unknown`, never to a wrong package. `elapsed`, `started_at`. |
| `completed` | `merged` (the packages the run merged), `elapsed`, and the `news` snapshot — see below. A pretend run carries `plan` instead (the merge list with its `N`/`U`/`D`/`R` symbols) and no news. |
| `failed` | `problem_class` (the enum below), `failed_package` (null for resolution-phase problems — they have no build directory), `phase` when known, `reason` (emerge's own marker, extracted), and `next_step` pointing at the right diagnostic path. No raw output tails: the build log is read through the diagnostics maps and the filesystem tools. |
| `cancelled` | The operator's stop, and the restart-repairs-anything note. |
| `orphaned` | A live emerge process from a previous daemon instance, with its pid. |
| `interrupted` | A run the previous daemon's shutdown terminated (ADR 0039): `kind`, `targets`, `interrupted_at`, the reason, and the recovery line — restart the run, already-merged packages are skipped. Reported from the finalized journal record until a new run replaces it. |

Every reported state carries the run's **start flags** flat (`update`,
`deep`, `newuse`, `changed_use`, `with_bdeps`, `emptytree`, `noreplace`,
`add_to_world`): with one start tool and no canonical defaults, the scope
varies run to run, and the status is the window clients poll — the flags
ride it so the scope is inspectable without the journal.

Every response also carries `observed_at` — the server's clock at the
response moment, in every state. While a real run is `running`, the
payload carries a `history_hint`: the interval's history lives in the
emerge log and `package_install_history` reports it. The poll loop
reports the current state **plus the interval**: window the history tool
between the previous poll's `observed_at` and this one, bootstrapping the
first window from `started_at`. Two caveats travel with the recipe: the
package being built may read `failed: true` in the history until its
completion line lands — `install_status` is authoritative for the run's
state — and the log is host-wide, so an operator's direct emerge falls
inside the window too, and its lines may lag slightly. A pretend run
merges nothing, so its `running` payload carries no hint.

### The failure vocabulary

The `problem_class` enum is stable and spec'd — fetch, digest, mask,
unstable, live, blocker, use-change, slot-conflict, license, compile,
configure, sandbox, test, disk, oom, lock, merge-collision, unknown.
Classification extracts emerge's own markers (verified formats: trap 52);
anything unrecognized degrades to `unknown` with the captured tail rather
than guessing. Two verified subtleties drive the priority order: digest
markers beat the fetch errors the re-fetch attempt produces, and the
specific mask reasons (`package.mask`, `missing keyword`) beat the generic
`masked by:`. The `live` class is a heuristic: a fetch/digest failure whose
package carries a live version shape (`9999`, `_pN`, `YYYYMMDD`).

### The news duty

A completed real run carries an unread GLEP 42 news snapshot — upgrades
often carry post-upgrade instructions in news, and emerge itself says so
(trap 55). The block points at `list_news` / `read_news` /
`mark_news_read`; reading the relevant items is part of the loop, not
optional polish.

## Stopping a run: `cancel_install`

**Only upon an explicit operator command** — the description says so, and
the prompts reinforce it. The authorization spec forbids partitioning the
API by scope, so the operator gate itself is contractual, not mechanical;
that limitation is recorded, not invented away (ADR 0024). What is
mechanical: the cancellation is a host write in its own right — it requires
an active session and the session journal carries the cancellation, so the
history keeps the fact that the run started and was then cancelled, even
for a pretend run, which carries no run record of its own (ADR 0032). The
call terminates the run's whole process group (SIGTERM, a grace period,
SIGKILL — no compiler orphans), moves the state to `cancelled`
synchronously, and the run's journal record finalizes with it. Cancellation
mid-merge is best effort: the restart loop, skipping merged atoms, is the
repair path. An `orphaned` run cannot be cancelled by this tool; its pid is
named there for the operator to stop directly.

## Planning: the pretend mode

Planning is a mode, not a tool: `install_packages(..., pretend=true)`
starts a resolve-and-report run that merges nothing. It needs no session,
writes no journal record, and the parallelism gate does not apply — but it
occupies the single run slot like every run, because a plan read against a
mutating database would be dishonest. The completed report arrives through
`install_status` and is emerge's own planning output, parsed
(source-verified against `_emerge/resolver/output.py` on 3.0.83; trap 57):

| Key | Meaning |
|---|---|
| `plan` | One entry per merge line: `source` (`ebuild`/`binary`), the verbatim `symbols` field and its parsed positions (interactive, new/reinstall, new-slot/replace, fetch-restricted/binhost, update, downgrade, keyword mask), the package identity (`cpv`/`slot`/`repository`), `old` — the previously installed specs (a list: several slots are common), `variables` (`USE`, `LUA_SINGLE_TARGET`, `ABI_X86`, …), `use_changes` — the tokens emerge marks (`*` transition, `%` added or removed), and `size_kib`. |
| `blocks` | The `[blocks …]` annotation lines, verbatim, with the unresolved flag. |
| `totals` | Portage's own `Total: …` summary: the official counts, `size_of_downloads` (raw and normalized to KiB), the `Conflict: N blocks (…)` count when the graph has blocks, and any fetch-restriction note — never recomputed. |
| `resolution` | The dependency-resolution time and the backtrack counters. |
| `issues` | The derived advisories: downgrades, fetch-restricted packages, interactive packages, forced reinstalls, unstable or missing keywords, unresolved blockers. Raw fields first, derivations advisory. |
| `notes` | Portage's `!!!` problem notices — a broken world file, masked-or-missing members. |
| `news_notices` | The news lines the run ends with — post-update reading is part of the loop. |

An unknown merge-line prefix surfaces as a raw entry — a line is never
silently dropped. The report is the proposal, not the act: show it to the
operator before the real run it justifies.

## Guards and refusals

| Status | When |
|---|---|
| `no_active_session` | A real start without an active session (pretend is exempt — it changes nothing), or `cancel_install` without one — the cancellation is a host write like every other. |
| `sync_in_progress` | A start while a repository sync runs — the tree is being modified. |
| `parallel_jobs_unsupported` | `EMERGE_DEFAULT_OPTS` enables emerge-level parallelism (`--jobs=N>1` or a bare `-j`, which means unbounded). The reason recommends removing it or setting `--jobs=1`; `MAKEOPTS` is package-internal parallelism and never triggers it. Pretend is exempt. |
| `install_in_progress` | The single slot is occupied — the refusal names the active run. |
| `update_required` | A set target without `update: true` — `emerge` against a set without `--update` would complete empty. |
| `invalid_atom` / `invalid_set` | The query-conventions grammar / a bare name that is not an atom / an unknown `@`-prefixed set name. |
| `no_active_run` | `cancel_install` with nothing to cancel. |

The guard order is deterministic: target validation → `update_required` →
session → sync → jobs → slot claim, so no refusal ever leaves the slot
taken.