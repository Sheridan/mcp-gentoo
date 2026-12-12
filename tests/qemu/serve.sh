#!/usr/bin/env bash
# mcp-gentoo — bring the QEMU test VM up as a live mcp-gentoo server
# (openspec change add-qemu-serve).
#
# One command from "nothing running" to "serving the current working tree":
#   1. VM up — reuse a healthy running VM, else start.sh (the first boot
#      without a golden image installs Gentoo, 10-25 min);
#   2. fresh code — rsync the working tree (test.sh's exclusions), venv
#      (created only when absent — uv venv fails rc=2 on an existing
#      directory), uv sync --frozen, config copy;
#   3. server up — systemctl enable + restart mcp-gentoo.service (restart,
#      not enable --now: a reused VM's running process holds old code),
#      socat bridge (hostfwd 1338 -> guest 1339 -> 1337), health gate in
#      the VM and through the hostfwd;
#   4. parameters — the served revision, then connect-info.sh;
#   5. logs — logs.sh in the foreground.
#
# The session owns the VM: INT/TERM (Ctrl-C) stops it and exits 0, and the
# VM never outlives the session. A health-gate failure exits non-zero and
# leaves the VM running for debugging (qemu_ssh / qemu_connect_info / VNC
# stay available; re-running this target is the retry).
#
# Caveat: a healthy VM without a golden image is an in-progress first-boot
# install (a concurrent qemu_test) — reusing it fails loudly at provisioning
# (no uv in the ISO live system); concurrent harness operations are user
# error (design, risks).
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

SSH=tests/qemu/ssh.sh
UNIT=mcp-gentoo.service
SRC_DIR=/opt/mcp-gentoo/src
VENV=/opt/mcp-gentoo/venv

# Same exclusion list as test.sh: the in-VM tree is the code, not the
# repo's metadata, docs, or host-side state.
RSYNC=(rsync -a --delete --mkpath
       -e "ssh -i .qemu/ssh/id_ed25519 -p ${QEMU_SSH_PORT:-2222} -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
       --exclude .git --exclude .qemu --exclude trash --exclude .venv --exclude openspec --exclude docs)

# Guard for every command that executes INSIDE the test VM (same mechanism
# and literal as test.sh / install.sh): refuse to run outside a QEMU VM.
# shellcheck disable=SC2016  # literal by design: the guard string is
# evaluated inside the VM, not on the host.
VM_GUARD='[ "$(cat /sys/class/dmi/id/sys_vendor 2>/dev/null)" = QEMU ] || { echo "guard: refusing to run outside a QEMU VM" >&2; exit 1; }'

log() { echo "qemu_serve: $*"; }

# Teardown — installed before start.sh so every point of the session
# (including the first-boot install) is interruptible with the same
# contract: best-effort stop, exit 0.
teardown() {
    trap - INT TERM
    log "session ended — stopping the VM"
    tests/qemu/stop.sh || true
    # Belt-and-braces for qemu's daemonize window: the pidfile appears a
    # beat after boot starts; a signal inside that window would leave a VM
    # with no pidfile for stop.sh to find. The -name is unique to the
    # harness VM.
    pkill -f "qemu-system-x86_64.*mcp-gentoo-qemu-test" 2>/dev/null || true
    exit 0
}
trap teardown INT TERM

