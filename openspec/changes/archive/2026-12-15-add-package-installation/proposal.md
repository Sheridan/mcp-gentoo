# Proposal

## Why

mcp-gentoo can inspect the tree, write Portage configuration, and sync
repositories, but it cannot merge anything: the LLM client has no way to
install packages, watch a build, diagnose a failure, or stop a runaway run.
Installation is the broadest capability of the service — the hard part is not
spawning emerge, it is covering the whole failure loop: resolution problems
before the build (masks, keywords, blockers, USE changes, licenses), build
failures with diagnosable artifacts, and operator-gated control. This change
adds that loop on the project's established patterns: the background-runner
plus pollable-status shape of `repo_sync`/`sync_state`, the job model of
`search_files`, and the deferred journal records of the session journal.

This change introduces spec-level behavior (new capability specs); it is not
pure tooling, so `skip_specs` does not apply.

## What Changes

- Six new MCP tools:
  - `install_packages` — start an asynchronous install of 1+ atoms
    (`add_to_world`, `noreplace`, `pretend` typed flags);
  - `install_updates` — start an asynchronous update of a selected set
    (typed flags `deep`, `changed_use`, `with_bdeps`, `emptytree`, `pretend`;
    dependency upgrades are not obstructed — that is `--update` semantics);
  - `install_status` — the current or most recent run: `idle` / `running`
    (resolving → building → finishing, with current package and phase parsed
    from emerge's own output markers) / `completed` (merged list plus an
    unread GLEP 42 news snapshot) / `failed` (classified problem enum, failed
    package, marker reason) / `cancelled` / `orphaned`. Strictly read-only.
  - `cancel_install` — kill the active run's process group; operator-only by
    tool-contract text (the authorization spec forbids partitioning the API,
    so the gate lives in the description and the prompts);
  - `package_install_work_files` — read-only map of a package's build work
    directory (phase markers, artifacts with path/exists/size/mtime, context);
    content itself is read with the existing filesystem tools;
  - `package_ebuild` — the ebuild path, the `files/` inventory with
    ebuild-reference flags, the `build-info` snapshot of the ebuild a failed
    build actually used, and the vdb copy for installed packages.
- One-slot asynchronous runner for all run kinds (install, update, pretend):
  a second start while a run is active refuses with `install_in_progress`;
  a start during a repository sync refuses with `sync_in_progress`;
  pre-launch, `EMERGE_DEFAULT_OPTS` is checked and emerge-level parallelism
  (`--jobs=N>1` or a bare `--jobs`/`-j`) refuses with
  `parallel_jobs_unsupported` (pretend is exempt). The runner always passes
  `--keep-going=n` explicitly (host defaults must not weaken the fail-fast
  invariant), never passes `--ignore-default-opts` or `--jobs=1`, pins
  `LC_ALL=C`, captures stdout incrementally (a full pipe would stall emerge),
  and records the child pid so a restarted daemon detects an orphaned run
  (the `sync_state` PID-file pattern).
- Fail-fast loop as the error model: a run dies at the first problem; the
  status reports the classified problem; the LLM investigates with
  `package_install_work_files` plus the filesystem tools, applies fixes with
  the existing layer-B tools (`add_keywords`, `unmask_package`, `flag_on`,
  `accept_license`, …), and restarts the same operation. `install_packages`
  passes `--noreplace` by default so a restart skips atoms that already
  merged — emerge's default would remerge them (verified against the portage
  3.x man page). Exits: success, or operator-ordered cancellation.
- Session-journal integration on the deferred-record pattern: the start call
  journals `finished: false`; the runner finalizes the record itself at
  completion — success, failure, or cancellation — targeting the initiating
  session even when it has closed. `finished: false` therefore means exactly
  one thing: the outcome is unknown (daemon died before conclusion).
- Operator-only gates (`emptytree`, `cancel_install`) live in tool
  descriptions and prompt text; no server-side partitioning exists or is
  invented.
