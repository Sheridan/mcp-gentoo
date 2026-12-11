# Design

## Context

See proposal.md — Why, and the verified environment facts recorded there. The
constraints that shape this design: the server is a daemon (stderr-only
logging, ADR 0002); Portage access goes through the typed facade (ADR 0003);
mypy runs strict; unit tests stay independent of Gentoo and Portage. The
read-only subprocess pattern is already recorded (ADR 0012: injectable
spawner, fixed argv, timeout, per-contribution degradation) and the
read/write split preference (ADR 0007).

## Goals / Non-Goals

**Goals:**

- Five tools whose parsers are pure functions over fixture data, so unit
  tests need no root, no Gentoo, and no special hardware.
- Procfs/sysfs/stdlib first; external commands only where no API exists.
- Per-section status objects so one missing or failing utility never blinds
  the client to the rest of a report.

**Non-Goals:**

- Composite-filesystem specifics (mdraid, btrfs, ZFS, LVM, dm-crypt) —
  deferred; the storage report lists block devices and mount types only.
- Connectivity or mirror-reachability checks.
- Changes to the testing container's privileges or image contents.
- Caching, pagination, or history — the lists here are bounded by the host's
  hardware and every call is fresh.

## Decisions

1. **Source hierarchy: procfs/sysfs/stdlib first; subprocess only where no
   API exists.** CPU details (lscpu-level), memory and swap totals, block
   devices, mounts, interfaces, addresses, routes, and statistics are parsed
   from `/proc`, `/sys`, and the standard library — no external commands.
   Subprocess is reserved for `lspci`, `lsusb`, `dmidecode`, and `smartctl`,
   which have no Python API in the project environment. This applies design
   decision 13 (API-first) and ADR 0012's reasoning. Alternatives rejected:
   shelling out to `lscpu`, `lsblk`, `findmnt`, or `ip` — their output is
   version-dependent, they add external boundaries, and the procfs/sysfs
   formats they parse are stable. `lscpu` is present in the testing image but
   is deliberately not used.

2. **Subprocess convention is the ADR 0012 pattern, reused.** A
   module-level injectable spawner replaced by the unit suite; fixed argv, no
   shell; 10-second timeout per call; every failure degrades one section,
   never the call. No new ADR: ADR 0012 already records the pattern and its
   consequences (the daemon gains an external-command boundary beyond
   `emerge` and `systemctl`), and this change applies it to four more
   read-only commands.

3. **Sectioned responses with per-section status.** Each tool returns
   structured sections; a section is either data or a status object carrying
   a reason. This is the package-files precedent (ADR 0012) applied to
   reports. Alternative rejected: failing the whole call when one utility is
   missing — one absent package should not blind the client to everything
   else.

4. **Absence and failure are distinct statuses.** Absent command → reason +
   the providing Gentoo atom (`sys-apps/pciutils`, `sys-apps/usbutils`,
   `sys-apps/dmidecode`, `sys-apps/smartmontools`). Present-but-failing →
   reason from the failure (non-zero exit, timeout, unparseable output). An
   LLM client acts differently on "install this" than on "this failed,
   because…", so the two must not collapse into one status.

5. **`dmidecode` is run as a plain read-only dump and filtered in-process to
   the record types system, baseboard, bios, and memory.** The full text dump
   stays ephemeral; only the structured, type-scoped records are returned.
   Rationale: type-scoped invocation varies across dmidecode versions, while
   in-process filtering is deterministic and unit-testable from one fixture.
   Unprivileged runs (the tool needs `/dev/mem`) degrade through decision 3's
   failure status; production runs as root.

6. **SMART: `smartctl` in JSON mode, one invocation per device, under the
   per-call timeout.** A dying disk can hang SMART queries — the timeout is
   per device so one bad disk does not stall the whole report. Eligible
   devices are whole-disk block devices as enumerated by the storage layer;
   partitions and synthetic devices (loop, device-mapper) are not candidates.
   An explicit `device` that names no readable block device is an
   `invalid_device` status — the query-conventions grammar for invalid input,
   never a silent widening to a full scan. The exact `smartctl` flag set is
   settled at implementation against the installed smartmontools; the
   behavior contract (JSON, read-only, per-device timeout) is fixed by the
   spec.

   The handler is async and emits per-device progress through the request's
   progress token — the `ctx.report_progress` pattern `scan_runner.py`
   already uses, a no-op when the client requested none. Rationale: the
   device count is the only unbounded loop among the five tools, and a host
   with many slow or hung disks can run for minutes, so the
   query-conventions progress requirement applies. No abort machinery: no
   Portage lock is held and the per-command timeout already bounds each
   step. `get_hardware_info` does not emit progress — its worst case is
   fixed (three commands under the 10-second cap); the line is drawn at
   unbounded iteration.

