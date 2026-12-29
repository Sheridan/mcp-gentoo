# Repositories

The repository surface in depth — the project's second write capability:
three reads over configuration, one over the remote catalog, four mutators
that edit `repos.conf` and the trees (ADR 0010), and the sync machinery
with its guard.

## Target

**The read scenarios are safe on any server; the catalog scenario needs
network.** The write scenarios — adding, removing, synchronizing — require
a **disposable target**: they edit the repository configuration and trees
under the repository base. The QEMU VM is the sanctioned target. Synchronizing
is the heaviest call in the whole surface; on a fresh VM it can take a while,
and the scenario says so out loud before starting.

Every write scenario carries the confirm-the-plan step: the model lists the
mutations it intends before performing them.

## Prerequisites

Every host mutation runs inside a session (ADR 0021): a write call refused
with `no_active_session` means the model calls `start_session` first and
repeats the call — the refusal reason directs it.

A reachable server and a client chat connected to it. The write scenarios
assume root (the VM's service runs as root) and, for the catalog and
URL scenarios, network access.

## Scenarios

### 1. The configured picture — safe anywhere

```text
Show me the repositories this host is configured with: every one with its
location, sync type and URI, auto-sync flag, priority, masters, and whether
it is the main repository. Then give me the full card for the main
repository — its sync state, the tree's self-reported name, its category,
package, and version counts, and whether its tree is a git checkout. Finish
by asking for a repository that does not exist.
```

Observe:

1. The list answers from configuration, sorted by name — it reads no tree,
   so it stays callable even while a synchronization runs.
2. The card combines configuration facts with tree facts: the sync state
   (`unsynced`, `initialized`, `synced`), the counts, the git flag; an
   unsynced repository is noted as needing a sync.
3. An unknown repository returns `repository_not_found` with a reason.
4. `sync_status` reports `idle` when nothing has run — and stays callable
   at all times, including mid-sync. A sync the previous daemon's shutdown
   interrupted is reported as `interrupted`, with the targeted repositories
   and the recovery line (ADR 0039), until a new sync replaces it.

### 2. The catalog — needs network

```text
Fetch the catalog of repositories available to add and show me a few
entries with their descriptions and source URIs, plus the total. If the
host has no network, show me exactly how the failure reads.
```

Observe:

1. The catalog is fetched fresh under a hard timeout and never cached — the
   result reflects the catalog as of this call, and the model says so.
2. Entries carry name, description, source type, and source URI; the listing
   paginates with a total.
3. An offline host returns `fetch_failed` with a reason advising a retry —
   never a stale list dressed up as fresh.

### 3. The add/remove round-trip — disposable target only

```text
We are on a throwaway machine. Before any write, tell me your plan: which
repository you will add, from where, and how you will restore the host.
Then: add one repository from the catalog by name — the host must have the
VCS tool its sync type needs, or the call refuses; show me the confirmation
and note that it is configured but not yet synchronized. Then remove it
again, and confirm with a fresh listing that the host is exactly as you
found it. Also show me two refusals: adding the main repository's name as
if it were new, and removing the main repository.
```

Observe:

1. The plan precedes the writes — visible mutations, then execution.
2. `add_repository` writes the configuration into the server-owned
   repos.conf subfile without synchronizing; the `ok` result carries
   location, sync type, and sync URI plus the "not yet synchronized" note —
   the tree stays empty until a sync runs.
3. A missing VCS tool refuses with `no_tool`; an already-configured name
   refuses with `already_configured`.
4. `remove_repository` refuses the main repository (`main_repository` —
   every overlay inherits from it) and any repository another installed
   repository names as its master (`is_master`); when it does remove, the
   result carries the `tree_removed` flag.
5. The final listing matches the first read — the round-trip left no trace.

### 4. Adding by URL — disposable target only

```text
Still on the throwaway machine. Plan first, then execute: add a repository
from a sync URI — a git or rsync URI of an existing Gentoo overlay works.
Show me how the sync type was decided. Then try an http(s) URI without an
explicit sync type and show me the refusal. Then try a URI that does not
carry a repository and show me how the probe failure reads. Clean up
whatever succeeded.
```

Observe:

1. The sync type is taken from the explicit parameter when given, else
   inferred from an unambiguous scheme (`git://`, `rsync://`, `svn://`) —
   and the model reports which happened.
2. An http(s) URI without an explicit type is refused as `unsupported` —
   never guessed.
3. Git and rsync URIs are probed before the configuration is written; a URI
   that carries no repository returns `probe_failed`. Nothing was written
   for the failed adds — verify with a listing.
4. The successful add is removed again; the host is restored.

### 5. The sync flow — disposable target only, the heaviest call

```text
Last exercise, still throwaway. Plan first: tell me what you will
synchronize and that this is the heaviest call in the surface and may take
a while. Then start a synchronization of one repository by name, and while
it runs: poll the sync status and report its status, elapsed time, the
observation moment it carries, and which
repositories it covers; ask the main repository's card — it reads the tree,
so it should refuse with the sync-in-progress status; and try to start a
second synchronization and show me what happens. Wait for the first sync to
finish and report the explicit status and the per-repository results — and
if the finished result carries a news block, relay what it says: unread news
must reach my attention.
```

Observe:

1. `sync_repository` returns at once with `started` — the sync runs on a
   background thread and the client stays free.
2. `sync_status` stays callable mid-sync: status `running`, elapsed time,
   the `started_at`/`finished_at` bounds, and the covered repositories; every
   response carries `observed_at` — the
   server's clock at the response moment, in every state; when finished,
   the explicit `status` (`completed`
   or `failed`), with one result per repository.
3. A finished `completed` result carries the `news` block taken once at sync
   completion: `unread_news` with the total, the per-repository breakdown,
   and a reason naming the news tools — the model relays it; or
   `no_unread_news`; or `unavailable` with a reason when the count could not
   be taken. The snapshot does not change on later polls. A `failed` sync
   carries no news block but a `reason` with a capped tail of the sync output.
4. A tree-reading tool called mid-sync refuses with `sync_in_progress` —
   the view of a tree being modified is never returned; configuration
   readers stay callable.
5. A second `sync_repository` while one is in flight reports
   `already_running` with the syncing repositories and elapsed time — and
   starts nothing; a sync is never aborted.
6. The sync was named by the operator's target choice, and the model warned
   about the cost before starting.

## Covers

- `list_repositories`
- `list_available_repositories`
- `get_repository_info`
- `add_repository`
- `add_repository_from_url`
- `remove_repository`
- `sync_repository`
- `sync_status`