# Design

## Context

See `proposal.md` — Why. This is the first change that touches Portage.

The API facts below were verified by running against Portage 3.0.83 on the target host, not read from
documentation. Published examples mostly predate Portage 3.x and do not import.

What works:

```python
settings = portage.config(config_root="/", env=dict(os.environ))
portdb = portdbapi(settings)          # portage.dbapi.porttree
vardb  = vardbapi(settings)           # portage.dbapi.vartree

portdb.cp_list("net-misc/ipcalc-ng")            # -> ['net-misc/ipcalc-ng-1.0.3']
portdb.aux_get(cpv, ("DESCRIPTION", "KEYWORDS", "IUSE"))
                                                # -> ('Modern IPv4/IPv6 ipcalc tool',
                                                #     '~amd64 ~arm ...', 'geoip')
portdb.cpv_exists(cpv)                          # -> 1
vardb.cpv_exists(cpv)                           # -> False
getmaskingstatus(cpv, settings=settings, portdb=portdb)   # -> ['~amd64 keyword']
settings["USE"]                                 # -> "X a52 aac ..."
settings["ACCEPT_KEYWORDS"]                     # -> "amd64"
```

The four traps that cost time and are recorded so implementation does not rediscover them:

| Trap | Reality |
|---|---|
| Class names | The classes are `portdbapi` and `vardbapi`. The modules are named `porttree` and `vartree`, and the obvious import fails. |
| `aux_get` argument | Requires a full CPV. Passing a category/package raises `InvalidPackageName`. |
| Masking entry point | `getmaskingstatus(mycpv, settings=None, portdb=None, myrepo=None)`. The package comes first; the obvious keyword order raises `AttributeError`. |
| Effective USE | `settings["USE"]`. There is no `settings.use`, `settings.myuse`, or `settings.usable_useflags`. |

## Goals / Non-Goals

**Goals:**

- A typed read adapter that the rest of the codebase uses, so untyped Portage stays behind one boundary.
- The seven reported fields, each traceable to a verified API call.
- A curated test package list and a harness that consumes it, established now so later changes inherit them
  rather than inventing their own.
- A guard that makes a miscurated test list fail loudly instead of removing something the host needs.

**Non-Goals:**

- Any operation that changes the system.
- Dependency resolution, reverse dependencies, USE dependency explanation.
- Reporting *why* a package is masked. `getmaskingstatus` returns reasons and it would be nearly free to pass
  them through, but the requirement is a flag, and adding the reason invites a follow-up requirement that
  should be decided on its own merits.
- Caching. Portage has its own caches; layering a second one on top before there is a measured need is
  premature.

## Decisions

### 1. Reads go through a typed adapter, established here

`add-project-foundation` decided that all Portage access goes through a typed facade. This change builds the
read half of it, because it is the first change with real reads to adapt.

The adapter returns plain, fully annotated dataclasses. Nothing from Portage crosses the boundary: no
`portage.config` objects, no dbapi handles, no raw tuples. Callers downstream see only project types.

This is what makes mypy strict survivable. Without the boundary, every call site would need `# type: ignore`
and strict mode would have to be weakened globally.

*Alternatives considered:* **calling Portage directly from the tool** — rejected; it scatters untyped calls
through the codebase and makes the mypy override permanent rather than bounded. **Writing stubs for Portage**
— rejected as disproportionate maintenance against an internal, moving API.

### 2. One adapter call per field, not one call per package

Each of the seven fields maps to a distinct Portage entry point with a different signature and failure mode.
Fetching them separately keeps each one testable in isolation and keeps a failure in one field from discarding
the other five.

The cost is more calls per version. For a package with many versions this is measurable, but correctness and
testability win until a profile says otherwise.

### 3. Masking is reported as a flag, derived from a non-empty status

`getmaskingstatus` returns a list of reasons. An empty list means unmasked. The tool reports the flag; the
reasons are discarded.

This keeps the requirement as specified and avoids implying that reasons are part of the contract.

### 4. The description comes from `DESCRIPTION`, not from `metadata.xml`

Two sources exist for a Gentoo package description. The ebuild's `DESCRIPTION` variable is short, always
present alongside the other metadata, and already reachable through `aux_get`. The `longdescription` element in
`metadata.xml` is longer and maintainer-curated, but reading it conveniently is not supported: `portage.metadata`
is oriented toward writing that file, not reading it back.

