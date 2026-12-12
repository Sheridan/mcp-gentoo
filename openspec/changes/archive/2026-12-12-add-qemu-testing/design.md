# Design

## Context

See proposal.md — Why. Current test tiers: unit tests on the host (no Gentoo
needed) and integration tests in a `gentoo/stage3` container (ADR 0011) with
persistent state under `trash/container/testing/` and an idempotent,
marker-based assembly entrypoint. This change adds a third tier: a full QEMU
VM. The container tier stays untouched until a follow-up change removes it.

Environment facts **verified against the target host on 2026-12-12** (not
assumed):

- 16 cores → `-smp 4` ("a quarter of the cores", user requirement); 125 GB
  RAM → 8 GB VM.
- `sheridan` ∈ `kvm` group; direct `/dev/kvm` access works after the service
  restart; `qemu -accel kvm` succeeds. (Earlier in the session the group was
  missing and session groups were stale — resolved.)
- QEMU 10.2.3, `qemu-img`, and TigerVNC `vncviewer` present; ports 2222,
  1338, 5900–5999 free.
- mkfs spike on files: `mkfs.btrfs` **fails on 16/32/64 MB, succeeds on
  128 MB**; LVM (pvcreate/vgcreate/lvcreate) and mdraid succeed even at
  16 MB. ZFS is not installed on the host (minimum pool size to be verified
  inside the VM).
- The mcp-gentoo config loader **rejects wildcard bind addresses** (Makefile
  `run_image` comment) — the loopback-only posture is enforced in code, so
  host access to the VM service needs a bridge, not a rebind.
- `tests/integration` is container-agnostic: `MCP_GENTOO_CONTAINER_ROLE`
  appears only in `tests/container/` (compose + entrypoint), never in
  `tests/` or `src/` — the suite can run inside the VM unmodified.
- Host root is btrfs (reflink copies possible, but not needed — see
  Decision 1); passwordless sudo available (only the pre-approved
  qemu-nbd fallback route needs it).
- The home LAN occupies the full `10.0.0.0/8` (`ip route`: `10.0.0.0/8 dev
  internal_0`), so SLIRP's default `10.0.2.0/24` guest subnet would sit
  inside the physical routing space — the harness uses a custom SLIRP
  subnet `192.168.245.0/24` instead (Decision 3; `ip route get
  192.168.245.15` shows no local conflict).
- In the current Gentoo tree LVM2 is **`sys-fs/lvm2`** (`sys-block/lvm2`
  resolves to an empty set; verified against the host's portage — the host
  itself has `sys-fs/lvm2` installed). World-file and scripts use the
  `sys-fs/lvm2` atom.
- ISO-phase bootstrap verified end-to-end on the spike VM (2026-12-12): the
  minimal ISO kernel emits nothing on ttyS0 (VGA console only) and
  auto-logs-in root there; QEMU 10.2.3 drops multi-key `sendkey` lines but
  accepts one key per monitor command; after chpasswd + sshd start + key
  injection, BatchMode ssh works (live kernel 6.18.65). The guest NIC is
  `enp0s2` (predictable naming, not eth0) and takes 192.168.245.15/24 by
  DHCP from SLIRP on the custom subnet — confirming Decision 3's addressing
  end-to-end. Details: `trash/qemu/logs/spike/`.

## Goals / Non-Goals

**Goals:**

- A reproducible QEMU test bed: cold `make qemu_test` from a fully clean
  state reaches a green integration suite; warm runs are fast.
- The installed system is a single immutable golden image; every test run is
  disposable (overlay).
- Full autonomy: no interactive prompts anywhere; every risk has a
  pre-approved fallback so the work does not depend on the user being
  present.

**Non-Goals:**

- No server code (`src/`) changes; no new specs (pure tooling).
- No storage-information tests for `/storage/*` — a separate future change
  (server feature with its own specs).
- No removal of `tests/container` — follow-up change.
- No `emerge -e @world` (full rebuilds will be exercised manually through
  mcp-gentoo later, per user).
