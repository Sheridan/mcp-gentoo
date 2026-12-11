# Tasks

## 1. Read foundations — installed-repository adapter and catalog fetch

- [x] 1.1 Create `src/mcp_gentoo/portage_repositories.py`, the sanctioned read adapter returning installed repositories and their config facts (name, location, sync_type, sync_uri, auto_sync, priority, main flag, masters, aliases, volatile) as frozen dataclasses over `settings.repositories`; verify with unit tests against fake settings/RepoConfig and a clean `mypy` run.
- [x] 1.2 Update `tests/unit/test_portage_boundary.py` to sanction `portage_repositories.py` alongside `portage_read.py` and `portage_sets.py`; verify the audit passes and still rejects a third unsanctioned importer.
- [x] 1.3 Create `src/mcp_gentoo/repo_catalog.py` fetching `https://api.gentoo.org/overlays/repositories.xml` under a hard timeout with stdlib XML, parsing name/description/source (type, URI); verify with unit tests over a fixture XML and a mocked fetch whose timeout yields a fetch-failed result.

## 2. repos.conf configuration writes

- [x] 2.1 Create `src/mcp_gentoo/repos_conf.py` adding a repository section by atomic tempfile + `os.replace` into the server-owned subfile `/etc/portage/repos.conf/mcp-gentoo.conf`; verify with unit tests over a fixture repos.conf tree that the section lands and comments in other files are preserved.
- [x] 2.2 Implement section removal by line surgery across the repos.conf files, excising only the named section; verify with unit tests that removing one section leaves every other section and all comments intact, and that the write is atomic.

## 3. Add support — tool presence and remote probe

- [x] 3.1 Implement the VCS-tool presence check mapping a sync type to its binary (git, rsync, svn, hg, cvs) via `shutil.which`; verify with unit tests that an absent tool yields a not-added-because-no-tool outcome.
- [x] 3.2 Implement the remote probe — `git ls-remote --exit-code` for git URLs of any scheme (the tool check runs first, so `git` is guaranteed present), a bounded `rsync` listing for rsync, and other sync types unsupported (they fall back to the tool check); verify with unit tests (mocked subprocess) that a valid repository passes, an invalid one fails, and a timeout is a failure.

## 4. Sync machinery — state tracker and runner

- [x] 4.1 Create `src/mcp_gentoo/sync_state.py` holding the in-memory tracker (running?, repositories, start time, result, subprocess handle) behind a threading lock, plus a PID file with an `os.kill(pid, 0)` liveness check; verify with unit tests that `is_syncing()` reflects state and detects an orphaned PID across a simulated restart.
- [x] 4.2 Create the async sync runner starting `emerge --sync [names]` in the background, capturing its output and deriving a per-repository result from the exit code; verify with unit tests over a fake subprocess that starting returns started/already-running and the status reports running then completed.

## 5. Cross-cutting sync guard

- [x] 5.1 Add an `is_syncing()` entry check to the tree-reading tools (`package_info`, `package_dependencies`, `package_search`, `get_flag_info`, `find_flag_packages`, `list_flag_names`, `list_use_expands`, `get_set`, `search_packages_in_set`) returning a `sync_in_progress` status with a reason; verify with unit tests that each refuses during a sync and proceeds when none runs.
- [x] 5.2 Verify the config/network-only tools (`portage_environment`, `list_repositories`, `list_available_repositories`, `list_sets`, `sync_status`) do not refuse during a sync; verify with unit tests that they proceed while `is_syncing()` is true.

## 6. Repository read tools

- [x] 6.1 Implement the `get_repository_info` tree-state reads — unsynced/initialized/synced state, last-sync (timestamp.chk → timestamp.x → unknown), self-reported repo_name, category/package/version counts from one directory walk, and the git-layout flag; verify with unit tests over a fixture tree.
- [x] 6.2 Implement the `list_repositories` and `list_available_repositories` handlers shaping adapter/catalog results sorted and paginated per query-conventions; verify with unit tests covering a normal page and an empty catalog.
- [x] 6.3 Start `src/mcp_gentoo/repositories.py` with a `register()` that adds the read tools; verify with a unit test that registration adds them.

## 7. Repository write and sync tools

- [x] 7.1 Add the new-repository location default (Portage-standard `/var/db/repos/<name>`, overridable) to the config loader and `deployment/config.example.toml`; verify with a unit test of the default and an override.
- [x] 7.2 Implement the `add_repository` handler (catalog lookup, tool-presence check, INI write) with statuses ok / already-configured / not-found / no-tool; verify with unit tests over fakes for each status.
- [x] 7.3 Implement the `add_repository_from_url` handler (sync_type explicit or inferred from scheme; http(s) without a type refused as unsupported; probe + tool check; INI write); verify with unit tests for git/rsync inference, the http(s) refusal, and a probe failure.
- [x] 7.4 Implement the `remove_repository` handler with the main, master, and syncing guards and the config + tree removal, noting orphaned packages; verify with unit tests that each guard refuses with its distinct reason and that a permitted removal deletes section and tree.
- [x] 7.5 Implement the `sync_repository` and `sync_status` handlers over the sync runner and tracker; verify with unit tests that sync-everything and sync-named start asynchronously, a second start reports already-running, and status reports progress then result.
- [x] 7.6 Complete `register()` with all eight tools and wire `repositories.register(server)` in `server.py`; verify with an integration test that the server exposes eight repository tools and `make check` passes.

## 8. ADR and documentation

- [x] 8.1 Write `docs/adr/0010-repository-write-boundary-and-sync-guard.md` recording the mixed write boundary (INI edits per ADR 0009 + `emerge` sync per ADR 0003), the in-memory + PID serialization, and the cross-cutting read guard, with the evidence and alternatives from design.md; verify it is numbered, short, and `make doc` builds.
- [x] 8.2 Write `docs/repositories.md` documenting all eight tools and their response shapes; verify `make doc` builds it and the documented commands run as written.

## 9. Integration coverage

- [x] 9.1 Add real-Portage integration tests covering installed/available listing, add by name and URL, removal with each guard, `get_repository_info` counts, sync with status, and the guard refusing tree tools during a sync; verify `make check` passes including `tests/integration`.

## Workflow follow-up

- Archive the change after review is satisfied (`openspec archive add-repositories`); the project lifecycle runs the commit-and-push action automatically on archive completion.
- Verify the archived result: the `repositories` spec lands under `openspec/specs/`, the `query-conventions` delta is applied, and ADR 0010 is present.