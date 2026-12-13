# Toolchains

Gentoo builds most packages from source, so the host's **active** compiler and
interpreter versions decide what gets built. Those versions are owned by
per-toolchain management tools — `gcc-config` and `binutils-config` for the
`*-config` toolchains, and the `eselect` modules (`python`, `ruby`, `rust`,
`lua`, `luajit`, `java-vm`, `maven`, `scala`, `zig`, `gradle`, `rails`,
`nodejs`) for the rest — and the installed set drifts as versions are updated.
The two `*toolchain*` tools surface that layer and let an administrator steer
it: `list_toolchains` reports every supported toolchain with its installed
versions and active marker, and `set_toolchain_version` activates one installed
version. The formal requirements live in the `toolchains` capability spec; the
shared request/response conventions live in [Query
conventions](query-conventions.md).

The read side touches no management tool: versions and the active marker are
read straight from each toolchain's state on disk (`/etc/env.d`, `/usr/bin`
symlinks, the `java-config-2` and python-exec config files), so listing works
— and still reports versions — when a management module is not installed. The
write side is the one operation with no direct-edit equivalent, and it runs
through the boundary recorded in [ADR
0016](adr/0016-toolchain-orchestration-subprocess.md): the toolchain's own
management tool, as a subprocess under a fixed command form with a validated
target.

## Calling them

| Tool | Arguments | What it does |
|---|---|---|
| `list_toolchains` | — | Every supported toolchain with its installed versions, active version, and availability. |
| `set_toolchain_version` | `toolchain`, `version` | Activate one installed version of a toolchain. |

`list_toolchains` takes no arguments and is bounded — the supported toolchains
are finite — so it carries no pagination. `version` is one of the version
identifiers `list_toolchains` reports for that toolchain (a gcc profile name, a
symlink basename, a rust `rust-bin-<ver>` label, …); each identifier is exactly
what the management tool accepts as the activation target.

## The listing

`list_toolchains` returns one entry per supported toolchain, sorted by name:

```json
{
  "toolchains": [
    {
      "toolchain": "gcc",
      "status": "available",
      "versions": ["x86_64-pc-linux-gnu-14", "x86_64-pc-linux-gnu-15", "x86_64-pc-linux-gnu-16"],
      "active": "x86_64-pc-linux-gnu-16"
    }
  ]
}
```

`status` is one of:

- **`available`** — the management tool is present: the versions and active
  marker are reported and `set_toolchain_version` can act. A managed
  toolchain with nothing installed reports an empty `versions` and a `null`
  `active`; that is a normal result, not an error.
- **`unavailable`** — the management module is not installed. Any versions
  already on disk are **still reported**, activation is refused, and the entry
  carries a `reason` and a `suggested_package` naming what to install — the
  same degradation convention the host-information tools use for a missing
  `lspci`. An unavailable toolchain never fails the whole listing.
- **`unsupported`** — the toolchain is recognized but this capability does not
  represent its state model. Only `php` is: it selects a version **per SAPI**
  (cli, cgi, apache2, …) rather than as one active version, so it is reported
  `unsupported` with a `reason` rather than guessed at.

The supported toolchains are a curated registry, not a scan of the host:

`gcc`, `binutils`, `python`, `ruby`, `rust`, `lua`, `luajit`, `java`, `maven`,
`scala`, `zig`, `gradle`, `rails`, `nodejs`, `php`.

Each entry declares how its state is read, how it is activated, and which
packages provide the management module and the toolchain. The registry declares
*support*, never installation — presence is probed at runtime, because a
management module is an ordinary package that may be absent (and one —
`app-eselect/eselect-nodejs` — has even left the tree, so `nodejs` reports
`unavailable` on a host that no longer carries it).

## Activating a version

`set_toolchain_version` is a **write**: the active toolchain decides what every
subsequent source build uses. It runs the toolchain's own management tool —
`gcc-config <profile>`, `binutils-config <profile>`, or
`eselect <module> set <target>` — under the registry's fixed command form, with
the target validated against the toolchain's installed versions, no shell, and
a timeout. The outcome is confirmed by exit status **plus a re-read of the
state**, never by parsing the tool's human-oriented output.

```json
{ "status": "activated", "toolchain": "gcc", "active": "x86_64-pc-linux-gnu-15" }
```

A refusal changes nothing and carries a `reason`. The statuses:

| `status` | Meaning |
|---|---|
| `activated` | The version is now active; `active` carries the re-read result. |
| `unknown_toolchain` | The name is not in the registry. |
| `version_not_installed` | The toolchain is supported but does not have that version installed. |
| `unavailable` | The management module is not installed; `suggested_package` names it. |
| `activation_failed` | The management tool ran but did not succeed, or the active version did not change. |
| `unsupported` | The toolchain's state model is not represented (php). |

Authorization is the existing single-credential model — a valid credential
grants the whole API — so the safety here is input validation and the fixed
command surface, not a separate gate: only a supported toolchain and one of its
installed versions are accepted, and the management command is built from a
template, never from a caller-supplied string.