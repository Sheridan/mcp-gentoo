# Proposal

## Why

mcp-gentoo can inspect packages, sets, USE flags, and host configuration, but
it cannot manage the repositories that make up the tree. An LLM client cannot
list the installed overlays, see which are available to add, add or remove an
overlay, read a repository's meta, or sync the tree — all through the server.
The `portage-environment` spec already deferred the repos.conf blob to "a
dedicated structured tool"; this change is that tool. Introducing async sync
also requires a cross-cutting guard so tree-reading tools never return an
inconsistent view while a sync is mutating the tree.

This change introduces **spec-level behavior** (a new `repositories`
capability and a modified `query-conventions`), so `skip_specs` is not set.

## What Changes

- **New `repositories` capability** — eight tools:
  - `list_repositories` — installed repositories with their config facts
    (name, location, sync_type, sync_uri, auto_sync, priority, main flag,
    masters, aliases, volatile).
  - `list_available_repositories` — the remote catalog
    (`api.gentoo.org/overlays/repositories.xml`), fetched directly with a hard
    timeout and no cache; a network failure returns a "try again later" status.
  - `add_repository` — add from the available catalog by name; checks the
    matching VCS tool is present; writes an INI section into our own
    repos.conf subfile.
  - `add_repository_from_url` — add by URL; sync_type given or inferred from
    the scheme; an http(s) URL returns a "clarify the type (maybe git?)" status;
    probes the remote and checks the tool.
  - `remove_repository` — removes the config section and the tree; refuses the
    main repository and any repository another installed repository names as a
    master; refuses to remove a repository that is syncing.
  - `get_repository_info` — a repository meta card: config facts plus tree
    state (unsynced/initialized/synced, last-sync time, self-reported name,
    category/package/version counts, git-layout flag).
  - `sync_repository` — starts `emerge --sync [names]` asynchronously (no names
    = the auto-sync repositories); serialized; no abort.
  - `sync_status` — pull-style status: running? which repository? elapsed?
    result?
- **Cross-cutting sync guard** — tree-reading tools (package inspection,
  search, dependencies, the USE-flag tools, and the tree-resolving set tools)
  refuse with a new `sync_in_progress` status while a sync runs. Config- and
  network-only tools are unaffected.
- **New ADR (0010)** — the repository write boundary (direct INI edits per the
  ADR 0009 precedent, the `emerge` subprocess for sync per ADR 0003) plus
  async sync serialized by an in-memory tracker and a PID file, and the
  cross-cutting read guard.
- **Deployment configuration** — the default location for new repositories
  (`/var/db/repos/<name>`), overridable in `mcp-gentoo.toml`.

Existing tool output is unchanged outside a sync; the new `sync_in_progress`
refusal occurs only while a sync is active, so this is additive, not breaking.

## Capabilities

### New Capabilities

- `repositories`: repository management — listing installed and available
  repositories, adding by name or URL with tool-presence checks and a remote
  probe, removing with main/master guards, per-repository meta, and async sync
  with pull-style status.

### Modified Capabilities

- `query-conventions`: adds a cross-cutting requirement that tree-reading
  tools refuse with a `sync_in_progress` status and reason while a repository
  sync is in progress, alongside the existing progress-signalling and
  hides-nothing conventions. The status is defined once here as a shared
  refusal, not restated per tool.

## Impact

- **Code**: a new repositories tool module and its support (repos.conf INI
  editing, repositories.xml fetch, the `emerge` sync subprocess, the sync-state
  tracker). The sync-guard check is added at the entry of the existing
  tree-reading tools: `package_info`, `package_dependencies`, `package_search`,
  `get_flag_info`, `find_flag_packages`, `list_flag_names`,
  `list_use_expands`, `get_set`, `search_packages_in_set`.
- **Portage access**: repository reads go through the typed facade; a new
  sanctioned adapter (or an extension of `portage_read.py`) for repos.conf
  access updates the boundary audit in `tests/unit/test_portage_boundary.py`.
- **Logging**: the sync runs `emerge` as a subprocess; its output handling
  respects the stderr-only convention (ADR 0002).
- **Deployment**: `deployment/config.example.toml` and the config loader gain
  the new-repository location default.
- **Docs**: `docs/repositories.md` (tool reference) and the new ADR.
- **Tests**: unit (fake Portage / files) and integration (real Portage) for the
  eight tools and the sync guard.

**Environment constraints (verified on the target host, Portage 3.0.83):**

- `emerge --sync` takes no exclusive lock (`AsynchronousLock` is build/merge
  only), so the daemon must serialize syncs itself.
- The remote catalog is `https://api.gentoo.org/overlays/repositories.xml`
  (eselect's `REMOTE_LIST_URI`); eselect is not required, and its `wget` carries
  no timeout.
- No universal cheap package cache: `pkg_desc_index` is absent on gentoo and
  `md5-cache` is missing on 8 of 14 repositories, so package/version counts use
  a directory walk, not a Portage index.
- `metadata/timestamp.chk` means different things per sync type — rsync writes
  it (≈ sync time), git repositories carry it as tracked CI content — so
  "last synced" is approximate for git.
- `masters` is optional; Portage defaults a non-main repository's masters to the
  main repo, and on this host every overlay has `masters=gentoo`, so the master
  removal guard rarely fires beyond the main-repository protection.
- `settings.repositories` / `RepoConfig` expose name, location, sync_type,
  sync_uri, auto_sync, priority, main_repo, masters, aliases, volatile.