#!/usr/bin/env bash
# mcp-gentoo — verify the emerge installation path inside the QEMU test VM
# (openspec change add-gentoo-packaging, tasks 5.1/5.2).
#
# One command from "nothing running" to the gentoo-packaging spec's
# observable behavior asserted:
#   1. VM up — reuse a healthy running VM, else start.sh;
#   2. fresh code — rsync the working tree (the overlay lives in the tree;
#      the versioned ebuild fetches the release tarball from GitHub itself);
#   3. clean state — a previous run in this boot may have left the package
#      installed, a generated configuration, and the fixture unit shadowing
#      the package unit (/etc beats /usr/lib for systemd): undo all three;
#   4. overlay connected — repos.conf entry + accept_keywords pins;
#   5. emerge =app-admin/mcp-gentoo-0.8.0 — the tree is synced first only
#      when the golden's tree cannot resolve the closure;
#   6. assertions — entry points, the portage import path, unit location,
#      configuration 0600 + generated credential, no credential in the
#      emerge output, no auto-enable, enable --now after network-online with
#      /health 200 + unauthenticated /mcp 401, and a second merge (unmerge +
#      emerge) leaving the configuration byte-for-byte unchanged;
#   7. success restores the fixture unit (the VM stays usable by the other
#      harness paths) and stops it; failure leaves the VM running.
#
# The generated credential never leaves the VM: every token check runs
# inside the VM and only the verdict travels back over ssh.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

SSH=tests/qemu/ssh.sh
UNIT=mcp-gentoo.service
SRC_DIR=/opt/mcp-gentoo/src
OVERLAY="$SRC_DIR/deployment/gentoo"
EMERGE_LOG=/tmp/mcp-gentoo-emerge.log

# Same exclusion list as test.sh / serve.sh: the in-VM tree carries the
# overlay and the deployment artifacts; the ebuild fetches the package source
# from GitHub, so the repository metadata, the docs sources, and the
# host-side state are not needed in the VM.
RSYNC=(rsync -a --delete --mkpath
       -e "ssh -i .qemu/ssh/id_ed25519 -p ${QEMU_SSH_PORT:-2222} -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
       --exclude .git --exclude .qemu --exclude trash --exclude .venv --exclude openspec --exclude docs)

# Guard for every command that executes INSIDE the test VM (same mechanism
# and literal as test.sh / serve.sh / install.sh): refuse to run outside a
# QEMU VM.
# shellcheck disable=SC2016  # literal by design: the guard string is
# evaluated inside the VM, not on the host.
VM_GUARD='[ "$(cat /sys/class/dmi/id/sys_vendor 2>/dev/null)" = QEMU ] || { echo "guard: refusing to run outside a QEMU VM" >&2; exit 1; }'

log() { echo "qemu_emerge: $*"; }

# Run a multi-line bash script inside the VM without nested-quoting hazards:
# the script travels base64-encoded and the VM's shell decodes and runs it.
# The ssh exit code is the script's, so the host's `set -e` stops on the
# first failing step.
vm_bash() {
    local script="$1" b64
    b64="$(printf '%s' "$script" | base64 -w0)"
    "$SSH" "$VM_GUARD; echo $b64 | base64 -d | bash"
}

fail_hint() {
    echo "qemu_emerge: FAILED — the VM is left running for debugging" >&2
    echo "hint: tests/qemu/ssh.sh (one-offs), make qemu_ssh (shell), make qemu_vnc; stop with make qemu_stop" >&2
}
trap fail_hint ERR

