"""Parsers and collectors for the hardware report sections
(capability: ``host-information``).

The CPU and memory facts are parsed from procfs and sysfs only — the spec
forbids external commands for them — at lscpu-level detail: model,
topology, caches, NUMA layout, flags, and virtualization detection. The
inventory parsers shape the read-only ``lspci -v``, ``lsusb -v``, and
``dmidecode`` outputs that run through the injectable spawner in
:mod:`mcp_gentoo.host_info` (ADR 0012 pattern).

Every parser is a pure function over text and raises :class:`ValueError`
with a readable reason on content it cannot shape; collectors propagate
``OSError`` so the section mapping reports it. Collectors take injectable
roots so the unit suite runs on ``tmp_path`` fixtures.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

DMI_TYPES = frozenset({0, 1, 2, 16, 17})
"""The SMBIOS record types the DMI section reports: BIOS (0), System (1),
Base Board (2), Memory Array (16), Memory Device (17) — the design's
system/baseboard/bios/memory scope (decision 5)."""

_LSPCI_DEVICE = re.compile(r"^(?P<slot>\S+)\s+(?P<rest>\S.*)$")
_USB_DEVICE = re.compile(
    r"^Bus (?P<bus>\d+) Device (?P<device>\d+): ID (?P<id>[0-9a-f]{4}:[0-9a-f]{4})"
    r"(?:\s+(?P<names>.*))?$"
)
_DMI_RECORD = re.compile(r"^Handle (?P<handle>0x[0-9a-f]+), DMI type (?P<type>\d+), \d+ bytes$")
_CPU_DIR = re.compile(r"cpu\d+")
_NUMA_DIR = re.compile(r"node\d+")


def collect_cpu(proc: Path, sys: Path) -> dict[str, Any]:
    """The CPU section data: procfs/cpuinfo facts plus the sysfs topology.

    Reads ``<proc>/cpuinfo`` and walks ``<sys>/devices/system/cpu``: the
    per-CPU topology (package, core, thread siblings), the cache indices,
    and the cpufreq limits of the first CPU; the NUMA layout comes from
    ``<sys>/devices/system/node``. Virtualization detection is the
    ``hypervisor`` CPUID flag in the processor's flag list.
    """
    cpuinfo = parse_cpuinfo((proc / "cpuinfo").read_text(encoding="utf-8"))
    cpu_root = sys / "devices/system/cpu"
    cpu_dirs = _cpu_dirs(cpu_root)
    section: dict[str, Any] = {**cpuinfo, **_collect_topology(cpu_dirs)}
    section["caches"] = _collect_caches(cpu_dirs)
    section["numa_nodes"] = _collect_numa(sys / "devices/system/node")
    section["cpufreq"] = _collect_cpufreq(cpu_dirs[0])
    online = _read_text_or_none(cpu_root / "online")
    if online is not None:
        section["online_cpus"] = online
    return section


def parse_cpuinfo(text: str) -> dict[str, Any]:
    """The static CPU facts of ``/proc/cpuinfo``: model, vendor, family,
    model number, stepping, microcode, flags, and the bug list.

    The first occurrence of each key wins (the processors report the same
    static fields); flag and bug lists are split on whitespace. Content
    without any processor field is an ``unparseable`` reason.
    """
    fields: dict[str, str] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        if key and key != "processor" and key not in fields:
            fields[key] = value.strip()
    if not fields:
        raise ValueError("no processor fields found")
    return {
        "model_name": fields.get("model name"),
        "vendor_id": fields.get("vendor_id"),
        "cpu_family": _int_or_none(fields.get("cpu family")),
        "cpu_model": _int_or_none(fields.get("model")),
        "stepping": _int_or_none(fields.get("stepping")),
        "microcode": fields.get("microcode"),
        "flags": fields.get("flags", "").split(),
        "bugs": fields.get("bugs", "").split(),
        "hypervisor": "hypervisor" in fields.get("flags", "").split(),
    }


def collect_memory(proc: Path) -> dict[str, Any]:
    """The memory and swap totals of ``/proc/meminfo``, in bytes.

    ``used`` follows the ``free(1)`` accounting — total minus free,
    buffers, and cache (``Cached`` plus ``SReclaimable``) — clamped at
    zero; swap ``used`` is total minus free. The meminfo values are
    kilobytes and are converted.
    """
    values = parse_meminfo((proc / "meminfo").read_text(encoding="utf-8"))
    total = values["MemTotal"] * 1024
    free = values["MemFree"] * 1024
    buffers = values["Buffers"] * 1024
    cache = (values["Cached"] + values.get("SReclaimable", 0)) * 1024
    swap_total = values["SwapTotal"] * 1024
    swap_free = values["SwapFree"] * 1024
    return {
        "memory": {
            "total_bytes": total,
            "used_bytes": max(0, total - free - buffers - cache),
            "free_bytes": free,
            "cache_bytes": cache,
        },
        "swap": {
            "total_bytes": swap_total,
            "used_bytes": max(0, swap_total - swap_free),
            "free_bytes": swap_free,
        },
    }


_MEMINFO_REQUIRED = ("MemTotal", "MemFree", "Buffers", "Cached", "SwapTotal", "SwapFree")


def parse_meminfo(text: str) -> dict[str, int]:
    """The ``Key: value`` fields of ``/proc/meminfo`` as integers (kB).

    Non-numeric lines are skipped; a missing required field is an
    ``unparseable`` reason naming the fields.
    """
    values: dict[str, int] = {}
    for line in text.splitlines():
        key, separator, rest = line.partition(":")
        if not separator:
            continue
        tokens = rest.split()
        if not tokens:
            continue
        try:
            values[key.strip()] = int(tokens[0])
        except ValueError:
            continue
    missing = [name for name in _MEMINFO_REQUIRED if name not in values]
    if missing:
        raise ValueError(f"meminfo is missing required fields: {', '.join(missing)}")
    return values


def parse_lspci_verbose(text: str) -> list[dict[str, Any]]:
    """Shape ``lspci -v`` output into device entries.

    A device starts at column zero (``slot class: names``); the
    indented lines that follow are kept verbatim (right-stripped) under
    ``details`` — the verbose payload includes capability blocks whose
    internal structure varies between versions, and the report hides
    nothing. Output without a single device line is an ``unparseable``
    reason.
    """
    devices: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line in text.splitlines():
        if not line.strip():
            continue
        if line[0] not in " \t":
            match = _LSPCI_DEVICE.match(line)
            if match is None:
                raise ValueError(f"malformed lspci device line: {line!r}")
            klass, separator, names = match["rest"].partition(":")
            if not separator:
                raise ValueError(f"lspci device line without a class separator: {line!r}")
            current = {
                "slot": match["slot"],
                "class": klass.strip(),
                "names": names.strip(),
                "details": [],
            }
            devices.append(current)
        elif current is None:
            raise ValueError(f"lspci detail line before any device: {line!r}")
        else:
            current["details"].append(line.rstrip())
    if not devices and text.strip():
        raise ValueError("no lspci devices found in the output")
    return devices


def parse_lsusb_verbose(text: str) -> list[dict[str, Any]]:
    """Shape ``lsusb -v`` output into device entries.

    A device starts with its ``Bus NNN Device NNN: ID vvvv:pppp`` header;
    the descriptor payload that follows is kept verbatim (right-stripped,
    indentation preserved) under ``details``. Content before the first
    header is an ``unparseable`` reason.
    """
    devices: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line in text.splitlines():
        if not line.strip():
            continue
        match = _USB_DEVICE.match(line)
        if match is not None:
            current = {
                "bus": int(match["bus"]),
                "device": int(match["device"]),
                "id": match["id"],
                "names": (match["names"] or "").strip(),
                "details": [],
            }
            devices.append(current)
        elif current is None:
            raise ValueError(f"lsusb content before any device header: {line!r}")
        else:
            current["details"].append(line.rstrip())
    if not devices and text.strip():
        raise ValueError("no lsusb devices found in the output")
    return devices


def parse_dmidecode(text: str) -> list[dict[str, Any]]:
    """Shape ``dmidecode`` output into the report's record types.

    A record starts at its ``Handle ...`` line; the next column-zero line
    is the record's type name; tab-indented ``Key: value`` lines become
    fields, and deeper-indented continuation lines append to the previous
    field (converting it to a list). Records outside :data:`DMI_TYPES`
    are dropped — the scope decision of design decision 5 — while the
    tool's header noise is ignored. Output without a single in-scope
    record is an ``unparseable`` reason, not silence.
    """
    records: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    last_key: str | None = None
    awaiting_name = False
    for line in text.splitlines():
        match = _DMI_RECORD.match(line)
        if match is not None:
            current = {
                "handle": match["handle"],
                "dmi_type": int(match["type"]),
                "type_name": None,
                "fields": {},
            }
            records.append(current)
            last_key = None
            awaiting_name = True
            continue
        if current is None:
            continue  # header noise before the first record
        if awaiting_name:
            if line and line[0] not in " \t":
                current["type_name"] = line.strip()
                awaiting_name = False
            continue
        if line and line[0] not in " \t":
            current = None  # column-zero text ends the record (trailing notes)
            last_key = None
            continue
        stripped = line.strip()
        if not stripped:
            continue
        indent = len(line) - len(line.lstrip("\t"))
        fields: dict[str, Any] = current["fields"]
        if indent >= 2 and last_key is not None:
            value = fields[last_key]
            if isinstance(value, list):
                value.append(stripped)
            else:
                fields[last_key] = [value, stripped] if value else [stripped]
            continue
        key, separator, value = stripped.partition(":")
        if not separator:
            raise ValueError(f"malformed DMI field line: {line!r}")
        key = key.strip()
        value = value.strip()
        if key in fields:
            existing = fields[key]
            if isinstance(existing, list):
                existing.append(value)
            else:
                fields[key] = [existing, value]
        else:
            fields[key] = value
        last_key = key
    kept = [record for record in records if record["dmi_type"] in DMI_TYPES]
    if not kept and text.strip():
        raise ValueError("no in-scope DMI records found in the output")
    return kept


def _cpu_dirs(cpu_root: Path) -> list[Path]:
    """The ``cpuN`` directories of the sysfs CPU tree, sorted by number."""
    cpu_dirs = sorted(
        (path for path in cpu_root.iterdir() if path.is_dir() and _CPU_DIR.fullmatch(path.name)),
        key=lambda path: int(path.name[3:]),
    )
    if not cpu_dirs:
        raise ValueError(f"no cpuN directories under {cpu_root}")
    return cpu_dirs


def _collect_topology(cpu_dirs: list[Path]) -> dict[str, Any]:
    """Topology from the per-CPU ``topology`` files: the cpu count, the
    sockets and cores they form, and the thread siblings per core. An
    unreadable topology file is skipped — the counts reflect the CPUs the
    kernel does describe."""
    packages: set[int] = set()
    cores: set[tuple[int, int]] = set()
    threads_per_core: int | None = None
    for cpu_dir in cpu_dirs:
        topology = cpu_dir / "topology"
        package = _read_int(topology / "physical_package_id")
        core = _read_int(topology / "core_id")
        if package is not None:
            packages.add(package)
            if core is not None:
                cores.add((package, core))
        if threads_per_core is None:
            siblings = _read_text_or_none(topology / "thread_siblings_list")
            if siblings:
                threads_per_core = len([token for token in siblings.split(",") if token])
    section: dict[str, Any] = {"cpu_count": len(cpu_dirs)}
    if packages:
        section["sockets"] = len(packages)
        if cores:
            section["cores_per_socket"] = len(cores) // len(packages)
    if threads_per_core is not None:
        section["threads_per_core"] = threads_per_core
    return section


def _collect_caches(cpu_dirs: list[Path]) -> list[dict[str, Any]]:
    """The cache hierarchy: every ``cache/index*`` directory of every CPU,
    deduplicated by (level, type, size, sharing list) — SMT siblings and
    sockets repeat the same caches — sorted by level."""
    caches: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for cpu_dir in cpu_dirs:
        cache_root = cpu_dir / "cache"
        if not cache_root.is_dir():
            continue
        for index_dir in sorted(cache_root.iterdir()):
            if not index_dir.is_dir() or not index_dir.name.startswith("index"):
                continue
            entry = {
                "level": _read_int(index_dir / "level"),
                "type": _read_text_or_none(index_dir / "type"),
                "size": _read_text_or_none(index_dir / "size"),
                "shared_cpu_list": _read_text_or_none(index_dir / "shared_cpu_list"),
            }
            key = (entry["level"], entry["type"], entry["size"], entry["shared_cpu_list"])
            if key in seen:
                continue
            seen.add(key)
            caches.append(entry)
    caches.sort(
        key=lambda entry: (entry["level"] if entry["level"] is not None else 0, str(entry["type"]))
    )
    return caches


def _collect_numa(node_root: Path) -> list[dict[str, Any]]:
    """The NUMA layout: each ``nodeN`` directory with its cpu list."""
    nodes: list[dict[str, Any]] = []
    if not node_root.is_dir():
        return nodes
    for node_dir in sorted(node_root.iterdir()):
        if node_dir.is_dir() and _NUMA_DIR.fullmatch(node_dir.name):
            nodes.append(
                {"node": int(node_dir.name[4:]), "cpus": _read_text_or_none(node_dir / "cpulist")}
            )
    nodes.sort(key=lambda entry: entry["node"])
    return nodes


def _collect_cpufreq(cpu_dir: Path) -> dict[str, Any] | None:
    """The frequency limits of the first CPU in MHz when the kernel
    exposes a ``cpufreq`` directory; ``None`` when there is none (the
    platform reports no frequencies — an honest null, not an error)."""
    freq_root = cpu_dir / "cpufreq"
    if not freq_root.is_dir():
        return None

    def _mhz(name: str) -> float | None:
        kilohertz = _read_int(freq_root / name)
        return kilohertz / 1000 if kilohertz is not None else None

    return {
        "min_mhz": _mhz("cpuinfo_min_freq"),
        "max_mhz": _mhz("cpuinfo_max_freq"),
        "cur_mhz": _mhz("scaling_cur_freq"),
    }


def _int_or_none(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _read_int(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _read_text_or_none(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