`DESCRIPTION` is the source. It is also per-version, which fits the result shape — a package can change its
description between versions, and reporting the one that belongs to the version being described is the correct
behaviour rather than a limitation.

*Alternatives considered:* **parsing `metadata.xml` for `longdescription`** — rejected; it means reaching into
repository internals for a field that has a supported accessor, for marginal gain. **Preferring
`longdescription` when present and falling back to `DESCRIPTION`** — rejected as two code paths and two
failure modes for a distinction the caller did not ask for.

### 5. `tests/packages_for_tests` is a curated, committed list

One package atom per line. The file is committed, and its entries are chosen so that building or removing them
cannot affect critical parts of the operating system.

The list exists because integration tests must run against a real tree, and a real tree means real packages.
Curating the list is a human act, so it is recorded in a reviewed file rather than hardcoded in test bodies
where it would be invisible.

### 6. A guard verifies the removal set before anything is removed

The harness checks, before performing any destructive operation, that the set of packages it is about to
remove is a **subset** of `tests/packages_for_tests`. If it is not, the run aborts.

This matters because curation is a human act and humans err. The guard converts a bad entry from "the test
suite removed a package the host depends on" into "the test suite refused to run". It is cheap, and it is the
only mechanical protection the destructiveness of these tests has.

This change adds the list and the guard. It does not yet perform destructive operations — inspection is read
only — but the guard lands now so the first destructive change inherits it instead of building its own.

### 7. Inspection takes the settings object once, per call

Portage's `config` is expensive to construct and carries the effective USE and keyword state. Building it per
version would be wasteful and would risk inconsistent snapshots across versions.

The adapter constructs one settings object per tool call and passes it through, so every version in a single
result is evaluated against the same view of the system.

## Risks / Trade-offs

- **[Risk] Portage's Python API is internal and moves between releases.** A routine `emerge -u sys-apps/portage`
  can break code written against it.
  → *Mitigation:* the typed adapter confines the damage to one module; the four traps above are recorded so a
  break is diagnosed quickly; integration tests exercise real Portage, so breakage surfaces on a test run
  rather than in use.

- **[Risk] A miscurated `tests/packages_for_tests` entry could remove something the host needs.**
  → *Mitigation:* decision 6 — the subset guard aborts the run before any removal.

- **[Risk] `aux_get` requires a CPV, and a category/package argument fails with an opaque
  `InvalidPackageName`.**
  → *Mitigation:* the adapter resolves versions through `cp_list` first, so a CPV is always available, and the
  error path is covered by a unit test.

- **[Risk] Masking status depends on the caller's keyword and USE configuration**, so the same package can
  report differently on two hosts.
  → *Mitigation:* accepted. The flag reflects the system as the server sees it, which is what a caller wants.
  Integration tests assert against the curated list rather than absolute masking values.

- **[Trade-off] One adapter call per field means more Portage calls per version.** Accepted for testability and
  failure isolation; revisited only if a profile shows it matters.

## Migration Plan

Nothing is deployed, so there is no rollback beyond deleting files.

1. Build the typed read adapter over the verified entry points.
2. Add the package information tool on top of it and register it on the server.
3. Add `tests/packages_for_tests` and the harness that reads it.
4. Add the subset guard, with a unit test proving it aborts on a package outside the list.
5. Verify against a real package: every version reported, every field populated, nothing changed on the host.

## Open Questions

None outstanding — the two questions raised during design were resolved during
implementation:

- **Whether to report masking reasons — resolved: no.** The spec requirement
  is a flag, and the reasons stay discarded (decision 3). `getmaskingstatus`
  does return them and passing them through would be nearly free — which is
  exactly why it needs its own decision: a reported reason becomes part of
  the contract, and masking reasons are Portage-internal strings that would
  then owe stability. If a caller ever needs them, that is a new spec change.
- **Whether the curated list needs a machine-checkable safety property —
  resolved: not yet.** The protection this change ships is the curation rules
  in `docs/test-packages.md` (exists in the tree, not in the world file, not
  an installed dependency), the integration test asserting every entry
  resolves against the real tree, and the subset guard that aborts destructive
  runs whose set falls outside the list. Asserting "not a dependency of
  anything in the world" mechanically would need resolver access and a world
  snapshot; it waits until the first destructive change makes the failure mode
  concrete — and the guard is the place to extend then.