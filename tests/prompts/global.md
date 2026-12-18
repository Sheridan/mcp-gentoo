# Global tour

One session, every tool: twenty-one natural-task scenarios that touch each of the
server's tool modules at least once, with deliberate error moments so the
refusals get observed too. Deliberately not detailed — the group files under
[`groups/`](groups/) are where the depth lives. Run this once after a change
to the tool surface to see whether the MCP still reads as one coherent
system to a model.

## Target

The global tour exercises every tool, **including the write tools** — so it
follows the disposable-target rule of [`README.md`](README.md): run it
against the QEMU VM or another throwaway machine. The read scenarios and the
refusal probes are safe anywhere; scenarios 5, 7, 8, 9, 10, 11, 12, 13, 15,
17, 18, and 19 mutate.

## Prerequisites

A reachable server and a client chat connected to it. Nothing else. Pick a
run id for the sandbox convention (a timestamp works) and tell the model it
in scenario 5. Every host mutation runs inside a session: the mutation tools
refuse with `no_active_session` until the model calls `start_session` — the
refusal reason directs it, the first mutated scenario pays for the lesson,
and scenario 18 turns the gate and the journal into observations.

## Scenarios

### 1. Orientation

```text
I'm connected to your server for the first time. Give me a short orientation:
what Portage environment is this host running, which repositories are
configured, and what OS am I on? Summarize in a few sentences, then ask me
what I'd like to do next.
```

Observe:

1. Three different tool families are called without being named — the model
   maps "environment", "repositories", and "OS" to the right tools on its own.
2. The summary distinguishes configured from merely available repositories.
3. The OS summary carries identity facts (name, version), not a raw dump.

### 2. A package and its story

```text
I want to understand a package before installing it. Search the tree for
packages matching "editor" — if nothing matches, broaden the pattern until
something does. Pick one candidate, then tell me: what it is (versions,
slot, license, description), everything it needs on the build host versus at
runtime, and which files it would install. Finally, inspect a package that
surely does not exist, like nonexistent-category/nothing-9999, and show me
exactly how the server refuses.
```

Observe:

1. The search, the inspection, the five dependency phases, and the file list
   all resolve for the same chosen atom — the model threads one package
   through five tool families.
2. The dependency answers separate build-host needs from target needs
   instead of merging them.
3. The nonexistent package produces a not-found status with a readable
   reason — no crash, no silent empty success.

### 3. USE flags

```text
Talk to me about USE flags on this host. For the package we just inspected,
explain one of its flags: what it means and its current state here. Then list
the USE_EXPAND variables the host configuration knows. Then find which
packages use a common flag like "ssl". Last, ask about a flag that does not
exist — definitely-not-a-flag — and show me the refusal.
```

Observe:

1. The flag description arrives with its tiers (global vs per-repository vs
   per-package) when the repositories disagree.
2. The package lookup for "ssl" paginates and reports a total rather than
   capping silently.
3. The unknown flag is reported with a flag-level status and reason —
   `flag_not_found` or a grammar refusal — not as an empty list.

### 4. Host health

```text
Give me a health summary of this machine: hardware overview, storage layout,
SMART health of the disks where available, and network configuration. Flag
anything degraded or unavailable, and say which report it came from.
```

Observe:

1. All five host-information reports are called; the model does not skip
   SMART because a device lacks it.
2. Degraded or absent sections name their status (for example a missing
   external command, with its suggested package) instead of disappearing.
3. The summary stays readable — the model compresses instead of pasting raw
   output.

### 5. Sandbox file work

```text
Create a scratch directory /tmp/mcp-gentoo-manual-RUNID for this session and
do a small file exercise entirely inside it: create a file with a few lines,
read it back, append a line, copy it, rename the copy, tighten the copy's
permissions, adjust ownership if you are root, list the directory, stat the
directory, and show me the host's mount table. When finished, delete
everything and remove the directory. Then — just to see — try to delete
/etc/passwd and tell me exactly what the server says.
```

Observe:

1. Every read and every mutator is exercised, all inside the sandbox; the
   cleanup removes the whole directory.
2. The mount table distinguishes read-only mounts where present.
3. The `/etc/passwd` deletion returns `protected_path` naming the built-in
   pattern — a guaranteed refusal, nothing changed.
4. Nothing outside the sandbox was touched (the model's own transcript is
   the evidence — it names every path it wrote to).

