"""Unit tests for the OS report sections (add-host-information tasks 2.1
and 2.2).

The parsers are pure functions over the text of the sources — fixtures
here are real host formats (Gentoo's os-release, ``/proc/modules`` lines,
loadavg) — and the handler is exercised with every root pointed at
``tmp_path`` trees and the Portage facade faked at the module boundary, so
the unit suite needs neither Gentoo nor Portage (design rule; the boundary
audit in ``test_portage_boundary.py`` keeps it that way).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from mcp_gentoo import host_info, host_info_os, portage_read

OS_RELEASE = """# /etc/os-release
NAME="Gentoo Linux"
ID=gentoo
PRETTY_NAME="Gentoo Linux"
VERSION="2.18"
VERSION_ID="2.18"
HOME_URL="https://www.gentoo.org/"
ANSI_COLOR="1;32"
"""

MODULES = """nvidia_uvm 1486848 8 - Live 0x0000000000000000 (O)
razerkbd 126976 0 - Live 0x0000000000000000
usb_storage 98304 2 - Live 0x0000000000000000
"""


def test_parse_os_release_strips_quotes_and_comments() -> None:
    fields = host_info_os.parse_os_release(OS_RELEASE)
    assert fields["NAME"] == "Gentoo Linux"
    assert fields["ID"] == "gentoo"
    assert fields["PRETTY_NAME"] == "Gentoo Linux"


def test_parse_os_release_without_fields_is_unparseable() -> None:
    with pytest.raises(ValueError, match="no KEY=VALUE fields"):
        host_info_os.parse_os_release("# nothing here\n\n")


def test_collect_os_release_includes_gentoo_release(tmp_path: Path) -> None:
    (tmp_path / "os-release").write_text(OS_RELEASE, encoding="utf-8")
    (tmp_path / "gentoo-release").write_text("Gentoo Base System release 2.18\n", encoding="utf-8")
    result = host_info_os.collect_os_release(tmp_path)
    assert result["fields"]["ID"] == "gentoo"
    assert result["gentoo_release"] == "Gentoo Base System release 2.18"
    assert "gentoo_release_error" not in result


def test_collect_os_release_without_gentoo_release_reports_null(tmp_path: Path) -> None:
    (tmp_path / "os-release").write_text(OS_RELEASE, encoding="utf-8")
    result = host_info_os.collect_os_release(tmp_path)
    assert result["gentoo_release"] is None


def test_collect_os_release_notes_an_unreadable_gentoo_release(tmp_path: Path) -> None:
    (tmp_path / "os-release").write_text(OS_RELEASE, encoding="utf-8")
    (tmp_path / "gentoo-release").mkdir()  # a directory: exists but unreadable as text
    result = host_info_os.collect_os_release(tmp_path)
    assert result["gentoo_release"] is None
    assert "could not read" in str(result["gentoo_release_error"])


def test_collect_os_release_propagates_a_missing_os_release(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        host_info_os.collect_os_release(tmp_path)


def test_parse_uptime_reads_the_first_field() -> None:
    assert host_info_os.parse_uptime("679687.24 7592248.21\n") == pytest.approx(679687.24)


def test_parse_uptime_rejects_garbage() -> None:
    with pytest.raises(ValueError, match="malformed uptime field"):
        host_info_os.parse_uptime("not-a-number x\n")


def test_parse_loadavg_reads_the_three_averages() -> None:
    result = host_info_os.parse_loadavg("10.84 10.76 8.65 1/2427 16\n")
    assert result == {
        "1m": pytest.approx(10.84),
        "5m": pytest.approx(10.76),
        "15m": pytest.approx(8.65),
    }


def test_parse_taint_reads_the_raw_value() -> None:
    assert host_info_os.parse_taint("4096\n") == 4096
    assert host_info_os.parse_taint("0\n") == 0


def test_parse_modules_reads_name_size_and_usage() -> None:
    modules = host_info_os.parse_modules(MODULES)
    assert modules[0] == {"name": "nvidia_uvm", "size_bytes": 1486848, "used_by": 8}
    assert modules[1]["used_by"] == 0


def test_parse_modules_handles_marker_columns() -> None:
    text = "foo 1000 2,bar, Live 0x0\nbaz 500 1,[permanent], Live 0x0\n"
    modules = host_info_os.parse_modules(text)
    assert modules[0]["used_by"] == 2
    assert modules[1]["used_by"] == 1


def test_parse_modules_rejects_malformed_lines() -> None:
    with pytest.raises(ValueError, match="malformed module line"):
        host_info_os.parse_modules("broken\n")


class FakeUname:
    """Stands in for ``os.uname()``; the handler reads three attributes."""

    nodename = "testhost"
    release = "6.18.52-test"
    machine = "x86_64"
    sysname = "Linux"
    version = "#1"


@pytest.fixture
def os_roots(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, Path]:
    """Point the handler's PROC and ETC at fixture trees; returns them."""
    proc = tmp_path / "proc"
    etc = tmp_path / "etc"
    (proc / "sys/kernel").mkdir(parents=True)
    (etc).mkdir(parents=True)
    (proc / "cmdline").write_text(
        "BOOT_IMAGE=/root/boot/vmlinuz ro rootflags=subvol=root\n", encoding="utf-8"
    )
    (proc / "uptime").write_text("679687.24 7592248.21\n", encoding="utf-8")
    (proc / "loadavg").write_text("10.84 10.76 8.65 1/2427 16\n", encoding="utf-8")
    (proc / "sys/kernel/tainted").write_text("0\n", encoding="utf-8")
    (proc / "modules").write_text(MODULES, encoding="utf-8")
    (etc / "os-release").write_text(OS_RELEASE, encoding="utf-8")
    monkeypatch.setattr(host_info, "PROC", proc)
    monkeypatch.setattr(host_info, "ETC", etc)
    monkeypatch.setattr(os, "uname", lambda: FakeUname())
    monkeypatch.setattr(portage_read, "get_selected_profile", lambda: "/profiles/default/linux")
    return proc, etc


