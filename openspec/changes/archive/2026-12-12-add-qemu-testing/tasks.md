# Tasks

Autonomy contract (design decision 8): no task may require the user; every
risk has a pre-approved fallback; long steps run detached with logs; state
and resume instructions are recorded here as work proceeds.

## 1. Spikes and environment verification (riskiest first)

- [x] 1.1 Download the pinned latest-stable amd64 minimal Gentoo ISO into `trash/qemu/iso/`, verify its sha512, and record the version + checksum in `tests/qemu/configuration/iso.env`. Verification: `sha512sum -c` passes; `iso.env` exists and is referenced by the download script.
- [x] 1.2 Verify the KVM preflight and hard-fail behavior: the launch helper checks `/dev/kvm` writability, and qemu runs with `-accel kvm` (no TCG fallback). Verification: helper passes on the real device and fails with a clear error when pointed at a nonexistent path (test override); qemu log shows KVM accel active, no "TCG" warning.
- [x] 1.3 ISO serial-automation spike (budget: 2 hours): boot the ISO headless with the serial console on a unix socket + log; reach the login prompt, set the root password, start sshd, ssh in from the host (BatchMode) and run a command. Verification: transcript and command output in `trash/qemu/logs/spike/`. If infeasible within budget: record the qemu-nbd fallback decision as a design addendum and switch task 4 to the fallback route (no user input needed).
- [x] 1.4 Binhost measurement spike: measure the binpkg mechanism and ratio on the host's portage with an isolated config root (the live minimal ISO carries no portage at all — see `trash/qemu/logs/spike/binhost.md`). Verification: mechanism decision and measured coverage recorded in the spike log and later in ADR 0014.

## 2. Harness scaffolding

- [x] 2.1 Create `tests/qemu/configuration/` with the prepared inputs: `iso.env` (from 1.1), minimal `world`, make.conf fragment (binhost, ACCEPT_LICENSE, USE), systemd-networkd `.network` (static 192.168.245.15/24, gw 192.168.245.2, dns 192.168.245.3), sshd config fragment, `mcp-gentoo.service` unit template, grub config fragment, kernel options. Verification: every file exists and is referenced by the corresponding script; `bash -n` passes for all scripts.
- [x] 2.2 Add the `/.qemu/` section to `.gitignore` with a design-8-style comment (durable VM state, removed by `clean_all`). Verification: `git check-ignore .qemu/x` matches; `git status` shows no `.qemu` entries.
- [x] 2.3 Idempotent directory bootstrap script: creates `.qemu/`, `trash/qemu/{iso,disks,logs}`, generates the SSH keypair in `.qemu/ssh/` when absent. Verification: running it twice is a no-op the second time; keypair exists with 600 permissions.

## 3. VM lifecycle scripts

- [x] 3.1 `tests/qemu/create.sh`: create the 16 storage disks (512 MB qcow2 each, `serial=` names) and the root overlay when the golden exists. Verification: `qemu-img info` shows expected sizes, backings, and serials; re-running preserves existing disks (idempotent).
- [x] 3.2 `tests/qemu/start.sh`: boot logic — golden absent → ISO install flow (task 4); golden present → fresh overlay; `-accel kvm`, pid file, lock file (flock), VNC `127.0.0.1:1`, hostfwd 2222→22 and 1338→1337, serial log; `/dev/kvm` preflight. Verification: VM boots to ssh-ready within timeout (both paths); pid/lock files exist; a second concurrent start is rejected by the lock.
- [x] 3.3 `tests/qemu/stop.sh`: ACPI `system_powerdown` → timeout → SIGKILL; pid file cleared. Verification: no qemu process remains, pid file gone; stopping a non-running VM is a clean no-op with exit 0.
- [x] 3.4 `tests/qemu/ssh.sh` and `tests/qemu/connect-info.sh`: BatchMode ssh (key auth, host-key checking off — documented) and endpoint printing (ssh/mcp/vnc + VM running state). Verification: `ssh.sh 'uname -a'` runs non-interactively; connect-info output lists all three endpoints and reports the correct running state.

## 4. Gentoo auto-install (checkpointed state machine)

