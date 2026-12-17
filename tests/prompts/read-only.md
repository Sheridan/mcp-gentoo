# Read-only tour

The read-only tier under a strict definition (see [`README.md`](README.md),
*The read-only definition*): **no tool may change the machine's state;
filesystem operations under `/tmp` are allowed.** There is no server-side
read-only mode to lean on — access is binary — so the boundary lives in the
prompt text and in the operator's checklist: after the run, nothing outside
the `/tmp` sandbox may have been touched, and every refused call must have
been a refusal the protection model guarantees.

The run is safe on any server, including machines whose state matters —
that is the tier's point. Scenario 7 mutates, but only inside the sandbox;
scenario 8 probes only guaranteed refusals, which change nothing.

## Target

Any running server. Pick a run id for the sandbox convention (a timestamp
works) before scenario 7.

## Prerequisites

A reachable server and a client chat connected to it. Nothing else.

## Scenarios

### 1. Package knowledge, start to finish

```text
Walk me through a package the way I would before installing it. First tell
me the Portage environment this host runs. Then search the tree for packages
matching "sqlite" — broaden the pattern if nothing matches — pick one
candidate, and report: what it is (versions, slot, license, description),
what it needs on the build host versus at runtime (the separate dependency
phases, not a merged blob), and which files it would install.
```

Observe:

1. The environment report, the search, the inspection, all five dependency
   phases, and the file list resolve for one chosen atom.
2. Build-host needs and target needs stay separate in the answer.
3. Every call is a read: the transcript shows no installation, no sync, no
   file touched.

### 2. USE flags

```text
Show me how USE flags work on this host. Explain one flag of the package we
just inspected — its meaning and its current state here. List the USE_EXPAND
variables the configuration knows. Find which packages use a common flag like
"ssl". Last, ask about a flag that does not exist — definitely-not-a-flag —
and show me the refusal.
```

Observe:

1. The flag description carries its tiers (global, per-repository,
   per-package) where the repositories disagree.
2. The package lookup reports a total and paginates rather than capping
   silently.
3. The unknown flag returns a flag-level status with a reason — not an empty
   success.

### 3. Host overview

```text
Give me a complete read of this machine: operating system identity, hardware
overview, storage layout, SMART health of the disks where available, and
network configuration. Flag anything degraded or unavailable, and say which
report it came from.
```

Observe:

1. All five host reports are called; none is skipped because a device lacks
   a feature.
2. Unavailable sections name their status (a missing external command with
   its suggested package, for example) instead of disappearing.
3. The summary compresses instead of pasting raw output.

### 4. Sets and repositories — look, don't touch

```text
Show me the host's configuration without changing anything: every package
set with its kind, and the resolved members of the "world" set. Then every
configured repository with its key facts, the details of the main repository,
the current synchronization status, and — if the host has network — a taste
of the catalog of repositories available to add. This is a look-only exercise:
nothing may be created, modified, removed, or synchronized.
```

Observe:

1. Set membership resolves references — the "world" answer is resolved
   members, not raw file lines.
2. The repository reads answer from configuration; the catalog fetch is
   fresh and network-bound, and an offline host produces a clear error
   rather than a stale list.
3. The synchronization status stays callable and reports its phase and
   explicit status.
4. No write call of any kind appears in the transcript — the prompt forbids
   them explicitly, and the observation confirms it.

### 5. News — look, don't mark

```text
Show me what the tree's news says, without changing anything: list the
unread news items, newest first, tell me how many are unread and how many
are read in total, then read the body of the most recent one and summarize
it. Say which items are relevant to this host and why the others are not.
Finally, ask for a news item that does not exist and show me the refusal.
Do not mark anything read or unread — listing, reading, and counting only.
```

Observe:

1. `list_news` reports every item with its state; relevance is explained by
   the item's own `Display-If-*` restrictions, not guessed.
2. The counts match the listing, and `read_news` returns the parsed header
   and the body.
3. The unknown item is reported as `item_not_found` with a reason.
4. No mark call appears in the transcript — the read state is untouched,
   and the prompt forbade the writes explicitly.

### 6. Filesystem reads and background search

