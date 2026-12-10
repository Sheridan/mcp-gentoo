# Package search

The `search_packages` tool answers the discovery question the other tools
assume away: **which packages match this string?** It matches a search
pattern against every configured repository's package atoms and version
descriptions and reports one entry per matching `(repository, package)`
pair. It is **read only** — it never installs, removes, merges, unmerges,
or syncs, and no package database lock is held after a call returns. The
formal requirements live in the `package-search` capability spec; the
shared request/response conventions live in
[Query conventions](query-conventions.md).

## Calling it

| Argument | Required | Meaning |
|---|---|---|
| `pattern` | yes | A case-sensitive regular expression with [search semantics](query-conventions.md#search-strings), matched against package atoms and version descriptions. |
| `offset` | no | How many entries to skip (at least 0). |
| `limit` | no | The page size (at least 1, default 512, no hard maximum). |

## What a match means

A repository copy of a package matches when the pattern matches either:

- its **atom** `category/package` — the whole atom, so the category is
  searchable too; or
- the **`DESCRIPTION`** recorded for **any version** of that copy — the
  same field [`inspect_package`](package-inspection.md) reports.

`metadata.xml` (`<longdescription>`, GLEP 56) and USE-flag descriptions
are deliberately not searched: "description" means the ebuild
`DESCRIPTION`. The pattern is case-sensitive — `MG` does not match `mg`.

## The result unit: (repository, package)

Each entry names the `repository` providing the matching copy and the
`package` atom — **no version**:

```json
{"repository": "gentoo", "package": "net-misc/ipcalc-ng"}
```

A package present in several configured repositories yields **one entry
per repository whose copy matches**. On the reference host 211 CPVs are
duplicated across the 14 configured repositories, so this is a real,
exercised case.

### Copies are evaluated independently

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
ebuild files) are listed under `unreadable` with their repository and a
`reason` — never silently dropped. An unreadable copy in one repository
says nothing about the same package's copy in another. A **name match
never depends on readable metadata**: a package whose every version is
unreadable is still reported when its atom matches.

## Response shape

```json
{
  "status": "found",
  "pattern": "ipcalc",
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

`total` counts every matching `(repository, package)` pair; `packages`
carries the page, ordered by package atom and then repository name.

## Statuses

| `status` | When |
|---|---|
| `found` | The scan ran — with matches, or with none: a pattern that matches nothing is a **successful empty result** with a `reason`, never an error. |
| `invalid_pattern` | The pattern cannot compile as a regular expression. |

A failure inside Portage itself propagates and fails the call rather than
guessing.

## Pagination, performance, and long calls

The tool scans the whole tree per call: Portage offers no index of package
atoms or descriptions to search. The scan reads one metadata field
(`DESCRIPTION`) per (repository, version) — the same I/O shape as the
USE-flag scan: **~157 s cold, ~8 s warm** on the reference host.
Consequences, by design:

- **Pagination**: `offset`/`limit` (default limit **512**, no hard
  maximum) with a `total` count and deterministic order
  ([query conventions](query-conventions.md#pagination)). Every page is a
  fresh full scan — paging through a large result costs a scan per page;
  a narrow `pattern` is the normal path.
- **No snapshot guarantee**: pages reflect the tree as of each call; a
  tree sync between calls can shift entries.
- **Warm-up**: the daemon pre-reads the tree's metadata files into the OS
  page cache at startup (`src/mcp_gentoo/warmup.py`), which is exactly
  what the per-repository metadata reads use, so the first real request
  runs warm. Requests arriving mid-warm-up are served normally.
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