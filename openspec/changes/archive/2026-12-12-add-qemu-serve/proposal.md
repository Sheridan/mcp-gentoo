# Proposal

## Why

There is no way to get a *connectable* mcp-gentoo server with one command. `make qemu_start` boots the VM and stops there — the unit is baked disabled into the golden and nothing provisions it — so the `mcp:` line `make qemu_connect_info` prints points at a closed port. The only place the full bring-up exists (rsync the tree → venv → `mcp-gentoo.service` → socat bridge) is inside `make qemu_test`, which runs the integration suite and then *stops* the VM. Observed directly: a session that ran `qemu_start` + `qemu_connect_info` found no listener on 1337/1339 and had to reproduce the `test.sh` steps by hand. That hand-sequence is exactly what the manual prompt-testing tier (`tests/prompts/`, README "Manual prompt testing") needs routinely: a running server an LLM client can be pointed at, with live logs, torn down when done.

## What Changes

- **New `tests/qemu/serve.sh`** driven by a thin **`make qemu_serve`** target (convention: the Makefile holds no build logic). One command takes the environment from "booted but unprovisioned" to "serving the current working tree":
  1. **VM up** — delegates to `start.sh` (first boot still installs Gentoo); a healthy already-running VM is *reused* instead (start.sh refuses to boot over a running VM, so serve.sh owns that branch);
  2. **fresh code** — rsync of the working tree with the same exclusions as `test.sh`, then venv assembly (`uv venv` only when absent + `uv sync --frozen`) and the committed example config copy;
  3. **server up** — `systemctl enable` + `restart mcp-gentoo.service`, socat bridge (`0.0.0.0:1339 → 127.0.0.1:1337`, stale pid replaced), then a health gate: in-VM `curl` loop plus an external `curl` through hostfwd 1338; a failure exits non-zero and leaves the VM running for debugging;
  4. **connection parameters** — prints the served revision (`git rev-parse HEAD` + dirty count) and delegates to `connect-info.sh` (single source of truth for ssh/mcp/vnc endpoints);
  5. **live logs** — runs `logs.sh` in the foreground (`[serial]`, `[service]` streams; the `[pytest]` source reports its usual "no cycle" notice);
  6. **Ctrl-C (INT/TERM)** — trap stops the VM via `stop.sh` and exits 0. The VM never outlives the session.
- **`README.md`**: a `qemu_serve` row in the QEMU targets table.
- Explicit non-goals: no changes to `test.sh`'s cycle semantics or report layout; no storage setup (only the integration tests consume `/storage/*`); no changes to `src/`, the golden image, or the VM shape.

This change is **pure tooling**: no spec-level behavior changes, so `skip_specs: true`. No conventions are touched — logging (ADR 0002 governs the server's stderr rule, untouched), Portage access, packaging, deployment, and secrets all stay as they are.

Environment constraints verified during exploration, not assumed:

- `uv venv` on an existing venv directory fails with rc=2 ("A virtual environment already exists … Use `--clear`") — probed on the host. This is the failure `start.sh:113` documents; serve.sh therefore creates the venv only when `venv/bin/python` is absent and lets `uv sync --frozen` reconcile an existing one.
- `uv sync` installs the project **editable** (`_editable_impl_mcp_gentoo.pth` in the venv's site-packages — verified in the host `.venv`), so after an rsync the freshly restarted service process serves the new code without a reinstall.
- `start.sh` hard-fails when the pidfile is alive ("VM already running — stop it first") — verified in the script and reproduced; serve.sh must handle the reuse branch itself.
- The full hand sequence (rsync → venv → `enable --now` → socat → health) was run against a live VM and works end-to-end: a POST `initialize` through hostfwd 1338 returned `serverInfo: mcp-gentoo 0.1.0`.
- `logs.sh` traps INT/TERM, kills its setsid'd stream groups, and exits 0; its `wait` is interruptible by the trap — composing it under serve.sh's own trap is safe.
- `connect-info.sh` honors `QEMU_SSH_PORT`/`QEMU_MCP_PORT` and reports `running:` from the pidfile — reusable as-is for the parameters step.
- ADR 0014 does not enumerate the target surface (only `qemu_test`/`qemu_connect_info` in passing), so no ADR update is needed; the README table is the user-facing surface.

## Capabilities

### New Capabilities

None — pure tooling change (`skip_specs: true`).

### Modified Capabilities

None — no requirement changes.

## Impact

- **New**: `tests/qemu/serve.sh`.
- **Modified**: `Makefile` (`qemu_serve` target + `.PHONY`), `README.md` (one table row).
- **Unchanged**: `src/`, all specs, unit tests, `tests/qemu/test.sh`, golden image and VM shape, the report layout under `trash/qemu/logs/<ts>/`.
- Runtime state: the same durable `.qemu/` state and ephemeral overlay as the existing targets. Deliberate lifecycle difference from `qemu_start`: `qemu_serve` stops the VM when the session ends (Ctrl-C) — that is the requested contract, and it keeps `clean_all`'s "stop before wipe" flow intact.