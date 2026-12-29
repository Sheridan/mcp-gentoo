# repositories Specification

## Purpose

Manages the Portage repositories that make up the package tree: listing
installed and available repositories, adding and removing overlays under
guards, reading per-repository meta, and synchronizing the tree asynchronously
with pull-style status.

## Requirements

### Requirement: The server lists installed repositories

The server SHALL expose a tool that lists every repository configured on the
host, sorted by name. Each entry SHALL carry the repository's configuration
facts: name, location, sync type, sync URI, auto-sync flag, priority, whether
it is the main repository, its masters, aliases, and volatile flag. The tool is
read-only.

#### Scenario: A call lists every configured repository

- **WHEN** a client calls the list_repositories tool
- **THEN** the result carries one entry per configured repository, sorted by
  name, each with its name, location, sync type, sync URI, auto-sync flag,
  priority, main flag, masters, aliases, and volatile flag

### Requirement: The server lists available repositories from the remote catalog

The server SHALL expose a tool that lists the repositories available to add,
drawn from the remote catalog. The catalog SHALL be fetched fresh on each call
under a hard timeout and SHALL NOT be cached. Each entry SHALL carry the
repository's name, description, and source (sync type and URI).

#### Scenario: A call lists the available repositories

- **WHEN** a client calls the list_available_repositories tool and the remote
  catalog is reachable
- **THEN** the result carries one entry per catalog repository with its name,
  description, and source type and URI

#### Scenario: The catalog fetch times out or fails

- **WHEN** the remote catalog cannot be fetched within the timeout or the
  network fails
- **THEN** the tool returns a failure status whose reason advises trying again
  later, and neither hangs nor returns a partial list

### Requirement: The server adds a repository from the available catalog

The server SHALL expose a tool that configures a repository by the name of an
available-catalog entry. Before writing configuration the tool SHALL verify the
matching VCS tool is present on the host. Adding SHALL configure the repository
on the host and SHALL NOT synchronize it.

#### Scenario: A catalog repository is added

- **WHEN** a client calls add_repository with the name of a catalog entry whose
  VCS tool is present
- **THEN** the repository is configured on the host and the tool reports success
  without synchronizing it

#### Scenario: The repository is already configured

- **WHEN** the named repository is already installed
- **THEN** the tool reports an already-configured status and writes nothing

#### Scenario: The name is not in the catalog

- **WHEN** the named repository is not in the available catalog
- **THEN** the tool reports a not-found status and writes nothing

#### Scenario: The VCS tool is missing

- **WHEN** the catalog entry's sync type needs a VCS tool that is absent from
  the host
- **THEN** the tool reports a not-added-because-no-tool status and writes no
  configuration

### Requirement: The server adds a repository by URL

The server SHALL expose a tool configuring a repository from a sync URI.
The sync type SHALL come from an explicit parameter or be inferred from the
URI scheme. An http(s) URI without an explicit sync type SHALL be refused,
recommending the caller clarify the type. Before writing the tool SHALL
verify the matching VCS tool is present and SHALL probe the URI to confirm
it is a repository — a sync type without a probe (all but git and rsync) is
accepted on the tool check alone.

#### Scenario: A git URI is added

- **WHEN** a client calls add_repository_from_url with a git:// URI whose tool is
  present and whose probe confirms a repository
- **THEN** the repository is configured with sync type git

#### Scenario: An http(s) URI without a sync type is refused

- **WHEN** the URI is http(s) and no explicit sync type is given
- **THEN** the tool reports an unsupported status recommending the caller
  specify the type, possibly git, and writes nothing

#### Scenario: The URI is not a repository

- **WHEN** the probe of a probed URI does not confirm a repository
- **THEN** the tool reports a probe-failure status and writes nothing

#### Scenario: A sync type without a probe is accepted on the tool check

- **WHEN** the URI's sync type has no probe implementation and the matching
  VCS tool is present
- **THEN** the repository is configured without a probe confirmation

### Requirement: The server removes a repository's configuration and tree

The server SHALL expose a tool that removes an installed repository by name.
Removal SHALL delete both the repository's configuration and its tree contents.
Packages installed from the removed repository are not uninstalled; they become
orphaned and are left to other tools.

#### Scenario: A repository is removed

- **WHEN** a client calls remove_repository for a repository that passes every
  guard
