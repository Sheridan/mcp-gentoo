# host-information Specification

## Purpose

Read-only host facts for an administrator managing a Gentoo host through an
LLM client: OS and kernel state, hardware inventory, storage layout and SMART
health, and network configuration — each gathered without mutating the host.

## Requirements

### Requirement: The server exposes five read-only host information tools

The server SHALL expose the tools `get_os_info`, `get_hardware_info`,
`get_storage_info`, `get_storage_smart_info`, and `get_network_info`. Every
call SHALL be read-only — it SHALL NOT mutate host state — and SHALL reflect
the host as of that call; results are never cached across calls.

#### Scenario: A call leaves the host untouched

- **WHEN** a client calls any host information tool
- **THEN** the tool returns a report and no host state is modified

#### Scenario: Every call is fresh

- **WHEN** a tool is called twice and host state changes between the calls
- **THEN** each call reports the state as of its own call

### Requirement: The OS report covers identity, kernel, and liveness

`get_os_info` SHALL report the hostname, the OS release, the selected Portage
profile, the architecture, the running kernel version, the kernel command
line, the uptime, the load average, the list of loaded kernel modules with
each module's name, size, and usage count, and the kernel taint state. Every
reported field SHALL identify its source.

#### Scenario: A complete OS report

- **WHEN** `get_os_info` is called on a running host
- **THEN** the report contains every listed field with its source attributed

#### Scenario: The module list cannot be read

- **WHEN** the kernel module list cannot be read
- **THEN** the module section reports a status carrying the reason and the
  remaining OS fields still return

### Requirement: CPU and memory facts are gathered without external commands

`get_hardware_info` SHALL report CPU details — model, core/thread/socket
topology, caches, NUMA layout, instruction flags, and virtualization
detection — and memory totals (total, used, free, cache) and swap totals
(total, used, free). These sections SHALL be parsed from procfs and sysfs and
SHALL NOT invoke any external command.

#### Scenario: CPU and memory sections return

- **WHEN** `get_hardware_info` is called
- **THEN** the CPU section reports the listed details and the memory section
  reports the listed totals

#### Scenario: No command is spawned for CPU and memory

- **WHEN** `get_hardware_info` is called with a command spawner under
  observation
- **THEN** the spawner records no invocation from the CPU or memory sections

### Requirement: Device inventory is gathered through read-only external commands

`get_hardware_info` SHALL report the PCI device inventory (`lspci`), the USB
device inventory (`lsusb`), and SMBIOS/DMI records (`dmidecode`) structured by
record type, limited to the defined scope — types 0 (BIOS), 1 (System),
2 (Base Board), 16 (Memory Array), and 17 (Memory Device). A `dmidecode` run
that succeeds but yields no in-scope record SHALL be reported as unparseable
with a reason. Each external command SHALL run read-only, with a fixed argv
and no shell, under a timeout.

#### Scenario: All commands available

- **WHEN** `get_hardware_info` is called and `lspci`, `lsusb`, and `dmidecode`
  are present
- **THEN** the report contains the detailed PCI and USB listings and DMI
  records structured by type

#### Scenario: A command exceeds its timeout

- **WHEN** an external command exceeds its timeout
- **THEN** its section reports a timeout status carrying the reason and the
  remaining sections still return

#### Scenario: DMI output carries no in-scope record

- **WHEN** `dmidecode` succeeds but its output contains no records of the
  defined types
- **THEN** the DMI section reports unparseable with a reason

### Requirement: External-command absence or failure degrades only its section

When `lspci`, `lsusb`, `dmidecode`, or `smartctl` is absent, the affected tool
SHALL still return: the affected section SHALL report a status stating the
command is unavailable together with the Gentoo package that provides it
(`sys-apps/pciutils`, `sys-apps/usbutils`, `sys-apps/dmidecode`,
`sys-apps/smartmontools`). Absence and failure (non-zero exit, unparseable
output) SHALL be distinguishable statuses. A missing or failing command SHALL
never fail the whole call.

#### Scenario: A missing command carries an install suggestion

- **WHEN** `lspci` is not installed and `get_hardware_info` is called
- **THEN** the PCI section reports the command as unavailable with a suggestion
  to install `sys-apps/pciutils`, and every other section returns normally

#### Scenario: A missing SMART command

- **WHEN** `smartctl` is not installed and `get_storage_smart_info` is called
- **THEN** the result reports the command as unavailable with a suggestion to
  install `sys-apps/smartmontools`

#### Scenario: A present command fails

- **WHEN** an external command exists but exits non-zero
- **THEN** its section reports a failure status carrying the reason, distinct
  from the absent status

### Requirement: The storage report covers devices, mounts, and network filesystem servers

