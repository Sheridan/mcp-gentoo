#!/usr/bin/env bash
# mcp-gentoo — compound storage setup inside the test VM (openspec change
# add-qemu-testing, task 5.1 / design decision 5).
#
# Content-based idempotence (design decision 5): healthy existing storage is
# reused (assemble/import/mount), absent storage is created, broken storage
# fails loudly with diagnostics — the user decided that an error here is a
# signal that something went wrong, not something to paper over. Filesystems
# on the extra disks are NEVER recreated while healthy.
#
# Run inside the VM (test.sh copies and runs it per boot). The storage disks
# persist across runs while the root overlay does not, so accumulated state
# (assembled arrays, imported pools, active VGs) is expected and tolerated.
#
# Disk identity comes from the QEMU drive serials set by start.sh:
# /dev/disk/by-id/virtio-qemu-<type>-<0..3>.
set -euo pipefail

# Guard (precedent for every script shipped to run INSIDE the test VM): this
# script manipulates the VM's virtio disks and mounts; on a physical host it
# would destroy real data, so refuse to run anywhere but a QEMU VM. DMI
# sys_vendor is "QEMU" under qemu and the real vendor on hardware. Host-side
# orchestrators (install.sh, test.sh, ...) must NOT carry this guard.
guard_in_vm() {
    local vendor
    vendor="$(cat /sys/class/dmi/id/sys_vendor 2>/dev/null || true)"
    [ "$vendor" = "QEMU" ] || {
        echo "storage-setup: refusing to run outside a QEMU VM (DMI sys_vendor='${vendor:-unavailable}')" >&2
        exit 1
    }
}
guard_in_vm

log() { echo "storage-setup: $*"; }
die() { echo "storage-setup: BROKEN: $*" >&2; exit 1; }
byid() { printf '/dev/disk/by-id/virtio-qemu-%s-%s\n' "$1" "$2"; }

mount_at() {  # $1 = source, $2 = mountpoint
    mkdir -p "$2"
    if mountpoint -q "$2"; then
        log "$2 already mounted — reusing"
        return 0
    fi
    mount "$1" "$2"
}

# ------------------------------------------------------- raid: mdraid10 + ext4
raid=()
for i in 0 1 2 3; do raid+=("$(byid raid "$i")"); done
if ! mdadm --detail /dev/md0 >/dev/null 2>&1; then
    log "creating mdraid10 over ${raid[*]}"
    mdadm --create /dev/md0 --level=10 --raid-devices=4 "${raid[@]}" --run >/dev/null
fi
mdadm --detail /dev/md0 >/dev/null 2>&1 || die "mdraid /dev/md0 not assembleable"
if ! blkid -s TYPE -o value /dev/md0 2>/dev/null | grep -qx ext4; then
    mkfs.ext4 -q /dev/md0
fi
mount_at /dev/md0 /storage/raid

# --------------------------------------------------- btrfs: RAID10, 4 devices
btrfs=()
nb=0
for i in 0 1 2 3; do
    d="$(byid btrfs "$i")"
    btrfs+=("$d")
    blkid -p "$d" 2>/dev/null | grep -q 'TYPE="btrfs"' && nb=$((nb + 1))
done
case "$nb" in
    0)
        log "creating btrfs RAID10 over 4 devices"
        mkfs.btrfs -f -d raid10 -m raid10 "${btrfs[@]}" >/dev/null
        ;;
    4)
        log "btrfs RAID10 present — reusing"
        ;;
    *)
        die "partial btrfs: ${nb}/4 devices carry a filesystem"
        ;;
esac
mount_at "${btrfs[0]}" /storage/btrfs

# ------------------------------------------------------ zfs: 2x 2-way mirror
# The module is built post-boot on the real kernel (install.sh step
# post-zfs); loading it here is idempotent and guards against a golden
# that lacks it (loud failure, not a silent skip).
modprobe zfs 2>/dev/null || die "zfs kernel module not loadable"
# `zpool list` only sees IMPORTED pools; on a fresh boot nothing is imported,
# so probing it alone sent every run down the create branch (and `zpool
# create -f` happily overwrote the existing pool label). Probe importability
# too: an on-disk pool is imported, not recreated.
if zpool list qemu-pool >/dev/null 2>&1 || zpool import qemu-pool >/dev/null 2>&1; then
    log "zpool qemu-pool present — reusing"
    zpool import -f qemu-pool 2>/dev/null || true
else
    log "creating zpool qemu-pool (mirror x2)"
    zpool create -f qemu-pool mirror "$(byid zfs 0)" "$(byid zfs 1)" \
        mirror "$(byid zfs 2)" "$(byid zfs 3)" || die "zpool create failed"
fi
if zfs list qemu-pool/data >/dev/null 2>&1; then
    zfs set mountpoint=/storage/zfs qemu-pool/data
else
    zfs create -o mountpoint=/storage/zfs qemu-pool/data >/dev/null ||
        die "zfs create failed"
fi
zfs mount qemu-pool/data 2>/dev/null || true
mountpoint -q /storage/zfs || die "zfs dataset not mounted at /storage/zfs"

# -------------------------------------------------- lvm: 4 PVs -> VG -> ext4
lvm=()
npv=0
# pvs reports resolved device names (/dev/vdX), not the by-id paths we
# created the PVs with; compare resolved paths on both sides.
pv_real="$(pvs --noheadings -o pv_name 2>/dev/null | while read -r p; do readlink -f "$p" 2>/dev/null; done)"
for i in 0 1 2 3; do
    d="$(byid lvm "$i")"
    lvm+=("$d")
    rd="$(readlink -f "$d" 2>/dev/null || true)"
    if [ -n "$rd" ] && printf '%s\n' "$pv_real" | grep -qxF "$rd"; then
        npv=$((npv + 1))
    fi
done
if vgs vmvg >/dev/null 2>&1; then
    log "VG vmvg present — reusing"
    [ "$npv" -eq 4 ] || die "partial LVM: ${npv}/4 PVs belong to vmvg"
    vgchange -ay vmvg
elif [ "$npv" -eq 0 ]; then
    log "creating PVs + VG vmvg + LV root"
    pvcreate -ff "${lvm[@]}" >/dev/null
    vgcreate vmvg "${lvm[@]}" >/dev/null
    lvcreate -l 100%FREE -n root vmvg >/dev/null
elif [ "$npv" -eq 4 ]; then
    log "4 PVs present but no VG vmvg — re-creating VG (resume path)"
    vgcreate vmvg "${lvm[@]}" >/dev/null
    lvcreate -l 100%FREE -n root vmvg >/dev/null
else
    die "partial LVM: ${npv}/4 PVs"
fi
[ -e /dev/vmvg/root ] || die "LV /dev/vmvg/root missing"
if ! blkid -s TYPE -o value /dev/vmvg/root 2>/dev/null | grep -qx ext4; then
    mkfs.ext4 -q /dev/vmvg/root
fi
mount_at /dev/vmvg/root /storage/lvm

log "storage-setup: OK"
# Verify each mountpoint individually (findmnt's multi-target form misbehaved
# inside the VM and its rc killed the script after the OK line under set -e).
for m in /storage/raid /storage/btrfs /storage/zfs /storage/lvm; do
    mountpoint -q "$m" || die "$m not mounted"
done
findmnt -no TARGET,FSTYPE /storage/raid /storage/btrfs /storage/zfs /storage/lvm || true