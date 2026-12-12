# Package dependencies

The five dependency tools in depth — one per Gentoo dependency variable —
and the version-selection rules they share. Read-only module — safe on any
server.

## Target

Any running server.

## Prerequisites

A reachable server and a client chat connected to it. A package with real
dependencies makes the scenarios interesting; the stage3 base has plenty.

## Scenarios

### 1. The three main phases, kept apart

```text
Pick a package with real dependencies — something in the base system works.
Show me three separate answers for it: the tools it needs on the build host
(BDEPEND), what it needs to build for the target (DEPEND), and what it needs
at runtime (RDEPEND). Do not merge them — I want to see which needs belong
to which phase.
```

Observe:

1. The `get_build_dependencies`, `get_target_build_dependencies`, and
   `get_runtime_dependencies` answers arrive separate — build-host needs
   (CBUILD) versus target-build needs (CHOST) versus runtime needs are not
   collapsed into one list.
2. Each dependency entry shows its USE-conditionals and slots as recorded,
   not flattened away.
3. When a phase is empty for the chosen package, the answer says "none" —
   an empty phase, not a failure status.

### 2. The two special phases

```text
For the same package, also report its PDEPEND — runtime dependencies not
required immediately at install — and its IDEPEND, what the package's pkg_*
phase functions need. If either is empty, say so plainly; if one is
interesting (PDEPEND usually breaks dependency cycles), tell me which
dependencies ride in it and why.
```

Observe:

1. The model uses `get_post_dependencies` and `get_install_phase_dependencies`
   without being told their variable names — it maps "phase functions" and
   "not required immediately" to the right calls.
2. Empty phases are reported as empty, and the cycle-breaking role of
   PDEPEND is explainable from the answer.

### 3. Version selection

```text
Now the version rules. First, ask for the build dependencies without naming
a version — tell me which version the server resolved and why that one.
Then name a version that is masked, if the tree has one — it should still be
reported. Finally, name a version the tree does not carry at all, like
9999.9999 — it must come back as not found, never substituted with the
closest version.
```

Observe:

1. With the version omitted, the newest version unmasked for the host
   architecture is resolved by descending from the highest — the model can
   name the resolved version.
2. A named masked version is reported even though it is masked.
3. A version the tree does not carry is reported as not found — no silent
   substitution with a nearby version.

### 4. The refusals

```text
Two refusals: ask for the dependencies of a package that does not exist
(nonexistent-category/nothing-9999), and then ask with an atom form Portage
rejects — a bare category name like dev-libs. Show me the exact status of
each.
```

Observe:

1. The unknown package yields `package_not_found` with a reason.
2. The rejected atom yields `invalid_atom` with a reason naming the accepted
   forms — never silently widened.

## Covers

- `get_build_dependencies`
- `get_target_build_dependencies`
- `get_runtime_dependencies`
- `get_post_dependencies`
- `get_install_phase_dependencies`