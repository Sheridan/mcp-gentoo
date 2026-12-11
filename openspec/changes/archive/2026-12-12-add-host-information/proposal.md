# Proposal

## Why

The server answers package-management questions only. An administrator driving
it through an LLM client repeatedly needs basic host context — which kernel is
running, how much memory and CPU the machine has, which devices are present,
how storage is laid out, how the network is configured — and today that would
require shell access the MCP boundary deliberately does not provide. This
change gives the client read-only, structured host facts.

This change introduces spec-level behavior (a new capability); it is not pure
tooling.

## What Changes

- New capability `host-information` with five read-only tools:
  - `get_os_info` — hostname, OS release, Portage profile, architecture,
    running kernel version, loaded kernel modules and kernel taint, uptime,
    load average, kernel command line.
  - `get_hardware_info` — CPU at lscpu-level detail, memory and swap totals,
    PCI device inventory (`lspci`), USB inventory (`lsusb`), SMBIOS/DMI data
    (`dmidecode`, structured by type).
  - `get_storage_info` — block devices with model, capacity, and hierarchy;
    mount points with filesystem type and usage (total, used, available
    bytes); server addresses for network filesystems.
  - `get_storage_smart_info` — SMART health data for one device (parameter)
    or for all eligible devices (parameter omitted).
  - `get_network_info` — resolver configuration and, per interface: state,
    addresses, routes, MAC, MTU, and statistics. No connectivity checks.
- Shared degradation convention: when an external command (`lspci`, `lsusb`,
  `dmidecode`, `smartctl`) is absent on the host, the affected section reports
  a status carrying the reason and an `emerge` atom suggestion; every other
  section still returns.
- No breaking changes; no new configuration; no new Python dependencies.

### Deferred — explicitly out of scope

- Composite-filesystem specifics (mdraid, btrfs, ZFS, LVM, dm-crypt):
  identification and composition reporting are deferred to a later change.
  Revisiting them requires granting the testing container capabilities
  (`CAP_SYS_ADMIN`, loop/device-mapper device access, filesystem tools in the
  image) plus an ADR 0011 exception, because loop devices, md arrays, and dm
  targets are host-global kernel state that outlives the container.
- Live loopback-filesystem integration tests (building real LVM/mdraid/btrfs
  stacks over loop files) — deferred together with composite-filesystem
  specifics.
- ZFS specifics can only ever be fixture-tested: the reference host has no ZFS
  kernel support (verified — no `zpool`, no `/dev/zfs`, no module).
- Network connectivity / mirror-reachability checks — excluded by decision;
  the tools report configuration, not reachability.

## Capabilities

### New Capabilities

- `host-information`: read-only, structured host facts — OS and kernel,
  hardware inventory, storage layout, SMART health, and network configuration
  — exposed as five tools with a shared missing-command degradation
  convention.

### Modified Capabilities

- None. `query-conventions` already covers "tool output hides nothing", and
  its sync-guard exemption applies naturally: these tools read
  configuration and procfs/sysfs, never the package tree, so they stay
  callable during a synchronization. `portage-environment` is unchanged —
  the host tools do not re-report Portage variables.

## Impact

- New modules under `src/mcp_gentoo/` (host-info family), registered in
  `server.py`; procfs/sysfs parsing with the standard library only.
- The subprocess boundary extends to `lspci`, `lsusb`, `dmidecode`, and
  `smartctl`: read-only commands, fixed argv, injectable spawner, per-call
  timeout — the ADR 0012 pattern, read side of the ADR 0007 split. CPU detail
  is parsed from `/proc/cpuinfo` and `/sys/devices/system/cpu`, so no `lscpu`
  dependency is added.
- Affected conventions: Portage access (the OS-profile read goes through the
  typed facade, ADR 0003); logging (new modules log via `logging_setup`,
  ADR 0002). Packaging, deployment, and secrets are untouched; production
  runs as root (`User=root` in `mcp-gentoo.service`), so DMI and SMART
  queries are available there.
- Environment constraints verified against the reference host and the test
  image, not assumed:
  - Host kernel 6.18.52-gentoo carries loop, device-mapper, md, and btrfs
    built in (only nine modules load: nvidia/razer/drm); `/sys/fs/btrfs` is
    live. ZFS is absent.
  - The `gentoo/stage3:20261207` testing container runs with Docker default
    capabilities — no `CAP_SYS_ADMIN`, `mount` fails with EPERM (probe
    verified) — and lacks `lspci`, `lsusb`, `dmidecode`, and `smartctl`
    (probe verified); `lscpu`, `mount`, `findmnt` are present but are not
    depended on. The container is therefore a live testbed for the
    missing-command degradation path.
- Tests: unit tests parse fixtures (no root, no Gentoo needed, per the
  design rules); integration tests run in the existing container and exercise
  the degradation path live plus read-only behavior against real procfs and
  sysfs. `make check` passes after the last task.