def test_the_handler_reports_every_os_field(os_roots: tuple[Path, Path]) -> None:
    report = host_info.handle_get_os_info()
    assert report["hostname"] == {
        "status": "ok",
        "source": "kernel hostname (os.uname)",
        "value": "testhost",
    }
    assert report["architecture"]["value"] == "x86_64"
    assert report["kernel"]["value"] == "6.18.52-test"
    assert report["kernel_cmdline"]["status"] == "ok"
    assert "BOOT_IMAGE" in str(report["kernel_cmdline"]["value"])
    assert report["uptime"]["value"] == pytest.approx(679687.24)
    assert report["load_average"]["value"]["1m"] == pytest.approx(10.84)
    assert report["taint"]["value"] == 0
    assert report["modules"]["status"] == "ok"
    assert report["modules"]["value"][0]["name"] == "nvidia_uvm"
    assert report["os_release"]["status"] == "ok"
    assert report["os_release"]["value"]["fields"]["ID"] == "gentoo"
    assert report["portage_profile"] == {
        "status": "ok",
        "source": "portage settings (profile hierarchy)",
        "value": "/profiles/default/linux",
    }


def test_an_unreadable_module_list_degrades_only_itself(os_roots: tuple[Path, Path]) -> None:
    """Spec scenario: the module list cannot be read — the section reports
    a status with the reason and the remaining fields still return."""
    proc, _etc = os_roots
    proc.joinpath("modules").unlink()
    report = host_info.handle_get_os_info()
    assert report["modules"]["status"] == "io_error"
    assert "could not read" in str(report["modules"]["reason"])
    assert "value" not in report["modules"]
    assert report["hostname"]["status"] == "ok"
    assert report["uptime"]["status"] == "ok"


def test_a_profile_facade_failure_degrades_only_its_section(
    os_roots: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom() -> str:
        raise RuntimeError("portage exploded")

    monkeypatch.setattr(portage_read, "get_selected_profile", boom)
    report = host_info.handle_get_os_info()
    assert report["portage_profile"]["status"] == "io_error"
    assert "portage exploded" in str(report["portage_profile"]["reason"])
    assert report["hostname"]["status"] == "ok"


def test_every_handler_entry_is_a_section(os_roots: tuple[Path, Path]) -> None:
    report = host_info.handle_get_os_info()
    for key, section in report.items():
        assert isinstance(section, dict), key
        assert section.get("status"), key
        if section["status"] == "ok":
            assert section.get("source"), key
