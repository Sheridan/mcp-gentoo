# Tasks

## 1. Shared host-info foundation

- [x] 1.1 Create the `host_info` module skeleton under `src/mcp_gentoo/` with
  the section-status convention: every report section is either data or a
  status object carrying a reason; map each external command to its providing
  Gentoo atom (`lspci`→`sys-apps/pciutils`, `lsusb`→`sys-apps/usbutils`,
  `dmidecode`→`sys-apps/dmidecode`, `smartctl`→`sys-apps/smartmontools`).
  Verify: `uv run pytest tests/unit/test_host_info_sections.py` passes,
  covering data-vs-status assembly and the absent-command suggestion mapping.
- [x] 1.2 Implement the injectable command spawner for the four external
  commands (ADR 0012 pattern: module-level `_spawn` the unit suite replaces,
  fixed argv, no shell, 10-second timeout). Verify:
  `uv run pytest tests/unit/test_host_info_spawn.py` passes with cases for
  success, absent binary, non-zero exit, timeout, and unparseable output —
  each mapping to the section status the spec requires, absence distinct from
  failure.

## 2. get_os_info

- [x] 2.1 Implement the OS parsers: hostname (`socket.gethostname`), OS
  release (`/etc/os-release`, `/etc/gentoo-release`), architecture and running
  kernel (`os.uname`), kernel command line (`/proc/cmdline`), uptime
  (`/proc/uptime`), load average (`/proc/loadavg`), taint
  (`/proc/sys/kernel/tainted`), modules (`/proc/modules` with name, size,
  usage count). Verify: `uv run pytest tests/unit/test_host_info_os.py`
  passes with a fixture per source, including the unreadable-module-list
  degradation case.
- [x] 2.2 Implement the Portage profile read through the typed facade — a new
  accessor over the settings snapshot's `profile_path`/`profiles` attributes
  (verified on the reference host; never dict-key access, which raises
  `NameError` inside Portage's warning path — trap 17 in
  `docs/portage-api-traps.md`) — and the `get_os_info` handler assembling
  every section. Verify: unit tests in `tests/unit/test_host_info_os.py` pass
  with the facade faked at the module boundary (no `portage` import in unit
  tests), the assembled report contains all spec-listed fields with sources
  attributed, and `make test-unit` stays green.

## 3. get_hardware_info

- [x] 3.1 Implement the CPU parser over `/proc/cpuinfo` and
  `/sys/devices/system/cpu`: model, core/thread/socket topology, caches, NUMA
  layout, instruction flags, virtualization detection. Verify:
  `uv run pytest tests/unit/test_host_info_hardware.py` passes against
  fixtures for both sources.
- [x] 3.2 Implement the memory and swap parser over `/proc/meminfo`: memory
  total/used/free/cache, swap total/used/free. Verify: unit tests in
  `tests/unit/test_host_info_hardware.py` pass against a meminfo fixture.
- [x] 3.3 Implement the device-inventory parsers: `lspci` and `lsusb`
  detailed listings and the `dmidecode` full dump filtered in-process to
  system/baseboard/bios/memory records. Verify: unit tests in
  `tests/unit/test_host_info_hardware.py` parse canned command output
  through the fake spawner.
- [x] 3.4 Implement the `get_hardware_info` handler assembling the CPU,
  memory, PCI, USB, and DMI sections, wiring the three inventory commands
  through the injectable spawner with per-section statuses. Verify: unit
  tests in `tests/unit/test_host_info_hardware.py` pass, including the
  spec's no-external-command scenario (the spawner records no invocation
  from the CPU or memory sections) and section degradation for an absent
  command carrying its atom suggestion.

## 4. get_storage_info

- [x] 4.1 Implement the block-device parser over `/sys/block`: model,
  capacity, and hierarchy (parent/child links). Verify:
  `uv run pytest tests/unit/test_host_info_storage.py` passes against a
  fixture sysfs tree.
- [x] 4.2 Implement the mount parser over `/proc/self/mountinfo`: mount point
  and filesystem type for every mount; server address parsed from the mount
  source for NFS/CIFS, absent for local filesystems. Verify: unit tests in
  `tests/unit/test_host_info_storage.py` pass against mountinfo fixtures for
  local, NFS, and CIFS mounts.
- [x] 4.3 Implement the `get_storage_info` handler assembling devices and
  mounts. Verify: unit tests in `tests/unit/test_host_info_storage.py` pass;
  every entry carries the spec-listed fields.

## 5. get_storage_smart_info

