#!/usr/bin/env bash
# mcp-gentoo — first-boot Gentoo install state machine (openspec change
# add-qemu-testing, task 4.2 / design decision 4).
#
# Runs while the VM is booted from the minimal ISO with the working root
# image (trash/qemu/root-work.qcow2, serial qemu-root => /dev/vda) attached,
# after iso-bootstrap.sh gave ssh access. Every step is idempotent and
# checkpointed: markers live on the target root filesystem
# (/var/lib/qemu-install/) and pre-mount steps use content checks (blkid /
# mountpoint). A crash leaves the VM inspectable; re-running install.sh
# resumes at the first incomplete step instead of redoing work.
#
# The heaviest steps (emerge @world, genkernel, zfs-kmod) are the ones the
# autonomous fix-loop iterates on: read trash/qemu/logs/install-*.log,
# adjust tests/qemu/configuration/*, re-run.
#
# Finishing: unmounts, stops the VM, promotes the working image to
# .qemu/golden.qcow2 (chmod a-w + sha256) — task 4.3.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

SSH=tests/qemu/ssh.sh
MNT=/mnt/gentoo
# Markers live on the TARGET root, not on the ISO live root: the ISO live
# root is a ramdisk whose markers die when the VM reboots into the installed
# system, which would silently re-run every step after boot-disk. Pre-mount
# steps (partition/mkfs/stage3/tree-sync) rely on content checks instead.
MARKERS=/mnt/gentoo/var/lib/qemu-install
TARGET_DISK=/dev/vda
TARGET_PART=/dev/vda2

# Guard for everything that executes INSIDE the test VM (live system or
# chroot): refuse to run anywhere else — on a physical host these steps would
# partition real disks. DMI sys_vendor is "QEMU" under qemu and the real
# vendor on hardware. Prepended to every in-VM script below; the one-liner
# `vm` calls are ssh-bound and cannot run without a VM at all. Host-side
# orchestrators never carry the guard.
# shellcheck disable=SC2016  # literal by design: the guard string is
# evaluated inside the VM, not on the host.
VM_GUARD='[ "$(cat /sys/class/dmi/id/sys_vendor 2>/dev/null)" = QEMU ] || { echo "guard: refusing to run outside a QEMU VM" >&2; exit 1; }'

log() { echo "install: $*"; }

vm() { "$SSH" "$@"; }

# Run a script inside the live system over ssh, guard first.
vm_script() { { printf '%s\n' "$VM_GUARD"; cat; } | "$SSH" bash -s; }

# Run a script inside the chroot of the target system over ssh, guard first.
chroot_script() { { printf '%s\n' "$VM_GUARD"; cat; } | "$SSH" "chroot ${MNT} bash -s"; }

marker_done() { vm "test -f $(marker_dir)/$1"; }
marker_put() { vm "mkdir -p $(marker_dir) && touch $(marker_dir)/$1"; }
# Markers live on the target root while the ISO live system runs with the
# target mounted, and on the installed system's own root after boot-disk
# switches the VM over (the ${MNT} prefix only exists in the ISO phase —
# writing markers to it after the switch failed with "Read-only file system"
# on the installed root).
marker_dir() {
    if vm "mountpoint -q ${MNT}" 2>/dev/null; then
        echo "${MNT}/var/lib/qemu-install"
    else
        echo /var/lib/qemu-install
    fi
}

step() {
    local name="$1"
    if marker_done "$name"; then
        log "step ${name}: already done — skipping"
        return 0
    fi
    log "step ${name}: running"
    "$2"
    marker_put "$name"
    log "step ${name}: done"
}

# ---------------------------------------------------------------- pre-mount

