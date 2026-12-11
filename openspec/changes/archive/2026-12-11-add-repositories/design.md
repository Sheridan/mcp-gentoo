# Design

## Context

See proposal.md — Why. The current state that shapes the approach:

- **Typed facade + write boundary.** All Portage access crosses one typed
  adapter; `tests/unit/test_portage_boundary.py` sanctions exactly
  `portage_read.py` (reads) and `portage_sets.py` (the sets write adapter).
  [ADR 0003](../../../docs/adr/0003-typed-portage-facade.md) routes reads
  through the Portage API and writes through `emerge`; [ADR 0009](../../../docs/adr/0009-sets-write-boundary.md)
  recorded the first exception — set files are configuration data edited by
  direct atomic file writes, not `emerge`.
- **Long-operation precedent.** `scan_runner.py` runs a blocking scan on a
  worker thread with progress and cooperative abort. Sync is different: it is
  a subprocess the client wants to *pull* status from, not abort.
- **Authorization.** One static token, no interlock on destructive operations
  ([ADR 0006](../../../docs/adr/0006-static-token-authorization.md)) — the
  same model `delete_set` already runs under.
- **Verified host constraints** (Portage 3.0.83): `emerge --sync` takes no
  exclusive lock; there is no universal package cache (`pkg_desc_index` absent
  on gentoo, `md5-cache` missing on 8 of 14 repos); `metadata/timestamp.chk`
  is syncer-written for rsync but tracked CI content for git; `masters` is
  optional and defaults to the main repo.

## Goals / Non-Goals

**Goals:**

- Eight repository tools over the typed facade and the established write
  boundary, plus a cross-cutting sync guard.
- Asynchronous sync with pull-style status and daemon-side serialization.
- Record the mixed write boundary and the sync machinery in
  [ADR 0010](../../../docs/adr/0010-repository-write-boundary-and-sync-guard.md).

**Non-Goals:**

- Uninstalling orphaned packages (left to other tools).
- eselect integration, catalog caching, local-repo creation (`eselect create`),
  sync abort, serializing a manual admin `emerge --sync`, and enriching
  `get_repository_info` with remote-catalog descriptions.

## Decisions

### 1. No eselect; direct fetch, direct INI edits, `emerge` for sync

eselect is only a wrapper over three primitives (download the catalog, edit
repos.conf, `rm -r` a tree) and performs no sync of its own. Depending on it
would add a third boundary the project has not sanctioned, and its catalog
fetch uses `wget` with no timeout — it hung for minutes during exploration
while `curl` fetched the same file in under a second. So: the catalog is
fetched directly, repos.conf is edited directly, and sync goes through
`emerge` per ADR 0003.

*Alternative considered:* shelling out to `eselect repository` — rejected for
the unbounded network fetch and fragile output parsing.

### 2. Write boundary: INI edits for add/remove, `emerge` subprocess for sync → ADR 0010

add/remove are configuration edits, so they follow the ADR 0009 precedent:
direct, atomic file writes, never `emerge`. sync is a merge-orchestration
operation, so it goes through the `emerge` subprocess per ADR 0003. A single
capability spanning both, plus the async/PID machinery and the read guard, is
load-bearing enough for its own ADR.

repos.conf is INI with comments; a `configparser` round-trip would drop them
(the exact reason ADR 0009 rejected `EditablePackageSet.write()`). So adds
write a new section into a server-owned subfile
(`/etc/portage/repos.conf/mcp-gentoo.conf`) via atomic tempfile + `os.replace`,
and removes excise one section by line surgery across the existing files,
preserving everything the server does not own.

*Alternative considered:* `configparser` round-trip — rejected (comment loss).

### 3. A new sanctioned read adapter, `portage_repositories.py`

Listing installed repositories and reading their config facts goes through
`settings.repositories` / `RepoConfig`, which is a Portage read. Rather than
bloat the already-1400-line `portage_read.py` (focused on package and flag
reads), a small dedicated adapter crosses the boundary and returns frozen
dataclasses. This mirrors ADR 0009 sanctioning `portage_sets.py` as a second
adapter; the boundary audit gains `portage_repositories.py`. The INI editing,
catalog fetch, and sync subprocess import no Portage, so they need no
sanction.

*Alternative considered:* extending `portage_read.py` — rejected (size and
concern mixing).

### 4. Catalog fetch: urllib, hard timeout, no cache

