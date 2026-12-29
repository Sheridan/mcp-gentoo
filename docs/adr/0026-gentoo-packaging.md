# 0026. The Gentoo packaging path

The project's production installation began as an interim procedure — build
a wheel, create a `--system-site-packages` venv, hand-adjust the unit's
`ExecStart` — because the main tree carries no `dev-python/mcp` and the
project had no packaging of its own. That procedure works, but every step is
the administrator's, and the venv's existence forces a unit override the
package could have owned. This ADR records the packaging contract the
`add-gentoo-packaging` change commits to: the project ships a Gentoo overlay
that turns the installation into one `emerge`, without weakening the
stance that the project ships artifacts and the administrator decides.

What this commits to:

- **An own overlay under `deployment/gentoo/`.** The main tree lacks
  `dev-python/mcp`; guru's `mcp-1.28.1` does not satisfy the project's
  `>=2.3,<3`; vendoring wheels would bypass vdb tracking and `emerge`
  semantics. The overlay is therefore the project's own and self-contained:
  `app-admin/mcp-gentoo` plus the three `dev-python` ebuilds the tree lacks
  (`mcp`, `mcp-types` — hard-pinned by `mcp`, and `sse-starlette`). It is
  consumed through a `repos.conf` `location` entry pointing at a checkout;
  `auto-sync = no`, because updates ride the project's `git pull`. A
  *rejected* alternative: depending on `::guru` — an external overlay
  requirement that today resolves to the wrong versions.
- **Live ebuild first** — framing superseded by versioned-as-default
  ([ADR 0040](0040-release-process.md)): the release process makes the
  versioned ebuild the documented default install path, with `9999` kept as
  opt-in bleeding-edge. `mcp-gentoo-9999` (git-r3) tracks the repository;
  versioned ebuilds arrive with each release. The standard live convention
  applies: `KEYWORDS=""`, `PROPERTIES="live"`.
- **System-wide installation into the Python carrying `portage`.** The
  server imports the system `portage` ([ADR
  0001](0001-portage-system-site-packages.md)); installing into that
  interpreter's site-packages satisfies the requirement with no venv and no
  `ExecStart` drop-in. The installed target must match the Python on which
  `sys-apps/portage` runs. *Rejected:* the `/opt` venv (the interim path —
  extra moving parts) and `/usr/local/bin` (FHS/Gentoo policy reserves
  `/usr/local` for administrator-installed software; package content belongs
  under `/usr`). The entry points are the console scripts hatchling
  generates from `[project.scripts]` — real scripts in `/usr/bin`, no
  symlinks or wrappers.
- **A declared dependency policy.** Hard: `sys-apps/pciutils` and
  `sys-apps/dmidecode`. Explicit: `dev-python/{mcp, pydantic, starlette,
  mcp-types}` — `src/` imports all four directly, and Gentoo convention is
  to declare imports rather than rely on transitive resolution through `mcp`.
  USE-gated, all default off: `usb` → `sys-apps/usbutils`, `smartctl` →
  `sys-apps/smartmontools` (both gate host-information commands that already
  degrade to `command_absent` with an install suggestion when missing), and
  `btrfs`/`zfs`/`xfs`/`ext2` → the matching `sys-fs` tools — forward-looking:
  no code invokes them today, and while unused they install nothing.
- **The unit is installed, never enabled.** `systemd_dounit` places it in
  `/usr/lib/systemd/system/`; `Wants=`/`After=network-online.target` order it
  after the network (the QEMU fixture unit carried this ordering all along).
  Boot-enablement stays the administrator's decision — the project's stated
  posture.
- **Configuration bootstrap: tracked template + postinst keygen.** The
  example configuration installs as a package file at
  `/etc/portage/mcp-gentoo.toml`, mode `0600`. `pkg_postinst` greps it for
  the development placeholder; on a match, `mcp-gentoo-keygen --force`
  replaces it with a freshly generated credential. A configuration carrying a
  real credential is never modified, and the credential is never printed.
  `mcp-gentoo-keygen` keeps its contract — it never creates configuration
  (the `credential-generation` capability): the ebuild creates the file,
  keygen only edits the token line. A
  postinst-only creation (no tracked file) was rejected: the tracked template
  gives administrators template changes through a pending `._cfgNNNN_` file on
  upgrade; the accepted cost is that pending-file noise once the generated
  credential makes the file differ from the template. (Originally recorded as
  `.blk` — a factual error; see Errata.)
- **Keywords: `~amd64 ~arm64` on the versioned ebuilds.** The architecture
  chain is set by the transitive native dependencies (Rust-built
  `pydantic-core`, `cryptography`, `rpds-py`) plus Python ≥ 3.12 and
  systemd: amd64 is tested (the QEMU stand), arm64 carries the full chain;
  x86 and riscv would likely build but are untested, and the 32-bit and
  weak architectures lack the chain. The consequence — an `accept_keywords`
  block is a required part of the installation procedure — is documented in
  `INSTALL.md`.
## Errata

- 2026-12-16 (`add-config-file-updates`): the `.blk` filename above is wrong —
  stand verification (traps 58–60; capture `c6-blk.txt`) shows CONFIG_PROTECT
  lands the new template beside the modified file as `._cfgNNNN_<name>`, and no
  `.blk` file exists anywhere in the Portage tree. The decision and its cost
  analysis are unchanged; `INSTALL.md` is corrected.
