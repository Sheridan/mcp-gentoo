# Proposal

## Why

Every later capability in this project reads from Portage, and none of them exist yet. This is the first
change that touches the package database, so it has to establish two things that everything after it depends
on: a typed boundary that keeps the untyped Portage library out of the codebase, and a curated list of test
packages that lets integration tests run against a real tree without endangering the host.

Picking a read-only operation for the first functional change is deliberate. Reading exercises every part of
the data path — tree access, metadata parsing, vdb comparison, masking — while carrying no risk of changing
the system. The write path arrives later, once the read path is proven.

## What Changes

- Add a **package information** tool. Given a package, it returns every available version, or a single named
  version when one is requested. For each version it reports:
  - description
  - available architectures
  - available USE flags
  - enabled USE flags
  - disabled USE flags
  - whether the version is installed
  - whether the version is masked
- Establish the **typed Portage adapter** introduced as a design decision in `add-project-foundation`, covering
  the read side. All Portage access in the codebase goes through it.
- Add **`tests/packages_for_tests`**, the curated list of packages that integration tests may operate on.
  Entries are chosen so that building or removing them cannot affect critical parts of the operating system.
- Add the integration test harness that consumes that list, including the guard described below.

## Capabilities

### New Capabilities

- `package-inspection`: reporting what the package tree and the installed database know about a package. Read
  only. It does not change the system and does not resolve dependencies.

### Modified Capabilities

None. `openspec list --specs` is still empty; `mcp-server-base` introduces `authorization`, which this change
does not alter.

## Impact

**New code**

- The Portage read adapter and its types
- The package information tool and its response shape
- Tool registration on the server from `mcp-server-base`

**New test data and harness**

- `tests/packages_for_tests` — the curated package list
- The integration harness that reads it, and the guard that verifies any removal set is a subset of it

**Verified against the real host**

A spike against Portage 3.0.83 confirmed all seven fields are reachable, and surfaced four API traps that the
design records so implementation does not rediscover them:

| Trap | Reality |
|---|---|
| Class names | `portdbapi` and `vardbapi`, not the module names `porttree` / `vartree` |
| `aux_get` argument | requires a full CPV, not a category/package |
| Masking entry point | `getmaskingstatus(mycpv, settings=..., portdb=...)`, argument order matters |
| Effective USE | `settings["USE"]`; there is no `settings.use` attribute |

**Dependencies**

- Requires `add-project-foundation` for the toolchain and layout
- Requires `mcp-server-base` for the server, configuration, and authorization

**Out of scope**

- Any operation that changes the system. No install, no remove, no sync.
- Dependency resolution, reverse dependencies, and USE dependency explanation.
- Reporting *why* a package is masked, as opposed to reporting *that* it is.