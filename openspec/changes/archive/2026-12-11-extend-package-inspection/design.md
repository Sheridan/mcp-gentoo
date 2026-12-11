# Design

## Context

See `proposal.md` — Why, and the host measurements recorded there. The state
this design builds on:

- `inspect_package` (`package_info.py` → `portage_read.inspect_package`)
  reports eight per-version fields; the vdb contributes only `cpv_exists`
  (`installed`). Tree metadata comes from `aux_get` on the merged CPV list,
  which resolves duplicated CPVs to the winning repository silently (trap 10).
- The set registry lives in `portage_sets.py` (traps 13–16): per-call
  construction via `create_trees` + `load_default_config`, the
  `creator == "usersets"` signal, `getSetAtoms` as the resolution entry point,
  and the lock-sharing convention (sequential holds, never nested).
- `warmup.py` plain-reads md5-cache and metadata.xml at startup under ADR
  0008's operating strategy: scan per call, warm the page cache, no locks.
- The typed-facade boundary (ADR 0003) sanctions exactly `portage_read` and
  `portage_sets` as Portage importers; the boundary audit test enforces it.

## Goals / Non-Goals

**Goals:**

- An additive `inspect_package` response: repository presence per version,
  vdb installation facts, additional tree metadata, curated set membership.
- A set-resolution whitelist that keeps the read-only guarantee (ADR 0007)
  and the call latency bounded.
- New Portage-API facts (set-resolution traps, vdb field coverage) recorded
  in `docs/portage-api-traps.md`; response shape in
  `docs/package-inspection.md`.

**Non-Goals:**

- Installed size (`SIZE`): the unit is inconsistent across observed packages
  (one matched bytes exactly, one did not) — verify separately, expose later.
- Per-repository metadata copies: the response keeps one record per CPV
  describing the winning copy; per-copy enumeration is `package_search`'s
  result unit, deliberately not duplicated here.
- Set management, installs/removes, and graph-built state sets
  (`changed-deps` family) as a future rebuild-state tool — separate work.
- Any in-process caching: ADR 0008 rejects scan indexes; revisiting it needs
  an ADR amendment, not a design decision here.

## Decisions

### 1. Response shape: additive per-version fields (shape A)

Each version entry keeps its CPV unit and gains fields; a package-level `sets`
list is added beside `versions`. Not-found results keep their existing shape
with `sets` present and empty, exactly as `versions` is present and empty.

Evidence: LLM clients read self-contained records and err at joins across
structures and at double-counting duplicated entries. Per-version lists keep
one representation of a version (the full CPV) everywhere, make absence
explicit (`null`, `[]`) instead of implied, and cost one small field per
version in the common single-repository case (211 duplicated CPVs of 39,402
on the target host).

Alternatives: a package-level repository → versions map was rejected — it
creates a second projection of the same versions (bare version strings beside
full CPVs invites conflation on revisions) and forces the client to join it
with `versions`. A `(repository, version)` entry unit was rejected — it
double-counts versions ("6 versions" for 3 in two repositories), duplicates
host-evaluated fields per copy, and breaks the documented contract.

### 2. Trap 10 becomes declared behavior; no winner field

The spec requirement "version metadata describes the highest-priority copy"
declares the existing silent resolution instead of hiding it. An explicit
`repository` (winning) field was rejected: the `repository`/`repositories`
singular-plural pair on one object is exactly the conflation trap LLM clients
fall into, and the declared requirement plus the full carrier list carries
the same honesty.

### 3. `repositories` comes from per-repository enumeration

For each configured repository path (`portdb.porttrees`), the version list is
read with `cp_list(atom, mytree=repo)` and the name resolved with
`getRepositoryName` — the pattern `package_search` already proves. The result
is sorted by name; the order carries no priority semantics, so nothing is
implied about which copy wins. `findname2` (the winner-only lookup) cannot
answer "which repositories carry this version" and was rejected.

### 4. vdb installation facts: one aux_get read per installed CPV

For versions where the vdb carries the CPV, one `vardb.aux_get` reads
`repository`, `USE`, `BUILD_TIME`, `REPO_REVISIONS`, `INHERITED` (Portage 3.x
consolidates these in the vdb metadata file, so the read is cheap). Field
semantics, each `null` when the version is not installed:

- `installed_from` — the `repository` record verbatim. Null is the defensive
  case: the record exists for all 2172 installed packages on the target host,
  but older or hand-edited vdbs may lack it; the entry is still returned
  (the empty-description precedent).
