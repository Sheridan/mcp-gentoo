# Repositories

The eight repository tools answer the questions the read tools assume away:
**which repositories make up this tree, and how do you manage them?** They list
what is installed, show what is available to add, add and remove overlays, read a
repository's meta, and synchronize the tree — asynchronously, with pull-style
status. This is the project's second **write** capability: the add/remove tools
edit `/etc/portage/repos.conf`, and sync runs `emerge --sync`. The write
boundary, the async sync machinery, and the cross-cutting read guard are
recorded in [ADR 0010](adr/0010-repository-write-boundary-and-sync-guard.md).
The formal requirements live in the `repositories` capability spec; the shared
request/response conventions live in [Query conventions](query-conventions.md).

While a synchronization runs, the tools that **read the tree** refuse with
`sync_in_progress` — see the [sync guard](#the-sync-guard). The repository
configuration, catalog, and status tools keep working mid-sync.

## Calling them

| Tool | Arguments | What it does |
|---|---|---|
| `list_repositories` | — | Every configured repository with its config facts. |
| `list_available_repositories` | `offset`, `limit` | The remote catalog of overlays you can add, paginated. |
| `get_repository_info` | `name` | One repository's meta card: config facts plus tree state. |
| `add_repository` | `name` | Add a repository from the available catalog, by name. |
| `add_repository_from_url` | `name`, `url`, `sync_type?` | Add a repository from a sync URI. |
| `remove_repository` | `name` | Remove a repository's config section and its tree. |
| `sync_repository` | `repositories?` | Start a background sync (no names = the auto-sync set). |
| `sync_status` | — | The current or most recent sync's progress and result. |

`name` is a repository name; `url` a sync URI; `sync_type` one of `git`,
`rsync`, `svn`, `hg`, `cvs`.

## list_repositories — what is installed

Every repository in the host's Portage configuration, sorted by name, each with
its config facts read through the typed adapter:

```json
{
  "repositories": [
    {
      "name": "gentoo",
      "location": "/storage/ceph/gentoo/portage",
      "sync_type": "rsync",
      "sync_uri": "rsync://rsync.gentoo.org/gentoo-portage",
      "auto_sync": "yes",
      "priority": -1000,
      "is_main": true,
      "masters": [],
      "aliases": [],
      "volatile": true
    }
  ]
}
```

`is_main` marks the main repository (gentoo), which removal guards protect.
`masters` are the repositories this one inherits from. `priority` is the
resolution priority (lower wins; gentoo is `-1000`). This tool reads the
configuration, not the tree, so it keeps working during a sync.

## list_available_repositories — what you can add

The remote catalog (`api.gentoo.org/overlays/repositories.xml`), fetched fresh
under a hard timeout and never cached. Results paginate with `offset`/`limit`
and report `total`:

```json
{
  "status": "ok",
  "repositories": [
    {"name": "guru", "description": "Gentoo Guru overlay",
     "source_type": "git", "source_uri": "https://github.com/gentoo-mirror/guru.git"}
  ],
  "total": 482,
  "offset": 0,
  "limit": 64,
  "reason": null
}
```

When the catalog cannot be fetched, `status` is `fetch_failed` and `reason`
advises trying again later; `repositories` is empty (never partial).
Arguments outside the pagination domain refuse with `invalid_page` before
the catalog is fetched. This tool
is network-bound, not tree-bound, so it keeps working during a sync.

## get_repository_info — one repository's meta card

Config facts plus what a walk of the tree reveals:

```json
{
  "status": "found",
  "repository": "guru",
  "name": "guru",
  "location": "/var/db/repos/guru",
  "sync_type": "git",
  "sync_uri": "https://github.com/gentoo-mirror/guru.git",
  "auto_sync": "yes",
  "priority": null,
  "is_main": false,
  "masters": ["gentoo"],
  "aliases": [],
  "volatile": false,
  "tree_state": "synced",
  "last_sync": "2026-11-26T13:00:20+00:00",
  "repo_name": "guru",
  "categories": 143,
  "packages": 2422,
  "versions": 2510,
  "is_git": true,
  "reason": null
}
```

`tree_state` is `unsynced` (configured but no tree — run `sync_repository`),
`initialized` (tree content, no sync timestamp), or `synced`. `last_sync` comes
from `metadata/timestamp.chk` (then `timestamp.x`), and is **approximate for git
repositories**, where that file is tracked CI content rather than the sync time.
Counts come from one directory walk — there is no universal package cache. An
unknown `name` reports `repository_not_found`. This tool reads the tree, so it
refuses with `sync_in_progress` during a sync.

## add_repository / add_repository_from_url

Both configure a repository **without synchronizing it** — the tree stays empty
until `sync_repository` runs. `add_repository` looks the name up in the catalog
and takes its sync type and URI from there; `add_repository_from_url` takes a
URI you supply, with `sync_type` given or inferred from an unambiguous scheme
(`git://`, `rsync://`, `svn://`). An `http(s)` URI without an explicit type is
refused rather than guessed (it may be git-over-https or a plain tarball). Both
check the host has the VCS tool the sync type needs before writing. The by-URL
path additionally probes the URI to confirm a repository lives there whenever
its sync type has a probe implementation — git and rsync do; a type without
one (svn) is accepted on the tool check alone. A probe that does not confirm a
repository refuses with `probe_failed` and writes nothing.

```json
{"status": "ok", "repository": "guru", "location": "/var/db/repos/guru",
 "sync_type": "git", "sync_uri": "https://github.com/gentoo-mirror/guru.git",
 "reason": "configured but not synchronized; the tree is empty until sync_repository runs"}
```

A new repository's location is under the configured base directory
(`/var/db/repos` by default — see [configuration](#configuration)).

## remove_repository — and its guards

Removes the repository's config section **and** its tree. It refuses, with a
distinct reason, when:

| `status` | When |
|---|---|
| `main_repository` | The name is the main repository — every overlay inherits from it. |
| `is_master` | Another installed repository names it as a `master`; removing it would leave them pointing at a missing master. |
| `syncing` | A synchronization is writing this repository's tree. |
| `not_found` | No configured repository carries the name. |

```json
{"status": "ok", "repository": "guru", "tree_removed": true,
 "reason": "the repository and its tree are removed; packages installed from it remain installed and are now orphaned, left to the other tools"}
```

Packages installed from a removed repository are **not** uninstalled — they
become orphaned and are left to other tools. `tree_removed` is `false` when the
repository was configured but never synchronized (no tree to remove).

## sync_repository / sync_status — asynchronous sync

`sync_repository` starts `emerge --sync` on a background thread and returns at
once, so a client is free to do other work and poll `sync_status`. With no
repository named it synchronizes the **auto-sync** repositories; with names it
synchronizes those regardless of their auto-sync flag. Only one sync runs at a
time — a second call reports `already_running`. A sync is never aborted.

```json
{"status": "started", "repositories": [],
 "reason": "synchronization of the auto-sync repositories started in the background; poll sync_status for progress"}
```

`sync_status` is the pull-style window into it — callable during a sync:

```json
{
  "status": "running",
  "observed_at": "2026-12-18T14:30:00+03:00",
  "running": true,
  "repositories": ["gentoo", "guru"],
  "started_at": "2026-12-18T14:29:17+03:00",
  "finished_at": null,
  "elapsed": 42.7,
  "results": []
}
```

`status` is the explicit outcome — `idle` before any sync, `running` while one
goes, `completed` or `failed` once it finishes, `interrupted` when the previous
daemon's shutdown terminated the sync (ADR 0039) — and `results` then carries one
`{repository, returncode, ok}` per repository. `started_at` and `finished_at`
are the run's host-local ISO-8601 time bounds (`finished_at` is `null` while a
sync runs), and every response carries `observed_at` — the server's clock at the
response moment. A `completed` result also carries a `news` block; a `failed`
result carries a `reason` with a capped tail of the sync output, the subprocess
pipe being the sync's only diagnostic record. An `interrupted` result carries
the targeted repositories, `interrupted_at`, the reason, and the recovery line —
restart the synchronization — reported until a new sync replaces it.

## The sync guard

While a synchronization runs, the tree is being modified, so the tools that read
it refuse with `sync_in_progress` rather than report an inconsistent view:
[package inspection](package-inspection.md), [search](package-search.md),
[dependencies](package-dependencies.md), [USE flags](use-flags.md), and the
tree-resolving [set](package-sets.md) tools. The configuration- and
network-only tools — `get_portage_environment`, `list_repositories`,
`list_available_repositories`, `list_sets`, `sync_status` — and the repository
writes that touch configuration rather than the tree (`add_repository`,
`add_repository_from_url`, `remove_repository` of a *different* repository) keep
working. The convention is defined once in
[query-conventions](query-conventions.md).

## The write boundary

The add/remove tools change host state. They edit `repos.conf` as **direct
atomic file writes** (tempfile + `os.replace`) — never the `emerge` subprocess,
which cannot add or remove a repository section. Sync is the exception: it runs
`emerge --sync` as a subprocess, per [ADR 0003](adr/0003-typed-portage-facade.md).
The full rationale, the rejected alternatives, and the async/PID serialization
are in [ADR 0010](adr/0010-repository-write-boundary-and-sync-guard.md).

### Configuration

- **`MCP_GENTOO_REPOS_BASE`** — the base directory a new repository is placed
  under (`/var/db/repos` by default). The `[repositories] location` config value
  is bridged into this variable at startup; the daemon reads it the same way it
  reads its other settings.
- **`MCP_GENTOO_PORTAGE_CONFIG_ROOT`** — a test seam that redirects where
  `repos.conf` is read and written, so the integration suite exercises the real
  file-edit path without touching the host's `/etc/portage`. Do not set it in
  production.