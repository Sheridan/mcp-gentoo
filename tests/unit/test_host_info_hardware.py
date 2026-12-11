"""Unit tests for the hardware report sections (add-host-information tasks
3.1-3.4).

Fixtures are trimmed real host formats: the reference machine's cpuinfo
block, meminfo fields, ``lspci -v`` and ``lsusb -v`` output, and a
``dmidecode`` dump with in-scope and out-of-scope records. The handler
test pins the spec's two contracts that span modules: the CPU and memory
sections spawn no external command, and a missing inventory command
degrades only its own section — with the providing package to install.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from mcp_gentoo import host_info, host_info_hardware

CPUINFO = """processor\t: 0
vendor_id\t: GenuineIntel
cpu family\t: 6
model\t\t: 167
model name\t: 11th Gen Intel(R) Core(TM) i9-11900KF @ 3.50GHz
stepping\t: 1
microcode\t: 0x66
cpu MHz\t\t: 4791.625
cache size\t: 16384 KB
physical id\t: 0
siblings\t: 16
core id\t\t: 0
cpu cores\t: 8
flags\t\t: fpu vme de avx2 ssse3
bugs\t\t: spectre_v1 spectre_v2
"""

CPUINFO_HYPERVISOR = CPUINFO.replace(
    "flags\t\t: fpu vme de avx2 ssse3", "flags\t\t: fpu vme hypervisor avx2"
)

MEMINFO = """MemTotal:       32768000 kB
MemFree:         4096000 kB
MemAvailable:   24000000 kB
Buffers:          512000 kB
Cached:         16000000 kB
SwapCached:            0 kB
Active:          8000000 kB
SReclaimable:     300000 kB
SwapTotal:       8000000 kB
SwapFree:        6000000 kB
"""

LSPCI = """00:00.0 Host bridge: Intel Corporation Device 4c43 (rev 01)
\tSubsystem: ASRock Incorporation Device 4c43
\tFlags: bus master, fast devsel, latency 0
\tKernel driver in use: icl_uncore

00:01.0 PCI bridge: Intel Corporation Device 4c01 (rev 01) (prog-if 00 [Normal decode])
\tSubsystem: ASRock Incorporation Device 4c01
\tFlags: bus master, fast devsel, latency 0, IRQ 120
\tCapabilities: <access denied>
"""

LSUSB = """Bus 001 Device 002: ID 046d:c52f Logitech, Inc. Unifying Receiver
Device Descriptor:
  bLength                18
  idVendor           0x046d Logitech, Inc.
  idProduct          0xc52f Unifying Receiver

Bus 001 Device 001: ID 1d6b:0002 Linux Foundation 2.0 root hub
Couldn't open device, some information will be missing
Device Descriptor:
  bLength                18
"""

DMIDECODE = """# dmidecode 3.7
Getting SMBIOS data from sysfs.
SMBIOS 3.3.0 present.
Table at 0x9BD61000.

Handle 0x0000, DMI type 0, 26 bytes
Platform Firmware Information
\tVendor: American Megatrends International, LLC.
\tVersion: P2.10
\tCharacteristics:
\t\tPCI is supported
\t\tUEFI is supported

Handle 0x0001, DMI type 1, 27 bytes
System Information
\tManufacturer: To Be Filled By O.E.M.
\tProduct Name: Z590 Steel Legend

Handle 0x0002, DMI type 2, 15 bytes
Base Board Information
\tManufacturer: ASRock Incorporation

Handle 0x0003, DMI type 4, 48 bytes
Processor Information
\tFamily: Other

Handle 0x0017, DMI type 17, 92 bytes
Memory Device
\tArray Handle: 0x0011
\tSize: 32 GiB
\tLocator: Controller0-ChannelA-DIMM0
\tType: DDR4