- **THEN** its configuration and tree contents are deleted and the tool reports
  success

#### Scenario: Orphaned packages are left for other tools

- **WHEN** a repository that provided installed packages is removed
- **THEN** those packages remain installed and the result notes they are now
  orphaned

### Requirement: Repository removal is guarded

The remove_repository tool SHALL refuse rather than delete: the main
repository; any repository that another installed repository names as a master;
and any repository that is currently synchronizing. Each refusal SHALL carry a
distinct reason.

#### Scenario: The main repository is refused

- **WHEN** remove_repository is called for the main repository
- **THEN** the tool refuses with a main-repository reason and deletes nothing

#### Scenario: A repository that is another's master is refused

- **WHEN** remove_repository is called for a repository another installed
  repository names as its master
- **THEN** the tool refuses with a reason naming the dependent repository and
  deletes nothing

#### Scenario: A syncing repository is refused

- **WHEN** remove_repository is called for a repository that is currently
  synchronizing
- **THEN** the tool refuses with a sync-in-progress reason and deletes nothing

### Requirement: The server reports a repository's meta

The server SHALL expose a tool that reports one installed repository's meta as
a card: its configuration facts; a tree state of unsynced, initialized, or
synced; the last-sync time when determinable; the repository's self-reported
name; counts of categories, packages, and versions; and whether the tree
carries a git layout.

#### Scenario: A synced repository's meta is reported

- **WHEN** a client calls get_repository_info for a synchronized repository
- **THEN** the result carries its configuration facts, a tree state of synced,
  a last-sync time, its self-reported name, and category, package, and version
  counts

#### Scenario: A just-added repository is reported unsynced

- **WHEN** get_repository_info is called for a repository configured but never
  synchronized
- **THEN** the tree state is unsynced and the result notes the repository must
  be synchronized before it carries packages

#### Scenario: An unknown repository is reported

- **WHEN** get_repository_info is called for a name that is not installed
- **THEN** the tool reports a not-found status

### Requirement: The server synchronizes repositories asynchronously

The server SHALL expose a tool that starts a repository synchronization and
returns immediately. With no repository named it SHALL synchronize the
auto-sync repositories; with names it SHALL synchronize those repositories
regardless of their auto-sync flag. The synchronization runs in the background
and SHALL NOT be aborted.

#### Scenario: Sync-everything starts

- **WHEN** a client calls sync_repository with no repository named and no sync
  is running
- **THEN** a background synchronization of the auto-sync repositories starts and
  the tool reports that it started

#### Scenario: Syncing named repositories

- **WHEN** sync_repository is called with repository names
- **THEN** those repositories are synchronized regardless of their auto-sync
  flag

#### Scenario: A running sync is not aborted

- **WHEN** the call ends or the client disconnects while a synchronization runs
- **THEN** the background synchronization continues to completion

### Requirement: Only one synchronization runs at a time

The server SHALL serialize synchronization: while one runs, a further
sync_repository call SHALL NOT start a second. The synchronization state SHALL
persist across a server restart so a still-running subprocess is detected
rather than overlapped.

#### Scenario: A second sync is refused while one runs

- **WHEN** sync_repository is called while a synchronization is running
- **THEN** the tool reports an already-running status with the running
  repository's details and starts nothing

#### Scenario: An orphaned sync is detected after restart

- **WHEN** the server restarts while a synchronization subprocess is still
  running
- **THEN** the tracker detects the running subprocess and does not start a
  second

### Requirement: The server reports synchronization status

The server SHALL expose a tool that reports the current or most recent
synchronization: whether one is running, which repositories, elapsed time, and
the result when finished. The result SHALL carry an explicit `status` of
`idle` (no synchronization yet), `running`, `completed` (the most recent
synchronization finished with every targeted repository ok), `failed`, or
`interrupted` — a synchronization the previous daemon's shutdown terminated,
reported from the journal until a new synchronization replaces it — alongside
the per-repository results. A result SHALL carry `started_at` and
`finished_at` — host-local ISO-8601 with its UTC offset, `finished_at` null
while a synchronization runs — and a `failed` result SHALL carry a `reason`
shaped from a capped tail of the synchronization subprocess's output. The tool
modifies no package state and SHALL remain callable while a synchronization
runs; its one side effect is finalizing the session journal record per 'The
server finalizes the session record when a synchronization completes'.

