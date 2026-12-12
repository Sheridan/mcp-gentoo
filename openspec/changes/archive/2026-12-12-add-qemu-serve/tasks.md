# Tasks

## 1. The serve script

- [x] 1.1 Create `tests/qemu/serve.sh` per the design: repo-root `cd`; INT/TERM trap installed before `start.sh` (best-effort `stop.sh`, exit 0 — design decision 9); VM state machine (design decision 1: `timeout 10 ssh.sh true` probe → reuse; pidfile alive but ssh dead → `stop.sh` then `start.sh`; else `start.sh`); every in-VM command carries `VM_GUARD` (same literal as `test.sh`); rsync of the working tree with `test.sh`'s exclusion list; venv created only when `/opt/mcp-gentoo/venv/bin/python` is absent, then `uv sync --frozen` and the config copy; `systemctl enable` + `systemctl restart mcp-gentoo.service` + `is-active` check; socat bridge in `test.sh`'s idempotent form (kill recorded pid, `setsid nohup socat TCP-LISTEN:1339,... TCP:127.0.0.1:1337`, record pid); health gate (in-VM `curl` loop 6×5 s on `127.0.0.1:1337/mcp`, then external `curl` through hostfwd — failure exits non-zero and leaves the VM running, design decision 6); revision line (`git rev-parse HEAD` + dirty count) then `connect-info.sh`; foreground `tests/qemu/logs.sh`; `stop.sh` + exit 0 after it returns. Verification: `shellcheck tests/qemu/serve.sh` and `bash -n tests/qemu/serve.sh` are clean.

## 2. Target and documentation

- [x] 2.1 Wire the target and document it: `Makefile` gains `qemu_serve` (thin wrapper `$(QEMU)/serve.sh`, `##` help comment, `.PHONY` entry) and the README QEMU table gains the `qemu_serve` row (including the first-boot-installs-Gentoo note). Verification: `make -n qemu_serve` prints `tests/qemu/serve.sh`; `grep -n qemu_serve README.md` shows the row; `make doc` passes.

## 3. Live proof

- [x] 3.1 Cold session end-to-end (golden exists, no VM running): run `make qemu_serve`, wait for the health output. Verification: the connect-info block prints with `running: yes`; `[serial]` and `[service]` stream lines appear; a POST `initialize` to `http://127.0.0.1:1338/mcp` with the bearer token returns `serverInfo: mcp-gentoo`. Then send TERM to the session. Verification: the command exits 0, no `qemu-system-x86_64` process remains, `.qemu/vm.pid` is gone, and host ports 2222/1338 stop answering.
- [x] 3.2 Warm reuse with fresh code: `make qemu_start`, drop a marker file in the repo root (e.g. `SERVE-PROBE.tmp`), run `make qemu_serve`. Verification: the script reports reusing the running VM instead of booting; the marker exists inside the VM at `/opt/mcp-gentoo/src/SERVE-PROBE.tmp` (rsync `--delete` propagation); the service journal shows a start time after the re-run (restart picked up the new session, design decision 4); the health gate passes. End the session with TERM. Verification: exit 0 and the VM stopped (same checks as 3.1). Remove the marker afterwards.
- [x] 3.3 Interrupt during boot (early-trap proof, design decision 9): run `make qemu_serve` and send TERM as soon as the start phase begins (VM still booting). Verification: exit 0, `stop.sh` cleaned up (no `qemu-system-x86_64` process, no pidfile), and a subsequent `make qemu_start` boots cleanly.

## 4. Final checks

- [x] 4.1 `make check` passes (host code untouched by the change). Verification: exit 0.
- [x] 4.2 Post-teardown hygiene after 3.1/3.2: `make qemu_connect_info` prints `running: no`; no orphaned harness processes (`pgrep -f "serve.sh|logs.sh"` empty; no leftover `tail -F`/`awk`/`ssh` from the log streams). Verification: the observed outputs match.

## Workflow follow-up

- After review, archive the change; the project lifecycle then commits and pushes the finished work automatically.