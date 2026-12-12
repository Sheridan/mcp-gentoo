#!/usr/bin/env bash
# mcp-gentoo — ISO-phase bootstrap of the running test VM (openspec change
# add-qemu-testing, task 4.1 / design decision 4c).
#
# The minimal ISO kernel has no serial console and auto-logs-in root on the
# VGA console (spike, task 1.3), so this script types into that console
# through the QEMU monitor with per-key sendkey (QEMU 10.2.3 drops multi-key
# sendkey lines): set the root password, start sshd, inject the harness
# public key. Everything is idempotent, so the whole sequence is retried
# until ssh answers — covering slow boots and partially typed lines.
#
# Requires: the VM booted from the ISO (start.sh), monitor socket at
# .qemu/monitor.sock, harness keypair in .qemu/ssh/.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

# shellcheck source=tests/qemu/sendkey.sh
# shellcheck source=tests/qemu/sendkey.sh
source tests/qemu/sendkey.sh
export MONITOR_SOCK=.qemu/monitor.sock

PUBKEY="$(cat .qemu/ssh/id_ed25519.pub)"

ssh_ready() {
    local i
    for ((i = 0; i < 24; i++)); do
        tests/qemu/ssh.sh true >/dev/null 2>&1 && return 0
        sleep 5
    done
    return 1
}

# The ISO boots through a GRUB menu: typing into the menu opens its editor
# (the letter 'e') and commands land in the kernel cmdline instead of a
# shell — verified the hard way (GRUB-editor screenshot, 2026-12-12). So:
# wait for the menu timeout to elapse and the live system to auto-login
# before the first attempt; before every attempt discard any editor state
# (ESC ESC), boot from the menu if it is still showing (Enter), and clear any
# half-typed line (ctrl-u). All harmless when the live shell is up.
sleep 120

for attempt in 1 2 3 4 5 6; do
    echo "iso-bootstrap: attempt ${attempt}"
    _monitor_cmd "sendkey esc" || true
    _monitor_cmd "sendkey esc" || true
    _monitor_cmd "sendkey ret" || true
    _monitor_cmd "sendkey ctrl-u" || true
    send_line "echo root:P@ssw0rd | chpasswd"
    send_line "/etc/init.d/sshd start"
    send_line "mkdir -p /root/.ssh"
    send_line "echo '${PUBKEY}' >> /root/.ssh/authorized_keys"
    if ssh_ready; then
        echo "iso-bootstrap: OK (ssh into the live system)"
        exit 0
    fi
    sleep 10
done

echo "iso-bootstrap: failed to reach the live system over ssh" >&2
exit 1