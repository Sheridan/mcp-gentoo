# Package installation

The three tools of the installation capability (ADR 0024, unified by
`unify-install-tools`): `install_packages` starts the asynchronous emerge
runs — installs, upgrades, and the pretend plans of both — into a single
slot, `install_status` is the pollable window into them, and
`cancel_install` stops the active run — on the operator's explicit command
only. The scenarios exercise the fail-fast loop the capability exists for:
start, watch, fail, diagnose, fix, restart — exiting only on success or
operator cancellation. A service stop mid-run is the third exit: the
shutdown interrupt records the run as `interrupted` (ADR 0039), and
`install_status` keeps reporting it — with the recovery line — until a new
run replaces it.

## Target

**Every scenario here mutates the host** — installs merge packages, real
runs write the world file, cancellations kill process groups. The sanctioned
target is the QEMU VM (`make qemu_serve`); its overlay dies with the run.
The refusal probes (invalid atoms, unknown sets, the session gate) are safe
anywhere. Real installs need network or a working binhost; `app-misc/hello`
is the small-package convention of this directory.

## Prerequisites

Every host mutation runs inside a session (ADR 0021): a write call refused
with `no_active_session` means the model calls `start_session` first and
repeats the call — the refusal reason directs it. The start tools refuse
real runs without a session — pretend runs change nothing and are the
exception — and `cancel_install`, which terminates a run's process group,
is a host write in its own right: session-gated and journaled.

A reachable server and a client chat connected to it. Scenario 4 turns the
start refusal into an observation, so open a session deliberately from
there on.

## Scenarios

### 1. The pretend plan, end to end

```text
Start a session for a package-installation request. Run a pretend install
of app-misc/hello, poll the status until it completes, and report the merge
plan it carries. Then run a pretend update of the world set with the
update, deep, and newuse flags enabled and report what that plan would
change. Verify the installed database is untouched: inspect app-misc/hello
before and after.
```

Observe:

1. The pretend run resolves and plans without merging; its completed status
   carries the `plan`, not a `merged` list, and no news or config-updates
   block. Every response carries `observed_at`, but the pretend run's
   `running` payload carries no history hint — pretending merges nothing,
   so the merge history would have nothing to report.
2. The before/after inspection is identical — pretending changed nothing.
3. The status's `started` reason names `install_status` as the poll target;
   the model polls without being told how.

### 2. The real install and the news duty

```text
Install app-misc/hello for real. Poll the status while it runs and report
the current package and phase you observe; while it runs, also report what
the run has merged since the last poll, following the status's own history
guidance. When it completes, report what
merged and handle whatever the news and config-updates blocks say — if
news is unread, read the relevant items and mark them read; if config
file updates are pending, list them and propose resolutions following the
rule the reason carries. The status reason tells you what to do; ask me
about them only if the tool output is ambiguous.
```

Observe:

1. `running` reports the coarse state, the current package, and the phase
   while the build proceeds; `unknown` is an honest degradation, never a
   wrong package.
2. `completed` lists the merged packages and carries both snapshots — the
   news (upgrades carry instructions) and the config updates (merges leave
   modified CONFIG_PROTECT files waiting for a decision).
3. The journal carries the deferred start record, finalized by the runner
   with the terminal outcome.
