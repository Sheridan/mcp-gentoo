"""The host information tools (capability: ``host-information``).

Five read-only tools over the host's own state: ``get_os_info`` (identity,
kernel, liveness), ``get_hardware_info`` (CPU, memory, PCI/USB/DMI
inventory), ``get_storage_info`` (block devices, mounts),
``get_storage_smart_info`` (SMART health, one device or all eligible), and
``get_network_info`` (resolver, per-interface configuration). Every report
section is either data — ``{"status": "ok", "source": ..., ...}`` — or a
status object carrying a human- and LLM-readable reason (design decision
3), so one unreadable file or missing utility never blinds the client to
the rest of the report (query-conventions: tool output hides nothing).

Procfs, sysfs, and configuration files are read directly with the standard
library; external commands (``lspci``, ``lsusb``, ``dmidecode``,
``smartctl``) run read-only through the injectable spawner — the
``repo_sync._spawn``/``portage_files._spawn`` pattern of ADR 0012: fixed
argv, no shell, one timeout. A missing command degrades its section to a
status carrying the providing Gentoo package; absence is never confused
with failure. No tool mutates host state and no result is cached across
calls (spec: read-only, fresh per call).
"""

from __future__ import annotations

import functools
import json
import logging
import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

import anyio
from mcp.server.mcpserver import Context

from mcp_gentoo import (
    host_info_hardware,
    host_info_network,
    host_info_os,
    host_info_smart,
    host_info_storage,
    portage_read,
)

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

OK = "ok"
"""The success status every host-info section reports.

Not a member of :class:`HostInfoStatus`: that set is the *failure* statuses
the tools report, and a success needs no classification (the ``fs_status``
pattern).
"""


class HostInfoStatus(StrEnum):
    """The failure statuses the host information tools report.

    The spec (``host-information``) fixes the vocabulary's anchors —
    ``invalid_device``, and the absence/failure distinction for external
    commands — and each status exists so a degraded section names its cause
    in one token an LLM client can branch on, with the detail in the
    accompanying reason.
    """

    IO_ERROR = "io_error"
    """A procfs, sysfs, or configuration file could not be read."""

    COMMAND_ABSENT = "command_absent"
    """An external command is not installed; the section carries the
    providing Gentoo package as ``suggested_package``."""

    COMMAND_FAILED = "command_failed"
    """An external command ran but failed — non-zero exit, or an unspawnable
    binary (permission); the section carries ``stderr`` when there is any."""

    COMMAND_TIMEOUT = "command_timeout"
    """An external command exceeded ``COMMAND_TIMEOUT_SECONDS``."""

    UNPARSEABLE = "unparseable"
    """A source was readable but its content could not be parsed."""

    INVALID_DEVICE = "invalid_device"
    """The ``device`` parameter names no readable block device."""

    DEVICE_UNSUPPORTED = "device_unsupported"
    """The device exists but does not answer SMART queries."""


COMMAND_PACKAGES: dict[str, str] = {
    "lspci": "sys-apps/pciutils",
    "lsusb": "sys-apps/usbutils",
    "dmidecode": "sys-apps/dmidecode",
    "smartctl": "sys-apps/smartmontools",
}
"""The Gentoo package each external command comes from (spec: a missing
command's status carries the install suggestion)."""

COMMAND_TIMEOUT_SECONDS: int | None = None
"""The per-command timeout, matching the ADR 0012 systemctl budget.

Unset until the entry point bridges ``[timeouts].host_info_command`` at
startup (ADR 0033); :func:`resolve_command_timeout` fails loudly when
unconfigured.
"""


def configure_command_timeout(seconds: int) -> None:
    """Bridge the configured command timeout; called once at startup.

    The loader has already validated the value (positive — the same domain
    call-time enforcement uses), so this only installs it.
    """
    global COMMAND_TIMEOUT_SECONDS
    COMMAND_TIMEOUT_SECONDS = seconds


def resolve_command_timeout() -> int:
    """The configured per-command timeout.

    Raises:
        RuntimeError: When unconfigured — a programming error surfacing as
            a server fault, never as a caller refusal.
    """
    if COMMAND_TIMEOUT_SECONDS is None:
        raise RuntimeError(
            "the host-info command timeout is not configured — the entry "
            "point must bridge [timeouts].host_info_command before serving"
        )
    return COMMAND_TIMEOUT_SECONDS


PROC = Path("/proc")
"""procfs root; module-level so the unit suite can point it at fixtures."""

SYS = Path("/sys")
"""sysfs root; module-level so the unit suite can point it at fixtures."""

