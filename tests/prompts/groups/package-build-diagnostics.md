# Build diagnostics

The two read-only maps of the evidence a build leaves behind:
`package_install_work_files` (the work directory — its state, phase
markers, artifact inventory, and context) and `package_ebuild` (the ebuild
sources — the tree path, the `files/` inventory with ebuild-reference
flags, the `build-info` snapshot of the ebuild the build actually used, and
the vdb copy). They exist so the installation loop's diagnosis leg never
guesses a path: the map is the tool's whole contract, and contents are read
with `list_directory` and `read_file`.

## Target

Both tools are reads and safe on any server — but the maps are only
interesting where builds happened. The richest transcript comes after the
`package-installation` group file's scenarios: the QEMU VM then carries
failed, leftover, and fresh build directories for all four states. On a
quiet host, `missing` and `package_not_found` are the honest answers, and
they are observations too (scenario 3).

## Prerequisites

A reachable server and a client chat. For a build directory to map, run a
small install first (or fail one deliberately — see the installation group
file). No session is needed: the tools mutate nothing.

## Scenarios

### 1. The map after a real build

```text
Build or reuse a recent build of app-misc/hello on this host, then map its
work directory with package_install_work_files. Report the state, the
completed phases, and every artifact with its existence, size, and mtime.
Then read the last lines of the build log the map lists with read_file —
the map itself must not contain any contents.
```

Observe:

1. `build_dir` resolves from the host's Portage settings or the run's own
   output — never a guessed default (this host's temporary directory is not
   the default one).
2. `build_state` tells the story: `fresh` while a run builds it, `failed`
   when the version is absent from the vdb, `stale` when it is installed,
   `missing` when nothing was built.
3. The phases come from the work directory's markers; the artifacts carry
   path, existence, size, and mtime — a map, not a content dump.
4. `read_file` serves the log tail; the tool boundary holds.

### 2. The ebuild sources and the snapshot

```text
Map the ebuild sources of app-misc/hello: the ebuild path, the repository
location, and the files directory with its per-file reference flags. If a
build left a build-info snapshot, report it and explain which ebuild the
build actually used — and why that snapshot, not the tree, is authoritative
for diagnosing a failed build.
```

Observe:

1. The paths come through Portage: the carrying repository need not live at
   its default location.
2. `referenced_in_ebuild` matches the ebuild's `FILESDIR` references — both
   referenced and unreferenced files are listed, flagged honestly.
3. The snapshot is marked `snapshot_authoritative` when present; the model
   explains the tree-may-have-changed-since reasoning without being told.

### 3. Missing and not-found answers

```text
Ask for the work directory of a package that was never built here, and the
ebuild sources of a package that exists in no repository. Report both
answers verbatim, try an invalid atom on each tool, and confirm that
nothing changed on the host — no session was needed for any of it.
```

Observe:

1. `missing` with its reason, and `package_not_found` per the
   query-conventions vocabulary.
2. `invalid_atom` with the grammar reason on both tools.
3. The transcript contains no mutation and no session opening — both tools
   are reads.

## Covers

- `package_install_work_files`
- `package_ebuild`