do_partition() {
    # GPT WITH a BIOS boot partition: legacy BIOS + GPT cannot embed grub's
    # core.img without one (verified the hard way: "will not proceed with
    # blocklists"). Layout: bios_grub 1-3 MiB, root ext4 from 3 MiB.
    # Unmount first — a crashed run may leave the target mounted, and
    # repartitioning a mounted disk is fatal.
    vm "umount -R ${MNT} 2>/dev/null || true"
    if vm "blkid -p ${TARGET_PART} >/dev/null 2>&1"; then
        log "  ${TARGET_PART} already exists"
        return 0
    fi
    vm "parted -s ${TARGET_DISK} mklabel gpt"
    vm "parted -s ${TARGET_DISK} mkpart BIOSGRUB 1MiB 3MiB"
    vm "parted -s ${TARGET_DISK} set 1 bios_grub on"
    vm "parted -s ${TARGET_DISK} mkpart root ext4 3MiB 100%"
    vm "partprobe ${TARGET_DISK} || sleep 2"
}

do_mkfs() {
    if vm "blkid -s TYPE -o value ${TARGET_PART} 2>/dev/null | grep -qx ext4"; then
        log "  ${TARGET_PART} already ext4"
        return 0
    fi
    vm "mkfs.ext4 -q ${TARGET_PART}"
}

do_mount_binds() {
    # Order matters: create the bind points AFTER mounting the target fs,
    # otherwise the mount hides them (verified the hard way: "mount point
    # does not exist" for /mnt/gentoo/dev).
    vm "mkdir -p ${MNT}"
    if ! vm "mountpoint -q ${MNT}"; then
        vm "mount ${TARGET_PART} ${MNT}"
    fi
    vm "mkdir -p ${MNT}/boot ${MNT}/dev ${MNT}/proc ${MNT}/sys ${MNT}/var/tmp"
    for spec in "dev devtmpfs" "proc proc" "sys sysfs"; do
        # shellcheck disable=SC2086  # intentional word splitting: spec is
        # "fstype fstype" pairs, split into positional params on purpose.
        set -- $spec
        vm "mountpoint -q ${MNT}/$1 || mount --rbind /$1 ${MNT}/$1 || mount -t $2 $2 ${MNT}/$1"
    done
}

do_stage3() {
    # The minimal ISO carries no stage3; download the current amd64 systemd
    # stage3 from the first working mirror and extract it.
    if vm "test -d ${MNT}/usr/portage -o -d ${MNT}/var/db/repos/gentoo"; then
        log "  stage3 already extracted"
        return 0
    fi
    vm_script <<'REMOTE'
set -euo pipefail
cd /tmp
for mirror in https://mirror.yandex.ru/gentoo-distfiles https://distfiles.gentoo.org; do
    listing=$(curl -sSL --fail --max-time 120 "${mirror}/releases/amd64/autobuilds/latest-stage3-amd64-systemd.txt" 2>/dev/null || true)
    # The listing is PGP-signed: skip the armor lines and the comments.
    path=$(printf '%s\n' "$listing" | grep -vE '^(#|-----|Hash:)' | grep -v '^$' | head -1 | awk '{print $1}')
    [ -n "$path" ] || continue
    if curl -sSL --fail --max-time 1800 --speed-limit 102400 --speed-time 60 \
            -o stage3.tar.bz2 "${mirror}/releases/amd64/autobuilds/${path}"; then
        echo "stage3: downloaded ${path}"
        break
    fi
done
[ -f stage3.tar.bz2 ] || { echo "stage3: all mirrors failed" >&2; exit 1; }
tar xpf stage3.tar.bz2 -C /mnt/gentoo
REMOTE
}

# ------------------------------------------------------------------ chroot