ETC = Path("/etc")
"""configuration root; module-level so the unit suite can point it at
fixtures."""


def ok_section(source: str, **data: Any) -> dict[str, Any]:
    """One healthy report section: status, source attribution, and data."""
    return {"status": OK, "source": source, **data}


def status_section(status: str, reason: str, **extra: Any) -> dict[str, Any]:
    """One degraded report section: a failure status and its reason."""
    return {"status": str(status), "reason": reason, **extra}


@dataclass(frozen=True, slots=True)
class CommandOutcome:
    """The transport-level result of one external command invocation.

    Attributes:
        status: :data:`OK` when the command ran to completion (whatever its
            exit code — callers interpret it), or the transport failure
            :class:`HostInfoStatus` (absent, failed to spawn, timed out).
        returncode: The process exit code, or ``None`` when the command
            never ran or never finished.
        stdout: Decoded standard output (empty when the command never ran).
        stderr: Decoded standard error (empty when the command never ran).
        reason: The failure description for a transport-level status.
    """

    status: str
    returncode: int | None = None
    stdout: str = ""
    stderr: str = ""
    reason: str | None = None


def _spawn(command: list[str]) -> subprocess.Popen[bytes]:
    """Spawn *command*, capturing its streams; the unit suite replaces this
    (the ``repo_sync._spawn`` pattern, ADR 0012)."""
    return subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def run_command(command: list[str]) -> CommandOutcome:
    """Run one fixed-argv read-only command under the shared timeout.

    The exit code is *not* interpreted here — the caller decides whether a
    non-zero exit is a failure (``lspci``) or a valid verdict carried in
    stdout (``smartctl``: exit 2 means the health self-assessment failed,
    and the JSON verdict is still on stdout). Transport failures map to
    their statuses: a missing binary is :attr:`HostInfoStatus.COMMAND_ABSENT`
    (never confused with failure), an unspawnable one is
    :attr:`HostInfoStatus.COMMAND_FAILED`, and a hung one is killed and
    reported as :attr:`HostInfoStatus.COMMAND_TIMEOUT`.
    """
    name = command[0]
    try:
        process = _spawn(command)
    except FileNotFoundError:
        return CommandOutcome(
            HostInfoStatus.COMMAND_ABSENT, reason=f"{name} is not installed on this host"
        )
    except OSError as exc:
        return CommandOutcome(
            HostInfoStatus.COMMAND_FAILED, reason=f"could not run {name}: {exc.strerror or exc}"
        )
    try:
        stdout, stderr = process.communicate(timeout=resolve_command_timeout())
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        return CommandOutcome(
            HostInfoStatus.COMMAND_TIMEOUT,
            reason=f"{name} did not finish within {resolve_command_timeout():g} seconds",
        )
    decoded_out = stdout.decode("utf-8", errors="replace")
    decoded_err = stderr.decode("utf-8", errors="replace")
    return CommandOutcome(OK, process.returncode, decoded_out, decoded_err)


def _transport_section(outcome: CommandOutcome, command: list[str]) -> dict[str, Any]:
    """The section for a transport-level command failure, with the install
    suggestion when the command is absent (spec: absence is distinguishable
    from failure and carries the providing package)."""
    section = status_section(outcome.status, outcome.reason or "", command=command[0])
    if outcome.status == HostInfoStatus.COMMAND_ABSENT:
        section["suggested_package"] = COMMAND_PACKAGES[command[0]]
    return section


def command_section(command: list[str], parse: Callable[[str], Any]) -> dict[str, Any]:
    """Run *command* and shape its stdout through *parse* into a section.

    *parse* raises :class:`ValueError` on content it cannot parse; the
    section then reports :attr:`HostInfoStatus.UNPARSEABLE` with the parser's
    reason. A non-zero exit reports
    :attr:`HostInfoStatus.COMMAND_FAILED` with the exit code and ``stderr``.
    """
    outcome = run_command(command)
    if outcome.status != OK:
        return _transport_section(outcome, command)
    if outcome.returncode != 0:
        section = status_section(
            HostInfoStatus.COMMAND_FAILED,
            f"{command[0]} exited with code {outcome.returncode}",
            command=command[0],
        )
        if outcome.stderr:
            section["stderr"] = outcome.stderr
        return section
    try:
        value = parse(outcome.stdout)
    except ValueError as exc:
        return status_section(
            HostInfoStatus.UNPARSEABLE,
            f"could not parse the output of {' '.join(command)}: {exc}",
            command=command[0],
        )
    return ok_section(" ".join(command), value=value)


