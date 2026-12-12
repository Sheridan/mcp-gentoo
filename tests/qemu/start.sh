#!/usr/bin/env bash
# mcp-gentoo — boot the QEMU test VM (openspec change add-qemu-testing,
# task 3.2 / design decisions 3, 4, 7).
#
# Two paths:
#   * golden absent — first boot: fetch the pinned ISO, boot from it with
#     the working root image attached, run the console bootstrap (task 4.1),
#     run the checkpointed install (tests/qemu/install.sh, task 4.2), which
#     promotes the working image to .qemu/golden.qcow2 and stops the VM
#     (task 4.3); start.sh then boots the fresh golden overlay;
#   * golden present — wipe any stale overlay, create a fresh one, boot it.
#
# Either way the VM ends running and ssh-ready. A flock on .qemu/lock
# rejects concurrent harness operations; -accel kvm hard-fails without KVM
# (no silent TCG fallback).
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

# shellcheck source=tests/qemu/common.sh
# shellcheck source=tests/qemu/common.sh
source tests/qemu/common.sh
require_kvm || exit 1

# shellcheck source=/dev/null
source tests/qemu/configuration/iso.env

tests/qemu/bootstrap.sh >/dev/null
tests/qemu/create.sh >/dev/null

lock=.qemu/lock
exec 9>"$lock"
flock -n 9 || {
    echo "start: another harness operation holds the lock" >&2
    exit 1
}

pidfile=.qemu/vm.pid
if [ -f "$pidfile" ] && kill -0 "$(cat "$pidfile")" 2>/dev/null; then
    echo "start: VM already running (pid $(cat "$pidfile")) — stop it first (make qemu_stop)" >&2
    exit 1
fi
if [ -f "$pidfile" ] && kill -0 "$(cat "$pidfile" 2>/dev/null || echo 0)" 2>/dev/null; then
    echo "start: VM already running (pid $(cat "$pidfile"))" >&2
    exit 1
fi

serial_log="trash/qemu/logs/$(date +%Y%m%d-%H%M%S)-serial.log"
mkdir -p trash/qemu/logs

boot_qemu() {
    local mode="$1"
    local extra=() t i
    if [ "$mode" = iso ]; then
        extra+=(
            -cdrom "trash/qemu/iso/${GENTOO_ISO_FILE}" -boot d
            -drive "file=trash/qemu/root-work.qcow2,if=none,id=root,format=qcow2"
            -device "virtio-blk-pci,drive=root,serial=qemu-root"
        )
    else
        extra+=(
            -drive "file=trash/qemu/run.qcow2,if=none,id=root,format=qcow2"
            -device "virtio-blk-pci,drive=root,serial=qemu-root,bootindex=1" -boot c
        )
    fi
    for t in raid btrfs zfs lvm; do
        for i in 0 1 2 3; do
            extra+=(
                -drive "file=trash/qemu/disks/${t}-${i}.qcow2,if=none,id=st${t}${i},format=qcow2"
                -device "virtio-blk-pci,drive=st${t}${i},serial=qemu-${t}-${i}"
            )
        done
    done
    qemu-system-x86_64 \
        -name mcp-gentoo-qemu-test \
        -machine q35 -accel kvm -cpu host -smp 4 -m 8G \
        -display none -vnc 127.0.0.1:1 \
        -netdev "user,id=net0,net=192.168.245.0/24,hostfwd=tcp:127.0.0.1:${QEMU_SSH_PORT:-2222}-:22,hostfwd=tcp:127.0.0.1:${QEMU_MCP_PORT:-1338}-:1339" \
        -device virtio-net-pci,netdev=net0 \
        -chardev "socket,id=ser,path=.qemu/serial.sock,server=on,wait=off,logfile=${serial_log}" \
        -serial chardev:ser \
        -monitor unix:.qemu/monitor.sock,server,nowait \
        -daemonize -pidfile "$pidfile" \
        "${extra[@]}"
}

wait_ssh() {
    local i
    for ((i = 0; i < 48; i++)); do
        tests/qemu/ssh.sh true >/dev/null 2>&1 && return 0
        sleep 5
    done
    return 1
}

golden=.qemu/golden.qcow2

if [ ! -f "$golden" ]; then
    echo "start: no golden — first-boot install flow"
    [ -x tests/qemu/install.sh ] || {
        echo "start: tests/qemu/install.sh missing (task 4.2)" >&2
        exit 1
    }
    tests/qemu/fetch-iso.sh
    work=trash/qemu/root-work.qcow2
    [ -f "$work" ] || qemu-img create -f qcow2 "$work" 50G >/dev/null
    boot_qemu iso
    tests/qemu/iso-bootstrap.sh
    tests/qemu/install.sh
fi

# Fresh overlay per boot: a leftover overlay from an aborted cycle must not
# leak into the next run (a stale venv made uv venv refuse to create).
rm -f trash/qemu/run.qcow2
tests/qemu/create.sh >/dev/null

boot_qemu overlay
if ! wait_ssh; then
    echo "start: VM did not become ssh-ready in time" >&2
    exit 1
fi

echo "start: OK (VM running, ssh ready; serial log: ${serial_log})"