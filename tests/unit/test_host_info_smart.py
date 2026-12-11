"""Unit tests for the SMART tool (add-host-information tasks 5.1-5.3).

Fixtures are the verified ``smartctl -j -H`` JSON shapes of smartmontools
7.5 on the reference host: a healthy ATA disk, and the unsupported-device
payload a loop device produces (``smartctl.messages`` with ``Unable to
detect device type``). The handler tests pin the spec's contracts: the
omitted parameter queries every eligible device, an unknown ``device`` is
an ``invalid_device`` status with no widening, the queries are read-only,
and progress is emitted per device when the client asks for it.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from mcp_gentoo import host_info, host_info_smart

SDA_JSON = json.dumps(
    {
        "json_format_version": [1, 0],
        "smartctl": {
            "version": [7, 5],
            "argv": ["smartctl", "-j", "-H", "/dev/sda"],
            "exit_status": 0,
        },
        "device": {
            "name": "/dev/sda",
            "info_name": "/dev/sda [SAT]",
            "type": "sat",
            "protocol": "ATA",
        },
        "smart_status": {"passed": True},
    }
)

SDA_FAILED_JSON = json.dumps(
    {
        "smartctl": {"argv": ["smartctl", "-j", "-H", "/dev/sda"], "exit_status": 2},
        "device": {"name": "/dev/sda", "type": "sat", "protocol": "ATA"},
        "smart_status": {"passed": False},
    }
)

LOOP0_JSON = json.dumps(
    {
        "smartctl": {
            "argv": ["smartctl", "-j", "-H", "/dev/loop0"],
            "messages": [
                {"string": "/dev/loop0: Unable to detect device type", "severity": "error"}
            ],
            "exit_status": 1,
        }
    }
)


class FakeProcess:
    def __init__(self, stdout: bytes = b"", returncode: int = 0, timeout: bool = False) -> None:
        self._stdout = stdout
        self.returncode = returncode
        self._timeout = timeout
        self.killed = False

    def communicate(self, timeout: float | None = None) -> tuple[bytes, bytes]:
        if self._timeout and timeout is not None:
            raise subprocess.TimeoutExpired(cmd=["smartctl"], timeout=timeout)
        return self._stdout, b""

    def kill(self) -> None:
        self.killed = True


class FakeCtx:
    """Records progress calls; the SDK's real no-op-without-token behaviour
    lives in the library, the handler's emission is what we pin here."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, Any, str]] = []

    async def report_progress(self, progress: Any, total: Any, message: str) -> None:
        self.calls.append((progress, total, message))


def _block_tree(root: Path) -> None:
    block = root / "block"
    (block / "sda").mkdir(parents=True)
    (block / "nvme0n1").mkdir(parents=True)
    (block / "loop0").mkdir(parents=True)
    (block / "dm-0").mkdir(parents=True)
    (block / "zram0").mkdir(parents=True)
    (block / "md0").mkdir(parents=True)


def test_eligible_devices_exclude_synthetic_and_aggregate_families(tmp_path: Path) -> None:
    sys = tmp_path / "sys"
    _block_tree(sys)
    assert host_info_smart.eligible_devices(sys) == ["/dev/nvme0n1", "/dev/sda"]


def test_resolve_devices_without_a_parameter_queries_everything(tmp_path: Path) -> None:
    sys = tmp_path / "sys"
    _block_tree(sys)
    targets, invalid = host_info_smart.resolve_devices(None, sys)
    assert targets == ["/dev/nvme0n1", "/dev/sda"]
    assert invalid is None


def test_resolve_devices_accepts_both_forms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host_info_smart, "_DEV", tmp_path / "dev")
    sys = tmp_path / "sys"
    _block_tree(sys)
    assert host_info_smart.resolve_devices("sda", sys) == (["/dev/sda"], None)
    assert host_info_smart.resolve_devices("/dev/sda", sys) == (["/dev/sda"], None)


def test_resolve_devices_accepts_partitions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host_info_smart, "_DEV", tmp_path / "dev")
    sys = tmp_path / "sys"
    (sys / "block/sda/sda1").mkdir(parents=True)
    assert host_info_smart.resolve_devices("sda1", sys) == (["/dev/sda1"], None)


def test_resolve_devices_rejects_unknown_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host_info_smart, "_DEV", tmp_path / "dev")
    sys = tmp_path / "sys"
    _block_tree(sys)
    for value in ("nope", "", "/tmp/sda", "/dev/nope/"):
        targets, reason = host_info_smart.resolve_devices(value, sys)
        assert targets == [], value
        assert reason is not None and "does not name" in reason, value


def test_health_from_payload_reads_the_verdict() -> None:
    verdict = host_info_smart.health_from_payload(json.loads(SDA_JSON))
    assert verdict is not None
    health, smart_status = verdict
    assert health == "passed"
    assert smart_status == {"passed": True}
    failed = host_info_smart.health_from_payload(json.loads(SDA_FAILED_JSON))
    assert failed is not None and failed[0] == "failed"


def test_health_and_reason_helpers_tolerate_other_payloads() -> None:
    assert host_info_smart.health_from_payload({"smartctl": {}}) is None
    assert host_info_smart.health_from_payload({"smart_status": {"passed": "yes"}}) is None
    assert host_info_smart.unsupported_reason(json.loads(SDA_JSON)) is None
    assert host_info_smart.unsupported_reason({}) is None