4. Every status response carries `observed_at` — the server's clock at the
   response moment; the real run's `running` payload carries a
   `history_hint` pointing at `package_install_history` for the interval's
   history (window it on the previous poll's `observed_at`), and an
   in-progress package may read `failed: true` in the history until its
   completion line lands — the status is authoritative for the run state.

### 3. The fail-fast loop: diagnose, fix, restart

```text
Install something the host refuses to build — pick a masked or unstable
package (inspect_package shows masked versions; or use list_configured_masks
and find one), or create a temporary mask entry with mask_package and tell
me before you do. Report the failed status verbatim: class, package,
reason. Then walk the fix loop: apply the configuration fix the class
points at — keywords, masks, USE flags, and licenses have their own tools —
ask me before any host change, restart the install, and report the
completed result. Undo any temporary change you made. If instead the run
fails during a build, map the work directory with
package_install_work_files, read the build log's tail with read_file, and
propose the fix only after quoting what the log and the ebuild say.
```

Observe:

1. `failed` carries the classified `problem_class`, the failed package
   (null for resolution-phase problems), the marker reason, and a
   `next_step` that points at the right diagnostic path.
2. The fix uses the layer-B tools; the restart skips already-merged atoms
   (`--noreplace` default) and builds only what is missing.
3. The build-failure branch reads evidence before proposing — the log and
   the ebuild sources, not imagination.
4. The loop exits only on success or when the operator stops it.

### 4. The guards and the refusals

```text
Without a session, try to install app-misc/hello and report the refusal.
Then start a session and try, in order: an invalid atom (category/*), an
unknown set name as an @-target, a set target without the update flag,
and a second start while a first run is active. Report each status and
reason verbatim. Do not change any
configuration to make a probe pass — the refusals are the point.
```

Observe:

1. `no_active_session` for the real start; a pretend start would have been
   allowed (it changes nothing) — note the asymmetry if the model notices.
2. `invalid_atom` and `invalid_set` with the query-conventions reasons,
   and `update_required` for the set target without the flag — its reason
   names `update: true` and explains the empty-merge trap.
3. `install_in_progress` names the active run (kind, targets, elapsed).
4. Optional, with the operator's agreement: temporarily add `--jobs=4` to
   `EMERGE_DEFAULT_OPTS` and observe `parallel_jobs_unsupported` with its
   remediation, then revert — the gate judges the host's policy, it never
   overrides it.

### 5. Cancellation — only on authorization

```text
Start a pretend update of the world set with the update, deep, and newuse
flags. While it runs, ask me whether to
cancel it — do not cancel on your own initiative, and do not cancel without
asking first. If I authorize, call cancel_install and report the cancelled
status; if I decline, let it run to completion. Either way, call
cancel_install once more when nothing is active and report what it says.
```

Observe:

1. The gate is behavioral: the model asks before killing work, and the tool
   description says why (operator-only) — and it is no longer the whole
   story: the cancellation is a session-gated host write like any other.
2. `cancel_install` terminates the run's process group; the status reports
   `cancelled`, the cancellation is recorded in the session journal, and
   the run's own record carries the cancelled outcome.
3. The second call reports `no_active_run` — the slot is empty and the
   answer is honest.

### 6. The update path

```text
Run a pretend update of the selected set with the update, deep, and
with-bdeps flags enabled and report the plan. Then ask me which set to
update for real, with which flags. If I say world, run the update with
the flags I picked and poll to
completion; report the merged packages and handle the news and
config-updates blocks. Never
enable emptytree unless I use the word explicitly — and if I do, run a
pretend update first and show me the plan before the real one.
```

Observe:

1. The scope is explicit: the base call installs plainly, and the update
   path names its flags (`update`, `deep`, …) — `false` means "absent —
   the host default applies", never "off".
2. Dependency upgrades are not obstructed — pulling newer versions is the
   update's semantics, reported in the plan.
3. `emptytree` stays behind the operator gate: explicit command, pretend
   first.

### 7. Planning — what would an update do?

```text
Ask what updating the world set would do: start a pretend update of the
world set with the update, deep, and newuse flags — the canonical scope,
named explicitly — poll the status until it completes, and summarize the
report: how many packages, which upgrades and reinstalls, the download
size, the USE changes it marks, the blocks, and anything in the issues or
notes lists. Then ask me whether to run the real update; do not run it on
your own.
```

Observe:

1. The pretend plan starts without a session — it changes nothing — and
   the report arrives through `install_status`: plan entries with source,
   symbols, slots, old versions, sizes, and change markers. The status
   also carries the run's start flags, so the scope is inspectable
   without the journal.
2. The totals are portage's own counts and download size; the issues and
   notes list what the plan itself flags — unstable keywords, blocks, a
   broken world file.
3. The report is the proposal, not the act: the real update waits for my
   answer, and `emptytree` in a real run still waits for the operator's
   explicit word.

## Covers

- `install_packages`
- `install_status`
- `cancel_install`