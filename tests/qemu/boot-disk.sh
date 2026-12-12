#!/usr/bin/env bash
# mcp-gentoo — boot the test VM from a given root disk image (no ISO).
#
# Used by install.sh's post-boot phase: zfs kernel modules must be built on
# the RUNNING kernel (linux-mod-r1), which inside a chroot is the live ISO
# kernel — the wrong one. Booting the installed system from the working
# image lets the modules be built (and modprobe-smoke-tested) against the
# real kernel before the golden promotion. Also reusable for manual
# inspection of any root image.
#
# Usage: tests/qemu/boot-disk.sh <root-image.qcow2>
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

# shellcheck source=tests/qemu/common.sh
source tests/qemu/common.sh
require_kvm

img="${1:?usage: boot-disk.sh <root-image.qcow2>}"
[ -f "$img" ] || { echo "boot-disk: no such image: $img" >&2; exit 1; }

# Guard: never attach the same image to two running QEMU instances (two
# writers on one qcow2 corrupt it).
if [ -f .qemu/vm.pid ] && kill -0 "$(cat .qemu/vm.pid)" 2>/dev/null; then
    echo "boot-disk: VM already running (pid $(cat .qemu/vm.pid)) — refusing to double-attach ${img}" >&2
    exit 1
fi

serial_log="trash/qemu/logs/$(date +%Y%m%d-%H%M%S)-serial.log"
mkdir -p trash/qemu/logs

qemu-system-x86_64 \
    -name mcp-gentoo-qemu-test \
    -machine q35 -accel kvm -cpu host -smp 4 -m 8G \
    -display none -vnc 127.0.0.1:1 \
    -netdev "user,id=net0,net=192.168.245.0/24,hostfwd=tcp:127.0.0.1:${QEMU_SSH_PORT:-2222}-:22,hostfwd=tcp:127.0.0.1:${QEMU_MCP_PORT:-1338}-:1339" \
    -device virtio-net-pci,netdev=net0 \
    -drive "file=${img},if=none,id=root,format=qcow2" \
    -device "virtio-blk-pci,drive=root,serial=qemu-root,bootindex=1" -boot c \
    -chardev "socket,id=ser,path=.qemu/serial.sock,server=on,wait=off,logfile=${serial_log}" \
    -serial chardev:ser \
    -monitor unix:.qemu/monitor.sock,server,nowait \
    -daemonize -pidfile .qemu/vm.pid

echo "boot-disk: booted ${img} (serial log: ${serial_log})"