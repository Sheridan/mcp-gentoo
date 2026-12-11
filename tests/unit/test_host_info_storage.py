"""Unit tests for the storage report sections (add-host-information tasks
4.1-4.3).

Fixtures are real formats: a sysfs block tree (the reference host's
``sda`` with two partitions, a model-less ``loop0``, an NVMe namespace
with a ``p1`` partition) and ``mountinfo`` lines including the host's
btrfs root, NFS and CIFS mounts, and an octal-escaped mount point.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mcp_gentoo import host_info, host_info_storage

MOUNTINFO = """62 1 0:28 /root / rw,noatime shared:1 - btrfs /dev/nvme0n1 rw,ssd,discard=async
30 62 0:30 / /mnt/data rw shared:2 - nfs 10.0.0.1:/export rw,vers=4.2
31 62 0:31 / /mnt/win rw shared:3 - cifs //fileserver/share rw,sep_files
32 62 8:1 / /mnt/sp\\040ace ro - ext4 /dev/sdb ro
"""


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _block_tree(root: Path) -> None:
    block = root / "block"
    _write(block / "sda/device/model", "WDC WD20EFRX-68E\n")
    _write(block / "sda/size", "3907029168\n")
    _write(block / "sda/sda1/size", "2048\n")
    _write(block / "sda/sda2/size", "3907027120\n")
    _write(block / "loop0/size", "0\n")
    _write(block / "nvme0n1/device/model", "Samsung SSD 970 EVO Plus 1TB\n")
    _write(block / "nvme0n1/size", "1953525168\n")
    _write(block / "nvme0n1/nvme0n1p1/size", "1953522128\n")
    _write(block / "dm-0/size", "1048576\n")


def test_collect_block_devices_reports_model_capacity_and_hierarchy(tmp_path: Path) -> None:
    sys = tmp_path / "sys"
    _block_tree(sys)
    devices = host_info_storage.collect_block_devices(sys)
    by_name = {device["name"]: device for device in devices}
    sda = by_name["sda"]
    assert sda["model"] == "WDC WD20EFRX-68E"
    assert sda["capacity_bytes"] == 3907029168 * 512
    assert [part["name"] for part in sda["partitions"]] == ["sda1", "sda2"]
    assert sda["partitions"][0]["capacity_bytes"] == 2048 * 512
    nvme = by_name["nvme0n1"]
    assert nvme["model"] == "Samsung SSD 970 EVO Plus 1TB"
    assert [part["name"] for part in nvme["partitions"]] == ["nvme0n1p1"]


def test_modelless_devices_report_null_not_omission(tmp_path: Path) -> None:
    sys = tmp_path / "sys"
    _block_tree(sys)
    devices = host_info_storage.collect_block_devices(sys)
    by_name = {device["name"]: device for device in devices}
    assert by_name["loop0"]["model"] is None
    assert by_name["loop0"]["capacity_bytes"] == 0
    assert by_name["loop0"]["partitions"] == []
    assert by_name["dm-0"]["model"] is None


def test_a_device_without_a_size_file_is_unparseable(tmp_path: Path) -> None:
    sys = tmp_path / "sys"
    (sys / "block/weird").mkdir(parents=True)
    with pytest.raises(ValueError, match="no readable size"):
        host_info_storage.collect_block_devices(sys)


def test_parse_mountinfo_decodes_points_and_extracts_servers() -> None:
    mounts = host_info_storage.parse_mountinfo(MOUNTINFO)
    assert len(mounts) == 4
    root, nfs, cifs, escaped = mounts
    assert root == {
        "mount_point": "/",
        "fstype": "btrfs",
        "source": "/dev/nvme0n1",
        "server": None,
    }
    assert nfs["server"] == "10.0.0.1"
    assert nfs["fstype"] == "nfs"
    assert cifs["server"] == "fileserver"
    assert escaped["mount_point"] == "/mnt/sp ace"
    assert escaped["server"] is None


def test_parse_mountinfo_rejects_malformed_lines() -> None:
    with pytest.raises(ValueError, match="no separator"):
        host_info_storage.parse_mountinfo("62 1 0:28 / / rw shared:1 btrfs /dev/x rw\n")
    with pytest.raises(ValueError, match="malformed mountinfo line"):
        host_info_storage.parse_mountinfo("62 1 - btrfs /dev/x\n")


def test_collect_mounts_reads_the_proc_tree(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    _write(proc / "self/mountinfo", MOUNTINFO)
    mounts = host_info_storage.collect_mounts(proc)
    assert mounts[0]["mount_point"] == "/"


def test_collect_mounts_adds_usage_for_a_readable_mount_point(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    real = tmp_path / "real-mount"
    real.mkdir()
    _write(proc / "self/mountinfo", f"29 25 0:28 /root {real} rw - ext4 /dev/sda1 rw\n")
    entry = host_info_storage.collect_mounts(proc)[0]
    assert "usage_error" not in entry
    usage = entry["usage"]
    assert {"size_bytes", "used_bytes", "available_bytes"} <= set(usage)
    assert all(isinstance(value, int) and value >= 0 for value in usage.values())
    assert usage["used_bytes"] <= usage["size_bytes"]


def test_collect_mounts_reports_a_vanished_mount_point(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    gone = tmp_path / "gone"  # never created: statvfs fails on it
    _write(proc / "self/mountinfo", f"29 25 0:28 /root {gone} rw - ext4 /dev/sda1 rw\n")
    entry = host_info_storage.collect_mounts(proc)[0]
    assert "usage" not in entry
    assert "could not read the usage" in str(entry["usage_error"])
    assert entry["mount_point"] == str(gone)
    assert entry["fstype"] == "ext4"
    assert entry["source"] == "/dev/sda1"


def test_the_storage_handler_reports_devices_and_mounts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sys = tmp_path / "sys"
    proc = tmp_path / "proc"
    _block_tree(sys)
    _write(proc / "self/mountinfo", MOUNTINFO)
    monkeypatch.setattr(host_info, "SYS", sys)
    monkeypatch.setattr(host_info, "PROC", proc)
    report = host_info.handle_get_storage_info()
    assert report["block_devices"]["status"] == "ok"
    assert report["block_devices"]["source"] == str(sys / "block")
    names = [device["name"] for device in report["block_devices"]["value"]]
    assert names == ["dm-0", "loop0", "nvme0n1", "sda"]
    assert report["mounts"]["status"] == "ok"
    assert len(report["mounts"]["value"]) == 4