- No UEFI, no bridged networking, no CI wiring, no other guest OSes.

## Decisions

1. **Golden image + per-run overlay.** `.qemu/golden.qcow2` holds the
   installed system; after finalization it is `chmod a-w` and its sha256 is
   recorded. Each run creates `trash/qemu/run.qcow2`
   (`qemu-img create -f qcow2 -b .qemu/golden.qcow2 -F qcow2`) and deletes it
   afterwards. *Alternative — backup/restore cycle (user's original idea):*
   rejected; copying 5–10 GB is slower than instant overlay creation and adds
   restore failure modes (partial copy, backup taken while the VM runs).
   *Alternative — qcow2 internal snapshots:* rejected; more moving parts and
   commit semantics for no gain. The overlay makes "do not fear breaking the
   VM" structural: the golden is never written.

2. **Directory split: `.qemu/` durable vs `trash/qemu/` scratch.** `.qemu/`
   (project root, by analogy with `.venv`): golden, `vm.pid`, lock, SSH
   keypair, state markers — gitignored, **survives `make clean`**, removed by
   `make clean_all` (which first stops a running VM via the pid file,
   otherwise qemu keeps writing into deleted files). `trash/qemu/`: ISO
   cache, 16 storage disks, run overlay, logs — **`make clean` empties it**
   (existing convention, `clean` itself unchanged); scripts recreate
   everything on demand (ISO downloaded when absent, disks created when
   absent). *Alternative — one directory plus a `clean` carve-out:* rejected;
   the user chose the `.venv` analogy, and leaving `clean` untouched removes
   any risk to the existing convention.

3. **VM shape.** `-machine q35 -accel kvm` (hard failure when `/dev/kvm` is
   unavailable — **never a silent TCG fallback**, which would make the
   install 10–50× slower and unbounded), `-cpu host`, `-smp 4`, `-m 8G`,
   legacy BIOS (user choice; no OVMF dependency), virtio disks with
   `serial=` → guest uses `/dev/disk/by-id/virtio-<serial>` (deterministic
   naming; user choice). Root disk 50 GB, one ext4 partition, grub to the
   MBR, no separate `/boot` (user: BIOS + grub + ext4 everywhere; simplest
   layout that boots). VNC `-vnc 127.0.0.1:1` (port 5901, verified free; no
   password — localhost-only, documented; the user wants a "monitor" via
   VNC). Networking: SLIRP user-mode (internet without root; user requires
   internet + ssh): `hostfwd` 2222→22 (ssh) and **1338**→1337 (mcp — 1337
   belongs to the host dev server per `make run`/`run_image`). Guest network
   via systemd-networkd, static 192.168.245.15/24, gw 192.168.245.2, dns
   192.168.245.3 —
   deterministic and automatically up after boot (a DHCP-only or
   unconfigured network would make ssh unreachable after the first reboot).
   The SLIRP subnet is custom (`net=192.168.245.0/24`): the default
   `10.0.2.0/24` would sit inside the host's `10.0.0.0/8` home LAN (verified
   via `ip route`), and disjoint address spaces keep debugging unambiguous.
   *Alternatives:* bridge/tap (needs root — rejected); UEFI (firmware
   dependency — rejected); guest DHCP (less deterministic — static chosen;
   SLIRP always hands the guest the .15 address of its subnet).