#### Scenario: Status during a sync

- **WHEN** a client calls sync_status while a synchronization is running
- **THEN** the result reports status `running`, the repository being
  synchronized, elapsed time, and a null `finished_at`

#### Scenario: Status after a sync

- **WHEN** sync_status is called after a synchronization finishes and every
  targeted repository succeeded
- **THEN** the result reports status `completed` and a per-repository result

#### Scenario: Status after a failed sync

- **WHEN** sync_status is called after a synchronization finishes with at
  least one targeted repository failed
- **THEN** the result reports status `failed`, the per-repository results
  carrying each repository's outcome, and a `reason` carrying a capped tail of
  the synchronization output

#### Scenario: Status before any sync

- **WHEN** sync_status is called and no synchronization has run since the
  server started
- **THEN** the result reports status `idle` and stays callable

#### Scenario: An interrupted sync is reported after the restart

- **GIVEN** the previous daemon's shutdown interrupted a synchronization and no
  new synchronization has started since
- **WHEN** a client calls sync_status
- **THEN** the result reports status `interrupted` with the targeted
  repositories and the recovery line — restart the synchronization

### Requirement: After a successful sync the server reports unread news

After a synchronization succeeds, the sync_status result SHALL carry a `news`
block: an unread-news snapshot counted once, at completion, across every
configured repository with news — status `unread_news` with the total, a
per-repository breakdown, and an attention-phrased reason, `no_unread_news`,
or `unavailable` with a reason. The snapshot SHALL NOT change on later
polls, and no news block SHALL appear for any other state.

#### Scenario: Unread news arrived with the sync

- **WHEN** sync_status is called after a successful synchronization and at
  least one configured repository carries an unread news item
- **THEN** the result carries a news block with status `unread_news`, the
  total unread count, one breakdown entry per repository with unread items,
  and a reason directing the client to the news tools

#### Scenario: The sync brought no news

- **WHEN** sync_status is called after a successful synchronization and no
  configured repository carries an unread news item
- **THEN** the result carries a news block with status `no_unread_news`

#### Scenario: The count cannot be taken

- **WHEN** the unread-news count fails after a successful synchronization
- **THEN** the result carries a news block with status `unavailable` and a
  reason, and the synchronization's own success status and per-repository
  results are still reported

#### Scenario: The snapshot survives operator reads

- **WHEN** a client polls sync_status repeatedly after a successful
  synchronization and the unread news is marked read in between by another
  tool or by eselect
- **THEN** every poll reports the same news block taken at sync completion

#### Scenario: A failed sync reports no news

- **WHEN** sync_status is called after a failed synchronization
- **THEN** the result carries no news block

### Requirement: The server finalizes the session record when a synchronization completes

When `sync_status` first observes that a synchronization has finished —
success or failure — the server SHALL update, in place, the journal record
of the `sync_repository` call that initiated it: `finished` true with the
final per-repository result and, on failure, the `reason`. The initiating
session is the one active when
`sync_repository` was called; finalization SHALL happen exactly once per
synchronization and SHALL proceed even when that session has since closed.
When a controlled stop interrupts a running synchronization, the shutdown
interrupt SHALL finalize the record the same way — `finished` true with the
`interrupted` result — and no later observation SHALL change it.

#### Scenario: A successful sync finalizes the record

- **WHEN** `sync_status` is called after a successful synchronization and
  the initiating session's journal carries the unfinished record of that
  `sync_repository` call
- **THEN** the record is updated in place to `finished` true carrying the
  per-repository result

#### Scenario: A failed sync finalizes the record

- **WHEN** `sync_status` first observes a synchronization that finished with
  a failed repository
- **THEN** the record is finalized with `finished` true and the result
  carrying the failure and its `reason` — finished means concluded, not
  succeeded

#### Scenario: Finalization happens once

- **WHEN** `sync_status` is polled again after the record was finalized
- **THEN** the record is unchanged and no duplicate entry appears

#### Scenario: A closed session still receives finalization

- **WHEN** the initiating session was closed before completion was observed
- **THEN** the closed session's journal receives the update and the session
  does not become active

#### Scenario: The interrupt finalizes on a controlled stop

- **GIVEN** a synchronization is in flight when the service receives the
  shutdown signal
- **WHEN** the shutdown interrupt runs
- **THEN** the record reads `finished` true with the `interrupted` result
