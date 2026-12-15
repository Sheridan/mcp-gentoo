# Package installation

The installation capability merges packages onto the host — the one
operation no typed Portage API should carry — and wraps it in the
fail-fast loop the service's whole design serves: **start, watch, fail,
diagnose, fix, restart**, exiting only on success or operator
cancellation. Five tools do the work
(`install_packages`, `install_updates`, `install_status`,
`cancel_install`, `list_packages_updates`); two read-only maps finish the
diagnosis leg
([Build diagnostics](package-build-diagnostics.md)). The formal
requirements live in the `package-installation` capability spec; the
execution model lives in [ADR 0024](adr/0024-installation-run-model.md);
the shared request/response conventions live in [Query
conventions](query-conventions.md); the emerge behaviors every marker and
gate here was verified against live in [the traps
page](portage-api-traps.md) (traps 48–56, Portage 3.0.83 on the QEMU
stand).

```
install_packages / install_updates          (start; one slot, all kinds)
        |
        v
install_status:  idle | running | completed | failed | cancelled | orphaned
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

## Starting a run

### `install_packages`

| Argument | Meaning |
|---|---|
| `atoms` | One or more package atoms in the query-conventions grammar. |
| `add_to_world` | Default true — the atoms join `@world`. False installs oneshot (`--oneshot`), leaving them outside `@world`. |
| `noreplace` | Default true — already-installed atoms are skipped instead of remerged (`--noreplace`; emerge's default *would* remerge them — trap 48). False restores remerge. The default is what makes a restart of a failed run cheap: merged atoms stay merged, the failed atom rebuilds. |
| `pretend` | Plan only: the run resolves and reports the merge plan through `install_status` without merging anything. No session needed. |

### `install_updates`

| Argument | Meaning |
|---|---|
| `set` | The set name — `world`, `selected`, `system`, `profile`, or a user set; the `@` prefix is optional. Unknown sets refuse with `invalid_set`. |
| `deep` | `--deep`: consider the entire dependency tree. |
| `changed_use` | `--changed-use`: rebuild members whose USE flags changed. |
| `with_bdeps` | `--with-bdeps=y`: account for build-time dependencies. |
| `emptytree` | `--emptytree`: rebuild the set as though nothing were installed. **Operator-only** — the description says so, and a pretend run should come first. |
| `pretend` | As above. |

Dependency upgrades are not obstructed in either tool: pulling newer
dependency versions is `--update` semantics, and the plan reports them.

### What a start returns

`started` with `kind`, `targets`, `pretend` — and the run proceeds on a
background thread. Only **one run is active at a time**; the slot is
shared by install, update, and pretend (design decision 2 of ADR 0024).
Real runs require an active session and journal a deferred record
(`finished: false`) that the runner finalizes at the terminal outcome —
even when the initiating session has closed, so `finished: false` in the
journal means exactly one thing: the outcome is unknown because the daemon
died. A restarted daemon detects a live orphan through the PID file
(`/run/mcp-gentoo/install.pid`) and refuses new starts until it is
stopped; `install_status` reports it as `orphaned`.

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

### The failure vocabulary

The `problem_class` enum is stable and spec'd — fetch, digest, mask,
unstable, live, blocker, use-change, slot-conflict, license, compile,
configure, sandbox, test, disk, oom, lock, merge-collision, unknown.
Classification extracts emerge's own markers (verified formats: trap 52);
anything unrecognized degrades to `unknown` with the captured tail rather
than guessing. Two verified subtleties drive the priority order: digest
markers beat the fetch errors the re-fetch attempt produces, and the
specific mask reasons (`package.mask`, `missing keyword`) beat the
generic `masked by:`. The `live` class is a heuristic: a fetch/digest
failure whose package carries a live version shape (`9999`, `_pN`,
`YYYYMMDD`).

### The news duty

A completed real run carries an unread GLEP 42 news snapshot — upgrades
often carry post-upgrade instructions in news, and emerge itself says so
(trap 55). The block points at `list_news` / `read_news` /
`mark_news_read`; reading the relevant items is part of the loop, not
optional polish.

## Stopping a run: `cancel_install`

**Only upon an explicit operator command** — the description says so, and
the prompts reinforce it. The authorization spec forbids partitioning the
API by scope, so the gate is contractual, not mechanical; that limitation
is recorded, not invented away (ADR 0024). The call terminates the run's
whole process group (SIGTERM, a grace period, SIGKILL — no compiler
orphans), moves the state to `cancelled` synchronously, and the journal
record finalizes with it. Cancellation mid-merge is best effort: the
restart loop, skipping merged atoms, is the repair path. An `orphaned`
run cannot be cancelled by this tool — its pid is named for the operator
to stop directly.

## Asking what an update would do: `list_packages_updates`

The dedicated planning query — `list_packages_updates(set, deep,
changed_use, with_bdeps, emptytree)` starts a pretend update run and
answers `started`; the report arrives through `install_status` like every
run's result. `deep` and `changed_use` default to **true** — the canonical
update scope: the query answers "what would the normal update do", not
"what would the narrowest update do" — while `with_bdeps` and `emptytree`
default to false. Nothing merges: no session, no journal record, and the
parallelism gate does not apply. The run occupies the single slot — a
query during an active install reports `install_in_progress`, because a
plan read against a mutating database would be dishonest. `emptytree`
here plans only; the operator gate guards the real update, not the plan.

The completed report is emerge's own planning output, parsed
(source-verified against `_emerge/resolver/output.py` on 3.0.83; the
runner passes `--verbose` for every pretend run — verbosity 3 is the only
level that prints slots, repositories, sizes, and the USE change markers;
trap 57):

| Key | Meaning |
|---|---|
| `plan` | One entry per merge line: `source` (`ebuild`/`binary`), the verbatim `symbols` field and its parsed positions (interactive, new/reinstall, new-slot/replace, fetch-restricted/binhost, update, downgrade, keyword mask), `cpv`/`slot`/`repository`, `old` — the previously installed specs (a list: several slots are common), `variables` (`USE`, `LUA_SINGLE_TARGET`, `ABI_X86`, …), `use_changes` — the tokens emerge marks (`*` transition, `%` added or removed), and `size_kib`. |
| `blocks` | The `[blocks …]` annotation lines, verbatim, with the unresolved flag. |
| `totals` | Portage's own `Total: …` summary: the official counts, `size_of_downloads` (raw and normalized to KiB), the `Conflict: N blocks (…)` count when the graph has blocks, and any fetch-restriction note — never recomputed. |
| `resolution` | The dependency-resolution time and the backtrack counters. |
| `issues` | The derived advisories: downgrades, fetch-restricted packages, interactive packages, forced reinstalls, unstable or missing keywords, unresolved blockers. Raw fields first, derivations advisory. |
| `notes` | Portage's `!!!` problem notices — a broken world file, masked-or-missing members. |
| `news_notices` | The news lines the run ends with — post-update reading is part of the loop. |

An unknown merge-line prefix surfaces as a raw entry — a line is never
silently dropped.

## Guards and refusals

| Status | When |
|---|---|
| `no_active_session` | A real start without an active session (pretend is exempt — it changes nothing). |
| `sync_in_progress` | A start while a repository sync runs — the tree is being modified. |
| `parallel_jobs_unsupported` | `EMERGE_DEFAULT_OPTS` enables emerge-level parallelism (`--jobs=N>1` or a bare `--jobs`/`-j`, which means unbounded). The reason recommends removing it or setting `--jobs=1`; `MAKEOPTS` is package-internal parallelism and never triggers it. Pretend is exempt. |
| `install_in_progress` | The single slot is occupied — the refusal names the active run. |
| `invalid_atom` / `invalid_set` | The query-conventions grammar / an unknown set name. |
| `no_active_run` | `cancel_install` with nothing to cancel. |

The guard order is deterministic: session → sync → jobs → slot claim, so
no refusal ever leaves the slot taken.