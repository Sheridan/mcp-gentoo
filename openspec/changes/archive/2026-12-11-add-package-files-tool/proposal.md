# Proposal

## Why

Given an installed package, an operator (or the client's LLM) needs the list
of files it owns — full path, permissions, size — and must be able to tell
what the package installed from what appeared while the package was running.
Portage records the former authoritatively in the VDB (`CONTENTS`), but it
tracks the latter nowhere: runtime files (everything a service creates under
`/var/lib/<package>`, say) exist only as filesystem facts. This change adds a
tool that joins the two sources into one list. The idea is already on the
roadmap (`TODO.md`: «файлы пакета (+ общий размер)»).

This change introduces spec-level behavior: a new capability, not pure
tooling.

## What Changes

- New MCP tool `list_package_files`: for every installed version of a
  package, lists every file and directory it owns, each entry carrying full
  path, type, permissions, size, owner/group, and a status of `installed`,
  `runtime`, or `missing` (recorded in `CONTENTS` but gone from disk).
- Runtime detection: files appearing under a package's runtime directories
  get status `runtime`. Runtime directories come from three sources: name
  conventions under `/var/{lib,log,cache,spool}`, top-level entries of those
  roots owned by one of the package's service users, and an explicit
  caller-provided list.
- Service-user resolution (union of all sources): an explicit tool parameter;
  `User=` read from the package's own systemd units, with template
  specifiers (`%i`, `%n`, `%p`) resolved through active/enabled instances via
  a read-only `systemctl show` call; `acct-user/*` packages named in the
  installed CPV's dependencies; the `acct-user/<pkgname>` name convention.
- The tool description tells the caller's LLM that a `runtime` entry could
  belong to another package and how to check (list candidate packages'
  files). The tool itself never attributes files across packages: a full
  owner index would mean parsing ~214 MB of `CONTENTS` per call on the
  target host.
- Consumes the existing query conventions unchanged: pagination
  (`offset`/`limit`/`total`, default 512), deterministic path sort,
  `total_size` over existing files, explicit `not_installed` status, one
  entry group per installed CPV (slots).

## Capabilities

### New Capabilities

- `package-files`: the file inventory of an installed package — installed
  files from the VDB `CONTENTS`, runtime files detected on the filesystem,
  per-entry facts (path, type, mode, size, owner, group, symlink target),
  and the statuses `installed` / `runtime` / `missing`.

### Modified Capabilities

None. The tool consumes `query-conventions` (atom forms, pagination,
nothing-hidden) and the read-only convention as they stand; no existing
requirement changes.

## Impact

- New code: a tool module and a typed-facade extension for reading `CONTENTS`
  and the vdb dependency records (Portage access through the typed facade
  only, ADR 0003), registration in `server.py`, a docs page
  `docs/package-files.md` documenting the response shape.
- New dependency surface: a read-only `systemctl show` subprocess. The
  server already owns an `emerge` subprocess for sync (ADR 0003, ADR 0010)
  behind an injectable spawner the unit suite replaces; the systemd call
  follows the same pattern. No new Python packages; graceful degradation
  when systemd is absent or the call fails.
- Conventions touched: typed Portage facade (ADR 0003); stderr-only logging
  (ADR 0002); read-only guarantee (ADR 0007); pagination and nothing-hidden
  from `query-conventions`. No sync guard: the tool reads the VDB and the
  filesystem, never the repository tree (recorded in design).
- Tests: unit tests with faked Portage/systemctl/filesystem state — no Gentoo
  or systemd needed; real-Portage coverage in `tests/integration` per the
  project's test design rule.

### Environment constraints (verified on the target host, Portage 3.0.83, 2172 installed packages)

- `CONTENTS` line grammar confirmed from `dblink._contents_re` in
  `portage/dbapi/vartree.py`: `dir|dev|fif <path>`, `obj <path> <md5>
  <mtime>`, `sym <path> -> <target> <mtime>`. It is a line-oriented field
  served by `vardb.aux_get`.
- A cross-package owner index would mean parsing ~1.78M lines (~214 MB) of
  `CONTENTS` per call — the measured reason attribution is left to the
  caller's LLM instead.
- 237 `.service` units referenced by package `CONTENTS`; 26 carry `User=`,
  including template specifiers (`User=c-%i`). `systemctl show
  '<prefix>@*' --property=Id,ActiveState,UnitFileState` returns instance
  names (verified: `ly@tty11.service`, active and enabled).
- Ownership is a more reliable runtime signal than name matching:
  `/var/lib/polkit-1` is owned by `polkitd` though no installed package is
  named `polkit-1`; of 49 `/var/lib` entries, only 27 match an installed
  package name.
- Only 27 installed packages carry `acct-user/*` in RDEPEND/DEPEND
  (`dev-db/postgresql` carries none) — dependency-based user discovery is
  partial by nature and cannot be the only source.
- systemd is PID 1 and `/usr/bin/systemctl` exists on the target host; no
  Python binding for systemd state is present in the venv.
- vdb `SIZE` stays unexposed (trap 19 in `docs/portage-api-traps.md`): all
  sizes come from `stat` on the spot.