`get_storage_info` SHALL report every block device with its model, capacity,
and hierarchy (parent/child relationships), and every mount point with its
filesystem type and its usage — total, used, and available bytes as the
kernel reports them for that mount point. For an NFS or CIFS mount, the
report SHALL include the server address parsed from the mount source when one
is present; a mount of any other network filesystem SHALL carry no server
address.

#### Scenario: Devices and mounts are listed

- **WHEN** `get_storage_info` is called
- **THEN** every block device entry carries model, capacity, and hierarchy
  links, and every mount entry carries its filesystem type and its usage

#### Scenario: A mount point whose usage cannot be read

- **WHEN** a mount point's usage cannot be determined — for example it
  vanished between the mount-table read and the query
- **THEN** its entry carries the reason as a usage error and the entry's
  other fields still return

#### Scenario: A network filesystem mount carries its server

- **WHEN** an NFS or CIFS mount is present
- **THEN** its mount entry includes the server address from the mount source

#### Scenario: A local mount has no server

- **WHEN** a local-filesystem mount is present
- **THEN** its entry carries no server address

### Requirement: SMART reporting takes an optional device parameter

`get_storage_smart_info` SHALL accept an optional `device` parameter naming a
block device. When omitted, it SHALL report SMART results for every eligible
whole-disk block device; when given, it SHALL report only that device.

#### Scenario: Omitted parameter reports every eligible device

- **WHEN** `get_storage_smart_info` is called without a `device` parameter
- **THEN** the report covers every eligible whole-disk block device, each with
  a health result or a reason

#### Scenario: A named device is reported alone

- **WHEN** `get_storage_smart_info` is called with a `device` parameter naming
  an existing block device
- **THEN** only that device is reported

### Requirement: The SMART tool rejects a device that does not exist

A `device` value that names no readable block device SHALL be reported as an
`invalid_device` status with a reason and SHALL NOT be silently widened to a
full scan.

#### Scenario: An unknown device is rejected

- **WHEN** `get_storage_smart_info` is called with a value that names no
  readable block device
- **THEN** the result is an `invalid_device` status with a reason and no SMART
  data is returned

### Requirement: SMART results report health or an unavailability reason per device

For each reported device, the result SHALL report the SMART health status or
the reason SMART data is unavailable — unsupported device, query failure, or
timeout.

#### Scenario: A device without SMART support

- **WHEN** a device does not support SMART queries
- **THEN** its result reports the unavailability reason instead of a health
  status

### Requirement: SMART reporting signals progress to clients that ask for it

`get_storage_smart_info` may run for a long time — one query per device under
a timeout, over a device count the host decides. When the request carries a
progress token, the tool SHALL emit progress notifications during its work;
when it carries none, it SHALL return the ordinary result.

#### Scenario: A client that asked for progress

- **WHEN** `get_storage_smart_info` is called with a request carrying a
  progress token
- **THEN** progress notifications are emitted during the per-device queries
  and the ordinary result is still returned

#### Scenario: A client that did not ask

- **WHEN** the call carries no progress token
- **THEN** the tool returns the ordinary result with no progress emission

### Requirement: SMART queries never change device state

The SMART tool SHALL issue only read-only queries — it SHALL NOT run self-tests,
attribute writes, or any other state-changing command.

#### Scenario: Only read-only commands are issued

- **WHEN** `get_storage_smart_info` is called with a command spawner under
  observation
- **THEN** every recorded command is a read-only SMART query

### Requirement: The network report covers resolver and per-interface configuration

`get_network_info` SHALL report the resolver configuration — nameservers,
search domains, and options — and, for every network interface, its
operational state, MAC address, MTU, IPv4 and IPv6 addresses, routing-table
entries for both families, and receive/transmit statistics. The tool SHALL NOT
probe reachability of any address; the report SHALL contain only locally read
configuration.

#### Scenario: A complete network report

- **WHEN** `get_network_info` is called
- **THEN** the report contains the resolver configuration and, for every
  interface, the listed state, address, route, MAC, MTU, and statistics fields

#### Scenario: No reachability probing

- **WHEN** `get_network_info` is called
- **THEN** no connectivity probe is made and the report contains no
  reachability result

### Requirement: Reports reflect the server's runtime environment

The tools SHALL report the state visible to the server process: identity and
configuration fields come from the runtime environment — a container's — while
kernel and module fields come from the running kernel. Reporting the
runtime-visible state SHALL be a normal successful result, never an error or
degradation status.

#### Scenario: A containerized server reports normally

- **WHEN** the server runs inside a container
- **THEN** hostname and network fields reflect the container environment,
  kernel fields reflect the running kernel, and every call succeeds normally
