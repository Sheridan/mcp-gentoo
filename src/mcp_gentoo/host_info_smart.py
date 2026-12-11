"""Eligibility, parameter validation, and payload helpers for the SMART
tool (capability: ``host-information``).

Eligible devices are the whole-disk block devices of the sysfs block tree
minus the synthetic and aggregate families (loop, device-mapper, zram,
ram, md); partitions and those families are not candidates (design
decision 6). The payload helpers read the ``smartctl -j -H`` JSON whose
shapes were verified against smartmontools 7.5 on the reference host:
``smart_status.passed`` carries the health verdict (also on exit code 2 —
a failed self-assessment is a verdict, not a command failure), and
``smartctl.messages`` carries the reason for a device that does not
answer SMART queries.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

_EXCLUDED_PREFIXES = ("loop", "dm-", "zram", "ram", "md")
"""Synthetic and aggregate block-device families that are never SMART
candidates: loop devices, device-mapper targets, compressed RAM devices,
RAM disks, and md RAID arrays (the array's members are the physical
disks)."""

_DEV = Path("/dev")
"""The device-node root; module-level so the unit suite can point it at
fixtures."""

_DEV_PREFIX = "/dev/"


def eligible_devices(sys: Path) -> list[str]:
    """The sorted ``/dev/...`` paths of every eligible whole-disk block
    device of the sysfs block tree."""
    block_root = sys / "block"
    names = [
        entry.name
        for entry in block_root.iterdir()
        if entry.is_dir() and not entry.name.startswith(_EXCLUDED_PREFIXES)
    ]
    return [f"{_DEV_PREFIX}{name}" for name in sorted(names)]


def resolve_devices(parameter: str | None, sys: Path) -> tuple[list[str], str | None]:
    """The devices to query — or the ``invalid_device`` reason.

    ``None`` queries every eligible device. A parameter names one device:
    a bare name (``sda``) or a ``/dev/`` path (``/dev/sda``), accepted
    when the kernel lists it under ``/sys/block`` (at the top level or as
    a partition of a listed device) or when ``/dev`` holds it as a block
    device. Anything else is rejected with a reason and never silently
    widened to a full scan (spec: the ``invalid_device`` requirement).
    """
    if parameter is None:
        return eligible_devices(sys), None
    text = parameter.strip()
    name = text[len(_DEV_PREFIX) :] if text.startswith(_DEV_PREFIX) else text
    if not name or "/" in name:
        return [], f"{parameter!r} does not name a block device"
    block_root = sys / "block"
    if (block_root / name).is_dir():
        return [f"{_DEV_PREFIX}{name}"], None
    if block_root.is_dir() and any(
        parent.is_dir() and (parent / name).is_dir() for parent in block_root.iterdir()
    ):
        return [f"{_DEV_PREFIX}{name}"], None
    try:
        if stat.S_ISBLK(os.stat(_DEV / name).st_mode):
            return [f"{_DEV_PREFIX}{name}"], None
    except OSError:
        pass
    return [], f"{parameter!r} does not name a readable block device"


def health_from_payload(payload: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """The health verdict — ``("passed"|"failed", smart_status)`` — when
    the payload carries one (verified shape: ``smart_status.passed``);
    ``None`` otherwise."""
    status = payload.get("smart_status")
    if isinstance(status, dict) and isinstance(status.get("passed"), bool):
        return ("passed" if status["passed"] else "failed"), status
    return None


def unsupported_reason(payload: dict[str, Any]) -> str | None:
    """The reason the device does not answer SMART queries, from the
    payload's ``smartctl.messages`` (verified shape: smartmontools 7.5
    reports e.g. ``Unable to detect device type`` there); ``None`` when
    the payload carries no messages."""
    wrapper = payload.get("smartctl")
    if not isinstance(wrapper, dict):
        return None
    messages = wrapper.get("messages")
    if not isinstance(messages, list):
        return None
    texts = [
        str(message.get("string"))
        for message in messages
        if isinstance(message, dict) and message.get("string")
    ]
    return "; ".join(texts) or None