do_chroot_base() {
    chroot_script <<'REMOTE'
set -euo pipefail
# Profile: the user-specified systemd desktop profile.
eselect profile set default/linux/amd64/23.0/desktop/systemd
REMOTE
    # Repository files are the single source of truth (task 2.1). Appends are
    # guarded so a resumed run does not duplicate them.
    if ! vm "grep -q EMERGE_DEFAULT_OPTS ${MNT}/etc/portage/make.conf 2>/dev/null"; then
        "$SSH" "cat >> ${MNT}/etc/portage/make.conf" < tests/qemu/configuration/make.conf
    fi
    # portage 3.x accepts /etc/portage/binrepos.conf as a file OR a directory
    # (the stage3 ships it as a directory — verified the hard way).
    if vm "test -d ${MNT}/etc/portage/binrepos.conf"; then
        "$SSH" "cat > ${MNT}/etc/portage/binrepos.conf/00-qemu-binhost.conf" \
            < tests/qemu/configuration/binrepos.conf
    else
        "$SSH" "cat > ${MNT}/etc/portage/binrepos.conf" \
            < tests/qemu/configuration/binrepos.conf
    fi
    if ! vm "grep -qxF 'sys-fs/zfs-kmod' ${MNT}/etc/portage/world 2>/dev/null"; then
        "$SSH" "cat >> ${MNT}/etc/portage/world" < tests/qemu/configuration/world
    fi
    # lvm2 arrives as a grub dependency WITHOUT USE=lvm (verified in the log:
    # "Please enable USE=lvm ..."), but the compound-storage setup needs
    # vgcreate/vgchange/lvcreate. Pin the flag for this VM.
    vm "mkdir -p ${MNT}/etc/portage/package.use"
    vm "printf 'sys-fs/lvm2 lvm\n' > ${MNT}/etc/portage/package.use/qemu-test"
    # The masking test surface (add-package-masking): the guest carries both
    # configuration families in directory form, so the image resembles a host
    # the masking tools manage. The integration suite stays isolated from
    # these fixtures — every mutation scenario runs against a per-test
    # isolated root, and the profile-override scenario builds its own scratch
    # repository — so they are realism for manual runs, not test state, and
    # nothing in the suite depends on or mutates them.
    vm "mkdir -p ${MNT}/etc/portage/package.mask ${MNT}/etc/portage/package.unmask"
    vm "printf 'mcp-gentoo-test-a/pkg\n' > ${MNT}/etc/portage/package.mask/qemu-fixture"
    vm "printf 'mcp-gentoo-test-b/pkg\n' > ${MNT}/etc/portage/package.unmask/qemu-fixture"
}

do_tree_sync() {
    # The chroot has its own /etc/resolv.conf (stage3 ships an empty one);
    # the live system's SLIRP-provided resolver config is NOT visible inside
    # (verified the hard way: webrsync's wget could not resolve). Write the
    # SLIRP DNS directly — fixed on our subnet — before any network-dependent
    # chroot step; the network-ssh step replaces it with the final config.
    vm "printf 'nameserver 192.168.245.3\nsearch home.lan\n' > ${MNT}/etc/resolv.conf"
    chroot_script <<'REMOTE'
set -euo pipefail
emerge-webrsync
REMOTE
}

do_emerge_world() {
    chroot_script <<'REMOTE'
set -euo pipefail
emerge --update --deep --newuse --with-bdeps=y @world
# portage 3.0.83's @world expansion silently skipped some world atoms on a
# fresh install (mdadm/socat/vim/git were absent after "Completed (261 of
# 261)" while `emerge -pv` on them resolves fine); merge the world atoms
# explicitly so the set is guaranteed complete (--noreplace skips installed).
# sys-fs/zfs is excluded: with default USE=modules its pkg_setup demands a
# CONFIGURED kernel, which only exists after the kernel step; do_zfs installs
# it userspace-only and post-zfs builds the modules on the real kernel.
emerge --noreplace $(grep -vE '^[[:space:]]*(#|$)' /etc/portage/world | grep -v '^sys-fs/zfs$')
# Fail loudly if world packages did not land: a silent resolver drop once
# left mdadm/btrfs-progs out of the image and storage-setup only died on
# "mdadm: command not found" at test time.
command -v mdadm >/dev/null
command -v mkfs.btrfs >/dev/null
command -v vgcreate >/dev/null
# world has silently dropped packages before (mdadm, btrfs-progs, socat,
# vim); assert the whole toolset the harness and the tests rely on.
command -v socat >/dev/null
command -v vim >/dev/null
command -v git >/dev/null
# The integration suite asserts lspci/lsusb/dmidecode are ABSENT (a container
# assumption baked into test_host_info); grub pulls pciutils in, so drop it to
# keep the VM aligned with what the suite expects.
emerge -C sys-apps/pciutils >/dev/null 2>&1 || true
REMOTE
}