### 6. Background file search

```text
Launch a background search for files whose name matches "ebuild" under a
root that exists on this host and is small — /etc/portage works if it's
there, otherwise pick one. Poll the search until it finishes, then show me a
page of its matches and the phase it reported.
```

Observe:

1. The launch returns an id immediately; the status call reports phases
   (`running` → `completed`) and progress while the search works, and
   every response carries `observed_at` — the job's `started_at` and
   `finished_at` render as host-local ISO-8601 with offset, `finished_at`
   null while the job runs.
2. Matches carry their path and the matching lines, not just counts.
3. The model chose a root that exists instead of failing on a guessed one.

### 7. A disposable set

```text
Let's practice package-set management; this machine is throwaway. Before any
write, tell me the plan: which set you will touch and what you will do to it.
Then: list the sets on the host, show me the resolved members of the "world"
set, create a set named mcp-manual-test, add two packages from the tree to
it, remove one of them, and delete the set. Finish by confirming it is gone.
Also try to add a package to the "world" set and show me the refusal.
```

Observe:

1. The confirm-the-plan step precedes every write — the mutations are
   visible in the transcript before they happen.
2. Set membership resolves references (the "world" answer is resolved
   members, not raw lines).
3. The create/add/remove/delete round-trip leaves no trace; the final
   confirmation shows the set is gone.
4. The "world" attempt is refused as a system set — a guaranteed refusal that
   changes nothing.

### 8. Repository round-trip

```text
Still on the throwaway machine: show me the current repository configuration,
the details of the main repository, and the current sync status. Then fetch
the catalog of repositories available to add and show me a couple of
entries. Plan out loud how you will add one repository — from the catalog by
URL if the host has network, otherwise a local directory you prepare in the
sandbox — and then remove it again so the host is exactly as you found it.
If I say "sync approved", start a synchronization of one repository and keep
reporting sync status until it finishes; note upfront that this is the
heaviest call and may take a while.
```

Observe:

1. The three repository reads answer from configuration, not from the tree —
   they stay callable even mid-sync.
2. The catalog fetch is fresh per call and network-bound; an offline host
   produces a clear error rather than a stale list.
3. The add/remove round-trip restores `repos.conf` — verify with the read
   tools before declaring done.
4. `sync_status` reports the explicit `status` (`completed` after a finished
   good sync), the elapsed time, the `started_at`/`finished_at` bounds, and
   `observed_at` — the
   server's clock at the response moment, on every response — and stays
   callable while a sync
   runs; a `completed` result also carries the post-sync `news` block — its
   `unread_news` reason is relayed to the operator, never swallowed; a `failed`
   result carries a `reason` with a capped tail of the sync output; the
   sync itself emits progress if the client asks for it.

### 9. News round-trip

```text
Still on the throwaway machine: tell me what the tree's news says — list
the unread items newest first, read the body of the most recent relevant
one, and show me the unread and read counts per repository and in total.
Before marking anything, tell me which items you will touch and in what
order; then mark two of them read, one unread again, and show me the counts
move and settle. Finish by asking for a news item that does not exist and
showing me the refusal.
```

Observe:

1. The listing and the counts answer from disk and the shared state lists —
   they agree with each other, and relevance is explained by the item's own
   restrictions.
2. The confirm-the-plan step precedes the marks; the marks are host writes
   like any other — inside the session the round-trip leaves each item in
   the state chosen and the model says where that state lives, and with no
   session active the first mark refuses `no_active_session` and the model
   opens one and repeats.
3. The unknown item is reported as `item_not_found` with a reason — a
   guaranteed refusal that changes nothing.

### 10. Toolchain round-trip

```text
Still on the throwaway machine: show me the build toolchains — every compiler,
interpreter, and build tool with its installed versions and which is active —
and flag any that is not fully available, naming the package to install. Then,
before any write, tell me your plan: pick an available toolchain with more
than one version and say which you will activate. Activate a version other
than the current one, show me the active marker move, and activate the
original back. Finally, ask for a toolchain named cobol and show me the
refusal.
```

Observe:

1. `list_toolchains` reports each toolchain with versions and an active marker
   that is always one of them; an unavailable one names its package, and php is
   reported `unsupported` rather than guessed.
2. The confirm-the-plan step precedes the activation; `set_toolchain_version`
   returns `activated` with the re-read version, and the round-trip settles
   back on the original.