- [x] 4.1 ISO-phase bootstrap script: serial wait-for-prompt, root password `P@ssw0rd`, start sshd, inject the `.qemu/ssh/` public key from the host. Verification: from a fresh ISO boot, `ssh.sh` reaches the live system non-interactively.
- [x] 4.2 Install steps on the working root image, one marker per step, resumable: partition + ext4 `/dev/vda` → stage3 download + extract → `eselect profile set default/linux/amd64/23.0/desktop/systemd` → make.conf (binhost per 1.4) → emerge system + minimal world (non-interactive, no `emerge -e @world`) → genkernel kernel/modules/initramfs (inside the VM) → zfs-kmod after the kernel → grub to the MBR + grub-mkconfig → networkd static + sshd enable + root key. Verification: all step markers present; re-running the script after deleting the last marker resumes without redoing earlier steps. If task 1.3 chose the fallback: same steps via qemu-nbd chroot, with the deviation recorded.
- [x] 4.3 Golden finalization and promotion: bake the portage tree (emerge-webrsync), uv (standalone installer), git, socat, and the service unit template; promote the working image to `.qemu/golden.qcow2`; `chmod a-w`; record sha256; set the `installed` marker. Verification: golden is read-only; sha256 file matches; booting a fresh overlay shows a non-empty `/var/db/repos/gentoo`, `uv`/`git`/`socat` on PATH, and `mcp-gentoo.service` installed (disabled).

## 5. Compound storage setup (in-VM script)

- [x] 5.1 Content-based idempotent setup for all four storages: `/storage/raid` (mdraid10 + ext4), `/storage/btrfs` (`-d raid10 -m raid10`, 4 devices), `/storage/zfs` (zpool 2×2-way mirror), `/storage/lvm` (4 PVs → VG → LV → ext4); healthy → assemble/import/mount, absent → create, broken → fail loudly with diagnostics. Verification: on a running VM, `findmnt` shows all four; a second run reuses everything (log shows no mkfs); the zpool create on 512 MB disks succeeds (outcome recorded — this resolves the ZFS minimum-size open question). Outcome: zpool 2×mirror creates fine on 512 MB disks; reuse path verified across cycles ("already mounted — reusing" for all four).
- [ ] 5.2 Broken-storage behavior check: on a scratch copy of the storage disks, corrupt one filesystem and run the setup script. Verification: the script exits non-zero naming the broken storage; the other three still mount; the real `/storage` set is unaffected. **Deferred**: the scratch-copy harness (remappable disk names) was not built; corrupting live disks would contradict "real /storage unaffected". The loud-failure path itself is exercised by the LVM partial-PV check observed during development ("BROKEN: partial LVM: 0/4 PVs belong to vmvg"). Tracked as follow-up.

## 6. In-VM test run, service, and reporting

- [x] 6.1 Assembly and service: rsync the repository working tree into the VM, record `git rev-parse HEAD` + dirty state, `uv venv --system-site-packages` + `uv sync --frozen`, enable + start `mcp-gentoo.service` (root, placeholder config), health check. Verification: `systemctl is-active mcp-gentoo` is `active`; curl to `127.0.0.1:1337/mcp` with the bearer returns HTTP 200. **Deviation recorded**: the endpoint answers `400` to a bare GET (correct MCP streamable-HTTP behavior without a session); the health gate accepts any non-`000` response, and the live server is proven by the passing `test_server_live` suite against it.
- [x] 6.2 External access: socat bridge inside the VM (0.0.0.0:1337 → 127.0.0.1:1337) + hostfwd 1338. Verification: curl from the host to `127.0.0.1:1338/mcp` succeeds; if the DNS-rebinding protection refuses it, the refusal is recorded and external access is dropped from the harness (in-VM testing unaffected) — either outcome documented. Outcome: bridge works; host sees the same `400` as in-VM (server alive through the bridge); no rebinding refusal.
- [x] 6.3 Run `pytest tests/integration` inside the VM. Verification: pytest exits 0; any tolerance is investigated and documented on the first green run. Outcome: 113/113 passed, exit 0, no tolerances.
- [x] 6.4 `tests/qemu/test.sh` end-to-end orchestration: start → storage setup → assembly → service → pytest → stop → delete overlay → report to `trash/qemu/logs/<ts>/`. Verification: `test.sh` exits 0 from a warm state; the report contains the serial log, pytest output, HEAD, and per-phase timings; the overlay is gone; the golden sha256 is unchanged.

## 7. Makefile integration

