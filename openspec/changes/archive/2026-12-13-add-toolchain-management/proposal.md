# Proposal

## Why

Gentoo builds most packages from source, so the host's active compiler and
interpreter versions decide what gets built. Those "active" versions are owned
by per-toolchain tools — `gcc-config`, `binutils-config`, and the `eselect`
modules (`python`, `ruby`, `rust`, `nodejs`, `zig`, `gradle`, …) — and the
installed set drifts as versions are updated. Today the server cannot surface
which toolchains are installed, which version is active, or switch the active
version, so an LLM administrator is blind to (and cannot steer) the toolchain
layer of the build environment it is meant to manage.

## What Changes

- New `toolchains` capability with two tools:
  - `list_toolchains` — enumerates the supported toolchains (compilers,
    interpreters, runtimes, and build tools) with their installed versions,
    which version is active, per-toolchain availability, and — following the
    `host-information` install-suggestion convention — names the package to
    install when a management module or toolchain is absent.
  - `set_toolchain_version` — activates one installed version of a supported
    toolchain.
- A curated driver registry maps each supported toolchain to its management
  tool, where its installed versions and active pointer live, and which package
  provides it. Presence is checked at runtime: the registry declares support,
  never installation.
- A new sanctioned write boundary: activation runs the toolchain's own
  management tool (`gcc-config <profile>`, `eselect <module> set <target>`) as
  a subprocess under a fixed command template, with the target validated
  against the toolchain's installed versions. Recorded in ADR 0016 — the first
  write boundary that is neither a direct file edit nor `emerge`.
- Reads stay direct (state files plus the installed database): listing depends
  on no management tool being installed and parses no human-oriented output.

## Capabilities

### New Capabilities

- `toolchains`: lists the host's compiler, interpreter, runtime, and build-tool
  toolchains with their installed versions and active markers, reports
  availability gaps with package install suggestions, and sets the active
  version of a supported toolchain.

### Modified Capabilities

- None. The existing single-credential model already covers the new write
  (a valid credential grants the whole API), and no existing requirement
  changes. Listing reads the installed database and state files, not the
  package tree, so the synchronization guard does not apply.

## Impact

- New adapter module(s) under `src/mcp_gentoo/` for toolchain state reads and
  the activation subprocess, registered in `server.py` alongside the other
  capabilities.
- New ADR `0016` recording the toolchain-orchestration subprocess boundary and
  its allowed-command shape.
- Conventions touched: **Portage access** — a new sanctioned subprocess write
  boundary joining ADR 0003/0009/0010/0015, while reads stay in the typed
  facade; **logging** — stderr only, unchanged. No deployment, secrets, or
  packaging impact.
- Environment facts verified against the target host (not assumed):
  `gcc-config -l` lists profiles with the active one marked, and the active gcc
  lives in `/etc/env.d/gcc/config-<TARGET>` as `CURRENT=`; eselect modules come
  from three sources (`app-admin/eselect` core, `app-eselect/eselect-*`, and
  `sys-devel/gcc-config` / `sys-devel/binutils-config`); one package can provide
  several modules (`maven.eselect` ships in `app-eselect/eselect-java`); and
  some installed modules (`eselect-nodejs`, `eselect-zig`) are absent from the
  current tree's `app-eselect`, so module presence must be probed at runtime
  rather than trusted from the registry.