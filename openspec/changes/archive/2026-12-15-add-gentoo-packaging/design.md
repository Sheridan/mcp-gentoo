# Design

## Context

See proposal.md — Why, and its "Environment constraints (verified against the target host)" for the verified state: the active base tree and its currentness, the `mcp` 2.3.0 dependency closure, the tree's pydantic-bundles-pydantic-core arrangement, the direct imports in `src/`, and the host/QEMU architecture facts. The shipped unit lives at `deployment/gentoo/files/mcp-gentoo.service`; the QEMU fixture unit (`tests/qemu/configuration/mcp-gentoo.service`) is a separate VM-only template that already carries `After=`/`Wants=network-online.target`.

## Goals / Non-Goals

**Goals:**

- One `emerge app-admin/mcp-gentoo` yields a working installation: console scripts, unit, documentation, and a configuration at the default path carrying a real generated credential.
- The overlay is self-contained: the only external requirement is the main tree (no `::guru` or other overlay needed).
- The ebuild RDEPEND declares exactly what the code imports plus the chosen optional-tool policy; nothing relies on transitive resolution.
- `mcp-gentoo-keygen` and the `credential-generation` capability are untouched.

**Non-Goals:**

- Versioned ebuilds and the release process (`make release` stays a placeholder).
- An ebuild test phase; installing tests anywhere.
- `pyproject.toml` dependency hygiene (declaring `pydantic`/`starlette`/`mcp-types` in `[project].dependencies`) — separate concern.
- Unit hardening/sandboxing (the interim posture of ADR 0013 stands).
- Changes to the QEMU fixture unit or golden.

## Decisions

### 1. Own overlay rooted at `deployment/gentoo/`

The main tree lacks `dev-python/mcp`; guru's `mcp-1.28.1` does not satisfy the project's `>=2.3,<3`; bundling wheels bypasses vdb tracking and `emerge` semantics. The project therefore carries its own overlay — the chosen self-containment — under `deployment/gentoo/` (overlay root with `profiles/repo_name`, `metadata/layout.conf`), consumed via a `repos.conf` `location` entry pointing at the checkout's subdirectory (`auto-sync = no`; updates ride the project's `git pull`). *Alternatives:* require `::guru` (external dependency, wrong versions today); vendor wheels (non-standard, untracked).

### 2. Overlay content: exactly four ebuilds

