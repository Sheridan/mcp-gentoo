#!/usr/bin/env bash
# mcp-gentoo — stop the running test VM (openspec change add-qemu-testing,
# task 3.3 / design decision 7).
#
# Graceful first: ACPI system_powerdown through the QEMU monitor, then a
# 30-second wait, then SIGKILL. The pid file and a stale monitor socket are
# cleaned up either way. Stopping a non-running VM is a clean no-op
# (exit 0) so `make clean_all` can call it unconditionally.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

pidfile=.qemu/vm.pid
sock=.qemu/monitor.sock

if [ ! -f "$pidfile" ]; then
    echo "stop: no VM running (no pid file)"
    exit 0
fi

pid="$(cat "$pidfile" 2>/dev/null || true)"
if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then
    rm -f "$pidfile" "$sock"
    echo "stop: stale pid file removed"
    exit 0
fi

if [ -S "$sock" ]; then
    { printf 'system_powerdown\n'; sleep 1; } |
        socat - "UNIX-CONNECT:${sock}" >/dev/null 2>&1 || true
fi

for ((i = 0; i < 30; i++)); do
    kill -0 "$pid" 2>/dev/null || break
    sleep 1
done

if kill -0 "$pid" 2>/dev/null; then
    echo "stop: guest did not shut down in time — SIGKILL"
    kill -9 "$pid" 2>/dev/null || true
    sleep 1
fi

rm -f "$pidfile" "$sock"
echo "stop: OK"