do_toolchains() {
    # The toolchain test surface (add-toolchain-management): the compilers,
    # interpreters, runtimes, and build tools — plus their eselect management
    # modules — the `toolchains` capability manages, so the integration suite
    # exercises list_toolchains and set_toolchain_version against real
    # toolchains instead of only the few a stage3 happens to carry. Shipped in
    # from the repository copy; ~amd64 is accepted for the masked toolchain
    # atoms and for dev-ruby/* (rails' component gems) through a generated
    # package.accept_keywords file, then emerged --noreplace so a resumed run
    # skips what is already installed.
    "$SSH" "mkdir -p ${MNT}/etc/portage/package.accept_keywords ${MNT}/tmp && cat > ${MNT}/tmp/packages.list" \
        < tests/qemu/configuration/packages.list
    chroot_script <<'REMOTE'
set -euo pipefail
# Accept ~amd64 for the toolchain atoms masked on amd64 (scala-bin, openjdk-bin,
# gradle-bin, rails) and for dev-ruby/* — rails 8.1 pulls ~60 component gems
# (activesupport, actionpack, …) released at the same ~amd64 version, and a
# per-package list cannot enumerate them. The ruby *interpreter* needs no help:
# rails targets ruby 3.3, which is stable, and the unversioned dev-lang/ruby
# that would drag in testing 4.0.x is omitted from the list on purpose.
# Deliberately NOT `*/* ~amd64`: blanket acceptance drags ~amd64 *core*
# packages (openssl, qtbase, systemd, python, curl) into slot conflicts with
# the installed stable base — dev-ruby/* is confined to gems, which coexist.
{
    awk '!/^[[:space:]]*(#|$)/ {print $1, "~amd64"}' /tmp/packages.list
    echo 'dev-ruby/* ~amd64'
} > /etc/portage/package.accept_keywords/qemu-toolchains
mapfile -t pkgs < <(awk '!/^[[:space:]]*(#|$)/ {print $1}' /tmp/packages.list)
emerge --noreplace "${pkgs[@]}"
REMOTE
}