4. **First-boot auto-install: ISO + console bootstrap + host-driven state
   machine.** Trigger: golden absent; `qemu_start` handles it automatically
   (user: install only when the VM is created from scratch). Flow:
   (a) download the pinned latest stable amd64 minimal ISO to
   `trash/qemu/iso/` when absent, verify sha512 (reproducibility +
   corruption detection); mirror fallback list with early abort on slow
   download and mirror switch; (b) boot `-cdrom … -boot d`, serial console
   on a unix socket, full log to `trash/qemu/logs/`; (c) console bootstrap (per-key sendkey via the QEMU monitor into the auto-logged-in VGA console — the ISO kernel has no serial console, and QEMU 10.2.3 drops multi-key sendkey lines):
   set the root password (`P@ssw0rd`, user
   requirement), start sshd (the minimal ISO does not run it by default),
   inject the host-generated
   keypair from `.qemu/ssh/`. From then on everything continues over ssh (BatchMode) and sendkey is no longer needed; the install script runs over ssh on the
   live system as a **checkpointed state machine** — every step idempotent
   with a marker, resume-on-rerun; this is the backbone for autonomous
   debugging (crash → read log → fix script → rerun the step, never redo
   the whole install): partition + ext4 `/dev/vda` → download and extract
   stage3 (the minimal ISO does not contain it) → `eselect profile set
   default/linux/amd64/23.0/desktop/systemd` (user-specified) → make.conf
   with binhost (mechanism verified empirically by a 20-minute measurement
   spike — the result is the binrepo fragment `configuration/binrepos.conf` + `--getbinpkg`; recorded in the spike log and the ADR),
   `ACCEPT_LICENSE="*"`, `--autounmask-continue`, minimal world file
   (openssh, grub, genkernel/gentoo-sources, sys-fs/zfs + zfs-kmod, git,
   socat; **no `emerge -e @world`**) → genkernel kernel, modules, and
   initramfs **built inside the VM** (user requirement), kernel installed
   **before** zfs-kmod so the module builds against it → grub-install to the
   MBR + grub-mkconfig → networkd static + sshd enable + root key/password →
   marker `installed` → golden finalization: bake the portage tree
   (emerge-webrsync, user-approved), uv (standalone installer; not in
   portage), git, socat, and the service unit template → `chmod a-w` +
   sha256 record.
   **Pre-approved fallback (the user is away; no one can answer):** if
   serial automation proves infeasible within a 2-hour debug budget, switch
   to the qemu-nbd route — the host mounts the root image via qemu-nbd
   (`sudo -n`; passwordless sudo verified), extracts stage3, and installs via
   chroot (host is amd64, same arch; the kernel is still built from the VM's
   sources inside the chroot, preserving "kernel built for the VM"). Same
   end state, same checks; the deviation is recorded in the ADR and tasks.
   **Terminal failure** (both routes fail): stop, write a full status report
   to `trash/qemu/logs/` and annotate tasks.md with the exact state.
   *Alternatives rejected:* prebuilt cloud image or host-side stage3 seeding
   without an install phase — the user explicitly chose the from-scratch
   install via the install CD.

5. **Compound storages: four at once, 512 MB disks, content-based
   idempotent setup.** 16 qcow2 disks (512 MB each — user confirmed after
   the btrfs evidence; the original 16 MB is infeasible for btrfs, LVM and
   mdraid would have worked but sizes are unified). Named via `serial=` →
   by-id. Layouts: `/storage/raid` = mdraid10 over 4 disks + ext4 (user:
   RAID level 10); `/storage/btrfs` = `mkfs.btrfs -d raid10 -m raid10` over
   4 devices (user-approved); `/storage/zfs` = zpool with 2×2-way mirror
   vdevs, zfs-native filesystem (user-approved; the zfs equivalent of
   RAID10); `/storage/lvm` = 4 PVs → 1 VG → one LV (all free space) → ext4
   (user: ext4 everywhere by default). The in-VM setup script runs per boot
   and is **content-based idempotent** (the entrypoint.sh marker philosophy):
   array/pool/VG present and healthy → assemble/import/mount; absent →
   create; present but broken → **fail loudly with diagnostics** (user
   decision: an error here is a signal that something went wrong; filesystems
   on the extra disks are never recreated when healthy — user decision).
   Storage disks persist across runs while the overlay does not, so the
   script tolerates accumulated state (`zpool import`, `mdadm --assemble
   --scan`, `vgchange -ay` each boot). Mounts are done explicitly by the
   setup script (fstab entries optional with `noauto` — disks may be absent).

