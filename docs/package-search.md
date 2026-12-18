# Package search

The `search_packages` tool answers the discovery question the other tools
assume away: **which packages match this string?** — and, with the pattern
omitted, **what packages are in this scope?** It matches a search pattern
against package atoms and version descriptions in the selected `scope` — the
configured tree, the installed database, the orphans, the tree restricted
to one package set's resolved members, or the host's configured
`package.env` records. It is **read only** — it never
installs, removes, merges, unmerges, or syncs, and no package database lock
is held after a call returns. The formal requirements live in the
`package-search` capability spec; the shared request/response conventions
live in [Query conventions](query-conventions.md).

## Calling it

| Argument | Required | Meaning |
|---|---|---|
| `pattern` | no | A case-sensitive regular expression with [search semantics](query-conventions.md#search-strings), matched against package atoms and version descriptions. Omit it to list every package in the scope. |
| `scope` | no | Where to search: `tree` (the default), `installed`, `orphans`, `env`, or an `@`-prefixed package-set reference such as `@world` — `list_sets` discovers the set names. |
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
- **`env`** — the host's configured [`package.env`](package-env.md) records,
  not the package tree or the installed database. The pattern matches a
  record's atom or any of its env names; omitted, every configured record is
  listed. The atom is reported **as written** — a hand-written wildcard
  record (`cat/*`, `*/*`) is reported like any other, never expanded into
  the tree. The result unit is `{atom, envs}`. This is a configuration
  scan: no tree scan, no package-database lock, no sync.
- **`@set`** — a package set, named with Portage's own set syntax: any
  `scope` beginning with `@` is a set reference (`@world`, `@security`, or a
  user set — `list_sets` discovers the names). The search is the `tree`
  scope restricted to the set's **resolved** members: references to other
  sets expanded, exactly what [`get_set`](package-sets.md) reports, so
  `@world` carries its true membership rather than the literal body of its
  definition. A pair is reported when its package atom is a member and the
  pair matches as in `tree`; a member written with an operator, slot, or
  USE suffix (`>=sys-apps/baselayout-2`) matches by its bare
  `category/package`. The result unit is the `tree` one, and the set members
  no configured tree carries are reported under `not_in_tree` — never
  silently dropped. An `@`-scope naming no set on the host is reported as
  `set_not_found` before the pattern is compiled.

## What a match means

A package matches when the pattern matches either:

- its **atom** `category/package` — the whole atom, so the category is
  searchable too; or
- the **`DESCRIPTION`** recorded for **any version** of that package in the
  scope — for `installed`, any installed version; for `orphans`, any orphan
  version; for `tree` and `@set`, any version of that repository's copy. It
  is the same field [`inspect_package`](package-inspection.md) reports.

The set scope matches exactly as `tree` does, over the members' tree copies:
the set narrows the candidates, the pattern still does the matching.

`metadata.xml` (`<longdescription>`, GLEP 56) and USE-flag descriptions
are deliberately not searched: "description" means the ebuild
`DESCRIPTION`. The pattern is case-sensitive — `MG` does not match `mg`.

When `pattern` is **omitted**, no matching happens: every package in the
scope is listed (paginated) and no version description is read. For a set
scope that means the members present in the trees are listed and `not_in_tree`
carries every member the trees do not carry.

## The result unit

The entry shape depends on `scope`:

- **`tree`** — `{repository, package}`, **no version**:

  ```json
  {"repository": "gentoo", "package": "net-misc/ipcalc-ng"}
  ```

- **`@set`** — the `tree` unit, `{repository, package}`, **no version**,
  plus the `not_in_tree` list for the members no tree carries (below).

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

- **`env`** — `{atom, envs}`, the record's atom **as written** and its env
  names, in the order the record lists them:

  ```json
  {"atom": "dev-python/numpy", "envs": ["lto.conf"]}
  ```

A package present in several configured repositories yields **one `tree`
entry per repository whose copy matches**. On the reference host 211 CPVs are
duplicated across the 14 configured repositories, so this is a real,
exercised case.

### not_in_tree (set scope only)

A set member present in no configured tree is reported under `not_in_tree`
instead of vanishing: each entry is `{atom, reason}`, the atom **as the set
writes it** — an operator form keeps its operator, honest about the set's
content:

```json
{"atom": ">=sys-apps/baselayout-2", "reason": "the set names this atom but no configured repository carries it"}
```

With a `pattern`, only the absent members whose atom matches the pattern are
listed — the result answers the query; with the pattern omitted (list-all),
every absent member is listed. The key appears only in set-scope responses —
including those scopes' error responses — so the three plain scopes keep
their shapes byte for byte.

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
dropped. For `tree` and `@set` (whose scan reads the tree), each entry also
carries the `repository` it belongs to (an unreadable copy in one repository
says nothing about the same package's copy in another); for
`installed`/`orphans`, each entry carries the `cpv` only. A **name match
never depends on readable metadata**: a package whose every version is
unreadable is still reported when its atom matches. For a set scope the
unreadable versions are the members' — the scan reads no non-member's
metadata at all.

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
and the `unreadable` entries are `{cpv, reason}`. For `env`, the `packages`
entries are `{atom, envs}` and `unreadable` is always empty — a
configuration scan reads no package metadata. An `invalid_scope`
response additionally carries `valid_scopes` — the list of accepted scope
values. `total` counts every matching entry; `packages` carries the page,
ordered by package atom (and then repository name for `tree`; by atom then
env name for `env`).

A set-scope response carries the tree-shaped entries plus `not_in_tree`:

```json
{
  "status": "found",
  "pattern": "ipcalc",
  "scope": "@myset",
  "reason": null,
  "packages": [
    {"repository": "gentoo", "package": "net-misc/ipcalc-ng"}
  ],
  "unreadable": [],
  "not_in_tree": [
    {"atom": ">=cat/example-ghost-1.0", "reason": "the set names this atom but no configured repository carries it"}
  ],
  "total": 1,
  "offset": 0,
  "limit": 512
}
```

## Statuses

| `status` | When |
|---|---|
| `found` | The scan ran — with matches, or with none: a pattern that matches nothing is a **successful empty result** with a `reason`, never an error. |
| `invalid_pattern` | The pattern cannot compile as a regular expression. |
| `invalid_scope` | `scope` is not `tree`, `installed`, `orphans`, `env`, or an `@`-prefixed set reference. The response carries a `valid_scopes` list naming the accepted values, and the reason points at the `@` convention and `list_sets`. |
| `set_not_found` | An `@`-prefixed `scope` names no set on this host. The reason names the set and points at `list_sets`. Reported in the scope phase — before the pattern is compiled — and no search runs. |
| `invalid_page` | The pagination arguments (`offset`, `limit`) are outside the query-conventions domain. The reason names the offending argument and its value; no search runs. |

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
what is absent. The `@set` scope enumerates the tree's CPVs like any tree
scan but reads `DESCRIPTION` only for the set's members — the membership
filter applies at enumeration, so non-members' metadata is never touched.
Resolving the set itself goes through Portage's `getSetAtoms` (**~35 ms**
for `@world`'s 633 members on the reference host; reference-bearing sets
walk profile data), so a narrow set costs the enumeration plus its members'
metadata, not the whole tree's walk. The `env` scope is the outlier: it reads
only the small `package.env` files and the env directory listing — no package
database, no tree, no lock — so it is effectively instantaneous and each page
is a fresh, cheap configuration read. Consequences, by design:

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