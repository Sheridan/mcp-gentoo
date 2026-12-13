# Design

## Context

See `proposal.md` — Why. The constraints that shape the approach, verified
against the target host:

- **The project's write boundaries so far** are direct typed file edits for
  plain data (ADR 0009 sets, ADR 0010 repos.conf, ADR 0015 news state) and the
  `emerge` subprocess for merge orchestration (ADR 0003). Toolchain activation
  is neither: it is system-wide orchestration (symlinks, `/etc/env.d`
  regeneration, ABI handling) with no Portage Python API.
- **Toolchain state is heterogeneous.** `gcc`/`binutils` are driven by
  `*-config` tools (`gcc-config`, `binutils-config`) whose active pointer lives
  in `/etc/env.d/gcc/config-<TARGET>` (`CURRENT=`) and whose installed profiles
  are the `/etc/env.d/gcc/<TARGET>-<VER>` entries. Interpreters and build tools
  are driven by `eselect` modules, each with its own state mechanism.
- **Management modules are packages that may be absent.** Verified: the
  installed `eselect-nodejs`/`eselect-zig` are not in the current tree's
  `app-eselect`, and `maven.eselect` ships inside `app-eselect/eselect-java`
  (one package, several modules). Presence cannot be trusted from a static list.
- **ADR 0015 rejected parsing eselect's human-oriented output** ("fragile,
  positional numbering") for news reads.

## Goals / Non-Goals

**Goals:**

- List the supported toolchains with installed versions, the active version,
  availability, and install suggestions for what is missing.
- Activate one installed version of a supported toolchain through its own
  management tool, safely and verifiably.
- A curated, extensible driver registry so adding a toolchain is one entry.

**Non-Goals:**

- Installing or removing toolchain packages — that is the future install
  capability; this change only *names* the package to install.
- Per-package environment overrides (`/etc/portage/env` + `package.env`) —
  the separate `add-package-env-management` change.
- Tree-available (installable) versions — the listing reports *installed*
  versions, which is the set activation can choose from.
- Reimplementing `gcc-config`/`eselect` logic, or managing `eselect profile` /
  `kernel` (system selectors, not versioned toolchains).

## Decisions

### 1. Activation runs the toolchain's own management tool as a subprocess — recorded in ADR 0016