6. **In-VM test run, service, and external access.** `qemu_test` cycle:
   start (fresh overlay) → storage setup → rsync the repository working tree
   to a fixed in-VM path (record `git rev-parse HEAD` + dirty state in the
   report) → assemble the venv (`uv venv --system-site-packages` + `uv sync
   --frozen`; ADR 0001 pattern; uv and the tree are baked into the golden,
   so assembly is fast) → install/enable/start `mcp-gentoo.service` (systemd
   unit from `tests/qemu/configuration/`; configuration follows the committed
   example pattern: `127.0.0.1:1337` + placeholder token; the unit runs as
   root — the `sudo_run` rationale: set-write tools need root) → health
   check (HTTP on `/mcp` with the bearer) → run `pytest tests/integration`
   inside the VM (suite is container-agnostic — verified) → stop the VM →
   delete the overlay → write the report to `trash/qemu/logs/<ts>/` (serial
   log, pytest output, HEAD, per-phase timings). **External client access**
   (manual testing): a socat bridge inside the VM (0.0.0.0:1337 →
   127.0.0.1:1337) + hostfwd 1338 — the bridge preserves the loopback-only
   posture the config loader enforces (evidence: wildcard binds are rejected;
   the docs/deployment.md DNS-rebinding protection accepts `Host:
   127.0.0.1`, to be verified at runtime and recorded). *Alternatives
   rejected:* loosening the server bind validation (deliberate posture, out
   of scope); running the suite from the host (the suite is designed to run
   where the server and Portage live).

7. **Makefile target surface.** `qemu_create` (images/ISO/disks prep),
   `qemu_start` (boot logic: install when golden absent, else overlay),
   `qemu_stop` (ACPI `system_powerdown` → timeout → SIGKILL; pid file
   cleared), `qemu_ssh` (ssh -p 2222, BatchMode, key auth, host-key checking
   off — disposable VM on a localhost tunnel, documented), `qemu_test`
   (full cycle + report), `qemu_connect_info` (prints ssh/mcp/vnc endpoints
   and VM status; the mcp line is meaningful only while the service runs),
   `qemu_vnc` (launches `vncviewer 127.0.0.1::5901`; TigerVNC verified
   present). All are thin wrappers over `tests/qemu/*.sh` (Makefile
   convention: single entry point, no build logic, never mutates the host —
   the kvm-group prerequisite is documented, not performed). `clean`
   unchanged; `clean_all` gains VM-stop + `rm -rf .qemu`. A lock file
   (`.qemu/lock`, flock) guards against concurrent runs fighting over the
   same overlay/disks. Every entry point pre-checks `/dev/kvm` writability
   and fails with a clear error (re-login or `sg kvm` hint).

8. **Autonomy contract** (the user is away for hours; nobody can answer).
   Encoded in the scripts, not in promises: (a) zero interactive prompts —
   emerge flags, `BatchMode=yes`, timeouts on every wait (boot, ssh
   readiness, each install step), background processes with log polling
   instead of foreground blocking; (b) hard failure over silent degradation
   (`-accel kvm`, per-step timeouts, loud storage errors); (c) spikes first
   with pre-approved fallback ladders (serial ISO → qemu-nbd; binhost
   mechanism → measurement; kvm access → already verified); (d) long steps
   detached with logs — if the agent session ends mid-install, the state and
   resume instructions are documented in tasks.md; (e) progress recorded as
   work happens: tasks.md ticked, deviations and lessons folded into this
   design and ADR 0014; (f) host safety: destructive operations confined to
   `.qemu/`, `trash/qemu/`, and the VM; host docker/portage/files untouched;
   `df` preflight before install; the VM is stopped at session end.