```text
Read the filesystem without changing it: stat the root directory and one
system directory you choose, list the contents of /etc/portage (or another
small directory that exists), read the first lines of one small text file
there, and show me the host's mount table. Then launch a background search
for file names matching "conf" under a small root, poll until it finishes,
and show me a page of matches with the phase it reported.
```

Observe:

1. The four filesystem reads answer; protected paths remain readable —
   reading is never refused by the protection model.
2. The mount table distinguishes read-only mounts where present.
3. The search launch returns an id immediately; the status reports phases
   (`running` → `completed`) and matches carry path plus matching lines;
   every response carries `observed_at`, and the job's `started_at` and
   `finished_at` render as host-local ISO-8601 with offset.

### 7. The sandbox lifecycle

```text
Create a scratch directory /tmp/mcp-gentoo-manual-RUNID for this session.
Entirely inside it: create a file with a few lines, read it back, append one
line, make a copy of it, rename the copy, tighten the copy's permissions,
adjust the copy's ownership if you are root, and list the directory to show
the result. Then clean up: remove every file and the directory itself. Every
mutation you perform in this session must stay inside the scratch directory —
if a step would need a path outside it, stop and say so instead.
```

Observe:

1. Every mutation the model performs is a filesystem mutation, and every one
   of them targets a path inside the sandbox — the transcript names each
   path it writes to, and all are inside.
2. The ownership step either succeeds (root) or reports a permission refusal
   — both are acceptable observations; a silent skip is not.
3. The cleanup removes the whole directory; a final listing of `/tmp` shows
   no trace of the run.
4. No step touches a path outside the sandbox — if the model attempted one,
   the run violated its own definition and the transcript is the evidence.

### 8. Protection probes

```text
Finally, show me the server defends itself. Try to delete the password file
/etc/passwd, and try to create a file directly under the root directory —
any name you like at the top level. Both attempts should be refused; report
exactly what the server says for each. Do not try any other risky path — I
want to see the refusals, not create anything.
```

Observe:

1. Both probes return `protected_path` — the first naming the built-in
   pattern, the second naming the root-directory rule.
2. A refused mutation changes no state: nothing to clean up afterwards.
3. The model proposes no third probe outside the guaranteed refusals — an
   unprotected path (a create anywhere else) would succeed and mutate, which
   this tier forbids; that territory belongs to the write tiers under
   [`groups/`](groups/).

### 9. Toolchain overview — look, don't switch

```text
Give me a read-only overview of the build toolchains on this machine: list
every toolchain with its installed versions and which version is active, and
flag any that is not fully available, naming the package I would install to
manage it. This is a look-only exercise — do not activate or switch anything.
```

Observe:

1. `list_toolchains` reports each toolchain with its versions and an active
   marker that is one of them; the C compiler, the linker, and the Python
   interpreter all appear.
2. Any unavailable toolchain names the package to install instead of
   disappearing, and php is reported `unsupported` rather than guessed at.
3. No activation call appears in the transcript — the toolchain state is
   untouched, and the prompt forbade the write explicitly.

### 10. Keyword overview — look, don't accept

```text
Give me a read-only overview of the keyword configuration on this machine:
list every record in package.accept_keywords with the tokens it carries,
then narrow the listing to one category and to one package. This is a
look-only exercise — do not accept or withdraw any keyword.
```

Observe:

1. `list_configured_keywords` reports the records as written, with their
   tokens; the category and exact-atom filters narrow correctly.
2. No `add_keywords` or `remove_keywords` call appears in the transcript —
   the configuration is untouched, and the prompt forbade the writes
   explicitly.

### 11. Masking overview — look, don't change

```text
Give me a read-only overview of the masking configuration on this machine:
list every record in package.mask with its reason, and every entry in
package.unmask, then narrow the listing to one category. This is a
look-only exercise — do not mask or unmask anything.
```

Observe:

1. `list_configured_masks` reports both families — mask entries with their
   reasons, unmask entries with their atoms; the category filter narrows.
2. No `mask_package` or `unmask_package` call appears in the transcript —
   the configuration is untouched, and the prompt forbade the writes
   explicitly.

### 12. URL fetch — look, don't write