- `installed_use` — the `USE` record split into tokens, unfiltered: it
  includes host-derived flags (`abi_*`, `elibc_*`, `kernel_linux`) that IUSE
  never lists. Filtering them would be an interpretation the contract does
  not promise, and the comparison use case ("built without X, enabled now")
  wants the record as-is.
- `installed_at` — `BUILD_TIME` (epoch, verified) rendered ISO-8601 UTC.
  The environment tool's "raw, never interpreted" convention governs config
  values, not timestamp presentation; an epoch integer forces every client to
  convert it, and the ISO string loses no information.
- `repo_revision` — `REPO_REVISIONS` parsed from its JSON form into a
  repository → commit map. It is Portage's own JSON written at merge time;
  parsing is structuring, not interpretation. Null when absent (1883 of
  2172 packages on the host carry it).
- `inherited` — `INHERITED` split into tokens, matching the `architectures`
  precedent.

### 5. Tree metadata rides the existing aux_get read

`_METADATA_KEYS` grows from three to ten keys (`LICENSE`, `HOMEPAGE`, `SLOT`,
`PROPERTIES`, `RESTRICT`, `REQUIRED_USE`, `SRC_URI` join `DESCRIPTION`,
`KEYWORDS`, `IUSE`) — one md5-cache read per version, so the marginal cost is
near zero. Presentation: `license`, `homepage`, `slot`, `required_use`,
`src_uri` are reported verbatim as raw strings (the free-form ones unparsed);
`restricted` and the `live` boolean (`"live"` in `PROPERTIES`) are structured.
A failure inside `aux_get` keeps today's behavior — it propagates; every
version in a successful result states a definitive value.

### 6. Set membership: provenance-guarded whitelist, CP-level matching, owned by `portage_sets`

A new lookup in `portage_sets.py` (the set adapter's territory; the handler
composes it with `portage_read.inspect_package` under sequential lock holds —
the `search_packages_in_set` precedent, never nested). A set is resolved only
when it passes the provenance guard **and** the whitelist:

```text
provenance: the set's class module is "portage" or starts with "portage."
AND (creator == "usersets"                       (the trap-14 signal)
     OR the class is file-based                  (StaticFileSet, portage._sets.files)
     OR name is "world", "system", or "security"
     OR name ends with "-rebuild" and name is not "module-rebuild")
```

The whitelist — not a blacklist — is the load-bearing shape: a future Portage
release can add a new dynamic set and it stays outside the field instead of
being resolved blind inside a read-only tool. The provenance guard extends the
same logic to **third-party** set code, which the name rules cannot see:

- The target host's registry carries one set implemented outside Portage —
  `smart-live-rebuild` (`smartliverebuild.sets.SmartLiveRebuildSet`, from the
  installed third-party package). Its `load()` runs the tool's own code, and
  as root that code proceeds to update live ebuilds through VCS processes
  ("Updating the repositories...") — mutating the tree from inside a
  read-only tool call, unbounded under `_PORTAGE_LOCK`. As non-root it fails
  loudly (`SLRFailure` after printing "Superuser privileges are required").
  The daemon runs as root, so the guard is mandatory, not defensive.
- The guard's discovery corrected an earlier misattribution: the privileged
  message was first blamed on `module-rebuild` from stderr ordering (unbuffered
  stderr vs block-buffered stdout proves nothing). Isolating every whitelisted
  set in its own subprocess pinned the message to `smart-live-rebuild`;
  `module-rebuild` isolated is 22.6 s of file-glob vdb mapping and spawns
  nothing — it stays excluded, by name, for **latency**.
- The guard is fail-safe by direction: a class with no readable `__module__`
  counts as foreign and is not resolved.

Membership is judged at package level through `Atom.cp` — the `SetMember.cp`
precedent from the set search scope — so operator- and slot-form atoms name
their package. Resolution uses `getSetAtoms` like `get_set` does; a set whose
load fails propagates, per the read tools' convention (no guessing).

Verified against the target host (Portage 3.0.83, 2026-12-11): of 22 sets,
the rule includes 10 (`world`, `system`, `security`, `psiplus`, and the six
Portage-native rebuild sets) and excludes 12 — including the third-party
`smart-live-rebuild` and `module-rebuild` (22.6 s). The included families
resolve in ~4 s total (security ~2.6 s dominates); `_filename` presence
was confirmed useless as a classifier (`selected-packages`/`selected-sets`
carry it without being file-based), which is why the rule keys on the class,
not on the attribute.

