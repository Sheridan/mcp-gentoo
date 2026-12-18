# Package files

The `list_package_files` tool reports the files a package owns: everything
its installed database record (`CONTENTS`) says it installed, plus everything
that appeared under its runtime directories while the package was running —
service state, logs, caches. Each entry carries the full path, type,
permissions, size, owner, and group, with a status that tells the two origins
apart. It is **read only** — it never creates, modifies, or deletes a file,
never writes the installed database, and its systemd queries are read-only
`systemctl show` calls. The formal requirements live in the `package-files`
capability spec; the read boundaries are [ADR 0003](adr/0003-typed-portage-facade.md),
[ADR 0007](adr/0007-read-write-split-applied.md), and
[ADR 0012](adr/0012-systemd-queries-via-readonly-systemctl.md).

## Calling it

| Argument | Required | Meaning |
|---|---|---|
| `package` | yes | A package atom in the [query conventions](query-conventions.md) grammar: `category/package`, `=category/package-version`, operator forms, slot suffixes, USE-dependency suffixes. |
| `runtime_paths` | no | Additional runtime directories to scan, unioned with the discovered ones. Every path must be absolute — a relative path is rejected as `invalid_runtime_path`, never resolved against a directory. |
| `service_users` | no | Service users to use, named exactly. When given, automatic resolution is skipped entirely. |
| `offset` | no | How many entries to skip (at least 0; default 0). |
| `limit` | no | The page size (at least 1; default 512; no hard maximum). |

## Response shape

The tool answers with a JSON object:

```json
{
  "status": "found",
  "package": "dev-libs/libev",
  "reason": null,
  "cpvs": ["dev-libs/libev-4.33"],
  "service_users": [],
  "warnings": [],
  "files": [ ... ],
  "runtime_directories": ["/var/lib/libev"],
  "total": 30,
  "total_size": 328064,
  "offset": 0,
  "limit": 512
}
```

Every key is present for every status. `status` tells the outcomes apart:

| Status | Meaning |
|---|---|
| `found` | At least one installed version matched the atom; `files` carries the entries. |
| `not_installed` | No installed version matches. The installed database is the only source of file records, so a tree-only package has no files to list. `reason` names the atom. |
| `invalid_atom` | The atom parser refused the atom (name glob, bare category, …). `reason` names the accepted forms. |
| `invalid_runtime_path` | A `runtime_paths` entry is not absolute. No scan is performed. |
| `invalid_page` | The pagination arguments (`offset`, `limit`) are outside the query-conventions domain. The reason names the offending argument and its value; every key is still present, the page empty, and no scan is performed. |

`total` and `total_size` always describe the **full** list, not the page:
`total_size` sums the sizes of the existing non-directory entries — files and
symlinks, directories and missing entries excluded.

## File entries

Each entry of `files` carries:

| Field | Meaning |
|---|---|
| `cpv` | The installed version the entry is listed under. An atom matching several versions (slots) lists every version's entries under its own CPV. |
| `path` | The full absolute path. `CONTENTS` records already carry `EPREFIX`; nothing is re-prefixed. |
| `type` | `dir`, `file`, `symlink`, `device`, or `fifo` — what `lstat` reports on disk, for every entry that exists. A `missing` entry keeps the kind its `CONTENTS` record carries: the record is not the truth about an entry that exists (the usr-merge alone turned recorded `dir` paths like `/bin` into symlinks). |
| `mode` | The symbolic permission string (`drwxr-xr-x`, `stat.filemode`), or `null` when the entry is missing. |
| `size` | The `lstat` size in bytes, or `null` when missing. A symlink's size is its target's length. |
| `owner`, `group` | The owner and group names; a numeric id when the name is unknown. `null` when missing. |
| `status` | `installed`, `runtime`, or `missing` — see below. |
| `target` | For symlinks, the `readlink` target on disk; `null` otherwise. |

The three statuses:

- **`installed`** — the version's `CONTENTS` record lists the path. The
  package installed it; the facts are what the disk says today.
- **`runtime`** — the path was found under one of the package's runtime
  directories and no record lists it: it appeared while the package was
  running. Directories are listed too — the runtime root itself and every
  subdirectory.
- **`missing`** — the record lists the path but it is gone from disk
  (removed by hand, or lost outside Portage). Mode, size, owner, and group
  are `null`; the entry is never silently dropped.

## Runtime detection

Portage records no file a package creates while running, so runtime
directories come from three sources, unioned:

1. **Name conventions** — `/var/lib/<package>`, `/var/log/<package>`,
   `/var/cache/<package>`, `/var/spool/<package>`, when they exist on disk.
2. **Ownership** — the top-level entries of those four roots owned by one of
   the package's service users. This is the reliable source when the
   directory name matches no package name: `/var/lib/polkit-1` is owned by
   `polkitd`, and a package whose service user is `polkitd` finds it without
   guessing names.
3. **Explicit `runtime_paths`** — whatever the caller names.

The directories actually walked are echoed in `runtime_directories`, so a
client can see where every `runtime` entry came from.

### Service users

The service users the ownership source (and the unit scan) work with are
resolved as follows. When the `service_users` parameter is given, it is used
exactly as named and automatic resolution is skipped. Otherwise the tool
takes the **union** of:

- **The package's own systemd units** — the `.service` files its `CONTENTS`
  records; non-root `User=` values go in as-is. Templated values
  (`User=c-%i`) resolve through the unit template's **active or enabled**
  instances via a read-only `systemctl show` query (ADR 0012); resolved
  values that do not exist on the host are discarded.
- **`acct-user/*` dependencies** — the `acct-user` packages named in the
  installed versions' `DEPEND`/`RDEPEND`.
- **The naming convention** — an installed `acct-user/<package>` or
  `acct-user/_<package>` package; the user it creates is the package's own
  name.

Limits, stated plainly: a unit with `DynamicUser=yes` and no `User=` cannot
be resolved (the uid is allocated at runtime); a systemd query that fails
degrades only that contribution — the response reports it under `warnings`
and the call still succeeds.

### Verification caveat

Entries are classified **only against the queried package's own records**. A
`runtime` entry could belong to a different package — the tool deliberately
does not attribute files across packages (a full owner index would mean
parsing every installed `CONTENTS` on the host — measured at ~214 MB per
call). When something looks off — an unexpected owner, a directory name that
matches no package you expected — verify by calling this tool for the
candidate packages and checking whether the path appears among their
`installed` entries. The `owner`/`group` fields suggest whom to ask.

## Pagination

The entry list paginates per the [query conventions](query-conventions.md):
`offset` and `limit` (default 512), `total` for every matching entry,
deterministic order — by CPV, then by path — and truncation only through
pagination, never silently.

## Read only

The tool changes nothing: no file is created, modified, or deleted, the
installed database is never written, and the systemd queries are `show` — a
read. The repository tree is never read, so unlike the tree-reading tools it
does not refuse calls during a repository sync.