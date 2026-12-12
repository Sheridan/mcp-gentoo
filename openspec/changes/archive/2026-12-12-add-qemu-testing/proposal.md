# Proposal

## Why

The Docker-based integration tests (tests/container, ADR 0011) share the host
kernel and cannot exercise the server against a real kernel, a real systemd, a
real bootloader, or compound storage stacks (mdraid/btrfs/zfs/lvm) the way a
production Gentoo machine has them. The ideal test bed is a disposable,
full-QEMU Gentoo VM: mcp-gentoo runs there as a systemd service, the existing
integration suite runs against it unmodified, and nothing outside the VM can
be broken. Once this environment is proven, the container infrastructure is
removed in a follow-up change.

**Pure tooling: `skip_specs: true`** — no server code (`src/`) changes and no
spec-level behavior changes.

## What Changes

- New `tests/qemu/` harness: scripts for VM lifecycle, first-boot Gentoo
  auto-install (a checkpointed state machine, resumable after failures),
  compound-storage setup, and in-VM test execution; plus
  `tests/qemu/configuration/` (world file, make.conf/binhost fragment,
  systemd-networkd config, sshd fragment, mcp-gentoo systemd unit, grub
  config, kernel options).
- New project-root directory `.qemu/` (by analogy with `.venv`): golden.qcow2
  (read-only after install), VM pid/lock, SSH keypair, state markers.
  Gitignored; `make clean` preserves it; `make clean_all` stops a running VM
  and removes it.
- `trash/qemu/` (existing scratch convention; `make clean` empties it):
  Gentoo ISO cache (downloaded when absent), 16×512 MB storage disks, the
  per-run root overlay, and all logs.
- New Makefile targets (thin wrappers, no build logic): `qemu_create`,
  `qemu_start`, `qemu_stop`, `qemu_ssh`, `qemu_test`, `qemu_connect_info`,
  `qemu_vnc`. `clean_all` gains VM-stop + `rm -rf .qemu`; `clean` is
  unchanged.
- First boot (golden absent): download a pinned amd64 minimal ISO (checksum
  verified), boot it, bootstrap sshd over the serial console, then drive a
  fully non-interactive install from the host: stage3, profile
  `default/linux/amd64/23.0/desktop/systemd`, binpkg emerge (no
  `emerge -e @world` — full rebuilds will be exercised manually through
  mcp-gentoo later), genkernel kernel built inside the VM, zfs-kmod against
  that kernel, grub to the MBR (legacy BIOS), systemd-networkd (static
  192.168.245.15/24 — a custom SLIRP subnet outside the host's 10.0.0.0/8
  home LAN), root SSH key plus password `P@ssw0rd`. The portage tree, uv,
  git, socat, and the service unit are baked into the golden.
- Four compound storages simultaneously, each backed by 4×512 MB qcow2 disks
  named via `serial=` → `/dev/disk/by-id/virtio-*`: `/storage/raid` (mdraid10
  + ext4), `/storage/btrfs` (btrfs RAID10, 4 devices), `/storage/zfs` (zpool
  2×2-way mirror), `/storage/lvm` (VG over 4 PVs + ext4 LV). Setup is
  content-based idempotent: healthy existing storage is reused, absent
  storage is created, broken storage fails loudly (a diagnostic signal).
- Test run: fresh overlay → storage setup → rsync the repository → `uv venv
  --system-site-packages` + `uv sync --frozen` → enable/start
  `mcp-gentoo.service` → run `tests/integration` inside the VM (the suite is
  container-agnostic) → stop the VM, discard the overlay → report to
  `trash/qemu/logs/<ts>/`.
- External access to the MCP service (manual testing): a socat bridge inside
  the VM (0.0.0.0:1337 → 127.0.0.1:1337, preserving the loopback-only
  posture the config loader enforces) plus hostfwd on host port 1338 (1337
  belongs to the host dev server). `qemu_connect_info` prints the ssh/mcp/vnc
  endpoints; `qemu_vnc` launches TigerVNC `vncviewer` against 127.0.0.1:5901.
- Docs: README section, an AGENTS.md row (new root directory and targets),
  and ADR 0014 recording the load-bearing harness decisions.
- Out of scope (follow-up change): removing `tests/container` and the
  container Makefile targets; new integration tests for `/storage/*` storage
  information (a server feature change with its own specs). `tests/container`
  is deliberately untouched here.

## Capabilities

### New Capabilities

None — pure tooling (see `skip_specs: true` in `.openspec.yaml`). The
project currently has no specs (`openspec list --specs` is empty); this
change adds none.

### Modified Capabilities

None.

## Impact

- **Affected conventions**: Makefile single entry point (new targets are
  thin wrappers over `tests/qemu/` scripts, no build logic); scratch
  (`trash/qemu` lives under the existing `trash/` convention); a new
  root-level durable directory `.qemu/` by analogy with `.venv` (gitignore
  section, README, AGENTS.md); docs/ADR (new 0014). Logging, Portage access,
  packaging, deployment, and secrets conventions are untouched — no server
  code changes; the VM uses the committed placeholder configuration.
- **Host prerequisites — verified against the target host on 2026-12-12,
  not assumed**: user `sheridan` ∈ `kvm` group with direct `/dev/kvm` access
  (`qemu -accel kvm` OK; the harness hard-fails without KVM — no silent TCG
  fallback); QEMU 10.2.3 and qemu-img present; TigerVNC `vncviewer` present;
  host ports 2222/1338 and 5900–5999 free; 16 cores → `-smp 4` (a quarter);
  125 GB RAM → an 8 GB VM; the home LAN occupies the full `10.0.0.0/8`
  (`ip route`), hence the custom SLIRP subnet `192.168.245.0/24`; all
  host-side tooling present (qemu, ssh, curl, rsync, flock, socat,
  vncviewer, shellcheck, passwordless sudo for the fallback route).
- **Verified storage limits** (mkfs spike on files, 2026-12-12):
  `mkfs.btrfs` fails on 16/32/64 MB and succeeds on 128 MB — the original
  16 MB idea is infeasible for btrfs, hence 512 MB test disks. LVM
  (pvcreate/vgcreate/lvcreate) and mdraid worked even at 16 MB; sizes are
  unified at 512 MB. ZFS is not installed on the host; its minimum pool size
  is verified inside the VM during setup (512 MB assumed sufficient).
- **Disk budget**: golden ~5–10 GB (`.qemu/`); `trash/qemu/` ~10–15 GB
  sparse (ISO ~1 GB, storage disks 8 GB, overlay) — host headroom exists.
- **Follow-up** (separate change, not here): remove `tests/container` +
  container Makefile targets, resolve ADR 0011, rewire `make
  test-integration`/`check` to the VM environment.