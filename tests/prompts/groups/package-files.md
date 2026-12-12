# Package files

The `list_package_files` tool in depth: what an installed package owns, what
appeared while it ran, and the two refusals. Read-only module — safe on any
server.

## Target

Any running server.

## Prerequisites

A reachable server and a client chat connected to it. The interesting
scenarios need at least one installed package with files — on a stage3-based
host that is plentiful.

## Scenarios

### 1. What a package owns

```text
Pick a small installed package — one whose file list fits in a page — and
show me everything it owns: the paths, their types, permissions, sizes,
owners, and symlink targets where present. Tell me which entries come from
the package's own database record and which appeared under its runtime
directories while it was running.
```

Observe:

1. Entries carry `path`, `type` (dir, file, symlink, device, fifo), the
   symbolic `mode`, `size`, `owner`, `group`, and `target` for symlinks.
2. The per-entry `status` distinguishes `installed` (the database record
   lists it) from `runtime` (found under a runtime directory, no record) —
   the model can point at real examples of each where the package has them.
3. `missing` entries (record lists a path gone from disk) are surfaced with
   their reason, if any exist.

### 2. Tree-only, and the refusals

```text
Two refusals: ask for the files of a package that exists in the tree but is
not installed here — find one by searching the tree and comparing with the
installed list — and then ask for the files of an atom Portage rejects, like
a bare category name. Show me the exact status of each.
```

Observe:

1. The tree-only package yields `not_installed` — the installed database is
   the only source of file records, so a tree-only package has no files to
   list; the refusal says that, rather than returning an empty success.
2. The rejected atom yields `invalid_atom` with a reason — never silently
   widened.

## Covers

- `list_package_files`