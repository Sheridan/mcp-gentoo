# Design

## Context

See proposal.md — Why. The state that shapes the approach: `start.sh` boots the VM and stops at ssh-ready (and refuses to run when the pidfile is alive); the whole provisioning chain (rsync → venv → `mcp-gentoo.service` → socat bridge) lives inline in `test.sh`, which ends by stopping the VM and discarding the overlay; `logs.sh` streams `[serial]`/`[service]`/`[pytest]` and traps INT/TERM itself; `connect-info.sh` prints the endpoints and honors the port overrides; `stop.sh` is an idempotent graceful stop (ACPI → 30 s → SIGKILL, no-op without a pidfile). The verified environment constraints are listed in proposal.md (uv venv rc=2 on an existing venv, editable install, start.sh's running-VM refusal, the working hand sequence).

## Goals / Non-Goals

**Goals:**

- One command from "nothing running" to "server answering on `http://127.0.0.1:1338/mcp` with the current working tree, logs streaming".
- The session owns the VM: Ctrl-C (or any signal that ends the log phase) stops the VM; the VM never outlives `qemu_serve`.
- Idempotent: re-running `qemu_serve` over a running VM re-provisions it with fresh code instead of failing or double-booting.

**Non-Goals:**

- Storage setup (`/storage/*`) — only the integration tests consume it; `qemu_test` owns that step.
- Changing `test.sh`, the report layout, or the golden image.
- Unattended operation: `qemu_serve` is an interactive foreground session by design (like `qemu_logs`).

## Decisions

1. **VM state machine: reuse-healthy, else (re)start.** Probe with `timeout 10 tests/qemu/ssh.sh true` (the same probe `logs.sh` uses). Healthy → reuse the running VM and re-provision it. Pidfile alive but ssh dead (hung VM — start.sh would refuse to boot over it) → `stop.sh` first, then `start.sh`. Nothing running → `start.sh` (which handles the golden-absent first-boot install). Alternatives rejected: always stop+start (throws away a healthy VM for no benefit — the re-provision already guarantees fresh code); fail when running (start.sh's behavior — wrong contract here, the user's flow starts from `qemu_start` and expects `qemu_serve` to complete the job).

2. **Standalone `serve.sh`; no refactoring of `test.sh`.** The provision steps (rsync with the same exclusion list, venv guard, service, bridge) are duplicated verbatim in `serve.sh`. Alternative rejected: extract a shared `tests/qemu/provision.sh` sourced by both — `test.sh`'s copies are interleaved with `ssh_retry`, `VM_GUARD`, and report logging; refactoring a verified, archived cycle for two consumers is the wrong trade. Drift risk accepted and noted: the duplicated block is ~20 stable lines; a third consumer would justify the extraction.

3. **venv: create only when absent, always `uv sync --frozen`.** `uv venv` fails rc=2 on an existing directory (verified), so the script guards on `[ -x /opt/mcp-gentoo/venv/bin/python ]`; `uv sync --frozen` then reconciles dependencies on every run (seconds when cached — measured 2.5 s for 58 packages). The project installs editable (verified `.pth`), so the restarted service serves the rsync'd tree without a reinstall. Alternative rejected: `uv venv --clear` every run — deterministic but discards a healthy environment and re-links 58 packages for nothing on the reuse path.

4. **Service: `systemctl enable` + `systemctl restart`.** `enable --now` (test.sh's form) does not restart an already-running unit, and the running process holds the old code in memory — the reuse path would silently serve stale code. `restart` on an inactive unit starts it, so one pair of commands covers first start and code refresh. Config (`deployment/config.example.toml` → `/opt/mcp-gentoo/config.toml`) is re-copied every run: the committed example is the single source of truth (the `make run` convention), and the overlay makes the copy ephemeral anyway.

5. **socat bridge: test.sh's idempotent pattern.** Kill the pid recorded in `/run/socat-bridge.pid`, relaunch `setsid nohup socat TCP-LISTEN:1339,bind=0.0.0.0,fork,reuseaddr TCP:127.0.0.1:1337`, record the new pid. Required because start.sh's hostfwd maps guest port **1339**, not the server's 1337 (start.sh:79) — without the bridge, host port 1338 has nothing behind it.

6. **Health gate before advertising.** In-VM `curl` loop (6 attempts × 5 s, as test.sh) against `127.0.0.1:1337/mcp`, then an external `curl` through hostfwd. Any failure: exit non-zero with the failing command's output, and **leave the VM running** — the harness philosophy is that failures stay inspectable (`qemu_ssh`, `qemu_connect_info`, VNC all remain available; re-running `qemu_serve` is the retry). Alternative rejected: stop the VM on failure — hides the failure state behind a reboot and slows debugging.

7. **Connection parameters: delegate to `connect-info.sh`, plus a revision line.** Print `serving: <git rev-parse HEAD> (<n> dirty file(s))` — the same facts `test.sh` records in `rev.txt` — then run `connect-info.sh` unmodified (single source of truth for ssh/mcp/vnc endpoints and the bearer token; it already reports `running:` from the pidfile). Alternative rejected: inlining the endpoint echo — duplicates the port overrides and the token string.

8. **Log phase: foreground `logs.sh`; session-end always stops the VM.** Run `tests/qemu/logs.sh` in the foreground (not `exec` — the trap must survive). An INT/TERM trap is installed as soon as the VM is confirmed up, before provisioning: teardown = best-effort `stop.sh`, exit 0 (the logs.sh precedent for interactive targets). On Ctrl-C, SIGINT reaches make, serve.sh, and logs.sh (same process group; logs.sh's streams are setsid'd and its own trap reaps them); bash defers serve.sh's trap until logs.sh returns, so stream cleanup and VM teardown do not race. After the `logs.sh` line returns normally (only reachable via its no-streams exit — impossible right after a start, since the serial log exists and the VM is up), serve.sh also calls `stop.sh` and exits 0: the contract is that the VM does not outlive the session, whatever ended it. `stop.sh` is idempotent, so overlap between the trap and this line is harmless.

9. **Trap placement: before `start.sh`, not after.** A Ctrl-C during the 10–25-minute first-boot install must also tear the VM down — `stop.sh` is a clean no-op when nothing is running, and an interrupted install leaves no golden (promotion is the last step), with install.sh's markers checkpointing the resume. Early placement makes every point of the session interruptible with the same contract.

10. **No new ADR.** ADR 0014 covers the QEMU environment and deliberately does not enumerate the target surface; `add-qemu-logs` set the precedent (a new target + script, no ADR). The lifecycle contract ("the session owns the VM") is recorded here and in the README row.

## Risks / Trade-offs

- [First run without a golden spends 10–25 minutes installing inside `qemu_serve`] → same cost as `qemu_start`/`qemu_test` (the script delegates, it does not add); the trap makes it cleanly abortable; stated in the README row.
- [Reuse path with a corrupt venv (crashed earlier run)] → `uv sync --frozen` fails loudly (harness style: no silent degradation); remedy is `make qemu_stop` + `qemu_serve` (fresh overlay, fresh venv). Accepted.
- [Concurrent `qemu_test` while a `qemu_serve` session is up] → `test.sh` stops leftover VMs by design (documented cycle behavior); `qemu_serve` is interactive and single-user — concurrent harness operations are user error, the existing flock in start.sh covers the boot path only. Accepted, unchanged from today.
- [`journalctl -f` over the SLIRP ssh can drop] → same acceptance as `add-qemu-logs`: dev observability tool, not a gate; the serial stream and the trap teardown still work.
- [serve.sh's provision block duplicates test.sh's] → drift risk accepted in decision 2; the block is small and stable, and both copies carry the same `VM_GUARD`.

## Migration Plan

None — purely additive tooling; rollback is reverting the change's commit. The currently running-VM case from the proposal's observation is covered by the reuse branch, so no migration of live state is needed.

## Open Questions

None.