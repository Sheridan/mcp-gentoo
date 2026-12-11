"""Unit tests for the host-info section conventions (add-host-information
task 1.1).

Every report section is either data — ``{"status": "ok", "source": ...,
...}`` — or a status object carrying a reason; a missing external command
maps to its providing Gentoo package. The helpers are the single place the
five tools shape their output, so the conventions are pinned here once.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp_gentoo import host_info
from mcp_gentoo.host_info import HostInfoStatus, ok_section, status_section


def test_ok_section_carries_status_source_and_data() -> None:
    assert ok_section("/proc/uptime", value=1.5) == {
        "status": "ok",
        "source": "/proc/uptime",
        "value": 1.5,
    }


def test_status_section_carries_status_and_reason() -> None:
    section = status_section(HostInfoStatus.IO_ERROR, "could not read /proc/x: boom")
    assert section == {"status": "io_error", "reason": "could not read /proc/x: boom"}


def test_status_vocabulary_matches_the_spec() -> None:
    assert HostInfoStatus.INVALID_DEVICE == "invalid_device"
    assert HostInfoStatus.COMMAND_ABSENT == "command_absent"
    assert HostInfoStatus.COMMAND_FAILED == "command_failed"
    assert HostInfoStatus.COMMAND_TIMEOUT == "command_timeout"
    assert HostInfoStatus.UNPARSEABLE == "unparseable"
    assert HostInfoStatus.IO_ERROR == "io_error"
    assert HostInfoStatus.DEVICE_UNSUPPORTED == "device_unsupported"


def test_every_external_command_maps_to_its_providing_package() -> None:
    assert host_info.COMMAND_PACKAGES == {
        "lspci": "sys-apps/pciutils",
        "lsusb": "sys-apps/usbutils",
        "dmidecode": "sys-apps/dmidecode",
        "smartctl": "sys-apps/smartmontools",
    }


def test_read_section_shapes_parsed_content(tmp_path: Path) -> None:
    source = tmp_path / "loadavg"
    source.write_text("1.50 0.25 0.10 1/2427 99\n", encoding="utf-8")
    section = host_info.read_section(source, lambda text: text.split()[0])
    assert section == {"status": "ok", "source": str(source), "value": "1.50"}


def test_read_section_without_a_parser_returns_the_stripped_text(tmp_path: Path) -> None:
    source = tmp_path / "cmdline"
    source.write_text("BOOT_IMAGE=/boot/vmlinuz ro \n", encoding="utf-8")
    section = host_info.read_section(source)
    assert section["status"] == "ok"
    assert section["value"] == "BOOT_IMAGE=/boot/vmlinuz ro"


def test_read_section_reports_an_unreadable_source(tmp_path: Path) -> None:
    section = host_info.read_section(tmp_path / "missing")
    assert section["status"] == "io_error"
    assert "could not read" in str(section["reason"])


def test_read_section_reports_unparseable_content(tmp_path: Path) -> None:
    source = tmp_path / "garbage"
    source.write_text("nonsense\n", encoding="utf-8")

    def parse(text: str) -> str:
        raise ValueError("malformed field: 'nonsense'")

    section = host_info.read_section(source, parse)
    assert section["status"] == "unparseable"
    assert "malformed field" in str(section["reason"])


def test_collect_section_wraps_collected_data() -> None:
    section = host_info.collect_section("/sys/block", lambda: [{"name": "sda"}])
    assert section == {"status": "ok", "source": "/sys/block", "value": [{"name": "sda"}]}


def test_collect_section_maps_oserror_and_valueerror() -> None:
    def boom() -> Any:
        raise OSError(13, "Permission denied")

    section = host_info.collect_section("protected", boom)
    assert section["status"] == "io_error"
    assert "Permission denied" in str(section["reason"])

    def malformed() -> Any:
        raise ValueError("no records")

    section = host_info.collect_section("dump", malformed)
    assert section["status"] == "unparseable"
    assert "no records" in str(section["reason"])