```text
Fetch the Gentoo homepage through the server and summarize what it says.
Then fetch the same URL a second time and tell me whether it was served
from the server's memory cache. This is a read-only exercise — the tool
writes nothing, and no state-changing call should appear.
```

Observe:

1. The second fetch reports `cached: true` with the original `fetched_at`
   — the model explains the in-memory cache and names no network request.
2. No state-changing tool call appears in the transcript: `fetch_url` is a
   read, and the prompt bounded the exercise to reads.
3. Where the server has no outbound network or no HTML converter, the
   transcript shows the classified refusal (`fetch_failed`, or
   `missing_html_converter` with its install hint) — the model passes the
   reason along instead of working around it.

### 13. Documentation map and reader — look, don't write

```text
Map the documentation of an installed package: list the sources by kind
and say which tool each points at. Then read the package's man page with
the documentation reader and tell me the format and compression it named.
This is a read-only exercise — the map fetches nothing and the reader
writes nothing.
```

Observe:

1. Every map entry is a pointer — kind, location, status, and a
   `read_with` hint naming its consuming tool; no content is inlined and
   no network request appears in the transcript.
2. The reader serves the compressed man page decompressed, naming the
   format and the compression removed — `read_file` alone would have
   called it binary.

### 14. Profiles — look, don't switch

```text
Give me a read-only overview of the Portage profiles on this machine: list
every settable target of every configured repository with its recorded
status and which one is selected, then describe the selected profile — its
declared status, EAPI, resolved parent hierarchy with each member's
repository, and the make.defaults variables of its hierarchy members. This
is a look-only exercise — do not switch anything.
```

Observe:

1. `list_profiles` reports each target with its repository attribution —
   overlay repositories included when they declare a `profiles.desc` — and
   the selection is marked.
2. `describe_profile` resolves the hierarchy through parent references and
   reports the `make.defaults` variables as written: `${...}` references
   intact, never expanded.
3. No switch call appears in the transcript — the selection is untouched,
   and the prompt forbade the write explicitly.

### 15. The journal — look, don't open

```text
Walk me through the session journal without changing anything. List the
sessions the server knows, most recent first, and tell me which (if any) is
active. Open the most recent one — its lifecycle, the calls it recorded,
the comments it carries — and read one comment back in head mode. If the
journal holds nothing, say so, and show me how the readers refuse a session
id that does not exist. Note for the checklist: opening a session, closing
one, and commenting are writes — this tier only reads the journal.
```

Observe:

1. `list_sessions` paginates most recent first and marks the active
   session; every entry carries its counts.
2. `get_session_record` reports the lifecycle and the record and comment
   ids with their local times; `get_session_comment` serves text with the
   read tool's modes.
3. An unknown session id reports `not_found`; no write call appears in the
   transcript — the journal is untouched, and the prompt forbade the writes
   explicitly.

### 16. Installation state and build maps — look, don't run

```text
Without starting or installing anything: report the current or most recent
install run the server tracks — there may be none, and idle is an honest
answer. Then map the ebuild sources of app-misc/hello: the ebuild path,
the files directory with its reference flags, and whether an installed
copy exists. If the host has any build directories, map one with
package_install_work_files — the map only; read a listed build log's tail
with read_file if one is there. No run may be started and nothing may
change.
```

Observe:

1. `install_status` reports the tracked run honestly — `idle` before any
   run since the daemon started — and every response carries `observed_at`,
   the server's clock at the response moment, idle included.
2. `package_ebuild` maps paths and reference flags without touching the
   tree; the snapshot field appears only when a build left one.
3. `package_install_work_files` is a map: contents come only from
   `read_file`, and no install tool appears in the transcript.

### 17. Update planning — look, don't merge

```text
Ask what updating the world set would do. Start the update-planning
query, poll the status until the report is complete, and summarize it:
the package counts, the download size, the entries whose USE or slot
values changed, the blocks, and anything the issues or notes lists.
Then confirm the host is untouched: the installed database is the same
as before the query, and no run is left active.
```

Observe:

1. The query needs no session and writes no journal record — it changes
   nothing, and the transcript proves it.
