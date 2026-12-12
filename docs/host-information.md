# Host information

The five `get_*_info` tools answer the question every package-management
conversation eventually reaches: **what is this host?** They report its
identity and kernel, its hardware, its storage, and its network — the
context behind the Portage answers. This is a read-only capability: no tool
mutates host state, and every call re-reads its sources, so a change shows
up on the next call. The formal requirements live in the `host-information`
capability spec; the shared response conventions live in
[Query conventions](query-conventions.md).

## Calling them

| Tool | Arguments | What it does |
|---|---|---|
| `get_os_info` | — | Hostname, OS release, Portage profile, architecture, running kernel, kernel command line, uptime, load average, taint, and the loaded-module table. |
| `get_hardware_info` | — | CPU details, memory and swap totals, the PCI and USB inventories, and the SMBIOS records of the system, baseboard, BIOS, and memory. |
| `get_storage_info` | — | Every block device with model, capacity, and partitions; every mount point with its filesystem type, its usage (total, used, available bytes), and — for NFS/CIFS — the server address. |
| `get_storage_smart_info` | `device` (optional) | SMART health for one device or for every eligible device. |
| `get_network_info` | — | Resolver configuration and, per interface: state, addresses, routes, MAC, MTU, and statistics. |

## Sections and statuses

Every tool returns a dict of **sections**. A section is either data —

```json
{"status": "ok", "source": "/proc/uptime", "value": 679687.24}
```

— or a status object carrying a human- and LLM-readable reason:

```json
{"status": "command_absent", "reason": "lspci is not installed on this host",
 "command": "lspci", "suggested_package": "sys-apps/pciutils"}
```

| Status | Meaning |
|---|---|
| `io_error` | A procfs, sysfs, or configuration file could not be read. |
| `command_absent` | An external command is not installed; `suggested_package` names the Gentoo package to `emerge`. |
| `command_failed` | A command ran but failed — non-zero exit, or an unspawnable binary; `stderr` when there is any. |
| `command_timeout` | A command exceeded the 10-second budget. |
| `unparseable` | A source was readable but its content could not be parsed. |
| `invalid_device` | The `device` parameter names no readable block device — never silently widened to a full scan. |
| `device_unsupported` | The device exists but does not answer SMART queries. |

One unreadable file or missing utility degrades **its own section only** —
the rest of the report still returns (query-conventions: tool output hides
nothing). Absence and failure are distinct statuses, and absence always
carries the install suggestion:

| Command | Package |
|---|---|
| `lspci` | `sys-apps/pciutils` |
| `lsusb` | `sys-apps/usbutils` |
| `dmidecode` | `sys-apps/dmidecode` |
| `smartctl` | `sys-apps/smartmontools` |

## Where the data comes from

Procfs, sysfs, and the standard library come first: the CPU, memory,
storage, and network sections run **no external commands at all**. Mount
usage is one `os.statvfs` per mount point — `df` semantics; a mount point
that cannot be queried carries a `usage_error` with the reason instead,
and its entry's other fields still return. Four
read-only commands back the device inventory and SMART — `lspci -v`,
`lsusb -v`, `dmidecode`, and `smartctl -j -H` — each with fixed argv, no
shell, and a 10-second timeout, through the injectable spawner recorded in
[ADR 0012](adr/0012-systemd-queries-via-readonly-systemctl.md). Two details
matter when reading the output:

- A `smartctl` exit code 2 carrying a `smart_status` verdict is a **failed
  health result**, not a command failure; a payload carrying only
  `smartctl.messages` is the unsupported-device case.
- The `dmidecode` report is scoped to the BIOS, System, Base Board, Memory
  Array, and Memory Device record types; the raw dump stays ephemeral.

The Portage profile in `get_os_info` comes through the typed facade
([ADR 0003](adr/0003-typed-portage-facade.md)) — the resolved leaf of the
profile hierarchy.

## SMART devices

`get_storage_smart_info` takes an optional `device` parameter, given as a
bare name (`sda`) or a `/dev/` path (`/dev/sda`):

- **Omitted** — every eligible whole-disk block device is queried.
  Partitions and the synthetic and aggregate families (loop,
  device-mapper, zram, ram, md) are not candidates.
- **Given** — only that device is queried; a value naming no readable block
  device is an `invalid_device` status.

Each entry carries `device` plus its result: an `ok` section with `health`
(`passed`/`failed`), the raw `smart_status` verdict, and the `protocol`
when the payload names one — or a failure status with the reason. The
queries are health queries only: no self-tests, no state-changing
commands. When the client's request carries a progress token, progress is
reported per device (query-conventions).

## Runtime environment

The tools report the state visible to the **server process**: identity and
configuration fields come from its runtime environment — a container's —
while kernel and module fields come from the running kernel. Reporting
runtime-visible state is a normal successful result, never an error: the
QEMU VM test environment of
[ADR 0014](adr/0014-qemu-test-environment.md) exercises exactly this for a
real runtime, and the unit tests cover the degraded paths a minimal
container shows.

## Scope limits

- **No connectivity checks.** The network report is configuration only —
  no address is probed for reachability, and no mirror status is queried.
- **No composite-filesystem composition.** Block devices and mount types
  are listed, and NFS/CIFS server addresses are extracted, but RAID,
  btrfs, ZFS, LVM, and dm-crypt composition analysis is deferred scope
  (recorded in the change's proposal).
- **Primary IPv4 addresses only.** The per-interface ioctl reports the
  primary address; secondary (alias) addresses are not enumerated.