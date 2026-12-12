# Proposal

## Why

The QEMU test cycle — the single integration tier since `remove-container-testing` — runs for 10–25 minutes with zero live observability: `ssh_retry` in `tests/qemu/test.sh` buffers the pytest output until the remote command completes (`pytest.log` stays 0 bytes mid-run — observed in report `20261212-162837`), the service log is reachable only via `ssh` + `journalctl` inside the VM, and the serial console log sits in `trash/qemu/logs/` with nothing streaming it. While verifying the previous change, "what is happening right now?" had to be answered with manual ssh probes, twice. A single `make qemu_logs` target that streams every mcp-gentoo-relevant log — serial console, service journal, and test output live — closes that gap.

## What Changes

- **New `tests/qemu/logs.sh`** driven by a thin **`make qemu_logs`** target (convention: the Makefile holds no build logic). It streams the available sources concurrently with prefixed lines (`[serial]`, `[service]`, `[pytest]`):
  - `[serial]` — the newest serial console log (`trash/qemu/logs/*-serial.log`), `tail -F` on the host;
  - `[service]` — `journalctl -u mcp-gentoo.service -f` inside the VM over `tests/qemu/ssh.sh` (only while the VM runs);
  - `[pytest]` — the live pytest output file inside the VM (only while it exists).
  A startup banner lists the discovered sources and their availability; missing sources degrade gracefully with a notice (VM stopped, no run yet); Ctrl-C tears down every background stream cleanly (trap).
- **`tests/qemu/test.sh`**: the pytest command gains a live tee inside the VM (`tee /tmp/mcp-gentoo-pytest-live.log`) under `set -o pipefail`, so the pytest exit status still propagates through the pipeline and test logs are streamable *during* a run, not only in the final report.
- **`README.md`**: a `qemu_logs` row in the QEMU targets table.
- Explicit non-goals: `ssh_retry`'s existing semantics stay untouched (it retries pytest rc=1 as a transient failure — pre-existing behavior, a separate concern); historical per-run phase logs (start/storage/venv) stay report files, not streams; no spec, server-code, or unit-test changes.

This change is **pure tooling**: no spec-level behavior changes, so `skip_specs: true`. No conventions are touched — logging (docs/logging.md governs the *server's* stderr/journald rule, untouched), Portage access, packaging, deployment, and secrets all stay as they are.

Environment constraints verified during exploration, not assumed:

- The buffering claim is observed behavior: two live runs kept `pytest.log` at 0 bytes until the remote pytest exited (`ssh_retry` captures `out="$(...)"`).
- Serial log names carry their own timestamp, distinct from the report dir (observed: report `20261212-162837`, serial `20261212-162838-serial.log`; `start.sh:49` passes it to qemu `-logfile`).
- GNU `tail -F` on a not-yet-existing file prints one retry notice to stderr and keeps waiting (probed on the host) — usable for a live log that appears mid-run; `logs.sh` will probe file existence first to keep the output clean.
- `tests/qemu/ssh.sh` execs ssh in BatchMode and propagates the remote exit status, so `pipefail`-based rc preservation works end-to-end.
- `journalctl` is the only service-log source (systemd unit; stderr-only logging per ADR 0002). Per-test server-subprocess stderr goes to `/tmp/pytest-of-root/…/*.stderr.log` inside the VM (`conftest.py`) — ephemeral and already attached to failure messages; deliberately not a stream source.
- `shellcheck` exists on the host (`/usr/bin/shellcheck`) — the new/modified harness scripts get linted.

## Capabilities

### New Capabilities

None — pure tooling change (`skip_specs: true`).

### Modified Capabilities

None — no requirement changes.

## Impact

- **New**: `tests/qemu/logs.sh`.
- **Modified**: `tests/qemu/test.sh` (one pytest command), `Makefile` (`qemu_logs` target + `.PHONY`), `README.md` (one table row).
- **Unchanged**: `src/`, all specs, unit tests, golden image and VM shape, the report layout under `trash/qemu/logs/<ts>/`.
- Runtime state: the live pytest log is ephemeral VM `/tmp` content (overlay, discarded with the run); everything durable already lives in the per-run report.