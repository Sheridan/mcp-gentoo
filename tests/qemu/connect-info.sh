#!/usr/bin/env bash
# mcp-gentoo — print how to reach the test VM (openspec change
# add-qemu-testing, task 3.4 / design decision 7; Makefile target
# qemu_connect_info).
#
# The mcp line is meaningful only while mcp-gentoo.service runs inside the
# VM (the service binds loopback 1337 there; the socat bridge + hostfwd 1338
# expose it to the host).
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

running="no"
if [ -f .qemu/vm.pid ] && kill -0 "$(cat .qemu/vm.pid)" 2>/dev/null; then
    running="yes"
fi

mcp_port="${QEMU_MCP_PORT:-1338}"
ssh_port="${QEMU_SSH_PORT:-2222}"

cat <<EOF
QEMU test VM (openspec change add-qemu-testing)
  running: ${running}
  ssh:     tests/qemu/ssh.sh   (ssh -p ${ssh_port} root@127.0.0.1, key .qemu/ssh/id_ed25519)
  mcp:     http://127.0.0.1:${mcp_port}/mcp  (hostfwd -> VM loopback 1337 via socat bridge)
           bearer: dev-placeholder-not-a-real-token (deployment/config.example.toml)
  vnc:     tests/qemu/vnc.sh   (vncviewer 127.0.0.1::5901)
EOF