# 0014. QEMU test environment

The container suite (ADR 0011) shares the host kernel: it cannot exercise a
real kernel, systemd, bootloader, or the compound storage stacks (mdraid,
btrfs, zfs, lvm) that production Gentoo machines have. The decision: a full
QEMU VM is the durable test bed. The container tier has since been removed
(change `remove-container-testing`, ADR 0011 superseded), leaving the VM as
the single integration tier.

**The installed system is a single immutable golden image; every run uses a
disposable overlay.** `.qemu/golden.qcow2` is created by the first-boot
install, then `chmod a-w` and checksummed; each run boots a fresh qcow2
overlay backed by it and discards it afterwards, so tests can never corrupt
the installed system. Backup/restore cycles and qcow2 internal snapshots were
rejected: overlay creation is instant and has no partial-restore failure
modes. Durable state lives in `.qemu/` at the project root by analogy with
`.venv` (`make clean` preserves it; `make clean_all` stops the VM and removes
it); scratch — the ISO cache, the sixteen storage disks, the run overlay,
logs — lives under `trash/qemu/` and is recreated on demand.

**The VM shape is fixed by verified host constraints.** q35 + KVM with a hard
failure when `/dev/kvm` is unavailable (no silent TCG fallback — a TCG run
would make the install unbounded), `-smp 4` (a quarter of the 16-core host),
`-m 8G`, legacy BIOS, virtio disks named by `serial=` so the guest sees
stable `/dev/disk/by-id/virtio-*` names. Networking is SLIRP user-mode with a
custom subnet `192.168.245.0/24`: the default `10.0.2.0/24` would sit inside
the host's `10.0.0.0/8` home LAN (verified via `ip route`), and disjoint
address spaces keep debugging unambiguous. SSH and MCP reach the VM through
localhost-only hostfwd tunnels (2222→22, 1338→1339); VNC on 127.0.0.1:5901.

**First boot installs Gentoo from the minimal ISO; the console bootstrap goes
through the QEMU monitor, not serial.** The ISO kernel has no serial console
(verified: the serial socket stays silent) and auto-logs-in root on the VGA
console, so `tests/qemu/iso-bootstrap.sh` types into that console with
per-key `sendkey` — QEMU 10.2.3 silently drops multi-key sendkey lines
(bisected with canary rounds) — and waits past the ISO's GRUB menu first,
because typing into the menu opens its editor (verified the hard way). After
sshd starts and the harness key is
injected, everything continues over ssh. The install is a checkpointed state
machine (`tests/qemu/install.sh`): every step idempotent with markers on the
target root, resumable after crashes. Binaries come from the official
binhost as a portage 3.x binrepo (`tests/qemu/configuration/binrepos.conf`,
verified by fetching a gpkg); uncovered packages fall back to source. The
kernel is built inside the VM (genkernel) before zfs-kmod so the ZFS module
builds against it. The qemu-nbd chroot fallback was pre-approved but never
needed.

**Compound storages are content-based idempotent and never silently
recreated.** `/storage/{raid,btrfs,zfs,lvm}` are built from four 512 MB disks
each (mdraid10 + ext4, btrfs RAID10, zpool 2×mirror, VG + ext4): healthy
existing storage is reused, absent is created, broken fails loudly — an error
there is a diagnostic signal, per the user. 512 MB because `mkfs.btrfs` fails
below ~128 MB (verified by spike).

**External MCP access keeps the loopback-only posture.** The config loader
rejects wildcard binds, so a socat bridge inside the VM (0.0.0.0:1339 →
127.0.0.1:1337) plus the hostfwd tunnel exposes the service without loosening
the server (rationale superseded — change `wildcard-bind-addresses`,
ADR 0038: the loader now accepts wildcard binds; the bridge's reason is
hostfwd reachability — QEMU's SLIRP delivers only to non-loopback guest
addresses — plus running the shipped example config as-is; the harness shape
is unchanged, and dropping the bridge is deferred to a separate change).
`make qemu_connect_info` prints the endpoints.

Consequences: `make qemu_test` is the single integration tier — `make test`
and `make check` run the unit tests only, on the host; unit tests stay
host-only and Portage-free; **the integration suite never runs on the host**
— invoking `pytest tests/integration` directly on the host is forbidden, the
VM is its only sanctioned place (a host run reaches real host state — trees,
services, networks — that the suite must not touch); the VM runs the existing
integration suite unmodified (it is environment-agnostic — verified: it passed
in the VM before the container tier was removed).