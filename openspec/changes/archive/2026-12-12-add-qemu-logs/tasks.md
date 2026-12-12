# Tasks

## 1. The streaming target

- [x] 1.1 Create `tests/qemu/logs.sh` per the design: discovery (newest
  `trash/qemu/logs/*-serial.log`, newest report dir for the banner), VM-up
  probe, concurrent prefixed streams `[serial]` (host `tail -F`),
  `[service]` (`journalctl -u mcp-gentoo.service -f` via `tests/qemu/ssh.sh`),
  `[pytest]` (`tail -F /tmp/mcp-gentoo-pytest-live.log` via ssh), each
  piped through the `awk` prefixer with `fflush`; existence probes before
  starting a stream; one-line notices for unavailable sources; startup banner
  ("no logs yet — run make qemu_test" when nothing exists); INT/TERM trap
  killing tracked child PIDs and exiting 0. Verification:
  `shellcheck tests/qemu/logs.sh` and `bash -n tests/qemu/logs.sh` are
  clean; with the VM stopped, `timeout 5 tests/qemu/logs.sh` prints the
  banner with graceful notices and exits 0 on TERM, leaving no orphan
  `tail`/`awk`/`ssh` processes (`pgrep -f "logs.sh"` empty afterwards).
- [x] 1.2 Wire the target and document it: `Makefile` gains `qemu_logs`
  (thin wrapper `$(QEMU)/logs.sh`, help text, `.PHONY` entry) and the
  README QEMU table gains the `qemu_logs` row. Verification:
  `make -n qemu_logs` prints `tests/qemu/logs.sh`; `grep -n qemu_logs
  README.md` shows the row; `make doc` passes.

## 2. Live pytest output

- [x] 2.1 Modify the pytest command in `tests/qemu/test.sh`: the remote
  command gains `set -o pipefail` and `2>&1 | tee /tmp/mcp-gentoo-pytest-live.log`
  so the pytest rc propagates through the pipeline; nothing else in the
  invocation changes. Verification: `shellcheck tests/qemu/test.sh` is
  clean; the host-side probe `bash -c 'set -o pipefail; false | tee
  /dev/null'; echo $?` prints 1 (pipefail semantics through a tee pipeline);
  `git diff tests/qemu/test.sh` shows the change confined to that one
  command.
- [x] 2.2 Full-cycle proof with live observation: run `make qemu_test` to
  completion (background), and while it runs, capture
  `tests/qemu/logs.sh` output to a file and check it mid-cycle: `[serial]`
  lines appear during boot, `[pytest]` lines during the pytest phase.
  Verification: `make qemu_test` exits 0 with in-VM pytest 113/113 (rc
  propagation through the new tee pipeline holds); the captured stream file
  contains both `[serial]` and `[pytest]` lines; the run's report
  `pytest.log` matches the live-log session output.

## 3. Final checks

- [x] 3.1 `make check` passes (host side untouched by the change).
  Verification: exit 0.
- [x] 3.2 Post-run streaming state: with the VM stopped after the cycle,
  `timeout 8 make qemu_logs` shows the banner pointing at the newest
  report, tails the newest serial log under `[serial]`, skips
  `[service]`/`[pytest]` with notices, and exits 0 on TERM. Verification:
  exit 0 with the observed banner, prefixes, and notices.

## Workflow follow-up

- After review, archive the change; the project lifecycle then commits and
  pushes the finished work automatically.