vm_process_alive() {
    local pidfile=.qemu/vm.pid pid
    [ -f "$pidfile" ] || return 1
    pid="$(cat "$pidfile" 2>/dev/null || true)"
    [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null
}

# --- 1. VM up: reuse-healthy, else (re)start -------------------------------

if timeout 10 "$SSH" true >/dev/null 2>&1; then
    log "VM already running and ssh-healthy — reusing it"
else
    if vm_process_alive; then
        # A hung VM would make start.sh refuse to boot over it.
        log "VM process alive but ssh not answering — stopping it first"
        tests/qemu/stop.sh
    fi
    log "starting the VM (first boot installs Gentoo)"
    tests/qemu/start.sh
fi

# --- 2. fresh code ----------------------------------------------------------

log "rsyncing the repository into the VM"
"${RSYNC[@]}" ./ "root@127.0.0.1:${SRC_DIR}/"

log "assembling the venv and refreshing the dependencies"
"$SSH" "$VM_GUARD; set -e
mkdir -p /opt/mcp-gentoo
cd $SRC_DIR
[ -x $VENV/bin/python ] || uv venv --system-site-packages $VENV
UV_PROJECT_ENVIRONMENT=$VENV uv sync --frozen
cp $SRC_DIR/deployment/config.example.toml /opt/mcp-gentoo/config.toml"

# --- 3. server up -----------------------------------------------------------

log "enabling and (re)starting $UNIT"
"$SSH" "$VM_GUARD; systemctl enable $UNIT >/dev/null
systemctl restart $UNIT
sleep 2
systemctl is-active $UNIT"

log "waiting for the server to answer inside the VM"
code=000
for i in 1 2 3 4 5 6; do
    code="$("$SSH" "$VM_GUARD; curl -s -o /dev/null -w \"%{http_code}\" -H \"Authorization: Bearer dev-placeholder-not-a-real-token\" http://127.0.0.1:1337/mcp" || true)"
    [[ "$code" =~ ^[0-9]{3}$ ]] && break
    log "server not answering yet (attempt ${i}/6) — retrying in 5s"
    sleep 5
done
if [[ ! "$code" =~ ^[0-9]{3}$ ]]; then
    echo "qemu_serve: MCP server not answering inside the VM" >&2
    echo "hint: the VM is left running for debugging (tests/qemu/ssh.sh, make qemu_stop)" >&2
    exit 1
fi
log "health (in-VM loopback): HTTP ${code}"

# The socat bridge is what puts the server behind the hostfwd: start.sh maps
# guest port 1339, the service listens on 1337.
log "starting the socat bridge (0.0.0.0:1339 -> 127.0.0.1:1337)"
"$SSH" "$VM_GUARD; if [ -f /run/socat-bridge.pid ]; then kill \"\$(cat /run/socat-bridge.pid)\" 2>/dev/null || true; rm -f /run/socat-bridge.pid; fi
setsid nohup socat TCP-LISTEN:1339,bind=0.0.0.0,fork,reuseaddr TCP:127.0.0.1:1337 >/dev/null 2>&1 < /dev/null &
echo \$! > /run/socat-bridge.pid
sleep 1"

ext_port="${QEMU_MCP_PORT:-1338}"
ext_code="$(curl -s -o /dev/null -w "%{http_code}" -H "Authorization: Bearer dev-placeholder-not-a-real-token" "http://127.0.0.1:${ext_port}/mcp" || true)"
if [[ ! "$ext_code" =~ ^[0-9]{3}$ ]]; then
    echo "qemu_serve: MCP server not answering through hostfwd ${ext_port} (HTTP ${ext_code})" >&2
    echo "hint: the VM is left running for debugging (tests/qemu/ssh.sh, make qemu_stop)" >&2
    exit 1
fi
log "health (host via hostfwd ${ext_port}): HTTP ${ext_code}"

# --- 4. connection parameters -----------------------------------------------

rev="$(git rev-parse --short HEAD 2>/dev/null || echo unknown)"
dirty="$(git status --porcelain 2>/dev/null | wc -l || true)"
log "serving: ${rev} (${dirty} dirty file(s))"
tests/qemu/connect-info.sh

# --- 5. logs, then the session is over --------------------------------------

log "streaming logs — Ctrl-C stops the session and the VM"
# logs.sh only returns on its own when it found no streams to follow (the
# trap path exits through serve.sh's own teardown); whatever ended the log
# phase, the contract is that the VM does not outlive the session — and the
# script ends on the stop, exiting 0 (design decision 8; the trailing
# top-level `exit` would also trip shellcheck SC2329 on the trap-only
# teardown).
tests/qemu/logs.sh || true
log "log session ended — stopping the VM"
tests/qemu/stop.sh