- [x] 5.1 Implement eligible-device enumeration (whole-disk block devices;
  partitions and synthetic loop/device-mapper devices excluded) and the
  optional `device` parameter validation, including the `invalid_device`
  status with reason and no silent widening. Verify: unit tests in
  `tests/unit/test_host_info_smart.py` pass for omitted parameter, named
  device, and unknown-device cases.
- [x] 5.2 Implement the `smartctl` adapter: JSON mode with the flag set
  verified against the smartmontools installed on the reference host, one
  invocation per device, per-device 10-second timeout, read-only queries
  only. Verify: unit tests in `tests/unit/test_host_info_smart.py` pass with
  canned JSON through the fake spawner — health result, unsupported device,
  query failure, timeout — and the recorded argv contains no self-test or
  write subcommand.
- [x] 5.3 Implement the `get_storage_smart_info` handler: assemble the
  per-device results from the enumeration and the adapter, and emit
  per-device progress through `ctx.report_progress` when the request carries
  a progress token (the `scan_runner` pattern; a no-op without one). Verify:
  unit tests in `tests/unit/test_host_info_smart.py` cover the assembled
  report shape (per-device health-or-reason), progress emission with a token
  and silence without one, and `make test-unit` stays green.

## 6. get_network_info

- [x] 6.1 Implement the resolver parser over `/etc/resolv.conf` (nameservers,
  search domains, options) and the per-interface facts over
  `/sys/class/net/*` (operational state, MAC, MTU, rx/tx statistics). Verify:
  `uv run pytest tests/unit/test_host_info_network.py` passes against a
  resolv.conf fixture and a fixture sysfs tree.
- [x] 6.2 Implement addresses and routes with stdlib only: IPv4 addresses via
  `fcntl`/`ioctl` (`SIOCGIFCONF` and friends), IPv6 addresses from
  `/proc/net/if_inet6`, routes from `/proc/net/route` and
  `/proc/net/ipv6_route`. Verify: unit tests in
  `tests/unit/test_host_info_network.py` pass against fixtures for all three
  sources; no test path performs a reachability probe.
- [x] 6.3 Implement the `get_network_info` handler assembling resolver and
  per-interface sections. Verify: unit tests in
  `tests/unit/test_host_info_network.py` pass; every interface entry carries
  the spec-listed fields.

## 7. Server registration and documentation

- [x] 7.1 Register the five tools in `server.py` following the existing
  `register(server)`/`TOOL_NAMES` pattern and update its tool-list docstring.
  Verify: the registration unit tests in `tests/unit/test_server.py` pass and
  list all five `get_*` host tools.
- [x] 7.2 Write `docs/host-information.md` following the per-capability doc
  pattern, add its `mkdocs.yml` nav entry and its `docs/index.md` Pages-list
  line, and add the `::: mcp_gentoo.host_info` module entry to
  `docs/api-reference.md`. Verify: `make doc` builds with `--strict` and the
  new page renders in the nav.

## 8. Integration coverage and full check

- [x] 8.1 Add `tests/integration/test_host_info.py` driving the live server
  through the existing conftest: all five tools are listed and callable; the
  degradation path runs live (the container lacks `lspci`, `lsusb`,
  `dmidecode`, `smartctl` — probe-verified — so sections report absence with
  the atom suggestion); CPU/memory/storage/network sections return against
  the container's real procfs and sysfs; calls are read-only; container
  runtime-environment reporting is a normal success. Verify:
  `make test-integration` exits 0 with the new tests passing in the
  container.
- [x] 8.2 Run the full gate. Verify: `make check` passes end to end
  (install, lint, typecheck, test-unit, test-integration, doctor) with the
  change in place.

## 9. Mount usage (added during review)

- [x] 9.1 Extend the `host-information` spec: mount entries SHALL carry
  filesystem usage (total, used, available bytes) with a per-entry reason
  when it cannot be read. Verify: `openspec validate "add-host-information"`
  passes.
- [x] 9.2 Implement per-mount-point usage in `host_info_storage`:
  `os.statvfs` with df semantics on every mount entry, `usage_error` with
  the reason on failure. Verify: unit tests in
  `tests/unit/test_host_info_storage.py` cover the usage shape on a real
  directory and the vanished-mount-point error path; `make test-unit` stays
  green.
- [x] 9.3 Update `docs/host-information.md` and the integration storage
  test for mount usage. Verify: `make doc` builds with `--strict`;
  `make test-integration` passes with the container asserting the root
  mount's usage is reported.

## Workflow follow-up

- Review the change artifacts, then implement via the apply workflow; after
  archiving, the configured `commit-and-push` lifecycle action runs
  automatically.