If you fix any of the issues dmidecode warns about, rerun it.
"""


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _cpu_tree(root: Path) -> None:
    """A two-CPU sysfs tree: one socket, two cores, two threads each."""
    cpu_root = root / "devices/system/cpu"
    _write(cpu_root / "online", "0-1\n")
    for index in (0, 1):
        cpu = cpu_root / f"cpu{index}"
        _write(cpu / "topology/physical_package_id", "0\n")
        _write(cpu / "topology/core_id", str(index) + "\n")
        _write(cpu / "topology/thread_siblings_list", f"{index},{index + 2}\n")
        _write(cpu / "cache/index0/level", "1\n")
        _write(cpu / "cache/index0/type", "Data\n")
        _write(cpu / "cache/index0/size", "48K\n")
        _write(cpu / "cache/index0/shared_cpu_list", f"{index},{index + 2}\n")
        _write(cpu / "cache/index1/level", "3\n")
        _write(cpu / "cache/index1/type", "Unified\n")
        _write(cpu / "cache/index1/size", "16384K\n")
        _write(cpu / "cache/index1/shared_cpu_list", "0-3\n")
    _write(cpu_root / "cpu0/cpufreq/cpuinfo_min_freq", "800000\n")
    _write(cpu_root / "cpu0/cpufreq/cpuinfo_max_freq", "5100000\n")
    _write(cpu_root / "cpu0/cpufreq/scaling_cur_freq", "4070000\n")
    _write(root / "devices/system/node/node0/cpulist", "0-3\n")


def test_parse_cpuinfo_reads_the_static_facts() -> None:
    facts = host_info_hardware.parse_cpuinfo(CPUINFO)
    assert facts["model_name"] == "11th Gen Intel(R) Core(TM) i9-11900KF @ 3.50GHz"
    assert facts["vendor_id"] == "GenuineIntel"
    assert facts["cpu_family"] == 6
    assert facts["cpu_model"] == 167
    assert facts["stepping"] == 1
    assert facts["microcode"] == "0x66"
    assert "avx2" in facts["flags"]
    assert facts["bugs"] == ["spectre_v1", "spectre_v2"]
    assert facts["hypervisor"] is False


def test_the_hypervisor_flag_detects_virtualization() -> None:
    assert host_info_hardware.parse_cpuinfo(CPUINFO_HYPERVISOR)["hypervisor"] is True


def test_parse_cpuinfo_without_fields_is_unparseable() -> None:
    with pytest.raises(ValueError, match="no processor fields"):
        host_info_hardware.parse_cpuinfo("\n\n")


def test_collect_cpu_reads_topology_caches_numa_and_freq(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    sys = tmp_path / "sys"
    _write(proc / "cpuinfo", CPUINFO)
    _cpu_tree(sys)
    cpu = host_info_hardware.collect_cpu(proc, sys)
    assert cpu["cpu_count"] == 2
    assert cpu["sockets"] == 1
    assert cpu["cores_per_socket"] == 2
    assert cpu["threads_per_core"] == 2
    assert cpu["online_cpus"] == "0-1"
    assert cpu["model_name"].startswith("11th Gen")
    levels = {(entry["level"], entry["type"]) for entry in cpu["caches"]}
    assert levels == {(1, "Data"), (3, "Unified")}
    assert cpu["numa_nodes"] == [{"node": 0, "cpus": "0-3"}]
    assert cpu["cpufreq"] == {"min_mhz": 800.0, "max_mhz": 5100.0, "cur_mhz": 4070.0}


def test_collect_cpu_without_cpufreq_reports_null(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    sys = tmp_path / "sys"
    _write(proc / "cpuinfo", CPUINFO)
    _cpu_tree(sys)
    for name in ("cpuinfo_min_freq", "cpuinfo_max_freq", "scaling_cur_freq"):
        (sys / f"devices/system/cpu/cpu0/cpufreq/{name}").unlink()
    cpu = host_info_hardware.collect_cpu(proc, sys)
    assert cpu["cpufreq"] == {"min_mhz": None, "max_mhz": None, "cur_mhz": None}


def test_collect_memory_computes_bytes_with_free_accounting(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    _write(proc / "meminfo", MEMINFO)
    memory = host_info_hardware.collect_memory(proc)
    assert memory["memory"]["total_bytes"] == 32768000 * 1024
    assert memory["memory"]["free_bytes"] == 4096000 * 1024
    # cache = Cached + SReclaimable; used = total - free - buffers - cache
    assert memory["memory"]["cache_bytes"] == (16000000 + 300000) * 1024
    assert memory["memory"]["used_bytes"] == (32768000 - 4096000 - 512000 - 16300000) * 1024
    assert memory["swap"]["total_bytes"] == 8000000 * 1024
    assert memory["swap"]["used_bytes"] == 2000000 * 1024
    assert memory["swap"]["free_bytes"] == 6000000 * 1024


def test_parse_meminfo_names_missing_required_fields() -> None:
    with pytest.raises(ValueError, match="MemTotal"):
        host_info_hardware.parse_meminfo("MemFree: 100 kB\n")


def test_parse_lspci_verbose_shapes_devices_and_details() -> None:
    devices = host_info_hardware.parse_lspci_verbose(LSPCI)
    assert len(devices) == 2
    first = devices[0]
    assert first["slot"] == "00:00.0"
    assert first["class"] == "Host bridge"
    assert first["names"] == "Intel Corporation Device 4c43 (rev 01)"
    assert first["details"] == [
        "\tSubsystem: ASRock Incorporation Device 4c43",
        "\tFlags: bus master, fast devsel, latency 0",
        "\tKernel driver in use: icl_uncore",
    ]


def test_parse_lspci_verbose_rejects_garbage() -> None:
    with pytest.raises(ValueError):
        host_info_hardware.parse_lspci_verbose("total garbage\nmore garbage\n")
    with pytest.raises(ValueError, match="before any device"):
        host_info_hardware.parse_lspci_verbose("\tindented detail first\n")


def test_parse_lsusb_verbose_keeps_the_descriptor_payload() -> None:
    devices = host_info_hardware.parse_lsusb_verbose(LSUSB)
    assert len(devices) == 2
    assert devices[0]["bus"] == 1
    assert devices[0]["device"] == 2
    assert devices[0]["id"] == "046d:c52f"
    assert devices[0]["names"] == "Logitech, Inc. Unifying Receiver"
    assert devices[1]["details"][0] == "Couldn't open device, some information will be missing"


def test_parse_lsusb_verbose_rejects_content_before_headers() -> None:
    with pytest.raises(ValueError, match="before any device header"):
        host_info_hardware.parse_lsusb_verbose("stray line\n")


def test_parse_dmidecode_filters_to_the_reported_types() -> None:
    records = host_info_hardware.parse_dmidecode(DMIDECODE)
    assert [(record["dmi_type"], record["type_name"]) for record in records] == [
        (0, "Platform Firmware Information"),
        (1, "System Information"),
        (2, "Base Board Information"),
        (17, "Memory Device"),
    ]


def test_parse_dmidecode_reads_fields_and_continuations() -> None:
    records = host_info_hardware.parse_dmidecode(DMIDECODE)
    system = records[1]
    assert system["handle"] == "0x0001"
    assert system["fields"]["Manufacturer"] == "To Be Filled By O.E.M."
    bios = records[0]
    assert bios["fields"]["Version"] == "P2.10"
    assert bios["fields"]["Characteristics"] == ["PCI is supported", "UEFI is supported"]
    memory = records[3]
    assert memory["fields"]["Size"] == "32 GiB"
    assert memory["fields"]["Type"] == "DDR4"


def test_parse_dmidecode_without_records_is_unparseable() -> None:
    with pytest.raises(ValueError, match="no in-scope DMI records"):
        host_info_hardware.parse_dmidecode("# dmidecode 3.7\nNothing here.\n")


class FakeProcess:
    def __init__(self, stdout: bytes = b"", returncode: int = 0) -> None:
        self._stdout = stdout
        self.returncode = returncode

    def communicate(self, timeout: float | None = None) -> tuple[bytes, bytes]:
        return self._stdout, b""

    def kill(self) -> None:
        return None


@pytest.fixture
def hardware_roots(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    sys = tmp_path / "sys"
    _write(proc / "cpuinfo", CPUINFO)
    _write(proc / "meminfo", MEMINFO)
    _cpu_tree(sys)
    monkeypatch.setattr(host_info, "PROC", proc)
    monkeypatch.setattr(host_info, "SYS", sys)


def test_the_hardware_report_spawns_nothing_for_cpu_and_memory(
    hardware_roots: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec scenario: the CPU and memory sections run no external command —
    only the three inventory commands reach the spawner."""
    recorded: list[list[str]] = []

    def absent_spawn(command: list[str]) -> FakeProcess:
        recorded.append(command)
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(host_info, "_spawn", absent_spawn)
    report = asyncio.run(host_info.handle_get_hardware_info())
    assert report["cpu"]["status"] == "ok"
    assert report["cpu"]["value"]["cpu_count"] == 2
    assert report["memory"]["status"] == "ok"
    assert report["memory"]["value"]["memory"]["total_bytes"] == 32768000 * 1024
    assert recorded == [["lspci", "-v"], ["lsusb", "-v"], ["dmidecode"]]


