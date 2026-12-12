#!/usr/bin/env bash
# mcp-gentoo — ssh into the running test VM (openspec change
# add-qemu-testing, task 3.4 / design decision 7).
#
# Usage:
#   tests/qemu/ssh.sh                 interactive shell
#   tests/qemu/ssh.sh 'uname -a'      single command (BatchMode)
#
# Host-key checking is off on purpose and documented: the VM is disposable
# and re-created often, so its host key changes legitimately; the ssh
# connection is a localhost-only hostfwd tunnel (127.0.0.1:2222), never
# reachable from the LAN. Auth is the harness keypair (.qemu/ssh/), with the
# root password (P@ssw0rd) as a manual fallback.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

key=.qemu/ssh/id_ed25519
port="${QEMU_SSH_PORT:-2222}"

[ -f "$key" ] || {
    echo "ssh: missing keypair — run tests/qemu/bootstrap.sh" >&2
    exit 1
}

opts=(-i "$key" -p "$port" -o StrictHostKeyChecking=no
      -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR)

if [ "$#" -eq 0 ]; then
    exec ssh "${opts[@]}" root@127.0.0.1
fi
exec ssh "${opts[@]}" -o BatchMode=yes root@127.0.0.1 "$@"