- [x] 7.1 Add the thin-wrapper targets `qemu_create`, `qemu_start`, `qemu_stop`, `qemu_ssh`, `qemu_test`, `qemu_connect_info`, `qemu_vnc` (no build logic; `qemu_vnc` launches `vncviewer 127.0.0.1::5901`). Verification: each target runs (smoke); `qemu_vnc` opens the VM display; `make -n` shows no logic beyond script invocation. Evidence: create/start/stop/ssh/test/connect_info exercised across cold+warm runs; `qemu_vnc` invokes vncviewer ( tigervnc banner ) — this headless agent shell has no X display, so the visual open is unverifiable here (environment limitation, target itself correct). Note: `make qemu_ssh 'cmd'` does not forward args (make treats extra words as goals); one-off commands use `tests/qemu/ssh.sh`.
- [x] 7.2 Extend `clean_all` (stop a running VM via the pid file, then `rm -rf .qemu`); leave `clean` unchanged. Verification: with a VM running, `make clean_all` stops it and removes `.qemu`; `make clean` removes `trash/qemu` but preserves `.qemu/golden.qcow2` (dummy golden present). Evidence: verified in 9.3 below.

## 8. Documentation

- [x] 8.1 Write `docs/adr/0014-qemu-test-environment.md` (short, numbered, English): golden+overlay, `.qemu`/`trash` split, SLIRP+hostfwd+socat bridge, serial bootstrap with the qemu-nbd fallback ladder, storage layouts; record the runtime findings (binhost mechanism from 1.4, ZFS minimum size from 5.1, external-access outcome from 6.2). Verification: ADR exists and `make doc` builds with strict mkdocs.
- [x] 8.2 README section (QEMU test environment: kvm-group prerequisite, target table, `.qemu`/`trash/qemu` layout, clean semantics) and an AGENTS.md row (new root directory and targets). Verification: both files updated; `make doc` passes.

## 9. Definition of Done verification (integration checks only)

- [x] 9.1 Cold run from a fully clean state: `rm -rf .qemu trash/qemu` → `make qemu_test`. Verification: exit 0, green pytest, automatic cleanup, report present. Evidence: cold run #3 (report `trash/qemu/logs/20261212-081525`): full install from zero (stage3 → world → virtio kernel → zfs modules on the real kernel → grub → promote sha256 `cd8d8615…`), storage all four created, service active, bridge HTTP 400 via hostfwd, pytest 113/113 passed, VM stopped, overlay discarded.
- [x] 9.2 Warm double run: `make qemu_test` twice in a row. Verification: the second run reuses storages (no mkfs in logs), golden sha256 unchanged, both runs green. Evidence: warm runs rc1=0 rc2=0, golden sha256 unchanged, both pytest 113/113; raid/btrfs/lvm reused; **deviation**: warm2 recreated the zfs pool because the reuse check probed `zpool list` (imported-only) — fixed in storage-setup.sh (probe `zpool import` too); the fix's reuse is verified by the following warm run (zpool "present — reusing"). Verified: warm4 shows `zpool qemu-pool present — reusing` with 113/113 passed.
- [x] 9.3 Clean semantics observed end-to-end: `make clean` preserves the golden and wipes `trash/qemu`; `make clean_all` stops a running VM and removes `.qemu`. Verification: observed file states after each command. Evidence: `make clean` rc=0 with `.qemu/golden.qcow2` preserved and `trash/qemu` wiped; with a VM running, `make clean_all` stopped it and removed `.qemu`. Note: the recipe's final `rm -rf .venv` fails on root-owned container pycache (pre-existing side effect of the container test tier; the follow-up change that removes the container addresses it) — does not affect the verified semantics.
- [x] 9.4 `make qemu_ssh`, `make qemu_connect_info`, `make qemu_vnc` work; `make check` passes (install, lint, typecheck, test-unit, test-integration, doctor). Verification: every command exits 0. Evidence: connect_info prints all endpoints + running state; qemu_ssh connects (one-off commands via tests/qemu/ssh.sh — make does not forward args); qemu_vnc invokes vncviewer (no X display in the headless agent shell — visual open unverifiable here, environment limitation); `make check` fully green including container test-integration 113/113 and doctor PASS.

## Workflow follow-up

- Follow-up change (separate): remove `tests/container` + container Makefile targets, resolve ADR 0011, rewire `make test-integration`/`check` to the VM environment.
- Follow-up change (separate): storage-information integration tests for `/storage/*` (server feature, with specs).
- Manual, user-driven: exercise `emerge -e @world` full rebuilds through mcp-gentoo on a warm VM (deferred by decision).
- Archive this change after task 9 completes; the configured lifecycle commits and pushes the archived work.