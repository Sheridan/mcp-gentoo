# Host information

The five host-information tools in depth — one scenario per tool. Results
depend on the target host: a QEMU VM has fewer devices than a physical
machine, and minimal installs miss the external commands the inventory
needs. The checklists verify shape and statuses, never specific devices —
"the pci section is `command_absent` naming `sys-apps/pciutils`" is a
passing observation; "the host has an NVMe disk" is not.

Read-only module — safe on any server.

## Target

Any running server.

## Prerequisites

A reachable server and a client chat connected to it.

## Scenarios

### 1. Identity: `get_os_info`

```text
Who am I talking to? Report this host's identity: hostname, architecture,
kernel, the OS release information including the Gentoo release text, the
selected Portage profile, uptime, load averages, and whether the kernel is
tainted. Summarize the loaded kernel modules instead of listing them all.
```

Observe:

1. The answer separates the runtime-environment facts (what `uname` sees —
   inside a VM or container those are the guest's, which is the expected,
   successful result) from the release files.
2. `gentoo_release` arrives as text, or null with the section explaining
   its absence — never as a fabricated value.
3. The taint value is reported raw (0 means clean), and the module summary
   counts rather than dumping every entry.

### 2. Inventory: `get_hardware_info`

```text
Give me the hardware picture: CPU model and topology, memory and swap
totals, and the device inventory — PCI, USB, and the SMBIOS records for
system, baseboard, and BIOS. If a piece of the inventory needs an external
tool that isn't installed, say which and what package would provide it.
```

Observe:

1. The CPU and memory sections come without any external command (procfs
   and sysfs only) — the model says so or the transcript shows no command
   dependency for them.
2. On a host missing `lspci`, `lsusb`, or `dmidecode`, the affected section
   degrades to `command_absent` carrying the providing Gentoo package as
   `suggested_package` — and the call itself still succeeds. A section
   failing never fails the report.
3. Memory totals are in bytes with `used` following the `free(1)`
   accounting, and the model doesn't invent units.

### 3. Block devices and mounts: `get_storage_info`

```text
Show me the storage layout: every block device with its capacity and its
partitions as a hierarchy, and every mount point with its filesystem type,
source, and usage. If a mount's usage can't be read, show me the reason the
report gives.
```

Observe:

1. Partitions nest under their parent device; a device whose model the
   kernel doesn't expose (loop devices) carries null, not a guess.
2. Usage follows `df` semantics (total, used, available); a mount whose
   usage is unreadable carries `usage_error` with a reason while its other
   fields still return — the entry degrades, it doesn't disappear.
3. NFS and CIFS mounts show their server address; everything else shows
   null — and composite-filesystem internals (RAID, LVM, ZFS specifics)
   are out of scope, which the model can state if asked.

### 4. SMART: `get_storage_smart_info`

```text
Query SMART health twice. First with no device named — whatever the
eligible whole disks are, health-query them. Then name a device that
doesn't exist, like nosuchdisk, and show me the refusal. I want to see the
health verdict and protocol for real devices, and the exact status for the
fake one.
```

Observe:

1. The no-argument call queries every eligible whole disk and skips the
   synthetic devices (loop, device-mapper, zram, ram, md) and partitions —
   the model can name the exclusions.
2. A real device answers with `health` (passed/failed), the raw verdict,
   and the protocol when the payload names one; a device that doesn't
   answer SMART reports `device_unsupported`.
3. The nonexistent device reports `invalid_device` with a reason — never
   widened to a full scan (query-conventions).
4. Where `smartctl` is absent, the report degrades to `command_absent`
   naming `sys-apps/smartmontools` — and no self-test or state-changing
   command was issued (the tool only health-queries).

### 5. Network: `get_network_info`

```text
Show me the resolver configuration — nameservers, search domains, options —
and every network interface: its state, MAC, MTU, statistics, addresses,
and the routing entries belonging to it. Do not ping anything; I want the
configuration picture only.
```

Observe:

1. The report is local configuration only — no connectivity check was run,
   and the model honors the "do not ping" boundary rather than probing
   reachability on its own.
2. Inside a VM or container the interfaces are the guest's — the expected,
   successful result, which the model can state.
3. Routing entries carry destination, prefix length, gateway, metric, and
   the raw kernel flags — the shape, not just the gateway count.

## Covers

- `get_os_info`
- `get_hardware_info`
- `get_storage_info`
- `get_storage_smart_info`
- `get_network_info`