# mcp-gentoo

MCP server for Gentoo package management.

**Status:** foundation only — packaging, toolchain, and conventions are in
place. The server itself lands with the `mcp-server-base` change; `make run`
says so until then.

## Gentoo only — and why

The server talks to Portage through its Python library, and `portage` is never
installed from PyPI. A PyPI-installed copy resolves its data paths inside the
virtual environment (`.venv/lib/portage`, `/share/portage/config`), where
nothing exists; only the system copy resolves to the real `/usr/lib/portage`
and `/usr/share/portage/config`
(see `docs/adr/0001-portage-system-site-packages.md`).

The development venv therefore has to see the system site-packages:

```console
make install    # creates .venv with --system-site-packages, syncs, runs the preflight
```

A plain `uv venv` cannot run the project: `import portage` fails outright, and
even if a PyPI `portage` were installed instead, it would look in the wrong
places. `make doctor` (`tools/check_env.py`) turns this environment failure
mode into a clear, actionable error instead of a confusing runtime crash.

## Development

All base operations go through the `Makefile` — the single entry point, a thin
wrapper over `uv` and `ruff` with no build logic of its own:

| Command | What it does |
|---|---|
| `make install` | venv with `--system-site-packages` + dependencies + preflight |
| `make lint` / `make format` | ruff check / reformat + autofix |
| `make typecheck` | mypy (strict) |
| `make test` | unit tests on the host — the integration suite runs in the QEMU VM (`make qemu_test`) |
| `make test-unit` | unit tests on the host — no Gentoo or Portage needed |
| `make check` | everything above, including `make doctor` (host-only) |
| `make doc` | build the documentation site (mkdocs) |
| `make clean` | empty `trash/` (scratch and tool caches) |
| `make clean_all` | owner-only full reset: clean + `.qemu/` + `.venv` |
| `make doctor` | verify this environment can support the project |

Unit tests do not require Gentoo or Portage; integration tests do — they run
inside a QEMU VM against a real Gentoo system (see
`docs/adr/0014-qemu-test-environment.md`), so `make test` and `make check`
are **host-only** and the integration suite runs exclusively through
`make qemu_test` (section below). That cycle needs KVM and the durable state
in `.qemu/`.

Scratch files and tool caches live under `trash/` (gitignored); `make clean`
empties it — the QEMU environment's scratch (ISO cache, storage disks, run
overlay, logs) is recreated on demand. `make clean_all` goes further (the
durable QEMU state in `.qemu/`, after stopping a running VM, and `.venv`)
and is the one documented exception to ".venv stays at the project root".

## Manual prompt testing

The tier the automated tests cannot provide: an operator pastes prompts from
[`tests/prompts/`](tests/prompts/README.md) into an LLM chat connected to a
running server and observes what the model does — whether the tool
descriptions steer it to the right call, and whether the `status`/`reason`
responses read clearly in a transcript. Nothing executes mechanically; the
prompts are paste-ready text, and
`tests/unit/test_prompt_coverage.py` keeps the prompt set in sync with the
tool registry in both directions. Three tiers: `global.md` (a tour of every
tool), `read-only.md` (the read-only surface — no state-changing tool, with
filesystem operations allowed under `/tmp` only), and `groups/` (one detailed
file per tool module). The operator guide — target choice, the read-only
definition, the `/tmp` sandbox convention, and the cleanup policy — is
[`tests/prompts/README.md`](tests/prompts/README.md).

## QEMU test environment

The single integration test tier: a full QEMU VM running real Gentoo — real
kernel, systemd, bootloader, and the compound storages (mdraid, btrfs, zfs,
lvm). The harness lives in `tests/qemu/` (scripts + `configuration/`) and is
driven by the Makefile targets below; decisions and verified environment
constraints: `docs/adr/0014-qemu-test-environment.md`.

| Command | Meaning |
| --- | --- |
| `make qemu_test` | full cycle: boot (first boot installs Gentoo), storages, venv, service, `tests/integration` in-VM, report, overlay discarded |
| `make qemu_serve` | interactive session: boot (or reuse) the VM, serve the current working tree over MCP, stream logs — Ctrl-C stops the VM (first boot installs Gentoo, 10–25 min) |
| `make qemu_logs` | stream the environment's logs live: serial console, service journal (in-VM), pytest output of a running cycle — Ctrl-C stops |
| `make qemu_create` / `qemu_start` / `qemu_stop` | disk prep, boot, graceful stop |
| `make qemu_ssh` | interactive shell in the running VM |
| `make qemu_connect_info` | ssh / mcp / vnc endpoints of the running VM |
| `make qemu_vnc` | open the VM display (VNC on 127.0.0.1:5901) |

Prerequisites: user in the `kvm` group (the harness hard-fails without KVM —
no TCG fallback), QEMU ≥ 9, TigerVNC's `vncviewer`. Durable state (golden
image, pid/lock, SSH keypair) lives in `.qemu/` at the project root — like
`.venv`, `make clean` preserves it and `make clean_all` stops the VM and
removes it. Scratch (ISO cache, storage disks, run overlay, logs) lives under
`trash/qemu/` and is recreated on demand after `make clean`. The first boot
downloads a pinned minimal install ISO (checksum verified) and installs
Gentoo into the golden image (binpkg where the official binhost covers a
package; the kernel is built inside the VM); subsequent boots reuse the
golden through a disposable overlay, so tests can never corrupt the installed
system.

## Configuration and secrets

One TOML file, two known locations: development reads
`deployment/config.example.toml` (every key documented, obviously non-secret
placeholder credential); production reads `/etc/portage/mcp-gentoo.toml`,
created by the administrator. Secrets never live in the repository. See
`docs/deployment.md`.

## Logging

All logging goes to stderr — the service runs under systemd and journald
collects stderr. The level comes from the `MCP_GENTOO_LOG_LEVEL` environment
variable. See `docs/logging.md`.