do_kernel() {
    # Emerge FIRST: on a fresh chroot /usr/share/genkernel (the pristine
    # config source) does not exist until the package is installed.
    chroot_script <<'REMOTE'
set -euo pipefail
emerge sys-kernel/genkernel sys-kernel/gentoo-sources
REMOTE
    # /etc/genkernel.conf is config-protected; if a crashed run left it
    # comments-only, restore the pristine copy from the package. Then append
    # our notes (comments only, task 2.1 reference).
    if ! vm "grep -q '^GK_SHARE' ${MNT}/etc/genkernel.conf 2>/dev/null"; then
        vm "cp ${MNT}/usr/share/genkernel/genkernel.conf ${MNT}/etc/genkernel.conf"
    fi
    "$SSH" "cat >> ${MNT}/etc/genkernel.conf" < tests/qemu/configuration/kernel.conf
    chroot_script <<'REMOTE'
set -euo pipefail
# genkernel expects /usr/src/linux; the sources package ships
# /usr/src/linux-<ver> and the symlink is made by eselect (or by hand).
if [ ! -e /usr/src/linux ]; then
    eselect kernel set 1 2>/dev/null ||
        ln -sfn "$(basename "$(ls -d /usr/src/linux-* | head -1)")" /usr/src/linux
fi
[ -e /usr/src/linux ] || { echo "kernel: no sources at /usr/src/linux"; exit 1; }
# genkernel's generated-config disables the entire virtio menu (verified in
# the initramfs rescue shell: empty /sys/bus/virtio, no virtio modules, root
# device never appears). Append virtio built-in and drop any saved config so
# the build regenerates from the patched file; oldconfig keeps these symbols
# (their deps — PCI, BLOCK, NET, TTY — are already =y).
genCfg=/usr/share/genkernel/arch/x86_64/generated-config
if [ -f "$genCfg" ] && ! grep -q '^CONFIG_VIRTIO_MENU=y' "$genCfg"; then
    # VIRTIO_MENU gates every virtio transport symbol in Kconfig 6.18
    # (`if VIRTIO_MENU` wraps VIRTIO_PCI etc.); generated-config ships it
    # unset, which made oldconfig drop CONFIG_VIRTIO_PCI=y silently.
    printf '%s\n' CONFIG_VIRTIO_MENU=y CONFIG_VIRTIO=y CONFIG_VIRTIO_PCI=y \
        CONFIG_VIRTIO_BLK=y CONFIG_VIRTIO_NET=y CONFIG_VIRTIO_MMIO=y \
        CONFIG_VIRTIO_CONSOLE=y >> "$genCfg"
fi
rm -f /etc/kernels/kernel-config-*
genkernel all
ls /boot/vmlinuz-* >/dev/null
REMOTE
}

do_zfs() {
    # Userspace ONLY in the chroot. The zfs kernel modules must be built on
    # the RUNNING kernel (the ebuild inherits linux-mod-r1), and inside a
    # chroot that is the live ISO kernel — the wrong one. So the modules are
    # built post-boot on the installed system (step post-zfs, real kernel).
    # sys-fs/zfs-kmod is not used at all: zfs 2.4 soft-blocks it.
    chroot_script <<'REMOTE'
set -euo pipefail
USE="-modules" emerge sys-fs/zfs
REMOTE
}

do_grub() {
    chroot_script <<'REMOTE'
set -euo pipefail
emerge sys-boot/grub
REMOTE
    # Replace the two keys we own, then append the repository fragment.
    "$SSH" "sed -i '/^GRUB_CMDLINE_LINUX_DEFAULT=/d; /^GRUB_TIMEOUT=/d' ${MNT}/etc/default/grub 2>/dev/null || true; cat >> ${MNT}/etc/default/grub" < tests/qemu/configuration/grub-default.conf
    chroot_script <<'REMOTE'
set -euo pipefail
grub-install /dev/vda
grub-mkconfig -o /boot/grub/grub.cfg
systemctl enable serial-getty@ttyS0
REMOTE
}

do_network_ssh() {
    "$SSH" "mkdir -p ${MNT}/etc/systemd/network ${MNT}/etc/ssh/sshd_config.d ${MNT}/root/.ssh"
    "$SSH" "cat > ${MNT}/etc/systemd/network/40-qemu-test.network" < tests/qemu/configuration/vm.network
    "$SSH" "cat > ${MNT}/etc/ssh/sshd_config.d/50-qemu-test.conf" < tests/qemu/configuration/sshd-vm.conf
    # The keypair lives on the HOST (.qemu/ssh/); pipe it in from there
    # (same pattern as the vm.network line above — a cat inside the VM
    # cannot see host files).
    "$SSH" "cat > ${MNT}/root/.ssh/authorized_keys" < .qemu/ssh/id_ed25519.pub
    "$SSH" "chmod 700 ${MNT}/root/.ssh && chmod 600 ${MNT}/root/.ssh/authorized_keys"
    chroot_script <<'REMOTE'
set -euo pipefail
systemctl disable systemd-resolved 2>/dev/null || true
# Host keys: Gentoo's openssh does NOT generate them at install time; without
# ssh_host_* keys sshd refuses to start and the hostfwd tunnel resets
# (verified the hard way: installed system booted, ssh never answered).
ssh-keygen -A
systemctl enable systemd-networkd sshd
printf 'nameserver 192.168.245.3\nsearch home.lan\n' > /etc/resolv.conf
REMOTE
}