def test_missing_inventory_commands_degrade_their_sections_with_atoms(
    hardware_roots: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def absent_spawn(command: list[str]) -> FakeProcess:
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(host_info, "_spawn", absent_spawn)
    report = asyncio.run(host_info.handle_get_hardware_info())
    for name, atom in (
        ("pci", "sys-apps/pciutils"),
        ("usb", "sys-apps/usbutils"),
        ("dmi", "sys-apps/dmidecode"),
    ):
        section = report[name]
        assert section["status"] == "command_absent", name
        assert section["suggested_package"] == atom, name
        assert "not installed" in str(section["reason"]), name


def test_inventory_output_reaches_the_sections(
    hardware_roots: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    outputs = {
        "lspci": LSPCI,
        "lsusb": LSUSB,
        "dmidecode": DMIDECODE,
    }

    def canned_spawn(command: list[str]) -> FakeProcess:
        return FakeProcess(stdout=outputs[command[0]].encode())

    monkeypatch.setattr(host_info, "_spawn", canned_spawn)
    report = asyncio.run(host_info.handle_get_hardware_info())
    assert len(report["pci"]["value"]) == 2
    assert report["pci"]["value"][0]["slot"] == "00:00.0"
    assert len(report["usb"]["value"]) == 2
    assert len(report["dmi"]["value"]) == 4
    assert report["dmi"]["value"][1]["fields"]["Product Name"] == "Z590 Steel Legend"