9. **Definition of Done** (user-approved): cold `make qemu_test` from a
   fully clean state → green pytest + automatic cleanup; a warm double run
   green (storages reused — no mkfs on the second run; golden sha256
   unchanged); `make clean` preserves the golden, `make clean_all` stops the
   VM and removes `.qemu`; `qemu_ssh`/`qemu_connect_info`/`qemu_vnc` work;
   `make check` passes (repo rule); README/AGENTS/ADR 0014 updated.

**ADR:** the load-bearing decisions (golden+overlay, `.qemu`/`trash` split,
SLIRP+hostfwd+socat bridge, serial bootstrap with the qemu-nbd fallback,
storage layouts) are recorded as **ADR 0014** in `docs/adr/` during
implementation (next free number; existing ADRs end at 0013).

**Test-tier rule:** the harness adds no unit tests (repo rule: unit tests
stay independent of Gentoo and Portage); `tests/integration` remains the
only real-Portage tier — now also running inside the VM.

## Risks / Trade-offs

- [ISO serial automation infeasible or fragile] → spike first with a 2-hour
  budget; pre-approved qemu-nbd fallback (same end state); VNC available as
  a human debugging aid.
- [zfs-kmod fails against the genkernel kernel] → kernel-before-zfs-kmod
  build order; retry with an alternate kernel config; if unresolvable, the
  zfs storage step fails loudly while the other three storages and the suite
  still run; outcome documented.
- [Install time unbounded if binhost does not work] → 20-minute measurement
  spike decides the mechanism; `--getbinpkg` fallback; detached background
  runs; a multi-hour source build is allowed to run, with state reported.
- [Mirror stall during ISO/stage3 download] → fallback mirror list; early
  abort on slow transfer and mirror switch.
- [Desktop profile USE flags bloat the emerge set] → minimal world file;
  moderate bloat accepted (user-chosen profile; the VM should resemble the
  user's real machine).
- [ZFS minimum pool size unknown] → verified inside the VM during setup;
  512 MB assumed sufficient; if it fails, disks grow (still cheap) and the
  outcome is recorded.
- [Golden accidentally written] → `chmod a-w` + sha256 guard checked before
  and after every run.
- [Port conflicts with the host dev server] → VM mcp on host port 1338;
  `qemu_connect_info` prints the truth.
- [Host disk fills mid-install] → `df` preflight; sparse images; `clean`
  semantics reclaim `trash/qemu`.
- [Stale group membership in a long-running session] → verified direct
  `/dev/kvm` access after the service restart; scripts re-check at start.
- [Suite flakiness over SLIRP (network-dependent tests)] → SLIRP provides
  outbound networking as the container does; the first green run is
  investigated and tolerances documented if any.

## Migration Plan

No deployment and no data migration — new infrastructure only. First-run
sequence: fully clean state (`.qemu/` and `trash/qemu/` absent) →
`make qemu_test` → golden created → warm runs. Rollback: `make clean_all`
(stops the VM, removes `.qemu`) + `rm -rf trash/qemu` + git revert of the
harness commits; the host is untouched throughout.

## Open Questions

All deferrable; each is resolved during implementation by the pre-approved
fallback ladders and does not change the approach, the task breakdown, or
any spec (there are none):

- ~~Exact binhost mechanism~~ — resolved by the task 1.4 spike: binrepo fragment + `--getbinpkg` (see `trash/qemu/logs/spike/binhost.md`, recorded in ADR 0014).
- ZFS minimum pool size — verified inside the VM; 512 MB assumed.
- ~~ISO serial console quirks~~ — resolved by the task 1.3 spike: console
  bootstrap via per-key sendkey into the auto-logged-in VGA console; the
  qemu-nbd fallback was not needed.
- Whether the DNS-rebinding protection accepts `Host: 127.0.0.1:1338`
  through the socat bridge + hostfwd — verified at first external access;
  if refused, external access is simply not offered (in-VM testing is
  unaffected); outcome recorded.
- The concrete latest-stable ISO version and checksum — resolved at download
  time and pinned in `tests/qemu/configuration/`.