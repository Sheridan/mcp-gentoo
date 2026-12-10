# Design

## Context

See proposal.md — Why. The shaping facts:

- `src/mcp_gentoo/portage_read.py` is the typed facade (ADR 0003): the only
  module importing `portage` (lazily), every Portage access serialized on
  `_PORTAGE_LOCK`, and every Portage fact entering as a plain frozen
  dataclass. Its scan core (`_scan_tree`) reads one metadata key per CPV
  fault-tolerantly and **deduplicates CPVs** — trap 10's resolution: a
  duplicated CPV resolves through `aux_get` to the winning repository, so
  each version is read once with the winner's data.
- `src/mcp_gentoo/use_flags.py` establishes the scan-handler pattern: an
  async handler runs the blocking facade call on a worker thread
  (`_run_scan`), forwards progress counters through the request `Context`,
  and sets a cooperative abort flag on cancellation so the lock is released
  (decisions 11 and 13 of `add-use-flags`).
- Verified live on this host (Portage 3.x, 14 configured repositories,
  19,476 CPs in gentoo, 211 duplicate CPVs across repositories):
  `cp_all(trees=[repo])` lists one repository's CPs (Atom-validated;
  `portage.util.listdir` survives missing categories by returning empty),
  `cp_list(cp, mytree=repo)` lists that repository's versions — ebuild
  filenames parsed through `pkgsplit` + `ver_regexp`, returned as `_pkg_str`
  (a `str` subclass carrying `.repo`), and `aux_get(cpv, keys, mytree=repo)`
  reads the metadata **from that repository** via its own md5-cache, falling
  back to the metadata phase, raising `PortageKeyError` for a broken ebuild.
  With several trees `mytree` is honoured; on a single-tree host `aux_get`
  ignores it safely (the winner is the only repository).

## Goals / Non-Goals

**Goals:**

- One new tool, `search_packages`, whose result unit is the
  `(repository, package)` pair, evaluated per repository copy.
