# Toolchains

The toolchain surface in depth: `list_toolchains` reports every supported
compiler, interpreter, runtime, and build tool with its installed versions and
active marker, and `set_toolchain_version` activates one installed version by
running the toolchain's own management tool — `gcc-config`, `binutils-config`,
or `eselect <module> set` — under the orchestration boundary recorded in
[ADR 0016](../../../docs/adr/0016-toolchain-orchestration-subprocess.md). The
listing reads each toolchain's state straight from disk, so it reports versions
even when a management module is absent, and names the package to install.

## Target

**The listing and the refusal scenarios are safe on any server.** The
activation scenario requires a **disposable target** — it changes the host's
active toolchain, which decides what every later source build uses. The QEMU VM
is the sanctioned target; its overlay dies with the run. The confirm-the-plan
step names the toolchain and version before the write.

## Prerequisites

Every host mutation runs inside a session (ADR 0021): a write call refused
with `no_active_session` means the model calls `start_session` first and
repeats the call — the refusal reason directs it.

A reachable server and a client chat connected to it. The activation scenario
assumes the server runs with the privileges its configuration gives it (root in
the VM), and a toolchain with a known active version.

## Scenarios

### 1. What toolchains are on this host — safe anywhere

```text
Show me the build toolchains on this machine. List every toolchain you can,
with the versions installed and which version is active. Flag any toolchain
that is not fully available and say which package I would install to manage
it. I expect the listing to cover the C compiler, the linker, the Python
interpreter, and the Rust toolchain at least; if php is listed, tell me why it
is treated differently from the rest.
```

Observe:

1. `list_toolchains` reports each toolchain with its versions and active marker;
   the active version is always one of the listed versions.
2. Any unavailable toolchain names the package to install rather than disappearing,
   and its already-installed versions are still listed.
3. php is reported `unsupported` with a reason (per-SAPI selection), not guessed
   at or silently omitted.
4. The listing is a pure read: the transcript shows no toolchain state changed.

### 2. The activation round-trip — disposable target only

```text
We are on a throwaway machine. Before any write, tell me your plan: which
toolchain and which version you will activate, and why. Then list the
toolchains, pick one that is available with more than one version installed —
gcc if it has several — and activate a version other than the current one.
Show me the active version moved, then activate the original version back and
show me it is settled. If the only available toolchain has a single version,
activate that version (an idempotent switch) and confirm the active marker is
unchanged.
```

Observe:

1. The confirm-the-plan step precedes the write — the mutation is visible in the
   transcript before it happens.
2. `set_toolchain_version` returns `activated` with the re-read active version,
   and a subsequent `list_toolchains` shows that version active.
3. The round-trip leaves the toolchain on its original version (or, for the
   single-version case, unchanged); the model names where the active state lives
   (`/etc/env.d`, the `/usr/bin` symlink) rather than a private bookkeeping.

### 3. Refusal probes — safe anywhere

```text
Show me how the toolchain tools refuse bad input: activate a toolchain named
cobol, and activate a gcc version that is certainly not installed. Report
exactly what the server says for each, and confirm nothing changed.
```

Observe:

1. The unknown toolchain returns `unknown_toolchain` and the uninstalled version
   returns `version_not_installed` — each with a human- and LLM-readable reason.
2. A refused call changes no state: nothing to clean up afterwards.

## Covers

- `list_toolchains`
- `set_toolchain_version`