The verified closure (proposal, environment constraints): `mcp`'s 13 dependencies — 10 in the tree at satisfying versions; `mcp-types` needs only `pydantic` + `typing-extensions` (tree); `sse-starlette` needs only `starlette` + `anyio` (tree). `pydantic-core` needs no ebuild: the tree's `pydantic` fetches and builds the core sdist itself (maturin/cargo) and blocks `!dev-python/pydantic-core` — a separate ebuild is neither needed nor possible. The transitive tail (`annotated-types`, `attrs`, `idna`, `jsonschema-specifications`, `referencing`, `rpds-py`, …) is entirely in the tree. *Alternative:* pull `sse-starlette` from guru (exists there at 3.4.x) — rejected: breaks self-containment; bundling `sse-starlette-3.7.1` (the version the project's lock resolves) keeps the overlay authoritative. A parallel guru copy is harmless — repo priority resolves it.

### 3. Live ebuild first (`mcp-gentoo-9999`, git-r3)

The release process is undefined (`make release` fails as a placeholder); versioned ebuilds need release tarballs. `9999` with `EGIT_REPO_URI` tracking `https://github.com/Sheridan/mcp-gentoo.git` works today. Versioned ebuilds arrive with the release-process change. *Alternative:* versioned-only — blocked on the undefined release process.

### 4. System-wide installation into the Python carrying `portage`

ADR 0001 requires the system `portage` import; a system-wide install into the same interpreter's site-packages satisfies it with no venv and no `ExecStart` drop-in (the interim path's main wart). `PYTHON_COMPAT` covers `python3_12` upward (the tree's `pydantic` supports 3.12–3.15); the installed target must match the Python on which `sys-apps/portage` runs — noted in INSTALL.md. *Alternatives:* `/opt` venv (the interim path — rejected for the emerge path: extra moving parts, drop-in required); per-user install (the service needs root anyway).

### 5. Scripts in `/usr/bin`, generated — no symlinks or wrappers

FHS/Gentoo policy reserves `/usr/local` for administrator-installed software; package content belongs under `/usr`. Both entry points are declared in `pyproject.toml` `[project.scripts]`, so hatchling generates real executable scripts at install — the question "scripts or symlinks" dissolves. The shipped unit's `ExecStart=/usr/bin/mcp-gentoo-server` then needs no adjustment. *Alternative:* `/usr/local/bin` — violates policy, would require a unit change.

### 6. RDEPEND: hard core, explicit direct imports, USE-gated optionals

- Hard: `sys-apps/pciutils`, `sys-apps/dmidecode` (administrator decision: needed always).
- Explicit `dev-python/{mcp, pydantic, starlette, mcp-types}`: `src/` imports all four directly (`pydantic` in `auth.py`/`message_log.py`, `starlette` in `server.py`/`auth.py`, `mcp_types` in ten modules) while `pyproject.toml` declares only `mcp`; Gentoo convention is to declare imports, not rely on transitive pulls.
- USE-gated, all default off: `usb` → `sys-apps/usbutils`, `smartctl` → `sys-apps/smartmontools`, `btrfs` → `sys-fs/btrfs-progs`, `zfs` → `sys-fs/zfs`, `xfs` → `sys-fs/xfsprogs`, `ext2` → `sys-fs/e2fsprogs`. The first two gate commands the host-information tools invoke — with the flag off, the section degrades to its designed `command_absent` status carrying an install suggestion, so gating is consistent with existing behavior. The four filesystem flags are deliberately forward-looking: no code invokes those tools today (composition analysis is deferred scope), and default-off means they install nothing until enabled. *Alternatives:* hard-depend on `usbutils`/`smartmontools` (rejected — administrator chose gating); one aggregate flag (rejected — granularity was requested).

### 7. Service: `systemd_dounit`, network ordering, no auto-enable

The unit installs to `/usr/lib/systemd/system/mcp-gentoo.service` (package-managed location) and gains `Wants=network-online.target` + `After=network-online.target` — the QEMU fixture unit has carried exactly this ordering all along; the shipped unit was lagging. The server does outbound fetches and may bind a real interface, so waiting for network-online is right even on the loopback default. `network-online.target` requires a wait-online service (systemd-networkd-wait-online, NetworkManager) — standard on Gentoo, noted in INSTALL.md. The ebuild does **not** enable the unit: boot-enablement stays the administrator's decision (the project's stated posture in INSTALL.md). *Alternative:* `systemd_enable_service` in postinst — rejected per that posture.

### 8. Configuration bootstrap: tracked template + postinst grep → keygen

The example configuration installs as a package file at `/etc/portage/mcp-gentoo.toml` with `fperms 0600` (a credential-bearing file must not be world-readable). `pkg_postinst` then greps the configuration for the development placeholder; on a match it runs `mcp-gentoo-keygen --force`, which replaces the placeholder with a fresh 256-bit CSPRNG credential (keygen replaces placeholders without asking, and postinst is non-TTY, so no prompt can hang the merge). A keygen refusal exits non-zero → `ewarn`, never `die`: on an admin-modified file the grep can only false-positive, keygen's TOML parse then refuses and leaves the file untouched, and the server fails loudly at startup if the token is ever missing. The credential is never printed (keygen's contract). An existing configuration with a real credential is never modified — the grep finds no placeholder.

`keygen` keeps its "never creates configuration" contract: the ebuild creates the file (template copy), keygen only edits the token line — the `credential-generation` capability is untouched. *Alternative considered:* postinst-only creation (configuration not a package file — zero `.blk` noise on upgrades) — the tracked-file scheme was chosen deliberately; its accepted consequence is recorded in Risks.

### 9. Keywords: `~amd64 ~arm64` on the versioned ebuilds; standard live handling for 9999

The architecture chain is set by the transitive native dependencies (Rust-built `pydantic-core`, `cryptography`, `rpds-py`) plus Python ≥ 3.12 and systemd: amd64 is tested (QEMU stand), arm64 has the full chain present; x86/riscv would likely build but are untested (addable later by one line); 32-bit arm/ppc/sparc/alpha/hppa/mips lack the Rust/Python chain. The `dev-python` ebuilds carry `KEYWORDS="~amd64 ~arm64"` (unstable, per decision); `mcp-gentoo-9999` follows the standard live convention — `KEYWORDS=""` + `PROPERTIES="live"`. Consequence: a stable host needs an `accept_keywords` block (`=app-admin/mcp-gentoo-9999 **` plus the three `~amd64`/`~arm64` pins) — a required part of the INSTALL.md emerge instructions and of the QEMU harness. *Alternative:* `KEYWORDS="*"` — installs anywhere without accept_keywords, but overstates supported architectures and was not chosen.