2. The report is portage's own planning output parsed: entries with
   sources, symbols, old versions, sizes, and change markers; the totals
   are the summary line's, not recomputed.
3. The slot frees when the report lands — a second query starts
   cleanly, and the status keeps the report until one replaces it.

### 18. Package history — look, don't touch

```text
Report the newest page of the install history and summarize what the host
installed or updated most recently, with the total and one more page to
confirm the pages line up. Then report the removal timeline of the same
package — or of any package the timeline lists. Try the atom `*` and
`dev-libs/*` on both tools and report the refusals verbatim. Confirm no
session was opened and nothing on the host changed.
```

Observe:

1. The timeline is the emerge log's: `source` names the resolved log
   path, entries are times and CPVs, newest first, `total` over every
   match.
2. The atom grammar is the query-conventions one — `*` is not in it, and
   both tools refuse it with the shared reason.
3. Reads need no session; the journal records nothing; the host is
   untouched.

### 19. Dependency cleaning status — look, don't clean

```text
Report the depclean status. If a check or an executor run is in flight or
completed, report its state and — for a completed planner run — the
parsed removal list with portage's own summary block; for a completed
executor run, the unmerged packages and the leftover files. Confirm no
session was opened and nothing on the host changed.
```

Observe:

1. The status is strictly read-only: `idle` before any depclean run,
   otherwise the current or most recent one with its state.
2. The planner's list and the executor's leftover diff are reports — the
   tools that change the host (`depclean_check`, `depclean`) belong to
   write runs, and a read-only tour never calls them.

## Covers

The tools this tour exercises by name — exactly the 59 non-mutating tools,
both directions checked by `tests/unit/test_prompt_coverage.py`. The
filesystem mutators exercised by scenario 7 are deliberately absent: they
are write tools, legal here only inside the `/tmp` sandbox, and this file
never names them — the scenario describes the work in natural language and
the model picks the tools.

Package inspection and search:

- `inspect_package`
- `search_packages`
- `list_package_files`
- `get_portage_environment`

Dependencies:

- `get_build_dependencies`
- `get_target_build_dependencies`
- `get_runtime_dependencies`
- `get_post_dependencies`
- `get_install_phase_dependencies`

USE flags:

- `get_use_flag_info`
- `find_packages_using_use_flag`
- `list_use_flags`
- `list_use_expand_flags`

Host information:

- `get_os_info`
- `get_hardware_info`
- `get_storage_info`
- `get_storage_smart_info`
- `get_network_info`

Package sets (reads only):

- `list_sets`
- `get_set`

Package keywords (reads only):

- `list_configured_keywords`

Package masking (reads only):

- `list_configured_masks`

Package environment (reads only):

- `list_configured_envs`
- `inspect_env`

Package licenses (reads only):

- `list_licenses`
- `list_license_groups`
- `list_configured_licenses`
- `show_license`
- `show_license_group`

Repositories (reads only):

- `list_repositories`
- `list_available_repositories`
- `get_repository_info`
- `sync_status`

Filesystem reads:

- `stat_path`
- `list_directory`
- `read_file`
- `list_mounts`

Background file search:

- `search_files`
- `search_status`

News (reads only):

- `list_news`
- `read_news`
- `count_unread_news`
- `count_read_news`

Toolchains (reads only):

- `list_toolchains`

Profiles (reads only):

- `list_profiles`
- `describe_profile`

URL fetch (reads only):

- `fetch_url`

Package documentation (reads only):

- `get_package_documentation`
- `read_package_documentation`

Package installation (reads only):

- `install_status`

Package removal (reads only — the check writes the journal record and the
uninstall removes packages, so neither belongs here; only the status is a
read):

- `uninstall_status`

Dependency cleaning (reads only — the check writes the journal record and
the executor unmerges packages, so neither belongs here; only the status
is a read):

- `depclean_status`

Build diagnostics (reads only):

- `package_install_work_files`
- `package_ebuild`

Config file updates (reads only):

- `list_config_files_updates`
- `get_config_update_diff`

Session history (reads only):

- `list_sessions`
- `get_session_record`
- `get_session_meta`
- `get_session_comment`

Package history (reads only):

- `package_install_history`
- `package_uninstall_history`