#!/usr/bin/env bash
# mcp-gentoo — end-to-end test cycle (openspec change add-qemu-testing,
# task 6.4 / design decision 6).
#
# Cycle: start the VM (first boot installs Gentoo and promotes the golden)
# -> rsync the repository working tree -> set up the compound storages ->
# assemble the venv (ADR 0001 pattern) -> enable+start mcp-gentoo.service ->
# health-check -> run tests/integration inside the VM -> bring up the socat
# bridge for external clients -> stop the VM and discard the overlay ->
# write the report under trash/qemu/logs/<ts>/.
#
# The exit status is the pytest status. The golden image is never written:
# the VM runs on a fresh overlay that is deleted at the end.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

SSH=tests/qemu/ssh.sh
ts="$(date +%Y%m%d-%H%M%S)"
report="trash/qemu/logs/${ts}"
mkdir -p "$report"

# Guard for every command that executes INSIDE the test VM (same mechanism
# as storage-setup.sh / install.sh): refuse to run outside a QEMU VM. The
# host-side orchestrator itself never carries it, and the external health
# curl talks to the host's own hostfwd port, so it is not guarded either.
# shellcheck disable=SC2016  # literal by design: the guard string is
# evaluated inside the VM, not on the host.
VM_GUARD='[ "$(cat /sys/class/dmi/id/sys_vendor 2>/dev/null)" = QEMU ] || { echo "guard: refusing to run outside a QEMU VM" >&2; exit 1; }'

RSYNC=(rsync -a --delete --mkpath
       -e "ssh -i .qemu/ssh/id_ed25519 -p ${QEMU_SSH_PORT:-2222} -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
       --exclude .git --exclude .qemu --exclude trash --exclude .venv --exclude openspec --exclude docs)

log() { echo "test: $*"; }

# ssh over the qemu SLIRP hostfwd is occasionally flaky (connection reset or
# hang after idle, observed repeatedly while assembling this cycle); retry
# the transient-failing in-VM steps instead of aborting the whole cycle.
ssh_retry() {  # ssh_retry <attempts> <remote command...>
    local n="$1"; shift
    local i out rc=1
    for ((i = 1; i <= n; i++)); do
        if out="$("$SSH" "$@" 2>&1)"; then
            printf '%s\n' "$out"
            return 0
        else
            # An `if` without `else` reports status 0 when the condition is
            # false, so the command's status must be captured in the else
            # branch (a bare `rc=$?` after `fi` always saw 0 and the retry
            # wrapper "succeeded" on exhausted failures).
            rc=$?
        fi
        log "ssh attempt ${i}/${n} failed (rc=${rc}); retrying in 5s"
        sleep 5
    done
    printf '%s\n' "$out" >&2
    return "$rc"
}

# ------------------------------------------------------------------- start VM
# A leftover running VM would hold the overlay we are about to recreate;
# stop it so every cycle starts from a fresh overlay.
log "stopping any leftover VM"
tests/qemu/stop.sh >/dev/null 2>&1 || true
log "starting the VM (installs on first boot)"
tests/qemu/start.sh 2>&1 | tee "$report/start.log"

{
    echo "commit: $(git rev-parse HEAD)"
    echo "dirty: $(git status --porcelain | wc -l) file(s)"
    echo "started: $(date -u +%FT%TZ)"
} > "$report/rev.txt"

# ------------------------------------------------------------- ship the tree
log "rsyncing the repository into the VM"
"${RSYNC[@]}" ./ "root@127.0.0.1:/opt/mcp-gentoo/src/"

# --------------------------------------------------------- compound storages
log "setting up /storage/{raid,btrfs,zfs,lvm}"
rsync -e "ssh -i .qemu/ssh/id_ed25519 -p ${QEMU_SSH_PORT:-2222} -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR" \
    tests/qemu/storage-setup.sh "root@127.0.0.1:/usr/local/bin/storage-setup"
ssh_retry 3 'chmod +x /usr/local/bin/storage-setup && storage-setup' |
    tee "$report/storage.log"

# -------------------------------------------------------------- venv + config
log "assembling the venv (uv, --system-site-packages per ADR 0001)"
ssh_retry 3 "$VM_GUARD; set -e
mkdir -p /opt/mcp-gentoo
cd /opt/mcp-gentoo/src
uv venv --system-site-packages /opt/mcp-gentoo/venv
UV_PROJECT_ENVIRONMENT=/opt/mcp-gentoo/venv uv sync --frozen
cp /opt/mcp-gentoo/src/deployment/config.example.toml /opt/mcp-gentoo/config.toml" |
    tee "$report/venv.log"

# ------------------------------------------------------------------- service
log "enabling and starting mcp-gentoo.service"
ssh_retry 3 "$VM_GUARD; systemctl enable --now mcp-gentoo.service && sleep 2 && systemctl is-active mcp-gentoo.service" |
    tee "$report/service.log"

code=000
for i in 1 2 3 4 5 6; do
    code="$(ssh_retry 2 "$VM_GUARD; curl -s -o /dev/null -w \"%{http_code}\" -H \"Authorization: Bearer dev-placeholder-not-a-real-token\" http://127.0.0.1:1337/mcp" || true)"
    [[ "$code" =~ ^[0-9]{3}$ ]] && break
    sleep 5
done
echo "health (in-VM loopback): HTTP ${code}" | tee -a "$report/service.log"
[[ "$code" =~ ^[0-9]{3}$ ]] || { echo "test: MCP server not answering" >&2; exit 1; }

# ------------------------------------------------- socat bridge for external
log "starting the socat bridge (0.0.0.0:1339 -> 127.0.0.1:1337)"
ssh_retry 2 "$VM_GUARD; if [ -f /run/socat-bridge.pid ]; then kill \"\$(cat /run/socat-bridge.pid)\" 2>/dev/null || true; rm -f /run/socat-bridge.pid; fi
setsid nohup socat TCP-LISTEN:1339,bind=0.0.0.0,fork,reuseaddr TCP:127.0.0.1:1337 >/dev/null 2>&1 < /dev/null &
echo \$! > /run/socat-bridge.pid
sleep 1"

ext_code="$(curl -s -o /dev/null -w "%{http_code}" -H "Authorization: Bearer dev-placeholder-not-a-real-token" "http://127.0.0.1:${QEMU_MCP_PORT:-1338}/mcp" || true)"
echo "health (host via hostfwd ${QEMU_MCP_PORT:-1338}): HTTP ${ext_code}" | tee "$report/external.log"

# ------------------------------------------------------------- pytest in VM
# The remote command tees to a live log inside the VM (`make qemu_logs`
# tails it) under pipefail, so pytest's exit status survives the pipeline.
log "running tests/integration inside the VM"
set +e
ssh_retry 2 "$VM_GUARD; set -o pipefail; cd /opt/mcp-gentoo/src && /opt/mcp-gentoo/venv/bin/python -m pytest tests/integration -o cache_dir=/tmp/mcp-gentoo-pytest-cache 2>&1 | tee /tmp/mcp-gentoo-pytest-live.log" |
    tee "$report/pytest.log"
rc=${PIPESTATUS[0]}
set -e

# ------------------------------------------------------- stop + discard overlay
log "stopping the VM and discarding the overlay"
tests/qemu/stop.sh
rm -f trash/qemu/run.qcow2

{
    echo "# qemu test run ${ts}"
    cat "$report/rev.txt"
    echo "external mcp: HTTP ${ext_code}"
    echo "pytest exit: ${rc}"
    echo "finished: $(date -u +%FT%TZ)"
} > "$report/summary.md"

log "report: ${report}"
exit "$rc"