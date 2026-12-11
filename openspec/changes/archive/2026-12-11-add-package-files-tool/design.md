# Design

## Context

See proposal.md — Why, and the verified environment constraints listed there.
Two host facts shape the approach beyond what the proposal lists:

- `vardbapi.match()` resolves general atom grammar against the installed
  database directly (verified: `match("=dev-libs/libev-4.33")` →
  `['dev-libs/libev-4.33']`), and `vardb.aux_get` serves `CONTENTS` as a
  single string plus `DEPEND`/`RDEPEND` for the acct-user scan. So the whole
  Portage side of this tool reads the vdb only — the repository tree is never
  touched.
- The server already owns one subprocess boundary: `repo_sync.py` spawns
  `emerge` behind an injectable `_spawn` the unit suite replaces (ADR 0003,
  ADR 0010). The systemd query follows that exact pattern.

## Goals / Non-Goals

**Goals:**

- One call answers "what files does this package own, what did it install,
  what appeared while it ran" with honest per-entry statuses.
- Unit tests need no Gentoo, no Portage, and no systemd: every external
  surface (vdb, filesystem roots, systemctl) is injectable.
- The client-facing description carries the verification guidance, since the
  tool deliberately does not attribute files across packages.

**Non-Goals:**

- Cross-package attribution (a `qfile`-style path→package reverse tool).
  The measured cost — parsing ~214 MB of `CONTENTS` per call — is why this
  stays out.
- Tracking runtime files over time (snapshots, diffs between calls).
- Any mutation: no repair, no cleaning, no vdb writes.
- Runtime heuristics outside the four `/var` roots plus explicit paths
  (`/etc` is covered by `CONTENTS` itself — config files are installed
  records).
- Resolving `DynamicUser=yes` units without `User=` (uid allocated at
  runtime, unknowable from disk).

## Decisions

### 1. A new per-domain adapter module, not an extension of `portage_read`

`portage_read.py` is already ~2700 lines of tree-and-vdb reading for the
inspection/search capabilities. The established pattern for new domains is a
separate adapter (`portage_sets.py`, `portage_repositories.py`,
`portage_environment.py`). This change adds `portage_files.py` owning: atom
→ installed-CPV resolution, `CONTENTS` parsing, vdb dependency reads, and
systemd unit/user resolution. The vardb construction traps (trap 1: the class
lives in `portage.dbapi.vartree`; trap 7: `settings` as keyword) are already
documented in `docs/portage-api-traps.md` and are reused, not rediscovered.

Alternative considered: extend `portage_read`. Rejected — growth without a
boundary; the file-listing domain (CONTENTS + units + systemd + filesystem)
does not belong in the metadata reader.

### 2. Atoms resolve through `vardbapi.match`, never the tree

The general atom grammar (query conventions) is validated with the existing
atom-validator pattern and resolved to installed CPVs with
`vardbapi.match(atom)` — verified on the target host. This keeps the tool off
the repository tree, which is why **no sync guard applies**: the guard exists
because a repo sync mutates the tree; this tool never reads the tree
(recorded here so the question does not resurface).

Alternative considered: the search tool's scan-and-match approach. Rejected —
`match` is the supported surface and handles the full grammar natively.

### 3. `CONTENTS` is parsed by hand against the verified grammar

Lines read as `<kind> <path> [<extra>]` where kind ∈ `dir|dev|fif|obj|sym`;
`obj` carries md5+mtime, `sym` carries `-> <target>`+mtime. The grammar is
verified against `dblink._contents_re` in Portage 3.0.83 and against the
host's 2172 `CONTENTS` files. Reading goes through
`vardb.aux_get(cpv, ["CONTENTS"])` (verified: one string). An unrecognized
line is logged to stderr and skipped — corruption must not fail the call, and
the log keeps it visible.

Alternative considered: `dblink`'s own parser. Rejected — heavy constructor
(settings, scheduler, pipes), no clean all-entries accessor, and it drags
merge-time machinery into a read-only tool.

### 4. Facts come from `lstat`, names from `pwd`/`grp`, mode as `stat.filemode`

Every listed entry (installed or runtime) is `lstat`ed on the spot: symbolic
mode via `stat.filemode` (`drwxr-xr-x`), size in bytes, owner/group resolved
through `pwd`/`grp` with a numeric-string fallback when an id has no name
(nothing hidden). Symlink `target` comes from `readlink` — the on-disk truth,
which may legitimately differ from what `CONTENTS` recorded. A failing
`lstat` yields status `missing` with null facts (spec).

### 5. The four runtime roots are injectable constants

`/var/lib`, `/var/log`, `/var/cache`, `/var/spool` live in a module constant
the adapter accepts as a parameter. Unit tests point them at `tmp_path` and
need no Gentoo layout (project design rule: unit tests independent of
Gentoo). Ownership discovery scans only the top level of these roots;
recursion happens inside discovered runtime directories with
`followlinks=False`.

### 6. Service users: parameter overrides, otherwise a union of three sources

- **Explicit `service_user` parameter** — used exactly as given; automatic
  resolution is skipped (spec).