7. **Network data stays in stdlib territory.** Interface enumeration via
   `socket.if_nameindex`; IPv4 addresses via `ioctl` (`SIOCGIFCONF` and
   friends, through `fcntl`); IPv6 addresses from `/proc/net/if_inet6`;
   routes from `/proc/net/route` and `/proc/net/ipv6_route`; per-interface
   state, MAC, MTU, and statistics from `/sys/class/net/*`; resolver config
   parsed from `/etc/resolv.conf`. No `ip`/`ss` subprocess, no new dependency
   (`pyroute2` and `netifaces` rejected: a new PyPI dependency for what the
   kernel already exposes in stable formats). The ioctl parsing is fiddly —
   that is why every parser is a pure function over fixtures.

8. **OS identity sources are fixed per field**: hostname from
   `socket.gethostname()`; OS release from `/etc/os-release` with
   `/etc/gentoo-release` when present; architecture and running kernel from
   `os.uname()`; kernel command line from `/proc/cmdline`; uptime from
   `/proc/uptime`; load average from `/proc/loadavg`; taint from
   `/proc/sys/kernel/tainted`; modules from `/proc/modules`. The Portage
   profile is read through the typed facade — the same layer
   `portage_environment.py` uses — never by importing `portage` outside it.
   Verified on the reference host: the `portage.config` snapshot exposes
   `profile_path` (the `make.profile` path) and `profiles` (the resolved
   hierarchy, ending at the selected profile); indexing the snapshot for a
   `PROFILE`-style key instead raises `NameError` inside Portage's warning
   path — trap 17 in `docs/portage-api-traps.md` — so the facade reads
   attributes and `.get()` only.

9. **One new module family, flat, following the `file_tools.py` precedent**:
   tool handlers and registration in one module exposing `TOOL_NAMES` and
   `register(server)`, with the parsers as pure functions separated from the
   handlers. Names carry the `get_` prefix like `get_portage_environment`:
   `get_os_info`, `get_hardware_info`, `get_storage_info`,
   `get_storage_smart_info`, `get_network_info`. The tools are registered
   without `ToolAnnotations`, consistent with every existing read-only tool;
   annotations stay scoped to the filesystem read/write split (ADR 0007).

10. **Testing split, per the project's design rule.** Unit tests: parsers fed
    fixture text (`/proc/modules`, `/proc/meminfo`, `/proc/net/route`,
    mountinfo lines, sysfs trees, canned `lspci`/`lsusb`/`dmidecode`/
    `smartctl` output through the fake spawner); no root, no Gentoo, no
    Portage import — the profile read is faked at the facade boundary.
    Integration tests: the existing container suite, where the external
    commands are verified absent (probe) — the degradation path is exercised
    live, and the tools run against the container's real procfs/sysfs. The
    present-command path has no live coverage in this change; that is the
    accepted consequence of not touching the image (see Risks).

11. **Mount usage comes from `os.statvfs` on the mount point** — df
    semantics (size = blocks×frsize, used = (blocks−bfree)×frsize,
    available = bavail×frsize), reported per mount entry in bytes.
    Pseudo-filesystems report what the kernel returns — no filtering (the
    report hides nothing). A `statvfs` failure — a mount point that
    vanished between the mount-table read and the query, or an unreadable
    path — degrades the entry, not the section: the entry carries a
    `usage_error` reason alongside its other fields. Alternatives rejected:
    parsing `df` output (version-dependent, and the data is already one
    syscall away); omitting usage for pseudo-filesystems (hides what the
    kernel reports). Added during implementation review — the original
    scope question was asked and left unresolved; the user confirmed the
    addition.

## Risks / Trade-offs

- [ioctl and procfs parsing is fiddly] → pure functions over fixtures;
  integration tests run the real readers against the container's kernel.
- [`lspci`/`lsusb`/`dmidecode`/`smartctl` output varies across versions] →
  parse defensively; unparseable output degrades to a section failure status
  with a reason (decision 3), never a whole-call failure.
- [`smartctl` can hang on failing devices] → per-device timeout, per-device
  degradation.
- [The present-command path is only fixture-covered in this change] →
  accepted: granting the container the tools or privileges is explicitly
  deferred. When composite-filesystem work returns, the same capability
  question (image contents, `CAP_SYS_ADMIN`, ADR 0011 exception for
  host-global kernel state) gets decided then.
- [An unprivileged server deployment cannot read DMI or SMART] → production
  runs as root (`User=root`); elsewhere the failure status says why.
- [The testing container may lack a Portage profile for the OS report] → the
  container assembles a real tree and has `/etc/portage`; if the profile read
  fails there it degrades through the section-status convention, and the
  integration test asserts the normal path or the documented degradation,
  never a crash.

## Migration Plan

Additive change: new tools, no configuration, no data migration, no
deployment change. Rollback is removing the registration.

## Open Questions

- The exact `smartctl` invocation flags (JSON mode variants across
  smartmontools versions) — settled at implementation; the spec fixes the
  behavior, not the flags.
- Whether the DMI scope grows beyond system/baseboard/bios/memory (e.g.
  processor, cache) — additive, no spec change needed beyond the type list.