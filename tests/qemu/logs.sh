#!/usr/bin/env bash
# mcp-gentoo — stream the QEMU test environment's logs (openspec change
# add-qemu-logs).
#
# Concurrent sources, each line-prefixed; unavailable ones are reported in
# the banner and skipped:
#   [serial]  the newest serial console log (trash/qemu/logs/*-serial.log),
#             `tail -F` — shows the last lines, then follows
#   [service] journalctl -u mcp-gentoo.service -f inside the running VM
#             (over tests/qemu/ssh.sh)
#   [pytest]  the live pytest output file inside the running VM
#             (/tmp/mcp-gentoo-pytest-live.log, teed by tests/qemu/test.sh);
#             `tail -F` waits for the file to appear, so a session started
#             before the cycle reaches the pytest phase still captures it
#
# Ctrl-C (INT/TERM) tears down every stream and exits 0. The post-run phase
# logs stay in the report directory the banner names.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

SSH=tests/qemu/ssh.sh
LIVE_LOG=/tmp/mcp-gentoo-pytest-live.log
UNIT=mcp-gentoo.service

pids=()

# cleanup — kill every stream's process group, reap, exit 0. The streams run
# under setsid, so each recorded PID is a session (and group) leader and
# `kill -- -PID` reaches the whole pipeline (tail/ssh + awk).
cleanup() {
    trap - INT TERM
    local pid
    for pid in "${pids[@]}"; do
        kill -- "-$pid" 2>/dev/null || true
    done
    wait 2>/dev/null || true
    exit 0
}
trap cleanup INT TERM

log() { echo "qemu_logs: $*"; }

# stream <tag> <producer...>
#   Run the producer in its own session, piped through a line-prefixing awk
#   (fflush per line: output streams through pipes and captures, not just
#   ttys). The session leader's PID is recorded for cleanup.
stream() {
    local tag="$1"
    shift
    # The inner script is a literal by design: its $1/$@/awk expressions must
    # survive to the inner bash (same pattern as VM_GUARD in test.sh).
    # shellcheck disable=SC2016
    local inner='
tag="$1"
shift
"$@" | awk -v t="$tag" "{ printf \"[%-7s] %s\n\", t, \$0; fflush() }"
'
    setsid bash -c "$inner" bash "$tag" "$@" &
    pids+=($!)
}

# --- discovery ----------------------------------------------------------------

report_dir="$( { find trash/qemu/logs -maxdepth 1 -type d -name '2*' 2>/dev/null || true; } | sort | tail -1 )"
serial_log="$( { ls -t trash/qemu/logs/*-serial.log 2>/dev/null || true; } | head -1 )"

vm_up=0
if timeout 10 "$SSH" true >/dev/null 2>&1; then
    vm_up=1
fi

# --- banner --------------------------------------------------------------------

log "streaming the QEMU test environment — Ctrl-C stops"
log "newest report: ${report_dir:-<none yet>}"
if [ -n "$serial_log" ]; then
    log "[serial]  $serial_log — following"
else
    log "[serial]  unavailable — no serial log yet (no cycle has started)"
fi
if [ "$vm_up" = 1 ]; then
    log "[service] $UNIT journal (in-VM) — following"
    if timeout 10 "$SSH" "test -e $LIVE_LOG" >/dev/null 2>&1; then
        log "[pytest]  $LIVE_LOG (in-VM) — following"
    else
        log "[pytest]  $LIVE_LOG (in-VM) — waiting for it to appear (no cycle in the pytest phase)"
    fi
else
    log "[service] unavailable — VM not reachable (not running or keypair missing)"
    log "[pytest]  unavailable — VM not reachable (not running or keypair missing)"
fi

# --- streams -------------------------------------------------------------------

if [ -n "$serial_log" ]; then
    stream serial tail -F "$serial_log"
fi
if [ "$vm_up" = 1 ]; then
    stream service "$SSH" "journalctl -u $UNIT -f"
    # The remote tail's retry notices are suppressed (waiting for the live
    # log is normal); ssh's own stderr stays visible (disconnects matter).
    stream pytest "$SSH" "tail -F $LIVE_LOG 2>/dev/null"
fi

if [ "${#pids[@]}" -eq 0 ]; then
    log "no logs yet — run make qemu_test"
    exit 0
fi

wait