### 10. Documentation set; no tests, no test phase

`/usr/share/doc/${PF}/` receives README.md, INSTALL.md, DEVELOPMENT.md, the `docs/` tree (including `adr/`), and `config.example.toml`. Tests are excluded twice over: the wheel never contains them (hatch builds only the two source packages), and the ebuild has no `src_test` and no `test?` BDEPEND — the suite lives in `make check` and the QEMU stand, and running a Portage-dependent suite on every 9999 build is impractical. *Alternative:* a `test` USE flag running unit tests — rejected by default.

### 11. Maintenance notes recorded in the overlay

`mcp` pins `mcp-types==2.3.0` exactly: a future `mcp` bump requires a lockstep `mcp-types` ebuild in the overlay. The `mcp-gentoo-9999` RDEPEND window (`>=dev-python/mcp-2.3`, `<3`) outlives the single overlay `mcp-2.3.0` ebuild — bumps add ebuilds, they do not replace the window.

### 12. Load-bearing decisions → ADR 0026

Per the project's design rule, the packaging decisions that shape how the project is installed (own overlay, system-wide install, USE gating, configuration bootstrap) get a short ADR — `docs/adr/0026-gentoo-packaging.md` — written as part of this change's tasks.

### 13. Verification strategy

Per the project rule that unit tests stay independent of Gentoo and Portage, packaging gets **no Python unit tests**. Verification is: `emerge -pv` dependency-set checks with and without USE flags; `systemd-analyze verify` on the unit; and an end-to-end QEMU run — overlay added in the VM (repos.conf + accept_keywords), `emerge app-admin/mcp-gentoo`, then: scripts present and runnable, configuration 0600 with a non-placeholder token, service enabled and started after network-online, `/health` answering, unauthenticated `/mcp` rejected.

## Risks / Trade-offs

- **`.blk` noise on every upgrade** — after token generation the admin's configuration always differs from the template, so CONFIG_PROTECT yields a `.blk` at each upgrade. Standard Gentoo behavior; documented in INSTALL.md. The `.blk` carries the template (placeholder), never the secret.
- **grep guard false-positive on admin-modified files** — safe by construction: keygen parses the TOML and refuses; `ewarn` informs; the server fails loudly at startup if a token is ever missing. The shipped template carries the placeholder on exactly one line.
- **Rust build time** — the tree's `pydantic` builds `pydantic-core` with maturin/cargo, so a source install pulls the Rust toolchain as a build dependency unless a binhost provides `pydantic`. Documented in INSTALL.md as expected build behavior.
- **FS USE flags gate nothing today** — deliberate forward-looking choice (default off: they install nothing until enabled); when filesystem tooling lands, the dependency sets are ready.
- **Overlay `mcp-2.3.0` is a point version** — upstream `mcp` bumps require lockstep overlay ebuilds (`mcp` + `mcp-types`); recorded as a maintenance note (decision 11).
- **`network-online.target` without a wait-online service never becomes reachable** — on hosts lacking one, the unit would wait; Gentoo profiles ship wait-online by default; noted in INSTALL.md.
- **arm64 keywords are untested** — the chain is present but the QEMU stand is amd64-only; arm64 adoption is best-effort until a stand exists (deferred, not blocking).

## Migration Plan

Additive change — no runtime migration, no existing behavior altered. Rollout: the overlay lands in the repository; adopting hosts add the `repos.conf` entry and `accept_keywords` block, then `emerge app-admin/mcp-gentoo` (INSTALL.md carries both steps). INSTALL.md's interim venv procedure is replaced by the emerge path, as that section's own note prescribes ("When one lands, this section is replaced by the emerge path"). Rollback: `emerge --unmerge app-admin/mcp-gentoo` removes the package files; the configuration and its credential survive (admin-owned by design); hosts that never adopted are untouched.

## Open Questions

- Whether the filesystem USE-flag set should grow beyond `btrfs`/`zfs`/`xfs`/`ext2` (f2fs-tools, jfsutils, reiserfsprogs, ntfs3g) — safely deferrable: adding a flag later is an additive ebuild edit, and the flags gate nothing until filesystem tooling lands.