def read_section(path: Path, parse: Callable[[str], Any] | None = None) -> dict[str, Any]:
    """Read one file into a section; *parse* shapes the content (default:
    the stripped text). Read failures report :attr:`HostInfoStatus.IO_ERROR`
    and parse failures :attr:`HostInfoStatus.UNPARSEABLE` — one unreadable
    file degrades its own section only."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return status_section(
            HostInfoStatus.IO_ERROR, f"could not read {path}: {exc.strerror or exc}"
        )
    if parse is None:
        return ok_section(str(path), value=text.strip())
    try:
        value = parse(text)
    except ValueError as exc:
        return status_section(HostInfoStatus.UNPARSEABLE, f"could not parse {path}: {exc}")
    return ok_section(str(path), value=value)


def collect_section(source: str, collect: Callable[[], Any]) -> dict[str, Any]:
    """Run a collector into a section: its ``OSError`` becomes
    :attr:`HostInfoStatus.IO_ERROR`, its ``ValueError``
    :attr:`HostInfoStatus.UNPARSEABLE`, and its return value the data."""
    try:
        return ok_section(source, value=collect())
    except OSError as exc:
        return status_section(
            HostInfoStatus.IO_ERROR, f"could not read {source}: {exc.strerror or exc}"
        )
    except ValueError as exc:
        return status_section(HostInfoStatus.UNPARSEABLE, f"could not parse {source}: {exc}")


def _portage_profile_section() -> dict[str, Any]:
    """The selected Portage profile through the typed facade (ADR 0003);
    any facade failure degrades this section, never the report."""
    try:
        profile = portage_read.get_selected_profile()
    except Exception as exc:
        # The facade sits over untyped Portage internals; any failure there
        # degrades this section, never the report (design decision 3).
        return status_section(HostInfoStatus.IO_ERROR, f"could not read the Portage profile: {exc}")
    return ok_section("portage settings (selected profile)", value=profile)


def handle_get_os_info() -> dict[str, Any]:
    """Report the host's identity, kernel, and liveness state.

    Read only: nothing on the host is modified, and every call re-reads the
    sources — a change shows up on the next call.

    Returns:
        A JSON-compatible dict of sections. ``hostname``, ``architecture``,
        and ``kernel`` carry the runtime-environment values from
        ``os.uname()`` — inside a container those are the container's, which
        is the expected, successful result (spec: reports reflect the
        server's runtime environment). ``os_release`` carries the parsed
        ``/etc/os-release`` fields plus ``gentoo_release`` (the text of
        ``/etc/gentoo-release``, null when absent or unreadable).
        ``portage_profile`` carries the selected profile from the Portage
        settings. ``kernel_cmdline``, ``uptime`` (seconds), ``load_average``
        (``1m``/``5m``/``15m``), and ``taint`` (the raw kernel taint value,
        0 when clean) come from their procfs files. ``modules`` lists every
        loaded kernel module with ``name``, ``size_bytes``, and ``used_by``
        (the usage count, or null when the column carries no count). Every
        section is data or a status object with the reason.
    """
    uname = os.uname()
    return {
        "hostname": ok_section("kernel hostname (os.uname)", value=uname.nodename),
        "os_release": collect_section(
            str(ETC / "os-release"),
            functools.partial(host_info_os.collect_os_release, ETC),
        ),
        "portage_profile": _portage_profile_section(),
        "architecture": ok_section("os.uname()", value=uname.machine),
        "kernel": ok_section("os.uname()", value=uname.release),
        "kernel_cmdline": read_section(PROC / "cmdline"),
        "uptime": read_section(PROC / "uptime", host_info_os.parse_uptime),
        "load_average": read_section(PROC / "loadavg", host_info_os.parse_loadavg),
        "taint": read_section(PROC / "sys/kernel/tainted", host_info_os.parse_taint),
        "modules": read_section(PROC / "modules", host_info_os.parse_modules),
    }


async def handle_get_hardware_info() -> dict[str, Any]:
    """Report the host's CPU, memory, and device inventory.

    Read only: nothing on the host is modified, and every call re-reads the
    sources. The ``cpu`` section (model, topology, caches, NUMA layout,
    flags, virtualization detection) and the ``memory``/``swap`` totals
    (bytes; ``used`` follows the ``free(1)`` accounting) are parsed from
    procfs and sysfs — no external command runs for them. The ``pci`` and
    ``usb`` sections carry the detailed ``lspci -v`` and ``lsusb -v``
    listings, and ``dmi`` the SMBIOS records of the system, baseboard, BIOS,
    and memory types — each read-only, fixed-argv, and under the shared
    timeout; a missing or failing command degrades its own section to a
    status (with the providing package to install) and never fails the
    call.
    """
    cpu = collect_section(
        f"{PROC / 'cpuinfo'} + {SYS / 'devices/system/cpu'}",
        functools.partial(host_info_hardware.collect_cpu, PROC, SYS),
    )
    memory = collect_section(
        str(PROC / "meminfo"),
        functools.partial(host_info_hardware.collect_memory, PROC),
    )
    pci = await anyio.to_thread.run_sync(
        functools.partial(command_section, ["lspci", "-v"], host_info_hardware.parse_lspci_verbose)
    )
    usb = await anyio.to_thread.run_sync(
        functools.partial(command_section, ["lsusb", "-v"], host_info_hardware.parse_lsusb_verbose)
    )
    dmi = await anyio.to_thread.run_sync(
        functools.partial(command_section, ["dmidecode"], host_info_hardware.parse_dmidecode)
    )
    return {"cpu": cpu, "memory": memory, "pci": pci, "usb": usb, "dmi": dmi}


def handle_get_storage_info() -> dict[str, Any]:
    """Report the host's block devices and mount points.

    Read only: nothing on the host is modified, and every call re-reads the
    sources. ``block_devices`` lists every block device with its ``model``
    (null when the kernel exposes none, e.g. loop devices), ``capacity_bytes``,
    and its ``partitions`` (name and capacity each — the parent/child
    hierarchy). ``mounts`` lists every mount point with its ``fstype``, its
    raw ``source``, and its ``usage`` — total, used, and available bytes as
    the kernel reports them (``df`` semantics); a mount point whose usage
    cannot be read carries a ``usage_error`` with the reason instead, and
    its other fields still return. ``server`` carries the server address
    parsed from the mount source for NFS and CIFS mounts and is null
    otherwise. Composite filesystem composition (RAID, btrfs, ZFS, LVM,
    dm-crypt specifics) is out of scope of this capability (proposal:
    deferred).
    """
    return {
        "block_devices": collect_section(
            str(SYS / "block"),
            functools.partial(host_info_storage.collect_block_devices, SYS),
        ),
        "mounts": collect_section(
            str(PROC / "self/mountinfo"),
            functools.partial(host_info_storage.collect_mounts, PROC),
        ),
    }


def smart_device_section(device: str) -> dict[str, Any]:
    """The per-device SMART result for *device* (a ``/dev/...`` path).

    ``smartctl -j -H`` is the read-only health query (no self-test, no
    write subcommand — spec: SMART queries never change device state). The
    JSON verdict is parsed whatever the exit code: exit 2 with a
    ``smart_status`` is a *failed* health result, not a command failure; a
    payload carrying only ``smartctl.messages`` is the unsupported-device
    case (verified against smartmontools 7.5). Transport failures degrade
    this device's entry only.
    """
    command = ["smartctl", "-j", "-H", device]
    outcome = run_command(command)
    if outcome.status != OK:
        return {"device": device, **_transport_section(outcome, command)}
    try:
        payload: Any = json.loads(outcome.stdout)
    except ValueError as exc:
        if outcome.returncode not in (None, 0):
            section = status_section(
                HostInfoStatus.COMMAND_FAILED,
                f"smartctl exited with code {outcome.returncode} and produced no parsable JSON",
                command="smartctl",
            )
            if outcome.stderr:
                section["stderr"] = outcome.stderr
            return {"device": device, **section}
        return {
            "device": device,
            **status_section(
                HostInfoStatus.UNPARSEABLE,
                f"could not parse the smartctl output: {exc}",
                command="smartctl",
            ),
        }
    if not isinstance(payload, dict):
        return {
            "device": device,
            **status_section(
                HostInfoStatus.UNPARSEABLE,
                "the smartctl output is not a JSON object",
                command="smartctl",
            ),
        }
    verdict = host_info_smart.health_from_payload(payload)
    if verdict is not None:
        health, smart_status = verdict
        section = ok_section(" ".join(command), health=health, smart_status=smart_status)
        device_info = payload.get("device")
        if isinstance(device_info, dict) and isinstance(device_info.get("protocol"), str):
            section["protocol"] = device_info["protocol"]
        return {"device": device, **section}
    reason = host_info_smart.unsupported_reason(payload)
    if reason is not None:
        return {
            "device": device,
            **status_section(HostInfoStatus.DEVICE_UNSUPPORTED, reason, command="smartctl"),
        }
    section = status_section(
        HostInfoStatus.COMMAND_FAILED,
        f"smartctl output carries no SMART verdict (exit code {outcome.returncode})",
        command="smartctl",
    )
    if outcome.stderr:
        section["stderr"] = outcome.stderr
    return {"device": device, **section}


async def handle_get_storage_smart_info(
    device: str | None = None, *, ctx: Context
) -> dict[str, Any]:
    """Report SMART health for block devices.

    Read only: the tool issues ``smartctl -j -H`` health queries and nothing
    else — no self-tests, no state-changing commands — and every call
    re-queries the devices.

    Args:
        device: An optional block device — ``sda``, ``/dev/sda``, or a
            partition name. When omitted, every eligible whole-disk block
            device is queried (partitions and synthetic devices — loop,
            device-mapper, zram, ram, md — are not candidates). When given,
            only that device is queried; a value naming no readable block
            device is reported as an ``invalid_device`` status with a reason
            and never widened to a full scan (query-conventions).

    Returns:
        A JSON-compatible dict with ``devices`` — one entry per queried
        device carrying ``device`` plus its result: an ``ok`` section with
        ``health`` ("passed"/"failed"), the raw ``smart_status`` verdict, and
        the ``protocol`` when the payload names one; or a failure status with
        the reason — ``device_unsupported`` when the device does not answer
        SMART queries, ``command_absent`` with ``suggested_package`` when
        ``smartctl`` is not installed, ``command_timeout``, or
        ``command_failed``. When the request carries a progress token,
        progress is reported per device (query-conventions: long-running
        tools signal progress; a no-op without a token).
    """
    targets, invalid_reason = host_info_smart.resolve_devices(device, SYS)
    if invalid_reason is not None:
        return status_section(HostInfoStatus.INVALID_DEVICE, invalid_reason, device=device)
    total = len(targets)
    entries: list[dict[str, Any]] = []
    for index, target in enumerate(targets):
        await ctx.report_progress(index, total if total else None, f"querying {target}")
        entries.append(
            await anyio.to_thread.run_sync(functools.partial(smart_device_section, target))
        )
    await ctx.report_progress(total, total if total else None, "SMART queries finished")
    logger.debug("reported SMART health for %s device(s)", total)
    return {"devices": entries}


def handle_get_network_info() -> dict[str, Any]:
    """Report the host's resolver configuration and network interfaces.

    Read only: every value is local configuration — the tool probes no
    reachability of any address (spec: no connectivity checks). ``resolver``
    carries the nameservers, search domains, and options parsed from
    ``/etc/resolv.conf``. ``interfaces`` lists every interface of the
    server's network namespace with its operational state, MAC address, MTU,
    rx/tx statistics, IPv4 and IPv6 addresses — every address the kernel
    reports for the interface, primary and secondary alike — and the
    IPv4/IPv6 routing-table entries
    belonging to it (destination, prefix length, gateway, metric, and the
    raw kernel flags). Inside a container these are the container's
    interfaces — the expected, successful result.
    """
    return {
        "resolver": collect_section(
            str(ETC / "resolv.conf"),
            functools.partial(host_info_network.collect_resolver, ETC),
        ),
        "interfaces": collect_section(
            f"{SYS / 'class/net'} + {PROC / 'net'}",
            functools.partial(host_info_network.collect_interfaces, SYS, PROC),
        ),
    }


_TOOL_HANDLERS: tuple[tuple[str, Callable[..., Any]], ...] = (
    ("get_os_info", handle_get_os_info),
    ("get_hardware_info", handle_get_hardware_info),
    ("get_storage_info", handle_get_storage_info),
    ("get_storage_smart_info", handle_get_storage_smart_info),
    ("get_network_info", handle_get_network_info),
)
"""Each tool's client-facing name and handler.

The names follow the ``get_*`` convention of ``get_portage_environment``;
the handler's docstring is what MCP clients see as the description, so the
name carries the capability. The tools carry no ``ToolAnnotations``: like
every existing read-only tool outside the filesystem capability, they need
no read/write-split signalling (design decision 9).
"""

TOOL_NAMES: tuple[str, ...] = tuple(name for name, _ in _TOOL_HANDLERS)
"""The MCP tool names clients see."""


def register(server: MCPServer[None]) -> None:
    """Register the five host information tools on *server*.

    No description string is passed: the SDK takes each handler's
    docstring, which keeps the client-facing description and the API
    reference in sync by construction.
    """
    for name, handler in _TOOL_HANDLERS:
        server.add_tool(handler, name=name)
        logger.debug("registered tool %s", name)