Activation invokes the toolchain's authoritative management tool —
`gcc-config <profile>` / `binutils-config <profile>` for the `*-config`
toolchains, `eselect <module> set <target>` for the eselect-driven ones — as a
subprocess under a fixed command form. This is the project's first write
boundary that is neither a direct file edit nor `emerge`; ADR 0003 reserved
exactly this ("a future operation may justify a different boundary, and that
decision gets its own ADR"), and the mission — managing the build environment —
is that operation. **ADR 0016 records the boundary, the allowed-command shape,
and the validation rule**; it is written as a task (news/repositories precedent)
and added to the `mkdocs.yml` nav.

*Evidence:* the active gcc is not a Portage-managed value — it is `gcc-config`'
state (`/etc/env.d/gcc/config-*` plus rebuilt `/usr/bin/<tool>` symlinks across
multilib ABIs). There is no Portage API to set it, and re-deriving it by hand
means reproducing `gcc-config`'s orchestration.

*Alternatives considered:*

- **Reimplement each tool in Python as a typed adapter** — rejected. Across a
  dozen modules this is hundreds of lines of system-wide symlink/`env.d`
  orchestration per tool, with no API and no stability guarantee; the exact
  fragility ADR 0015 avoided for news, but far larger.
- **Read-only (no `set`)** — rejected. The user needs to steer the active
  version, not just observe it; without `set` the capability cannot manage the
  build environment.
- **Route everything through `eselect`** — noted, not required. `gcc`/`binutils`
  eselect modules are thin wrappers over the `-config` tools; the registry calls
  each toolchain's authoritative command directly, preferring the underlying
  tool where one exists.

### 2. The listing reads state directly; it never parses human-oriented output and never requires the management tool

Installed versions and the active version are read from toolchain state files
and the filesystem directly — for gcc, the `/etc/env.d/gcc/*` entries and the
`config-*` pointer; for others, the state their management tooling maintains on
disk. The listing never shells out to a management tool and never parses its
formatted output. Because the versions activation chooses from are toolchain
state (gcc profiles in `/etc/env.d/gcc/`), not vdb package versions, the module
imports no `portage`: it sits outside the typed-facade boundary, so
`test_portage_boundary.py` needs no new sanctioned adapter.

*Evidence:* ADR 0015 already rejected parsing eselect's human-oriented listing
for news; the same output would be no more parseable here. And the whole point
of the availability/gap reporting (Decision 5) is that the management tool may
be *absent* — a read that required the tool could not report the gap it exists
to surface. Reading state directly keeps `list_toolchains` working, and
reporting versions, when a module is missing.

*Alternatives considered:*

- **`eselect <module> list` / `<tool> -l` and parse** (tool-as-source-of-truth)
  — rejected. Repeats the parse-fragility ADR 0015 rejected, and makes reads
  depend on a tool that may not be installed. The registry already encodes each
  toolchain's state location, so the "less custom logic" gain is small.

*Consequence:* each toolchain's state location is registry-encoded and validated
per toolchain by real-Portage integration tests (unit tests stay Gentoo-free,
per the design rule).

### 3. A curated driver registry maps toolchain → management command, state, and packages

The supported toolchains live in a code-owned registry (the same curation spirit
as `docs/portage-api-traps.md`), each entry declaring: its identity; the
management command form used for activation; where its installed versions and
active pointer are read from; and the packages that provide the management
module and the toolchain itself. The registry **declares support, never
installation** — every call probes presence at runtime (module file present?
toolchain versions present?), because the registry can drift from the tree.

Adding a toolchain is one registry entry; the tools and the safety layer are
shared. This is what makes the capability "generic" without being a catch-all:
the architecture is open, the shipped set is curated (core compilers,
interpreters, runtimes, and build tools).

### 4. Activation is guarded by validation and a fixed command form

`set_toolchain_version` accepts only (a) a toolchain identity present in the
registry and (b) a version present in that toolchain's *installed* versions.
The management tool is invoked under the registry's fixed command form with the
validated target; no caller-supplied string is ever used as a command or
argument, and no shell is involved. The subprocess is bounded by a timeout, and
its outcome is confirmed by exit status plus a subsequent state read — never by
parsing its human-oriented output. A refusal (unknown toolchain, uninstalled
version) changes nothing and carries a reason.

*Why this is the safety story:* the project's authorization model is a single
credential that grants the whole API (no per-tool partitioning), so safety here
is input validation and a fixed command surface, not an extra auth gate. This
mirrors how `remove_repository` is guarded by refusing invalid targets.

### 5. Gap suggestions follow the `host-information` convention

When a toolchain's management module is absent, the listing reports that
toolchain as unavailable for activation, still reports any versions it can read,
and names the package that provides the module — never failing the whole call,
and keeping absence distinct from failure (the `host-information`
`lspci`/`smartctl` pattern). The registry holds the module→package mapping so
the suggestion is concrete.

### 6. Tool surface and capability name

Two tools, matching the project's `verb_noun` naming: `list_toolchains` (the
listing; installed versions and the active marker are inline, so no separate
"query versions" tool is needed) and `set_toolchain_version` (activation). The
capability is `toolchains`, following the project's flat, plural-noun spec
layout (`repositories`, `use-flags`, `news`).

## Risks / Trade-offs

- **Some eselect modules keep active state in a form that is not cleanly
  readable directly** → each toolchain's state reader is validated by a
  real-Portage integration test during apply; a module whose state proves
  unreadable is investigated and, only if necessary, revisited — the registry
  isolates the knowledge to one entry.
- **Activating a toolchain is system-wide and can break subsequent builds** →
  activation is an explicit, validated tool call (installed versions only, fixed
  command form); the risk is inherent to the operation and stated to the caller
  through the tool description, not hidden.
- **The registry drifts from the tree** (modules move, packages rename) →
  presence is probed at runtime, never trusted from the registry; the curated
  registry is updated as drift is observed.
- **A management subprocess hangs or fails** → bounded by a timeout; failure is
  reported as a status distinct from absence (host-information convention) and
  never fails silently.
- **Listing reports installed versions only, so a caller cannot see a newer
  installable version** → deliberate non-goal; the install capability (future)
  owns "what could be installed", and `list_toolchains` names the package to
  install when management is missing.

## Migration Plan

Additive: a new capability and two new tools. No existing tool, spec, or host
state changes, and no data migration. Rollback is removal of the tools from
`server.py`; nothing on the host is mutated by the read side, and the write side
changes only what `gcc-config`/`eselect` themselves would change.

## Open Questions

- Final tool names (`list_toolchains` / `set_toolchain_version`) — settled here
  but adjustable without changing the specs' behavior.
- Whether a future revision wants `list_toolchains` to also surface tree-
  available versions — deferred to the install capability; does not affect this
  change's specs or tasks.