- **Units**: `.service` paths from the package's own `CONTENTS`; `User=`
  values that are non-root and specifier-free go in as-is; values with
  `%i`/`%n`/`%p` are resolved through the unit template's known instances
  (decision 7), active or enabled ones; resolved values are validated
  against `pwd` (name, or uid when numeric — `User=%i` on `user@.service`
  yields uids) and discarded when unknown.
- **Dependencies**: `acct-user/*` atoms in the installed CPVs'
  `DEPEND`/`RDEPEND` (vdb-readable, verified).
- **Naming convention**: installed `acct-user/<pkg>` or
  `acct-user/_<pkg>`.

The union runs across all matched CPVs (slots can ship different units).
Evidence for the union instead of a priority chain: no single source covers
the host (27 packages have acct-user deps; `dev-db/postgresql` has none;
26 units carry `User=`; name matching misses `postgresql`→`postgres`).
Resolved numeric values compare against `st_uid`; names against the owner
name from `pwd`.

### 7. Template instances resolve through a read-only `systemctl show`, behind an injectable spawner

For each unit template `<prefix>@.service` found in `CONTENTS`:
`systemctl show '<prefix>@*' --property=Id,ActiveState,UnitFileState`,
parsed as key=value lines (verified: `Id=ly@tty11.service`,
`ActiveState=active`, `UnitFileState=enabled`). Instances that are active or
enabled contribute their instance name for specifier resolution; `masked`
and unknown states do not. Fixed argv list, no shell, a timeout, and the
spawner is injectable exactly like `repo_sync._spawn` so unit tests replace
it. Missing binary, non-zero exit, timeout, or parse failure removes only
that contribution (spec: graceful degradation).

Alternatives considered: (a) `*.wants/` symlink inspection — enabled-only,
misses running-but-disabled instances; (b) cgroup scan — instance directories
moved to per-template slices (`system-ly.slice/`) in current systemd and the
layout varies across versions. `systemctl` is authoritative and one call.
This boundary gets its own ADR (0012), per foundation decision 13's own
guidance that a new external boundary is recorded, not implied.

### 8. Runtime scan: package-level directories, per-CPV entries

Runtime directories are discovered once per package (name conventions +
ownership + explicit paths, deduplicated) because service users and
convention paths do not vary per slot. Each runtime entry is then listed in
every matched CPV's group, tagged with that CPV (spec). The duplication
across slots is accepted: it keeps the flat, paginated entry list honest
about which installation the view belongs to (see Risks).

The walk reports progress through the existing scan/progress machinery when
the request carries a progress token (query conventions); unreadable
directories are logged to stderr and skipped, never fatal.

### 9. Response shape

Flat, deterministic: entries sorted by `(cpv, path)`, paginated with
`offset`/`limit` (default 512)/`total`. Statuses: `found`, `not_installed`,
`invalid_atom`, `invalid_runtime_path` (relative runtime path — structured
rejection, no scan). `total_size` sums the `lstat` sizes of existing
non-directory entries over the full list (spec wording; symlink sizes are
their target lengths). The response also echoes the discovered
`runtime_directories` so a client can see where `runtime` entries came from
— extra facts beyond the spec minimum, in the spirit of nothing-hidden.

### 10. Docs: one page, one traps addition, one ADR

- `docs/package-files.md` — the response shape, mirroring
  `docs/package-inspection.md`; the tool handler docstring stays the single
  source of truth for the client-facing description (pattern of
  `package_info.py`), including the verification guidance the spec requires.
- `docs/portage-api-traps.md` — new trap entries: the `CONTENTS` grammar and
  its `aux_get` serving; the cgroup per-template slice layout (why decision 7
  prefers `systemctl`); the vdb `DEPEND`/`RDEPEND` readability for the
  acct-user scan.
- `docs/adr/0012-systemd-queries-via-readonly-systemctl.md` — the new
  external boundary: no Python binding exists (verified absent from the
  venv), read-only queries only, injectable spawner, graceful degradation.

## Risks / Trade-offs

- **A runtime-directory file owned by another package is reported
  `runtime`.** → The tool description tells the client to verify suspicious
  entries by listing candidate packages' files; `owner`/`group` on every
  entry is the hint for whom to ask. A full owner index was measured at
  ~214 MB of `CONTENTS` per call and rejected.
- **Multi-slot calls repeat runtime entries in each CPV group.** → Rare
  (most atoms have one installed version); the alternative — a CPV-less
  runtime section — would break the flat paginated contract for a corner
  case.
- **A runtime directory can be huge** (container storage under, say,
  `/var/lib/docker`). → The scan is bounded to discovered directories,
  output is paginated, and progress notifications tell the client the scan
  is alive; worst case is latency, never an unbounded response.
- **`systemctl` output format drift across versions.** → Parsing is
  key=value tolerant; any mismatch degrades that contribution only.
- **`CONTENTS` staleness** (files removed outside Portage, upgrades that
  kept old paths) → surfaces as `missing` entries instead of silent gaps.
- **Name-convention misses** (`polkit` vs `/var/lib/polkit-1`) → covered by
  the ownership source; the spec scenario pins exactly this case.

## Migration Plan

None — a new read-only tool. No data migration, no configuration changes, no
behavior change to existing tools. Rollback is reverting the deployment.