`list_available_repositories` fetches
`https://api.gentoo.org/overlays/repositories.xml` fresh per call under a hard
timeout, parsed with the standard library's XML. No cache: the operation is
rare (the user's call), and a timeout turns the hang that killed eselect into a
fast `fetch_failed` "try again later" status.

*Alternative considered:* a TTL cache — rejected (rare operation; staleness is
a cost with no benefit here).

### 5. Package/version counts come from one directory walk

No universal cheap cache exists, so `get_repository_info` counts categories,
packages (CP), and versions (CPV) with a single `os.scandir` walk of the tree
— plain file I/O, no Portage lock. One walk yields all three counts; on gentoo
(~30k CPVs) it is sub-second to a second, acceptable for a one-shot info call
that is blocked during sync anyway.

*Alternative considered:* `portdb.cp_all(trees=[repo])` or `pkg_desc_index` /
`md5-cache` — rejected (need the Portage lock and setup, and the caches are not
universal).

### 6. `last_sync` reads `timestamp.chk`, with a git caveat

The last-sync time is `metadata/timestamp.chk` (the file `emerge --info`
itself reads), falling back to `timestamp.x`, then unknown. For rsync repos the
syncer writes it (≈ sync time); for git repos it is tracked CI content, so the
value is approximate. This limitation is documented, not hidden.

### 7. Sync serialization: in-memory tracker + PID file with a liveness check

`emerge --sync` takes no lock, so the daemon serializes. The in-memory tracker
(the sync subprocess handle, repos, start time, result) is the source of truth
for pull status and serializes the daemon's own concurrent calls. A PID file
with an `os.kill(pid, 0)` liveness check survives a daemon restart so an
orphaned sync subprocess is detected instead of overlapped.

*Alternatives considered:* a bare `flock` lock file — rejected (the lock is
released when the daemon dies while the orphaned `emerge` child keeps running,
so a restarted daemon would not see it); in-memory only — rejected (lost on
restart); a process-table scan as the primary mechanism — rejected as fragile,
though it remains the only way to catch a manual admin sync, which is
documented as an unsupported limitation.

### 8. Async sync with pull status, not blocking-with-push

`sync_repository` starts the sync in the background and returns immediately;
`sync_status` is polled. An LLM client does not reliably surface MCP progress
notifications, so a pull-style status tool is the dependable way for it to see
the process run — and it frees the client to do other work while the sync
proceeds. No abort: killing `emerge`/`rsync` mid-flight is riskier than letting
a idempotent sync finish.

*Alternatives considered:* blocking with `ctx.report_progress` push — rejected
(push unreliable for LLM visibility); a single capped-wait tool — rejected
(holds a worker thread and creates a done-vs-restart ambiguity).

### 9. The sync guard is one shared predicate

A lightweight sync-state module exposes `is_syncing()`; the tree-reading tools
(`package_info`, `package_dependencies`, `package_search`, the four USE-flag
tools, `get_set`, `search_packages_in_set`) check it at entry and refuse with
`sync_in_progress`. Config- and network-only tools do not check it. The
convention is defined once in `query-conventions` rather than restated per
tool, matching how shared statuses (`invalid_atom`) already live there.

*Alternative considered:* a per-tool status-enum member — rejected
(duplication across five capabilities for one behavior).

### 10. Removal guards: main, master, syncing

`remove_repository` refuses the main repository; refuses any repository another
installed repository names as a master (deleting it would make Portage print
"Unavailable repository … referenced by masters entry" on every config load);
and refuses a repository that is currently syncing (deleting a tree under a
running rsync/git write). Orphaned packages are explicitly out of scope. On
this host the master guard rarely fires beyond main protection — every overlay
is a leaf — but it is the safety net for overlay chains.

### 11. add-by-URL never guesses an http(s) sync type

`git://`, `rsync://`, `svn://` infer their type from the scheme; an http(s) URI
without an explicit type is refused with a "clarify the type, possibly git?"
status rather than guessed, because https is ambiguous (git-over-https or a
plain tarball). The tool checks the VCS tool is present first — an absent tool
is the not-added-because-no-tool status, and the probe never runs — then probes
the remote: `git ls-remote --exit-code` for git URLs of any scheme (https,
`git://`, ssh; the tool check has already established `git` is present, so one
command covers them all and reads the refs rather than just an HTTP endpoint),
a bounded `rsync` listing for rsync. Other sync types have no lightweight probe
and fall back to the tool check alone.

### 12. Sync subprocess output is captured, not forwarded

The `emerge` subprocess writes to stdout/stderr; the sync runner captures it
and derives a per-repository result from the exit code and output tail for
`sync_status`, logging the captured stream at debug. Raw emerge output is not
dumped to the client, and nothing is written to stdout (ADR 0002).

### 13. Test strategy

Unit tests stay independent of Gentoo and Portage: the INI editing, catalog
parsing, count walk, sync-state tracker, and guards are exercised with fakes
and fixture files. Real-Portage behavior (repo listing, sync, guard refusal
against a live tree) lives in `tests/integration`.

## Risks / Trade-offs

- **[Risk] A manual admin `emerge --sync` is not serialized** against a daemon
  sync, so two syncs could touch one tree. → *Mitigation:* documented
  limitation; the daemon's own syncs are serialized by the tracker + PID file;
  a process-table scan could be added later as a catch-all.
- **[Risk] INI line surgery could corrupt repos.conf.** → *Mitigation:* atomic
  tempfile + `os.replace`, excise only the exact section, preserve all other
  content, unit-tested against fixture repos.conf trees.
- **[Risk] The catalog fetch is a network dependency.** → *Mitigation:* hard
  timeout, `fetch_failed` "try again later", no cache to go stale.
- **[Risk] `last_sync` is approximate for git repos.** → *Mitigation:*
  documented; report `timestamp.chk` when present, else unknown.
- **[Trade-off] No catalog cache.** Accepted — rare operation, and a timeout
  already bounds the cost of a miss.
- **[Trade-off] Async sync adds tracker + PID machinery.** Accepted — the user
  wants pull-style visibility and the ability to do other work mid-sync.

## Migration Plan

Additive change: the eight tools are new, and the sync guard is inert unless a
sync is running, so no existing behavior changes outside a sync. The new
deployment option (new-repository location) ships with the Portage-standard
default, so no administrator action is required. Rollback is removing the tools
and the guard; there is no persisted state to migrate. Deploy is a daemon
restart.

## Open Questions

- The exact `emerge` output parsing that yields a clean per-repository result
  for `sync_status` (implementation detail; the spec fixes the observable
  outcome).
- The PID-file location (`/run/mcp-gentoo/` vs `/var/...`) and final tool /
  parameter names — both settle during implementation without changing the
  specs.