Excluded with measured reasons: `module-rebuild` (22.6 s isolated — file-glob
configuration plus per-path vdb mapping; the `OwnerSet` class's own load is
plain vdb mapping), `installed`/`selected`/`selected-packages`/`selected-sets`
(redundant with the per-version `installed` field and derivable from
world/system/user sets), the graph-built family `changed-deps`/
`changed-subslot`/`unavailable`/`downgrade` (~4.2 s together, and they
describe the next merge's actions, not the package), `rebuilt-binaries` and
`profile` (transient/unclear).

`x11-module-rebuild` is included: despite its name it is Portage's
`VariableSet` (~0.1–0.3 s, clean in isolation) — the danger lived in
third-party configuration, which the provenance guard now covers.

### 7. `security` resolves per call; warm-up pre-reads the GLSA files

~2.6 s per call with a fresh registry (measured four times: 2.55–2.68 s);
the in-process cache does not survive registry rebuild, and ADR 0008 rejects
in-process indexes. The sanctioned lever is the warm-up: extend `warmup.py`
to plain-read the GLSA tree files at startup — no locks, no propagation of
failures, exactly ADR 0008's pattern — so the first call runs warm (~2.6 s
instead of the ~10 s cold measurement). The per-call cost is accepted under
ADR 0008's operating strategy; the call total lands at ~4.5 s warm, in the
band the ADR already accepts for scanning tools.

A module-level cache with sync invalidation was rejected: ADR 0008 rejects
it explicitly, and `security` membership depends on the vdb (installed ∩
affected), so installs would also need invalidation hooks that do not exist
until install tooling lands — an incomplete consistency story for a latency
saving the warm-up mostly delivers.

### 8. Test shape

Unit tests stay Gentoo-independent: the inspection core keeps injecting
handles (the existing `_collect` pattern) and gains fakes for per-repository
enumeration and vdb reads; the set-membership core is pure over injected
registry rows (name/creator/class/file) so the whitelist rule is pinned
without Portage. Real-Portage behavior — vdb field coverage, whitelist
resolution on the host's real registry, the read-only guarantee over set
resolution — belongs in `tests/integration`, extending the existing
vdb-snapshot assertion.

### 9. No new ADR

Every load-bearing decision applies an existing record: ADR 0003 (all new
reads stay inside the typed facade), ADR 0007 (the whitelist preserves
read-only), ADR 0008 (per-call resolution plus warm-up; the cache rejection
is already recorded there), ADR 0009's write-boundary precedent (set writes
stay out of this read path). The whitelist itself is capability-scoped
behavior and lives in the spec delta, not an ADR.

## Risks / Trade-offs

- [Calls grow to ~4.5 s warm under `_PORTAGE_LOCK`, blocking other tools] →
  Accepted under ADR 0008 ("tools are for debugging, not high concurrency");
  the warm-up extension removes the cold first-call penalty.
- [A whitelisted set file referencing a set outside the whitelist (e.g. a
  user set carrying `@smart-live-rebuild`) makes `getSetAtoms` expand the
  reference and resolve it — the provenance guard covers the sets the tool
  chooses to resolve, not reference targets] → Accepted and documented: set
  files are admin-authored and such a reference is pathological; recorded as
  a trap so a future incident has a diagnosis path.
- [The whitelist's class/creator tests drift across Portage versions] →
  Verified on 3.0.83 and recorded in traps; integration tests pin the
  expected membership on the host registry, so drift surfaces as a test
  failure rather than silent omission.
- [A whitelisted set whose load raises fails the whole inspection call] →
  Existing read-tool convention (propagate, never guess); documented in the
  tool's error behavior.
- [`src_uri` can be long (many mirror URLs)] → Reported verbatim per the
  contract; token cost is the client's concern, documented in the response
  docs.
- [`repo_revision` is null on ~13% of installed packages] → Null semantics,
  entry still returned; the coverage number is recorded in traps.

## Migration Plan

The response is additive: no existing field, status, or tool behavior
changes, so no client migration is needed and rollback is a redeploy of the
previous build. The daemon restart picks up the new shape and the extended
warm-up; the warm-up addition is fail-safe by ADR 0008's construction (no
locks, failures never propagate).