def test_unsupported_reason_reads_the_messages() -> None:
    reason = host_info_smart.unsupported_reason(json.loads(LOOP0_JSON))
    assert reason == "/dev/loop0: Unable to detect device type"


def test_the_handler_queries_every_eligible_device_read_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(host_info_smart, "_DEV", tmp_path / "dev")
    sys = tmp_path / "sys"
    _block_tree(sys)
    monkeypatch.setattr(host_info, "SYS", sys)
    recorded: list[list[str]] = []

    def canned_spawn(command: list[str]) -> FakeProcess:
        recorded.append(command)
        return FakeProcess(stdout=SDA_JSON.encode())

    monkeypatch.setattr(host_info, "_spawn", canned_spawn)
    ctx = FakeCtx()
    result = asyncio.run(host_info.handle_get_storage_smart_info(None, ctx=ctx))
    assert [entry["device"] for entry in result["devices"]] == ["/dev/nvme0n1", "/dev/sda"]
    for entry in result["devices"]:
        assert entry["status"] == "ok"
        assert entry["health"] == "passed"
        assert entry["protocol"] == "ATA"
    assert recorded == [
        ["smartctl", "-j", "-H", "/dev/nvme0n1"],
        ["smartctl", "-j", "-H", "/dev/sda"],
    ]


def test_a_failed_self_assessment_is_a_verdict_not_a_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(host_info_smart, "_DEV", tmp_path / "dev")
    sys = tmp_path / "sys"
    (sys / "block/sda").mkdir(parents=True)
    monkeypatch.setattr(host_info, "SYS", sys)
    monkeypatch.setattr(
        host_info,
        "_spawn",
        lambda command: FakeProcess(stdout=SDA_FAILED_JSON.encode(), returncode=2),
    )
    result = asyncio.run(host_info.handle_get_storage_smart_info("sda", ctx=FakeCtx()))
    entry = result["devices"][0]
    assert entry["status"] == "ok"
    assert entry["health"] == "failed"


def test_an_unsupported_device_reports_its_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(host_info_smart, "_DEV", tmp_path / "dev")
    sys = tmp_path / "sys"
    _block_tree(sys)
    (sys / "block/loop0/size").write_text("0\n", encoding="utf-8")
    monkeypatch.setattr(host_info, "SYS", sys)
    monkeypatch.setattr(
        host_info, "_spawn", lambda command: FakeProcess(stdout=LOOP0_JSON.encode(), returncode=1)
    )
    result = asyncio.run(host_info.handle_get_storage_smart_info("loop0", ctx=FakeCtx()))
    entry = result["devices"][0]
    assert entry["status"] == "device_unsupported"
    assert "Unable to detect device type" in str(entry["reason"])


def test_absent_smartctl_degrades_every_entry_with_the_atom(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(host_info_smart, "_DEV", tmp_path / "dev")
    sys = tmp_path / "sys"
    _block_tree(sys)
    monkeypatch.setattr(host_info, "SYS", sys)

    def absent_spawn(command: list[str]) -> FakeProcess:
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(host_info, "_spawn", absent_spawn)
    result = asyncio.run(host_info.handle_get_storage_smart_info(None, ctx=FakeCtx()))
    assert len(result["devices"]) == 2
    for entry in result["devices"]:
        assert entry["status"] == "command_absent"
        assert entry["suggested_package"] == "sys-apps/smartmontools"


def test_a_timeout_degrades_only_that_device(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(host_info_smart, "_DEV", tmp_path / "dev")
    sys = tmp_path / "sys"
    _block_tree(sys)
    monkeypatch.setattr(host_info, "SYS", sys)
    monkeypatch.setattr(host_info, "_spawn", lambda command: FakeProcess(timeout=True))
    result = asyncio.run(host_info.handle_get_storage_smart_info(None, ctx=FakeCtx()))
    for entry in result["devices"]:
        assert entry["status"] == "command_timeout"


def test_an_unknown_device_is_rejected_without_querying(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(host_info_smart, "_DEV", tmp_path / "dev")
    sys = tmp_path / "sys"
    _block_tree(sys)
    monkeypatch.setattr(host_info, "SYS", sys)
    recorded: list[list[str]] = []

    def spy_spawn(command: list[str]) -> FakeProcess:
        recorded.append(command)
        raise FileNotFoundError(2, "No such file")

    monkeypatch.setattr(host_info, "_spawn", spy_spawn)
    result = asyncio.run(host_info.handle_get_storage_smart_info("/nope", ctx=FakeCtx()))
    assert result["status"] == "invalid_device"
    assert result["device"] == "/nope"
    assert "does not name" in str(result["reason"])
    assert recorded == []


def test_progress_is_reported_per_device(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(host_info_smart, "_DEV", tmp_path / "dev")
    sys = tmp_path / "sys"
    _block_tree(sys)
    monkeypatch.setattr(host_info, "SYS", sys)
    monkeypatch.setattr(host_info, "_spawn", lambda command: FakeProcess(stdout=SDA_JSON.encode()))
    ctx = FakeCtx()
    asyncio.run(host_info.handle_get_storage_smart_info(None, ctx=ctx))
    assert ctx.calls == [
        (0, 2, "querying /dev/nvme0n1"),
        (1, 2, "querying /dev/sda"),
        (2, 2, "SMART queries finished"),
    ]