do_fstab() {
    local uuid
    uuid="$(vm "blkid -s UUID -o value ${TARGET_PART}")"
    # The fstab that matters is the TARGET's: the installed system remounts
    # / rw per its fstab; writing it to the live system's fstab left the
    # installed root read-only (verified the hard way).
    vm "grep -q ${uuid} ${MNT}/etc/fstab || echo 'UUID=${uuid} / ext4 defaults 0 1' >> ${MNT}/etc/fstab"
}

do_bake_golden() {
    # uv (standalone installer; not in portage), git and socat arrive via the
    # world file; the mcp-gentoo unit is baked disabled (task 4.3).
    "$SSH" "mkdir -p ${MNT}/etc/systemd/system"
    "$SSH" "cat > ${MNT}/etc/systemd/system/mcp-gentoo.service" < tests/qemu/configuration/mcp-gentoo.service
    chroot_script <<'REMOTE'
set -euo pipefail
if ! command -v uv >/dev/null 2>&1; then
    curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh
fi
command -v uv
REMOTE
}

do_unmount() {
    vm "umount -R ${MNT} 2>/dev/null || true"
}

do_boot_installed() {
    tests/qemu/boot-disk.sh trash/qemu/root-work.qcow2
    local i
    for ((i = 0; i < 48; i++)); do
        tests/qemu/ssh.sh true >/dev/null 2>&1 && return 0
        sleep 5
    done
    echo "install: the installed system did not become ssh-ready" >&2
    return 1
}

do_post_zfs() {
    # Build the zfs kernel modules on the REAL kernel (linux-mod-r1 uses the
    # running kernel) and smoke-test them before promotion.
    "$SSH" "$VM_GUARD; emerge sys-fs/zfs"
    "$SSH" "$VM_GUARD; modprobe zfs && zpool version | head -1"
}

# ------------------------------------------------------------------- driver

step partition do_partition
step mkfs do_mkfs
step mount-binds do_mount_binds
step stage3 do_stage3
# Tree before profile: `eselect profile set` reads profiles.desc from the
# synced tree, and a fresh stage3 carries none (verified the hard way).
step tree-sync do_tree_sync
step chroot-base do_chroot_base
step emerge-world do_emerge_world
step toolchains do_toolchains
step kernel do_kernel
step zfs do_zfs
step grub do_grub
step network-ssh do_network_ssh
step fstab do_fstab
step bake-golden do_bake_golden
step unmount do_unmount

# --------------------------------- post-boot: zfs modules on the real kernel
# The ISO VM stops here; the installed system boots from the working image so
# the zfs modules are built (and modprobe-smoke-tested) against the real
# kernel — a chroot would build them against the live ISO kernel instead.
log "stopping the ISO VM for the post-boot phase"
tests/qemu/stop.sh
step boot-installed do_boot_installed
step post-zfs do_post_zfs
log "stopping the installed VM"
tests/qemu/stop.sh

# ------------------------------------------------------- promote to golden

log "stopping the VM before promoting the golden image"
tests/qemu/stop.sh
if [ -f trash/qemu/root-work.qcow2 ]; then
    mv trash/qemu/root-work.qcow2 .qemu/golden.qcow2
    chmod a-w .qemu/golden.qcow2
    (cd "$repo_root" && sha256sum .qemu/golden.qcow2 | awk '{print $1}' > .qemu/golden.sha256)
    log "golden promoted: .qemu/golden.qcow2 ($(cat .qemu/golden.sha256))"
fi
log "install complete"