vm_process_alive() {
    local pidfile=.qemu/vm.pid pid
    [ -f "$pidfile" ] || return 1
    pid="$(cat "$pidfile" 2>/dev/null || true)"
    [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null
}

# --- 1. VM up: reuse-healthy, else (re)start ---------------------------------

if timeout 10 "$SSH" true >/dev/null 2>&1; then
    log "VM already running and ssh-healthy — reusing it"
else
    if vm_process_alive; then
        # A hung VM would make start.sh refuse to boot over it.
        log "VM process alive but ssh not answering — stopping it first"
        tests/qemu/stop.sh
    fi
    log "starting the VM"
    tests/qemu/start.sh
fi

# --- 2. fresh code ------------------------------------------------------------

log "rsyncing the repository into the VM"
"${RSYNC[@]}" ./ "root@127.0.0.1:${SRC_DIR}/"

# --- 3. clean state ------------------------------------------------------------

# The golden bakes the QEMU fixture unit into /etc/systemd/system, which
# would shadow the package unit the emerge installs under /usr/lib/systemd
# (systemd prefers /etc). Undo every piece of state a previous run (or a
# serve.sh session) could have left: the running/enabled service, an
# installed mcp-gentoo, a generated configuration, and the fixture unit.
log "restoring a clean pre-install state"
vm_bash '
set -e
systemctl disable --now mcp-gentoo.service >/dev/null 2>&1 || true
emerge --unmerge app-admin/mcp-gentoo >/dev/null 2>&1 || true
rm -f /etc/portage/mcp-gentoo.toml
rm -f /etc/systemd/system/mcp-gentoo.service
systemctl daemon-reload
'

# --- 4. overlay connected ------------------------------------------------------

log "connecting the project overlay (repos.conf + accept_keywords)"
vm_bash "
set -e
mkdir -p /etc/portage/repos.conf /etc/portage/package.accept_keywords
printf '[mcp-gentoo]\nlocation = %s\nauto-sync = no\n' '$OVERLAY' > /etc/portage/repos.conf/mcp-gentoo.conf
printf '%s\n' '=app-admin/mcp-gentoo-0.8.0 ~amd64' '=dev-python/mcp-2.4.0 ~amd64' '=dev-python/mcp-types-2.4.0 ~amd64' '=dev-python/sse-starlette-3.7.1 ~amd64' > /etc/portage/package.accept_keywords/mcp-gentoo
"

# --- 5. emerge ------------------------------------------------------------------

log "checking the golden tree resolves the closure (syncing only if it does not)"
vm_bash '
set -e
if ! emerge --pretend '=app-admin/mcp-gentoo-0.8.0' >/dev/null 2>&1; then
    echo "resolution failed against the golden tree — syncing"
    emerge --sync
fi
'

log "emerging app-admin/mcp-gentoo 0.8.0 (in-VM log: $EMERGE_LOG)"
vm_bash "
set -e
set -o pipefail
emerge =app-admin/mcp-gentoo-0.8.0 2>&1 | tee $EMERGE_LOG
"

# --- 6. assertions ---------------------------------------------------------------

log "assert: both entry points answer --help"
vm_bash '
set -e
/usr/bin/mcp-gentoo-server --help >/dev/null
/usr/bin/mcp-gentoo-keygen --help >/dev/null
echo "ok: entry points answer --help"
'

log "assert: the server python imports the system portage from /usr/lib"
# shellcheck disable=SC2016  # the check script is VM-side by design: its
# variables expand inside the VM, not on the host.
vm_bash '
set -e
# The installed script carries a #!/usr/bin/python-exec2c shebang (the
# python-exec wrapper resolves the active interpreter at run time); python3
# is the same wrapper family, hence the interpreter the server runs on.
p=$(python3 -c "import portage; print(portage.__file__)")
case "$p" in
    /usr/lib/*) echo "ok: portage imported from $p" ;;
    *) echo "portage not under /usr/lib: $p" >&2; exit 1 ;;
esac
'

log "assert: unit installed under /usr/lib/systemd/system with network ordering"
vm_bash "
set -e
test -f /usr/lib/systemd/system/$UNIT
grep -q network-online.target /usr/lib/systemd/system/$UNIT
echo \"ok: unit installed with network ordering\"
"

log "assert: documentation installed, no test files"
# shellcheck disable=SC2016  # the check script is VM-side by design: its
# variables expand inside the VM, not on the host.
vm_bash '
set -e
qlist app-admin/mcp-gentoo > /tmp/mcp-gentoo-contents.txt
grep -q "/usr/bin/mcp-gentoo-server" /tmp/mcp-gentoo-contents.txt
grep -q "/usr/bin/mcp-gentoo-keygen" /tmp/mcp-gentoo-contents.txt
grep -q "/usr/lib/systemd/system/mcp-gentoo.service" /tmp/mcp-gentoo-contents.txt
grep -q "/usr/share/doc/mcp-gentoo-0.8.0/README" /tmp/mcp-gentoo-contents.txt
grep -q "/usr/share/doc/mcp-gentoo-0.8.0/INSTALL" /tmp/mcp-gentoo-contents.txt
grep -q "/usr/share/doc/mcp-gentoo-0.8.0/DEVELOPMENT" /tmp/mcp-gentoo-contents.txt
grep -q "/usr/share/doc/mcp-gentoo-0.8.0/docs/adr/" /tmp/mcp-gentoo-contents.txt
grep -q "/usr/share/doc/mcp-gentoo-0.8.0/config.example.toml" /tmp/mcp-gentoo-contents.txt
if grep -qE "tests/|test_.*\.py" /tmp/mcp-gentoo-contents.txt; then
    echo "test files present in the package" >&2
    exit 1
fi
echo "ok: documentation installed, no test files"
'

log "assert: configuration 0600 with a generated credential"
# shellcheck disable=SC2016  # the check script is VM-side by design: its
# variables expand inside the VM, not on the host.
vm_bash '
set -e
cfg=/etc/portage/mcp-gentoo.toml
test -f "$cfg"
[ "$(stat -c %a "$cfg")" = "600" ]
tok=$(python3 <<PYEOF
import tomllib
with open("/etc/portage/mcp-gentoo.toml", "rb") as fh:
    print(tomllib.load(fh)["server"]["token"])
PYEOF
)
[ -n "$tok" ]
[ "$tok" != "dev-placeholder-not-a-real-token" ]
echo "ok: configuration 0600 with a generated credential"
'

log "assert: no credential in the emerge output"
# shellcheck disable=SC2016  # the check script is VM-side by design: its
# variables expand inside the VM, not on the host.
vm_bash '
set -e
tok=$(python3 <<PYEOF
import tomllib
with open("/etc/portage/mcp-gentoo.toml", "rb") as fh:
    print(tomllib.load(fh)["server"]["token"])
PYEOF
)
if grep -qF -- "$tok" /tmp/mcp-gentoo-emerge.log; then
    echo "the credential appears in the emerge output" >&2
    exit 1
fi
echo "ok: no credential in the emerge output"
'

log "assert: the merge did not enable the service"
vm_bash '
set -e
if systemctl is-enabled mcp-gentoo.service >/dev/null 2>&1; then
    echo "the service is enabled by the merge" >&2
    exit 1
fi
echo "ok: service not enabled by the merge"
'

log "assert: enable --now starts the service after network-online, /health 200, /mcp 401"
# shellcheck disable=SC2016  # the check script is VM-side by design: its
# variables expand inside the VM, not on the host.
vm_bash '
set -e
systemctl enable --now mcp-gentoo.service >/dev/null
sleep 3
systemctl is-active mcp-gentoo.service
systemctl show mcp-gentoo.service -p After -p Wants | grep -q network-online.target
code=000
for i in 1 2 3 4 5 6; do
    code=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:1337/health || true)
    [ "$code" = "200" ] && break
    sleep 5
done
[ "$code" = "200" ]
mcp_code=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:1337/mcp)
[ "$mcp_code" = "401" ]
echo "ok: service active after network-online, /health 200, /mcp 401 unauthenticated"
'

log "assert: a second merge leaves the configuration byte-for-byte unchanged"
vm_bash '
set -e
systemctl stop mcp-gentoo.service >/dev/null 2>&1 || true
sha256sum /etc/portage/mcp-gentoo.toml > /tmp/mcp-gentoo-cfg.sha
emerge --unmerge app-admin/mcp-gentoo
test -f /etc/portage/mcp-gentoo.toml
emerge =app-admin/mcp-gentoo-0.8.0 >/dev/null
sha256sum -c /tmp/mcp-gentoo-cfg.sha
echo "ok: second merge left the configuration byte-for-byte unchanged"
'

# --- 7. success: restore the fixture unit, stop the VM ----------------------------

log "restoring the QEMU fixture unit (the VM stays usable by the other harness paths)"
vm_bash "
set -e
systemctl disable mcp-gentoo.service >/dev/null 2>&1 || true
cp $SRC_DIR/tests/qemu/configuration/mcp-gentoo.service /etc/systemd/system/mcp-gentoo.service
systemctl daemon-reload
"

log "all assertions green — stopping the VM"
tests/qemu/stop.sh