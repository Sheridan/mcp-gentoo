# 0016. Toolchain activation: a management-tool subprocess boundary

The `toolchains` capability of `add-toolchain-management` activates the
host's active compiler, interpreter, runtime, or build-tool version through
the toolchain's **own management tool** as a subprocess: `gcc-config
<profile>` and `binutils-config <profile>` for the `*-config` toolchains,
`eselect <module> set <target>` for the eselect-driven ones (`python`, `ruby`,
`rust`, `lua`, `luajit`, `nodejs`, `zig`, `maven`, `gradle`, `java-vm`). The
subprocess runs under the registry's fixed command form with the target
validated against the toolchain's installed versions, no shell, and a timeout.
The outcome is confirmed by exit status plus a state re-read, never by parsing
the tool's human-oriented output.

This is the project's **first write boundary that is neither a direct file
edit nor `emerge`**. [ADR 0003](0003-typed-portage-facade.md) routed writes
through `emerge` because merge orchestration lives in a private module;
[ADR 0009](0009-sets-write-boundary.md), [ADR 0010](0010-repository-write-boundary-and-sync-guard.md),
and [ADR 0015](0015-news-write-boundary.md) each routed *plain data* writes
through direct typed edits. Toolchain activation is neither: it is system-wide
orchestration with no Portage API, so ADR 0003's reserved clause — "a future
operation may justify a different boundary, and that decision gets its own
ADR" — is exercised here. The mission that motivates it is managing the
build environment: the active toolchain decides what every source build uses,
and an LLM administrator must be able to steer it.

Two facts make the alternatives wrong, verified against the target host and
the QEMU VM:

- **Reimplementing the management tools is not viable.** The active gcc is
  `gcc-config`'s state — `CURRENT=` in `/etc/env.d/gcc/config-<TARGET>` plus
  rebuilt `/usr/bin/<tool>` symlinks across multilib ABIs — and there is no
  Portage Python API to set it. Reproducing that orchestration by hand across a
  dozen toolchains (each eselect module keeps its own state: symlinks in
  `/usr/bin`, a `java-config-2` pointer, a python-exec preference file) is
  exactly the fragility [ADR 0015](0015-news-write-boundary.md) avoided for
  news, at a far larger scale.
- **The read side stays out of the subprocess entirely.** Listing reads state
  files and the filesystem directly, so it depends on no management tool being
  installed and parses no formatted output — the same reasons ADR 0015 gave.
  The subprocess boundary is confined to activation, the one operation with no
  direct-edit equivalent.

What this commits to:

- `set_toolchain_version` accepts only a toolchain in the curated registry and
  a version in that toolchain's *installed* set; it builds the management
  command from a fixed template (`[tool, profile]` or
  `[eselect, module, set, target]`) and never passes a caller-supplied string
  as a command or argument. An unknown toolchain or uninstalled version is
  refused with a reason and changes nothing.
- The subprocess is bounded by a timeout; a missing management tool is reported
  as unavailable with the providing package (the `host-information`
  convention), distinct from a failure.
- The module imports no `portage` (state reads are file I/O), so it is not a
  sanctioned facade adapter and `test_portage_boundary.py` is unchanged.
- Authorization is the existing single-credential model (a valid credential
  grants the whole API); safety here is input validation and the fixed command
  surface, mirroring how `remove_repository` is guarded by refusing invalid
  targets rather than by a separate gate.

Rejected alternatives:

- **Reimplement each toolchain's activation as a typed Python adapter** —
  rejected; system-wide symlink/`env.d` orchestration per tool, no API, no
  stability guarantee, and a far larger surface than the news two-file move.
- **Read-only (no `set`)** — rejected; the capability exists to steer the build
  environment, and observation alone cannot.
- **Route everything through `eselect`** — not required; `gcc`/`binutils` are
  driven by their `*-config` tools (whose eselect modules are thin wrappers),
  so the registry calls each toolchain's authoritative command directly.