# Proposal

## Why

The server can inspect and manage packages but cannot touch the files Gentoo
administration actually lives on — `/etc/portage` configuration, repository
trees, system settings. Clients can query the package world but cannot read,
edit, or maintain the files around it, so every filesystem task still means
leaving the server. This change adds a filesystem tool surface governed by an
explicit, configurable protection model, making file and directory
administration possible through the server while keeping destructive
operations bounded.

## What Changes

- New tool surface (the `filesystem-tools` capability):
  - Reads: `stat` (metadata including mode, owner, group), directory listing,
    content reading in four modes — full, head, tail (by lines), and a middle
    range (`start_line` + line count, reporting the chunk's coordinates) —
    and a mount-point listing. The range scan cap is operator-configurable
    (`[read_limits].range_scan_max_bytes`, default 64 MiB).
  - Background search: several searches run concurrently, each identified by a
    search id; name-based by default, optional content regular expression;
    returns everything found, paginated, with per-file errors surfaced with a
    reason; reads of blocking files time out with a status.
  - Writes: create (file or directory, recursive for directories,
    owner/group/mode parameters, defaults root:root with owner-write and
    other-read), edit (full replacement or exact `old → new` replacements,
    each matching exactly once; returns a unified diff), delete (recursive
    flag; returns the list of what was removed; literal-path-only — no
    glob or pattern expansion — and every response carries the target's
    resolved `realpath` so a symlinked component's destination is visible
    before the deletion lands), rename/move and copy
    (overwrite flag), chown and chmod (recursive flag).
  - Path safety: every path argument is one literal absolute path — a path
    carrying `.` or `..` components is refused `invalid_path` in every
    tool, never silently collapsed.
  - Every failure returns a classified, LLM-readable status with a reason;
    OS errno values map onto statuses.
- New protection model (the `filesystem-protection` capability):
  - `[protected_paths]` configuration section: case-sensitive regular
    expression entries, compiled at startup — an invalid entry fails startup.
  - Built-in minimum, unioned with the configured entries: `/boot`,
    `/etc/passwd`, `/etc/shadow`, `/etc/group`, `/etc/gshadow`.
  - Hard-coded rules: `/` is listing-only; the server's own configuration
    file is protected from deletion and renaming.
  - Protection covers mutations only — create, edit, delete, rename, copy
    destination, chown, chmod; reads and search always work. A protected
    path, any ancestor of one, and any directory recursively operated on that
    contains protected descendants are refused whole, with a status naming
    the violations.
- Sync interaction: filesystem mutations targeting paths under the repository
  base refuse with `sync_in_progress` while a synchronization runs; a
    background search is checked at launch; a search already running is never
    aborted.
- Deployment posture change: the systemd unit's sandbox is removed entirely
  (`ProtectSystem=strict`, the empty `CapabilityBoundingSet`, and the related
  hardening) so the tools can do what they need; restrictions are
  re-established later from actual usage. This reverses the sandbox decision
  recorded for `mcp-server-base`; the removal and the hardening plan are
  recorded in a new ADR (0013).
- No new dependencies — the whole surface is Python standard library (`os`,
  `shutil`, `pathlib`, `re`, `pwd`, `grp`, `difflib`, `threading`). Diffs are
  computed with `difflib.unified_diff`, never a subprocess; mount points are
  parsed from `/proc/self/mountinfo`, never `findmnt`. This keeps the
  subprocess boundary of ADR 0003 untouched: `emerge` stays the only
  sanctioned subprocess.

Environment constraints (to verify against the target host, not assumed):
procfs does not support rename-over, so procfs/sysfs writes take an in-place
path while real filesystems take tempfile + `os.replace`; some `/proc` files
block on read (`/proc/kmsg`) and sysctl files commonly report `st_size = 0`,
so content reads use bounded reads and first-chunk binary detection rather
than size checks. The current unit's restrictions are verified from
`deployment/gentoo/files/mcp-gentoo.service` in the repository.

## Capabilities

### New Capabilities

- `filesystem-tools`: the file and directory operation tool surface — stat,
  listing, background search, content reading (full/head/tail), edit with
  diff, create, delete, rename, copy, chown, chmod, mounts — with
  per-operation semantics, return shapes, and failure statuses.
- `filesystem-protection`: the protection model governing those tools — the
  `[protected_paths]` configuration and its startup validation, the built-in
  minimum, the hard-coded rules, the regular-expression matching semantics
  (fullmatch of a path or an ancestor; descendant traversal for recursive
  operations), and the mutation-only scope.

### Modified Capabilities

- `query-conventions`: one new shared requirement — filesystem tools refuse
  during a synchronization: mutations under the repository base and search
  launches rooted there return `sync_in_progress`; non-repository paths stay
  callable; a running search is not aborted. Search-result pagination and
  failure-status reasons reuse the existing requirements unchanged.

## Impact

- Code: new modules under `src/mcp_gentoo/` (tool handlers, the protection
  model, the search job tracker, path and errno utilities); registration in
  `server.py`; the new `[protected_paths]` section in `config.py` following
  the existing strict-validation style; the guard interaction with
  `sync_state.py`.
- Deployment: `deployment/gentoo/files/mcp-gentoo.service` (sandbox removed,
  comments rewritten to match), `deployment/config.example.toml` (the new
  section documented — its header promises every key is documented),
  `docs/deployment.md`.
- Docs: ADR 0013 — sandbox removal and the hardening plan (written during
  implementation, following the ADR 0010 task pattern).
- Logging: every mutation is logged to stderr (path, operation, outcome) per
  ADR 0002; search jobs live in memory and die with the daemon.
- Packaging: no new PyPI dependencies; no Portage API surface added — the
  typed facade is untouched.
- Secrets: no impact — the own-config protection guards deletion and
  renaming; the file's content handling is unchanged.
- Tests: unit tests on `tmp_path` with no Gentoo or Portage dependency (the
  project rule); edge coverage for symlink handling, ancestor and descendant
  protection, regular-expression validation, the two write paths, search
  pagination, diff output, and status mapping; target-host verification of
  the procfs constraints above.