# Spec Delta

## MODIFIED Requirements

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