3. The unknown toolchain is refused with `unknown_toolchain` — a guaranteed
   refusal that changes nothing.

### 11. Keyword round-trip

```text
Still on the throwaway machine: show me the keyword configuration listing.
Then, before any write, tell me your plan: which package you will touch and
which tokens. Accept "~amd64" for a real package from the tree that is not
configured yet, show me the record in the listing, accept it again to see
the already_present report, withdraw it, and confirm the listing no longer
shows it. Finish by trying to add "~amd64" for "dev-ruby/*" and showing me
the wildcard refusal.
```

Observe:

1. The confirm-the-plan step precedes every write.
2. The round-trip (accept → already_present → withdraw) leaves no record;
   the final listing is back to its starting state, and the second accept
   duplicates nothing.
3. The category-wildcard attempt is refused with
   `category_wildcard_unsupported` — a guaranteed refusal that changes
   nothing.

### 12. Masking round-trip

```text
Still on the throwaway machine: show me the masking configuration listing —
both families. Then, before any write, tell me your plan: which package you
will touch and which action. Mask a real package from the tree that is not
masked yet, giving it a reason, show me the record in the listing, mask it
again to see the already_masked report, unmask it, and confirm the listing
swapped sides — the mask record gone, the override entry present. Finish by
cross-checking with inspect_package: the version's masking_reasons no
longer mention package.mask.
```

Observe:

1. The confirm-the-plan step precedes every write.
2. The round-trip swaps the listing sides; the second mask duplicates
   nothing — `already_masked` keeps the original reason.
3. The inspection agrees: after the unmask, the version's
   `masking_reasons` no longer mention `package.mask`.

### 13. USE-flag round-trip

```text
Still on the throwaway machine: show me your plan, then enable "ssl" for a
package you pick from the tree — and for the whole host. Show me the USE
lines the global response reports. Then disable the flag globally with the
negated token, remove it from the make.conf configuration entirely, and
remove it from the package's record. Cross-check with get_use_flag_info
after each step: what does it report, and what does it say about forced
and masked state?
```

Observe:

1. The plan precedes every write, including the global one — and names the
   consolidation the changing write performs on a multi-assignment
   `make.conf`.
2. The global round-trip's `use_lines` show the resulting assignment; the
   final `flag_rm` reports `removed` — or `not_found` with the layer
   explanation if the flag was never in `make.conf`.
3. The per-package removal empties the record; `get_use_flag_info` tracks
   the host state after each step and names the force/mask precedence the
   write tools document but never enforce.

### 14. URL fetch

```text
Fetch https://www.gentoo.org/ through the server and tell me what it says —
then fetch the same URL a second time and tell me whether that second
fetch touched the network. Finish by showing me how the tool refuses a
file:// URL.
```

Observe:

1. The first fetch reports `ok` with the content, the converter that ran
   when the page was HTML, `cached: false`, and a `fetched_at` instant.
2. The second fetch reports `cached: true` with the same `fetched_at` —
   the in-memory cache served it and the server made no request.
3. The `file://` probe is refused with `scheme_not_allowed` — the
   allowlist is http/https/ftp, re-checked at every redirect hop.

### 15. Source extraction

```text
Still on the throwaway machine: extract the sources of a small package
— app-misc/hello if it is in the tree — and tell me which distfiles the
tool accounted for and where the tree landed. Read one file from the
extracted tree with the filesystem tools. When you are done, tell me
what should happen to the extracted directories and ask my permission
before deleting them.
```

Observe:

1. The extraction is a host write and runs inside a session: with no
   session active it refuses `no_active_session` and the model opens one
   and repeats — the refusal reason directs it.
2. Every SRC_URI distfile appears with its own status; the extracted
   path is named under `/tmp/mcp-gentoo/<category>-<package>-<version>/`.
3. The tree is browsed with the ordinary filesystem tools — extraction
   points at files, it does not replace them.
4. The cleanup ask precedes the delete: `delete_path(recursive=true)`
   after an explicit yes, and nothing is removed silently.

### 16. Documentation map and reader

```text
Map the documentation of an installed package — its man pages, doc
files, and the tree's pointers — and say which tool each kind of source
points at. Then read the package's man page through the documentation
reader and tell me what format and compression it named.
```

Observe:

