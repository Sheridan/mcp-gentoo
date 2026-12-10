# Package search

The `search_packages` tool answers the discovery question the other tools
assume away: **which packages match this string?** — and, with the pattern
omitted, **what packages are in this scope?** It matches a search pattern
against package atoms and version descriptions in the selected `scope` — the
configured tree, the installed database, or the orphans. It is **read only** —
it never installs, removes, merges, unmerges, or syncs, and no package
database lock is held after a call returns. The formal requirements live in
the `package-search` capability spec; the shared request/response conventions
live in [Query conventions](query-conventions.md).

## Calling it

| Argument | Required | Meaning |
|---|---|---|
| `pattern` | no | A case-sensitive regular expression with [search semantics](query-conventions.md#search-strings), matched against package atoms and version descriptions. Omit it to list every package in the scope. |
| `scope` | no | Where to search: `tree` (the default), `installed`, or `orphans`. |
| `offset` | no | How many entries to skip (at least 0). |
| `limit` | no | The page size (at least 1, default 512, no hard maximum). |

## The scopes

`scope` selects the data source; the default, `tree`, is the original
behaviour, so every existing call is unchanged.

- **`tree`** — every configured repository. The result unit is the
  `(repository, package)` pair: one entry per repository whose copy matches,
  so a package present in several repositories yields one entry per
  repository.
- **`installed`** — the installed database (`var/db/pkg`), the authoritative
  record of what the system actually carries. Every installed package is a
  candidate, **orphans included** — packages installed but present in no
  configured tree are reported just like any other. The result unit is
  `{package, versions}`.
- **`orphans`** — the installed versions that are absent from every configured
  tree. A package is reported only when it has at least one orphan version,
  and the reported `versions` are exactly those orphan versions. This covers
  both a whole-package orphan (every installed version is absent from the
  trees) and a package that carries individual orphan versions while other
  versions are still in a tree.

## What a match means

A package matches when the pattern matches either:

- its **atom** `category/package` — the whole atom, so the category is
  searchable too; or
- the **`DESCRIPTION`** recorded for **any version** of that package in the
  scope — for `installed`, any installed version; for `orphans`, any orphan
  version; for `tree`, any version of that repository's copy. It is the
  same field [`inspect_package`](package-inspection.md) reports.

`metadata.xml` (`<longdescription>`, GLEP 56) and USE-flag descriptions
are deliberately not searched: "description" means the ebuild
`DESCRIPTION`. The pattern is case-sensitive — `MG` does not match `mg`.

When `pattern` is **omitted**, no matching happens: every package in the
scope is listed (paginated) and no version description is read.

## The result unit

The entry shape depends on `scope`:

- **`tree`** — `{repository, package}`, **no version**:

  ```json
  {"repository": "gentoo", "package": "net-misc/ipcalc-ng"}
  ```

- **`installed` / `orphans`** — `{package, versions}`, **no repository**:

  ```json
  {"package": "dev-libs/libev", "versions": ["dev-libs/libev-4.33"]}
  ```

  The installed database attributes no repository to an installed package,
  so an honest entry cannot name one; the `scope` echo on the response is
  what identifies the source. For `installed`, `versions` are all of the
  package's installed versions; for `orphans`, `versions` are exactly the
  package's orphan versions. Both are full CPVs, ordered by Gentoo version
  semantics (oldest first).

A package present in several configured repositories yields **one `tree`
entry per repository whose copy matches**. On the reference host 211 CPVs are
duplicated across the 14 configured repositories, so this is a real,
exercised case.

### Tree copies are evaluated independently

A copy is reported only when the pattern matches **that copy** — its atom
or one of its versions' descriptions. A description that exists only in
an overlay reports the overlay's entry alone: the main tree's copy of the
same package matches nothing, and an entry that cannot justify itself
against the pattern is not reported.

This deliberately diverges from the USE-flag scan, which reports a
multi-repository package **once**, with the winning repository (the
`use-flags` spec's "reporting repository" requirement, and trap 10's
resolution). The two tools answer different questions: the flag scan asks
"which packages use this flag" — one entry per package suffices; the
search asks "where does this string match" — every matching copy is part
of the answer.

## unreadable

Versions whose metadata Portage cannot read (broken ebuilds, missing
ebuild files) are listed under `unreadable` with a `reason` — never silently
dropped. For `tree`, each entry also carries the `repository` it belongs to
(an unreadable copy in one repository says nothing about the same package's
copy in another); for `installed`/`orphans`, each entry carries the `cpv`
only. A **name match never depends on readable metadata**: a package whose
every version is unreadable is still reported when its atom matches.

## Response shape

```json
{
  "status": "found",
  "pattern": "ipcalc",
  "scope": "tree",
  "reason": null,
  "packages": [
    {"repository": "gentoo", "package": "net-misc/ipcalc-ng"}
  ],
  "unreadable": [],
  "total": 1,
  "offset": 0,
  "limit": 512
}
```

For `installed`/`orphans`, the `packages` entries are `{package, versions}`
and the `unreadable` entries are `{cpv, reason}`. An `invalid_scope`
response additionally carries `valid_scopes` — the list of accepted scope
values. `total` counts every matching entry; `packages` carries the page,
ordered by package atom (and then repository name for `tree`).

## Statuses

| `status` | When |
|---|---|
| `found` | The scan ran — with matches, or with none: a pattern that matches nothing is a **successful empty result** with a `reason`, never an error. |
| `invalid_pattern` | The pattern cannot compile as a regular expression. |
| `invalid_scope` | `scope` is not `tree`, `installed`, or `orphans`. The response carries a `valid_scopes` list naming the accepted values. |

A failure inside Portage itself propagates and fails the call rather than
guessing.

## Pagination, performance, and long calls

The tree scope scans the whole tree per call: Portage offers no index of
package atoms or descriptions to search. The scan reads one metadata field
(`DESCRIPTION`) per (repository, version) — the same I/O shape as the
USE-flag scan: **~157 s cold, ~8 s warm** on the reference host. The
`installed` and `orphans` scopes read the small installed database instead —
**~0.5 s** for the full `DESCRIPTION` walk on the reference host — and the
`orphans` scope additionally enumerates the tree's CPVs (~1 s) to decide
what is absent. Consequences, by design:

- **Pagination**: `offset`/`limit` (default limit **512**, no hard
  maximum) with a `total` count and deterministic order
  ([query conventions](query-conventions.md#pagination)). Every page is a
  fresh full scan — paging through a large result costs a scan per page;
  a narrow `pattern` is the normal path.
- **Omitted pattern**: listing a scope reads no version descriptions, so a
  list-all call costs about the enumeration rather than the metadata walk.
- **No snapshot guarantee**: pages reflect the tree/installed database as of
  each call; a tree sync or a merge between calls can shift entries.
- **Warm-up**: the daemon pre-reads the tree's metadata files into the OS
  page cache at startup (`src/mcp_gentoo/warmup.py`), which is exactly
  what the per-repository metadata reads use, so the first real request
  runs warm. The installed/orphans scopes need no warm-up — the installed
  database is small and already on local disk. Requests arriving mid-warm-up
  are served normally.
- **Progress notifications**: a client that passes a progress token
  receives progress notifications while the scan runs
  ([query conventions](query-conventions.md#progress-notifications)); a
  client that passes none gets the ordinary result.
- **Cancellation**: a client that disconnects mid-scan triggers a
  cooperative abort — the scan stops at its next poll and the Portage
  lock is released, instead of running to completion for a dead client.

The strategy, its measured evidence, and the rejected alternatives
(cached index, early-stop, async batching) are recorded in
[ADR 0008](adr/0008-scan-per-call-with-warmup.md).

## Failure behaviour

Every failure carries a `reason` phrased to be understood and relayed by
an LLM client; the `status` is the stable machine contract. The Portage
API traps behind this tool — the per-repository metadata reads
(`cp_all`/`cp_list`/`aux_get` with `mytree`), duplicate CPVs across
repositories and why the search deliberately keeps them, broken ebuilds —
are documented in [Portage API traps](portage-api-traps.md).