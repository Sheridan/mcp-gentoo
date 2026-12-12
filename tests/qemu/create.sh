#!/usr/bin/env bash
# mcp-gentoo — QEMU harness disk creation (openspec change
# add-qemu-testing, task 3.1 / design decisions 2 and 5).
#
# Creates the sixteen compound-storage disks (4 x 512 MB per storage type:
# raid, btrfs, zfs, lvm) under trash/qemu/disks/, and — when the golden
# image exists — the per-run root overlay trash/qemu/run.qcow2 backed by it.
#
# Idempotent: existing disks and overlay are preserved. The test cycle
# (task 6.4) replaces the overlay with a fresh one per run; `make clean`
# wipes the whole scratch directory and this script recreates it.
#
# Disk names inside the VM are deterministic via `serial=` on the QEMU drive
# option in start.sh (virtio serials land in /dev/disk/by-id/virtio-*); the
# qcow2 files themselves carry no serial.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

"$repo_root/tests/qemu/bootstrap.sh" >/dev/null

STORAGE_TYPES=(raid btrfs zfs lvm)
DISK_SIZE=512M

created=0
for type in "${STORAGE_TYPES[@]}"; do
    for i in 0 1 2 3; do
        disk="trash/qemu/disks/${type}-${i}.qcow2"
        [ -f "$disk" ] && continue
        qemu-img create -f qcow2 "$disk" "$DISK_SIZE" >/dev/null
        created=$((created + 1))
    done
done

overlay="no (golden absent)"
if [ -f .qemu/golden.qcow2 ]; then
    if [ ! -f trash/qemu/run.qcow2 ]; then
        qemu-img create -f qcow2 -b "$repo_root/.qemu/golden.qcow2" -F qcow2 \
            trash/qemu/run.qcow2 >/dev/null
    fi
    overlay="yes"
fi

echo "create: OK ($created storage disk(s) created; overlay: $overlay)"