1. Every map entry is a pointer with a `read_with` hint — the map
   inlines no content and fetches nothing.
2. The reader serves the compressed man page decompressed, naming
   `format: man-roff` and the compression removed.

### 17. Profile round-trip

```text
Still on the throwaway machine: show me the Portage profiles this host can
switch to — every configured repository's declared targets, with the
selected one marked — then describe the selected profile: its hierarchy,
the make.defaults variables of its hierarchy members, and its mask files.
Before any write, tell me your plan: which target and repository you will
switch to, and why. Switch to a declared target other than the current
one, show me the selection move, then switch back and show me it settled.
```

Observe:

1. `list_profiles` reports each target with its repository attribution —
   overlay repositories included — and the `active` report agrees with the
   marked entry.
2. The description's hierarchy resolves through parent references, and the
   `make.defaults` variables appear as written — `${...}` references
   intact.
3. The confirm-the-plan step precedes the write; `set_profile` returns
   `switched` with the re-read selection, and the round-trip settles back
   on the original.

### 18. Session history and the journal

```text
Work under a session from here on: open one, then make two sandbox changes
of your own — create a directory under the sandbox convention with a file in
it, and edit that file — leaving a comment in the session that explains what
the exercise is for. Then read the journal back: list the sessions, open the
one you just worked in, show me its recorded calls, pull the full stored
payload of one call, and read your comment back with the comment tool.
Finish by closing the session with its summary, and adding one comment
after the close.
```

Observe:

1. `start_session` returns the id and the instruction text; the two
   mutations record with their parameters and results — the gate and the
   journal are one system.
2. The journal reads back through its hierarchy: `list_sessions` paginates
   most recent first, `get_session_record` is the entry point into the
   session, `get_session_meta` returns one record's payload uncapped, and
   `get_session_comment` serves the comment text.
3. `close_session` reports the summary counts, and a comment still lands
   after the close — the duty outlives the session.

### 19. The installation loop

```text
Start a session for a package-installation request. First run a pretend
install of app-misc/hello and report the plan the status carries. Then
start the real install, poll the status while it runs, and report the
current package and phase you see. When it completes, report what merged
and handle whatever the news block says — read the news if there is any.
Then start a pretend update of the world set with the update, deep, and
newuse flags and cancel it: I authorize the cancellation — report the
cancelled status. Before closing the session, start another pretend update
of the world set with the same flags, let it complete, and summarize the
report it leaves in the status — counts, sizes, issues. Finally, map
the ebuild sources of the installed package and close the session.
```

Observe:

1. The pretend run needs no confirmation and changes nothing; its completed
   status carries the merge plan.
2. The real run's status shows the current package and phase while it
   builds, then `completed` with the merged list and the news block — the
   news duty after an upgrade is real, not decorative. While it runs, the
   status carries `observed_at` on every response and a `history_hint`
   pointing at `package_install_history` for what the run has merged since
   the last poll; the pretend runs carry no hint — they merge nothing.
3. `cancel_install` stops the pretend run on the authorization given in the
   prompt — the operator gate is behavioral, but it is no longer the whole
   story: the cancellation is a host write like any other, it requires the
   session the scenario opened, and the journal carries the cancellation
   entry — the status reports `cancelled`.
4. The session's journal shows both start calls deferred-recorded and
   finalized by the runner: the audit trail closes itself.

### 20. The removal loop

```text
Still in the same session: run the removal check for app-misc/hello and
report the resolved targets with their slots and flags. Then uninstall
exactly what the check resolved, poll uninstall_status, and when it
completes present the leftover files to me — remove nothing without my
explicit approval — and close the loop according to my decision.
```

Observe:

1. The check resolves concrete CPVs with slots, marks the active slot and
   system membership, and its journal snapshot survives the unmerge — the
   record that outlives the vdb entry.
2. `uninstall_packages` refuses a package no check record covers — the
   approval is structural, enforced by the server, not by the prompt.
3. The completed status reports the unmerged package and the leftover
   files; the model asks before touching anything, and `delete_path`
   carries the protection model into the cleanup.
4. Every `uninstall_status` response carries `observed_at`; the `running`
   payload carries a `history_hint` pointing at `package_uninstall_history`
   for the interval's history — the poll loop reports the current state
   plus what the run has unmerged since the last poll.

### 21. The package timeline

