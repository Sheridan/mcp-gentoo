# Design

## Context

See proposal.md — Why. The current state that shapes the approach: `tests/qemu/test.sh` orchestrates the cycle over ssh (`ssh_retry` buffers remote output until completion); the VM's service logs to journald (stderr-only, ADR 0002); qemu writes the serial console to `trash/qemu/logs/<ts>-serial.log` on the host (`start.sh:49`); per-test server subprocesses write their stderr to ephemeral `/tmp/pytest-of-root/…/*.stderr.log` inside the VM (`conftest.py` — already attached to failure messages, so it is deliberately not a stream source; this resolves the question left open in the earlier discussion). The harness is plain bash scripts with no unit tests; `shellcheck` is available on the host and the existing scripts carry shellcheck annotations.

## Goals / Non-Goals

**Goals:**

- One command (`make qemu_logs`) shows everything relevant to a running — or most recent — test cycle, concurrently.
- Works gracefully in every state: VM stopped, no run yet, VM up but idle.
- The cycle's exit semantics are unchanged: a pytest failure must still fail `make qemu_test`.
- No new package dependencies.

**Non-Goals:**

- Fixing `ssh_retry`'s conflation of pytest rc=1 with transient ssh failures (pre-existing behavior; a separate concern).
- Streaming historical per-run phase logs (start/storage/venv) — the report directory under `trash/qemu/logs/<ts>/` remains the post-mortem surface, and the banner points to it.
- Streaming per-test server-subprocess stderr (see Context).

## Decisions

1. **Concurrent prefixed streams, no multiplexer dependency.** `logs.sh` starts one background producer per available source, each piped through a prefixer — `awk '{ print "[tag] " $0; fflush() }'` (GNU awk is present on Gentoo; preferred over `sed -u` for portability of the unbuffered flag) — then waits. Alternatives rejected: `multitail` (new package dependency), sequential tails (not concurrent — defeats the purpose).

2. **rc preservation via `set -o pipefail` in the remote command.** `pytest … | tee /tmp/mcp-gentoo-pytest-live.log` would otherwise return tee's rc (always 0) and silently turn a failing suite into a green cycle. Under `pipefail` the pipeline yields pytest's rc, and `ssh.sh` (exec ssh, BatchMode) propagates the remote exit status, so `ssh_retry` and `test.sh` see the true result. Proof obligation: a failing-command probe of the exact pipeline shape (expect rc 1) plus the full green run (expect rc 0) — both are tasks.

3. **Fixed live-log path inside the VM.** `/tmp/mcp-gentoo-pytest-live.log`: ephemeral by construction (the overlay is discarded every cycle, so no stale content can leak between runs), absolute (no `cd` dependency), and consistent with the existing cache relocation (`/tmp/mcp-gentoo-pytest-cache`).

4. **Probe before streaming.** The serial stream starts only when a `*-serial.log` exists; the service and pytest streams only when the VM is up (`ssh.sh 'true'` under `timeout 10`, so a hung ssh cannot stall the start). The pytest stream does *not* gate on the live log's existence: the remote `tail -F` waits for the file to appear (retry notices suppressed), so a session started before the cycle reaches the pytest phase still captures it — gating on existence would skip the stream in exactly that scenario. The `test -e` probe only tunes the banner wording. Missing sources are reported as one-line notices in the startup banner; with nothing available the script prints "no logs yet — run make qemu_test" and exits 0.

5. **Ctrl-C teardown via tracked PIDs.** A trap on INT/TERM kills the recorded child PIDs, waits, and exits 0. `kill 0` was rejected: it signals the whole process group, including the script's own pipelines, making the exit path racy; tracked PIDs are precise and leave no orphans (`tail`, `awk`, `ssh`, `journalctl`).

6. **The banner names the latest report directory** (`trash/qemu/logs/2*/`, lexicographic = chronological) so post-run files are one step away, and lists each source with its availability state.

## Risks / Trade-offs

- [`pipefail` changes the pytest command's rc semantics in `test.sh`] → the rc direction is proven both ways by tasks (failing probe → 1, green run → 0); `ssh_retry`'s behavior on rc≠0 is unchanged by design (documented pre-existing concern, out of scope).
- [`journalctl -f` over the SLIRP ssh can drop — the documented flaky-ssh surface] → accepted: `qemu_logs` is a dev observability tool, not a gate; the serial stream and the report files remain, and re-running the target restarts the streams.
- [`tail -F` follows the serial snapshot chosen at start; a *new* cycle writes a new timestamped serial file, so a long-lived `qemu_logs` session keeps tailing the older one] → accepted for v1 and stated in the banner ("follows the newest log at start"); restarting the target picks up the new file.
- [Concurrent `journalctl`/`ssh` sessions are cheap but unbounded if the target is left running for hours] → same acceptance as above; the tool is interactive by design (Ctrl-C ends it).

## Migration Plan

None — purely additive tooling; nothing to migrate, rollback is reverting the change's commit.

## Open Questions

None. The one question raised during exploration (per-test server-subprocess stderr) was resolved by inspecting `conftest.py`: those files are ephemeral, per-test, and already surfaced in failure messages — not a stream source.