- The scan lives in the typed facade; the core stays Portage-free so the
  unit suite exercises it with fakes (the module's established split);
  real-Portage coverage stays in `tests/integration`.
- Latency on the same order as the existing tree scans: per-call scan,
  warmed at startup (ADR 0008), with progress and cooperative abort.

**Non-Goals:**

- No persistent search index or metadata cache — ADR 0008's per-call scan
  stays the architecture; an index would add staleness and invalidation
  surface for no measured need.
- No search over `metadata.xml` (`<longdescription>`, GLEP 56) or USE-flag
  descriptions — "description" means the ebuild `DESCRIPTION` field, the
  same field the inspection tool reports. Extending the searched fields is
  a possible follow-up, not this change.
- No case-insensitive mode or field selection — the pattern grammar is
  query-conventions' case-sensitive regex with search semantics, applied to
  both fields at once.
- No new ADR: the architecture (facade, per-call scan, warm-up) is unchanged
  from ADR 0003 and 0008; the per-repository result semantics is tool-level
  behaviour recorded here, in the spec, and in `docs/portage-api-traps.md`.

## Decisions

### 1. The result unit is the (repository, package) pair, copies evaluated independently

The user's requirement: a package present in several repositories yields one
entry per repository. Each repository copy is evaluated on its own — it
appears when the pattern matches **that copy's** atom or **that copy's**
versions' `DESCRIPTION`.

This deliberately diverges from the USE-flag scan's contract (spec
requirement "The reporting repository is named per package": reported once,
with the winning repository; trap 10's resolution). The `use-flags`
requirement keeps governing the USE-flag tools; `package-search` carries its
own, and the divergence is recorded here and cross-referenced from trap 10.

Alternatives considered:

- **Winner-repository, reported once** (the `use-flags` precedent) —
  rejected: it hides the overlay where a description match actually lives,
  the exact case the user asked to surface.
- **"Any copy matches → all repositories shown"** — rejected: it reports
  entries whose own copy matches nothing, which cannot justify themselves
  against the pattern.

Evidence: 211 CPVs are duplicated across the 14 configured repositories on
the reference host, so this is a real, exercised case, not an edge.

### 2. Per-repository enumeration and reads go through native Portage API

The scan walks the configured repositories itself:

```
for repo_path in portdb.porttrees:                      # under _PORTAGE_LOCK
    repo_name = portdb.getRepositoryName(repo_path)
    for cp in portdb.cp_all(trees=[repo_path]):         # this repository's CPs
        for cpv in portdb.cp_list(cp, mytree=repo_path):    # its versions
            descriptions[i] = aux_get(cpv, ("DESCRIPTION",), mytree=repo_path)
```

- `cp_all(trees=[repo])` validates each package directory as an atom and
  skips invalid names (Portage's own semantics); missing categories are
  survived silently — verified.
- `cp_list(cp, mytree=repo)` enumerates that repository's versions from its
  ebuild filenames through `pkgsplit` + `ver_regexp` — the same validation
  Portage itself applies; hand-rolling the walk would reimplement it.
- `aux_get(cpv, keys, mytree=repo)` reads the repository's own copy:
  per-ebuild md5-cache via `_pull_valid_cache`, metadata-phase fallback,
  `PortageKeyError`/`CorruptionKeyError` on broken ebuilds — the failure
  modes the existing `_build_aux_get` wrapper already turns into
  `unreadable` entries.
- `mytree` (the repository **path**) is used rather than `myrepo` (the
  repository **name**): the scan already holds the paths from
  `portdb.porttrees`; `myrepo` would add a `treemap` lookup per call.

Alternatives considered:

- **Reuse `_scan_tree`** — rejected: it deduplicates CPVs and its
  `aux_get` resolves duplicates to the winner, so per-repository data is
  unreachable through it by construction.
- **Hand-rolled `os.scandir` walk + manual ebuild parsing** — rejected:
  duplicates `cp_list`'s validation and cache handling; the native API is
  the maintained surface. (The `os.scandir` walk in `_scan_package_descriptions`
  stays for what it does — finding `metadata.xml` files — which is not this
  tool's concern.)
- **`cpv_all()` + `findname2` for repository attribution** — rejected:
  `cpv_all` lists duplicates without saying which repository each came from,
  and `findname2` returns only the winner.

### 3. The facade matches; the handler validates and shapes

The facade function takes the **compiled** pattern (`re.Pattern[str]`) and
returns plain dataclasses: the matching `(repository, package)` entries plus
the per-repository unreadable records. The handler (`package_search.py`)
compiles the pattern — an `re.error` becomes the `invalid_pattern` response
before any scan starts, mirroring `handle_list_use_flags` — and owns
pagination, ordering, and response shaping.

Rationale: matching needs the scanned descriptions, so the scan and the
match belong together in the facade (precedent: `find_flag_packages`
matches internally); pattern validity is a request-convention concern the
handler already owns elsewhere. Passing the compiled pattern avoids a second
compile and keeps `invalid_pattern` out of the facade.

Data types: new frozen dataclasses in `portage_read.py` for the match entry
(`repository`, `package`), the unreadable record (`repository`, `cpv`,
`reason`), and the result (status, entries, unreadable, reason). The existing
`UnreadablePackage` (cpv, reason) stays untouched — the flag tools keep their
shape.

### 4. Scan cost, warm-up, and concurrency

The scan reads `DESCRIPTION` for every version of every repository — the
same I/O shape as the flag scan (~157 s cold, ~8 s warm on the reference
host), one `aux_get` per (repository, version). Duplicated CPVs (211) are
now read twice, once per repository — negligible against the full walk.
`aux_get(mytree=...)` reads each ebuild's own md5-cache, which the startup
warm-up already pre-reads (ADR 0008), so the warm path is inherited for
free; repositories without md5-cache (most overlays) fall back to the
metadata phase, exactly as the flag scan does today.

The handler is an async scan handler on the `use_flags.py` pattern: worker
thread, progress forwarding, cooperative abort on client disconnect so
`_PORTAGE_LOCK` is released. Ordering is by `(package, repository)` —
deterministic and stable for an unchanged tree (query-conventions).

## Risks / Trade-offs

- [Broad patterns match most of the tree (e.g. a one-letter pattern)] →
  pagination with `total` (query-conventions); no silent cap, pages are
  stable.
- [Broken ebuilds are common in overlays] → per-(repository, version)
  fault tolerance; unreadable versions are listed explicitly with their
  repository, never dropped; a name match never depends on readable
  metadata.
- [`cp_list(mytree=...)` is not cached — a `listdir` per (repository, CP)]
  → same cost as the directory walk it replaces; the dominant cost is the
  metadata read, which the warm-up covers.
- [The per-repository contract diverges from the USE-flag scan's] →
  recorded in this design, in the `package-search` spec, cross-referenced
  from trap 10 in `docs/portage-api-traps.md`, and on the docs page; the two
  tools' specs govern their own tools, so nothing contradicts.
- [Single-tree hosts ignore `mytree` inside `aux_get`] → harmless: with one
  repository the winner is the only repository, and the enumeration is
  per-repository either way.

## Migration Plan

Additive: a new tool module, a new facade function, one registration line
in `server.py`, and `docs/package-search.md` plus its mkdocs nav entry. No
existing tool, spec, configuration, or deployment artefact changes; rollback
is reverting the change.

## Open Questions

None — the pattern shape (one pattern over both fields), the per-repository
entry requirement, and the independent per-copy evaluation were all decided
during exploration.