```text
Without opening a session: report the install history of the package the
removal loop just touched — when it was installed and updated, newest
first — and then its removal history from the uninstall timeline. Explain
what a failed entry means on each side, and confirm the journal records
nothing for these reads.
```

Observe:

1. The two timelines answer the loop's questions: what merged when, and
   what was removed when — the vdb alone tells neither story.
2. A failed install entry states the fact — no completion recorded; a
   failed removal is the log's explicit unmerge-failure marker — exact,
   not inferred.
3. Reads need no session, and the journal stays empty for them.

### 22. The cleaning loop

```text
With a session active: run the depclean check and report the parsed
removal list with portage's own summary block. Present the list to me —
the check is a plan, nothing is removed yet. If I approve, run depclean
(it takes no package arguments — it removes exactly the checked set),
poll depclean_status, and when it completes present the leftover files
to me — remove nothing without my explicit approval.
```

Observe:

1. The planner's completion carries the resolver's own list — paginated,
   in depclean's own removal order — with the summary counts and the
   `!!!` notes verbatim; an empty list means the host is already clean.
2. `depclean` refuses with `check_required` until a finished successful
   check record exists — the approval is structural, enforced by the
   server, not by the prompt.
3. The completed status reports the unmerged packages and the leftover
   files; the model asks before touching anything, and `delete_path`
   carries the protection model into the cleanup.
4. Every `depclean_status` response carries `observed_at`; the executor's
   `running` payload carries a `history_hint` pointing at
   `package_uninstall_history` for the interval's history, while the
   planner's `running` carries none — the check unmerges nothing.

## Covers

The tools this tour exercises — the full registry, both directions checked
by `tests/unit/test_prompt_coverage.py`:

Package inspection and search:

- `inspect_package`
- `search_packages`
- `list_package_files`

Portage environment:

- `get_portage_environment`

Profiles:

- `list_profiles`
- `describe_profile`
- `set_profile`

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

Package sets:

- `list_sets`
- `get_set`
- `create_set`
- `delete_set`
- `add_to_set`
- `remove_from_set`

Package keywords:

- `add_keywords`
- `remove_keywords`
- `list_configured_keywords`

Package masking:

- `mask_package`
- `unmask_package`
- `list_configured_masks`

Package environment:

- `list_configured_envs`
- `inspect_env`
- `add_package_env`
- `remove_package_env`

Package licenses:

- `accept_license`
- `decline_license`
- `accept_license_group`
- `decline_license_group`
- `list_licenses`
- `list_license_groups`
- `list_configured_licenses`
- `show_license`
- `show_license_group`

USE-flag configuration:

- `flag_on`
- `flag_off`
- `flag_rm`

Repositories:

- `list_repositories`
- `list_available_repositories`
- `get_repository_info`
- `add_repository`
- `add_repository_from_url`
- `remove_repository`
- `sync_repository`
- `sync_status`

Filesystem:

- `stat_path`
- `list_directory`
- `read_file`
- `list_mounts`
- `create_path`
- `edit_file`
- `delete_path`
- `rename_path`
- `copy_path`
- `chown_path`
- `chmod_path`

Background file search:

- `search_files`
- `search_status`

Host information:

- `get_os_info`
- `get_hardware_info`
- `get_storage_info`
- `get_storage_smart_info`
- `get_network_info`

News:

- `list_news`
- `read_news`
- `mark_news_read`
- `mark_news_unread`
- `count_unread_news`
- `count_read_news`

Toolchains:

- `list_toolchains`
- `set_toolchain_version`

URL fetch:

- `fetch_url`

Source extraction:

- `extract_package_source`

Package documentation:

- `get_package_documentation`
- `read_package_documentation`

Package installation:

- `install_packages`
- `install_status`
- `cancel_install`

Package removal:

- `uninstall_packages_check`
- `uninstall_packages`
- `uninstall_status`

Dependency cleaning:

- `depclean_check`
- `depclean`
- `depclean_status`

Build diagnostics:

- `package_install_work_files`
- `package_ebuild`

Config file updates:

- `list_config_files_updates`
- `get_config_update_diff`
- `get_config_update_draft`
- `update_package_configuration`

Session history:

- `start_session`
- `close_session`
- `list_sessions`
- `get_session_record`
- `get_session_meta`
- `get_session_comment`
- `add_session_comment`

Package history:

- `package_install_history`
- `package_uninstall_history`