- **Update planning, enriched** (revision after first live use): pretend
  runs pass `--verbose` (portage's verbosity 3 — the only level that
  guarantees slot, repository, mask, per-package size, and USE-change
  markers), and the merge-list parser was rebuilt from the portage source
  grammar (`_emerge/resolver/output.py`, `resolver/output_helpers.py` on
  3.0.83): entries carry source (`ebuild`/`binary`), the verbatim symbol
  field, cpv/slot/repository, the old installed spec, the `VAR="…"`
  variables with `*`/`%` USE-change markers, and per-package size;
  `[blocks …]` lines, the resolution line, and portage's own
  `Total: …, Size of downloads: …` summary are captured too. Unknown line
  prefixes surface as raw entries, never silently dropped.
- **`list_packages_updates`** — a dedicated asynchronous update-planning
  query: it starts a pretend update run through the same runner and slot
  (a plan queried during an active merge would be dishonest — the vdb is in
  flux), needs no session, and delivers the enriched plan, blocks, totals,
  and derived issues through `install_status`. `install_updates(pretend=…)`
  remains for the loop: one mechanism, two entry points.

Out of scope (explicit): package removal and depclean; etc-update / config
conflict resolution — including the `._cfg` auto-scan in run results, which
arrives with a future change; a `reinstall` (force remerge) flag;
`emerge --resume`; automatic run timeouts (operator cancel is the escape
hatch — legitimate builds run for hours); `@preserved-rebuild` automation
(reachable today via `install_updates("@preserved-rebuild")`).

## Capabilities

### New Capabilities

- `package-installation`: the lifecycle of merge operations — starting
  install/update/pretend runs with guards and typed flags, run status states
  with current-package progress and failure classification, the enriched
  update-planning report (merge-list entries, blocks, totals, issues),
  operator-gated cancellation, journal finalization, and the post-success
  news snapshot.
- `package-build-diagnostics`: read-only maps of build evidence — the work
  directory of a package's build (existence, phase markers, artifacts,
  context) and the ebuild sources behind a build (ebuild path, `files/`
  inventory with ebuild references, build snapshot, vdb copy).

### Modified Capabilities

None. The session journal's deferred-record mechanism (design decision 7 of
`add-session-history`), the query-conventions grammars and status/reason
vocabulary, the package-sets read facade, and the filesystem tools are
reused as-is; the new statuses belong to the new capabilities' specs.

## Impact

- **Code**: new runner and run-state modules (pattern: `repo_sync` +
  `sync_state`), tool handlers, server registration; the ebuild/work-directory
  readers go through the existing sanctioned Portage modules behind the
  portage-compat gate (ADR 0023).
- **Conventions touched**: Portage access — merges run as `emerge`
  subprocesses per ADR 0003, never in-process API; logging — runner logging
  on the stderr-only handler (ADR 0002/0018); session journal — runner-side
  finalization, an evolution of the sync status-poll finalization; deployment
  — the daemon runs as root and must be able to read `0700 portage:portage`
  build directories (to be documented).
- **Artifacts**: README tools catalog between the `tools:start`/`tools:end`
  markers, docs page for the new tool group, `tests/prompts/` coverage for
  every new tool including the operator gates, unit tests independent of
  Gentoo (spawn seam per `repo_sync._spawn`), QEMU integration coverage.
- **Environment constraints verified during exploration** (man emerge,
  portage 3.x; host facts user-verified): explicit atoms remerge when already
  installed unless `--noreplace`; dependencies do not remerge by default;
  `--update` implies `--selective`; emerge stops at the first failure by
  default (`--keep-going` is opt-in); a bare `--jobs` means unbounded
  parallelism. Host: portage 3.0.83-r1; `PORTAGE_TMPDIR` is non-default
  (`/storage/hdd/tmp` — read from settings, never hardcoded); repositories
  live on non-standard mounts; `@world` holds 584 atoms. Still to be
  verified on the QEMU stand, not assumed: emerge's non-TTY behavior
  (`--ask` inside `EMERGE_DEFAULT_OPTS`, config-protect prompts), the exact
  output marker formats on portage 3.x, `--noreplace` behavior on a live
  host, and `--pretend` timing on large sets.