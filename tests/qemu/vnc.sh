#!/usr/bin/env bash
# mcp-gentoo — open the test VM's display in a VNC viewer (openspec change
# add-qemu-testing, task 7.1 / design decision 7; Makefile target qemu_vnc).
#
# The VM exposes VNC on 127.0.0.1:5901 (qemu display :1, no password —
# localhost-only, documented). TigerVNC's vncviewer is the client (verified
# present on the host); any VNC client pointed at 127.0.0.1:5901 works.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

if [ ! -f .qemu/vm.pid ] || ! kill -0 "$(cat .qemu/vm.pid)" 2>/dev/null; then
    echo "vnc: VM not running — start it first (tests/qemu/start.sh)" >&2
    exit 1
fi

command -v vncviewer >/dev/null || {
    echo "vnc: vncviewer (net-misc/tigervnc) not found" >&2
    exit 1
}

exec vncviewer "127.0.0.1::${QEMU_VNC_PORT:-5901}"