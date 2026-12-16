#!/usr/bin/env bash
# mcp-gentoo — restart-drain check (openspec change add-shutdown-drain, task
# 4.1; ADR 0029, the server-lifecycle spec).
#
# Verifies the observable shutdown behavior against a served VM: with a legacy
# MCP session held open — a standalone GET SSE stream, the connection that
# used to pin `systemctl restart` until systemd's 90 s stop timeout killed it
# — the restart must
#
#   1. return in under 10 s (the drain ends the held stream at once);
#   2. leave the held stream ended (the background curl is gone);
#   3. come back healthy (`/health` answers `ok`).
#
# Prerequisite: a VM serving the current tree — `make qemu_serve` in another
# terminal. This script never boots or stops the VM; against anything else it
# fails loudly (the harness convention: hard errors, no silent degradation).
# The guest artifacts are /tmp/drain-check-* and are cleaned on success; a
# failure leaves them for debugging, as the other checks do.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

SSH=tests/qemu/ssh.sh
UNIT=mcp-gentoo.service

# Guard for every command that executes INSIDE the test VM (same mechanism
# and literal as serve.sh / test.sh / install.sh): refuse to run outside a
# QEMU VM.
# shellcheck disable=SC2016  # literal by design: the guard string is
# evaluated inside the VM, not on the host.
VM_GUARD='[ "$(cat /sys/class/dmi/id/sys_vendor 2>/dev/null)" = QEMU ] || { echo "guard: refusing to run outside a QEMU VM" >&2; exit 1; }'

# Run a script inside the live system over ssh, guard first (install.sh's
# pattern: the guard line is prepended to the stdin script).
vm_script() { { printf '%s\n' "$VM_GUARD"; cat; } | "$SSH" bash -s; }

log() { echo "restart_drain: $*"; }
fail() { echo "restart_drain: FAIL: $*" >&2; exit 1; }

# --- 0. prerequisites ---------------------------------------------------------

timeout 10 "$SSH" true >/dev/null 2>&1 \
    || fail "VM not ssh-healthy — run 'make qemu_serve' first (this script never boots the VM)"
vm_script <<'CHECK' >/dev/null \
    || fail "$UNIT is not active in the VM"
set -euo pipefail
systemctl is-active mcp-gentoo.service >/dev/null
CHECK

# --- 1. hold a legacy session open (inside the guest) --------------------------

log "opening a legacy session and holding its GET SSE stream open"
vm_script <<'CHECK'
set -euo pipefail
config=/opt/mcp-gentoo/config.toml
token=$(sed -n 's/^token *= *"\(.*\)"/\1/p' "$config" | head -1)
[ -n "$token" ] || { echo "no token in $config" >&2; exit 1; }

# initialize without an MCP-Protocol-Version header takes the legacy stateful
# path; the session id arrives in the response headers.
curl -sS --max-time 30 \
    -D /tmp/drain-check-init.headers -o /tmp/drain-check-init.json \
    -X POST http://127.0.0.1:1337/mcp \
    -H "Authorization: Bearer $token" \
    -H "Content-Type: application/json" \
    -H "Accept: application/json, text/event-stream" \
    -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"restart-drain-check","version":"0"}}}'
sid=$(grep -i '^mcp-session-id:' /tmp/drain-check-init.headers | tr -d '\r' | awk '{print $2}')
[ -n "$sid" ] || { echo "initialize returned no Mcp-Session-Id" >&2; exit 1; }

# Complete the handshake best-effort — a real client does; the check needs
# the held stream, not the notification.
curl -sS --max-time 10 -o /dev/null \
    -X POST http://127.0.0.1:1337/mcp \
    -H "Authorization: Bearer $token" \
    -H "Content-Type: application/json" \
    -H "Accept: application/json, text/event-stream" \
    -H "Mcp-Session-Id: $sid" \
    -d '{"jsonrpc":"2.0","method":"notifications/initialized"}' || true

# The standalone GET SSE stream — the connection that used to pin shutdown.
setsid nohup curl -sS -N --max-time 300 \
    -D /tmp/drain-check-stream.headers -o /tmp/drain-check-stream.out \
    -H "Authorization: Bearer $token" \
    -H "Accept: text/event-stream" \
    -H "Mcp-Session-Id: $sid" \
    http://127.0.0.1:1337/mcp >/dev/null 2>&1 </dev/null &
echo $! > /tmp/drain-check-stream.pid
sleep 2
kill -0 "$(cat /tmp/drain-check-stream.pid)" \
    || { echo "the GET stream did not stay open" >&2; exit 1; }
grep -qE 'HTTP/[0-9.]+ 200' /tmp/drain-check-stream.headers \
    || { echo "the GET stream did not answer 200" >&2; exit 1; }
CHECK

# --- 2. the timed restart (host side) ------------------------------------------

log "restarting $UNIT (timed)"
start=$(date +%s)
timeout 120 "$SSH" "$VM_GUARD; systemctl restart $UNIT" \
    || fail "systemctl restart did not complete within 120 s"
elapsed=$(( $(date +%s) - start ))
log "restart returned in ${elapsed}s"
[ "$elapsed" -lt 10 ] \
    || fail "restart took ${elapsed}s — the drain did not end the held stream (systemd's stop timeout is 90 s)"

# --- 3. the held stream ended (inside the guest) --------------------------------

log "checking the held stream ended"
stream_gone() {
    vm_script <<'CHECK'
set -euo pipefail
pid=$(cat /tmp/drain-check-stream.pid)
for _ in $(seq 1 15); do
    kill -0 "$pid" 2>/dev/null || exit 0
    sleep 1
done
echo "stream curl (pid $pid) still alive 15 s after the restart" >&2
exit 1
CHECK
}
stream_gone || fail "the held GET stream is still open after the restart"

# --- 4. health after the restart (inside the guest) -----------------------------

log "checking /health after the restart"
health_ok() {
    vm_script <<'CHECK'
set -euo pipefail
for _ in $(seq 1 30); do
    body=$(curl -s --max-time 5 http://127.0.0.1:1337/health || true)
    if [ "$body" = ok ]; then
        exit 0
    fi
    sleep 1
done
echo "/health never answered ok (last body: '${body:-<empty>}')" >&2
exit 1
CHECK
}
health_ok || fail "/health did not answer ok after the restart"

# --- 5. cleanup and verdict ------------------------------------------------------

vm_script <<'CHECK' >/dev/null || true
rm -f /tmp/drain-check-*
CHECK
log "PASS — restart returned in ${elapsed}s with a held session; the stream ended; health ok"