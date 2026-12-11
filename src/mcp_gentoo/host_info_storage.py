"""Parsers and collectors for the storage report sections
(capability: ``host-information``).

Block devices come from the sysfs block tree and mount points from
``/proc/self/mountinfo`` — no external commands, and no composite-
filesystem composition analysis (deferred scope, proposal). Each mount
entry also carries its ``df``-style usage from ``os.statvfs`` on the mount
point (design decision 11). The parsers are pure functions over text so
the unit suite feeds them fixtures; the collectors take injectable roots
and run on ``tmp_path`` trees.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

_MOUNT_ESCAPE = re.compile(r"\\([0-7]{3})")
_NFS_FSTYPES = frozenset({"nfs", "nfs4"})
_CIFS_SERVER = re.compile(r"^//([^/]+)/")
_SECTOR_BYTES = 512
"""The size of a ``/sys/block/*/size`` sector, whatever the device's
logical block size — the kernel counts sectors in 512-byte units."""


def collect_block_devices(sys: Path) -> list[dict[str, Any]]:
    """Every block device of the sysfs tree with model, capacity, and its
    partitions.

    ``model`` is null when the kernel exposes no ``device/model`` file —
    loop and device-mapper devices have none, and the report prints the
    null rather than omitting the field (query-conventions: tool output
    hides nothing). ``capacity_bytes`` is the ``size`` file's 512-byte
    sector count in bytes. A device directory's children whose names
    extend it and that carry their own ``size`` are its partitions.
    """
    block_root = sys / "block"
    devices: list[dict[str, Any]] = []
    for entry in sorted(block_root.iterdir()):
        if not entry.is_dir():
            continue
        name = entry.name
        size = _read_int(entry / "size")
        if size is None:
            raise ValueError(f"block device {name} has no readable size")
        model_path = entry / "device" / "model"
        model = _read_text_or_none(model_path) if model_path.exists() else None
        partitions: list[dict[str, Any]] = []
        for child in sorted(entry.iterdir()):
            if not child.is_dir() or not child.name.startswith(name):
                continue
            child_size = _read_int(child / "size")
            if child_size is not None:
                partitions.append(
                    {"name": child.name, "capacity_bytes": child_size * _SECTOR_BYTES}
                )
        devices.append(
            {
                "name": name,
                "model": model,
                "capacity_bytes": size * _SECTOR_BYTES,
                "partitions": partitions,
            }
        )
    return devices


def collect_mounts(proc: Path) -> list[dict[str, Any]]:
    """Every mount point of ``<proc>/self/mountinfo`` with its filesystem
    type, its usage, and — for NFS and CIFS mounts — the server address
    parsed from the mount source.

    Each entry additionally carries ``usage`` — total, used, and available
    bytes from :func:`os.statvfs` on the mount point, with ``df``'s
    semantics — or ``usage_error`` with the reason when the query fails
    (a mount point that vanished between the table read and the query):
    one unreadable mount degrades its own entry, never the section.
    """
    text = (proc / "self/mountinfo").read_text(encoding="utf-8")
    mounts = parse_mountinfo(text)
    for entry in mounts:
        _add_usage(entry)
    return mounts


def _add_usage(entry: dict[str, Any]) -> None:
    """Attach the ``df``-style usage of one mount point to its entry.

    size = blocks×frsize, used = (blocks−bfree)×frsize, available =
    bavail×frsize — what ``df`` computes from the same syscall. Pseudo
    filesystems report whatever the kernel gives (zeros included); the
    report hides nothing.
    """
    mount_point: str = entry["mount_point"]
    try:
        info = os.statvfs(mount_point)
    except OSError as exc:
        entry["usage_error"] = f"could not read the usage of {mount_point}: {exc.strerror or exc}"
        return
    frsize = info.f_frsize
    entry["usage"] = {
        "size_bytes": info.f_blocks * frsize,
        "used_bytes": (info.f_blocks - info.f_bfree) * frsize,
        "available_bytes": info.f_bavail * frsize,
    }


def parse_mountinfo(text: str) -> list[dict[str, Any]]:
    """Shape ``mountinfo`` lines into entries.

    Each line contributes its ``mount_point`` (octal-escaped sequences
    decoded), ``fstype``, the raw ``source``, and ``server`` — the server
    address for NFS (``server:/export``) and CIFS (``//server/share``)
    mounts, null for everything else. Lines are reported as they come: an
    overmount's two entries both appear (the spec hides nothing).
    """
    mounts: list[dict[str, Any]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        left, separator, right = line.partition(" - ")
        if not separator:
            raise ValueError(f"malformed mountinfo line (no separator): {line!r}")
        fields = left.split()
        rest = right.split()
        if len(fields) < 6 or len(rest) < 2:
            raise ValueError(f"malformed mountinfo line: {line!r}")
        mount_point = _MOUNT_ESCAPE.sub(lambda match: chr(int(match.group(1), 8)), fields[4])
        fstype, source = rest[0], rest[1]
        mounts.append(
            {
                "mount_point": mount_point,
                "fstype": fstype,
                "source": source,
                "server": _server_for(fstype, source),
            }
        )
    return mounts


def _server_for(fstype: str, source: str) -> str | None:
    """The server address of a network-filesystem mount source, when the
    filesystem type and source carry one."""
    if fstype in _NFS_FSTYPES:
        server, separator, _rest = source.partition(":")
        return (server or None) if separator else None
    if fstype == "cifs":
        match = _CIFS_SERVER.match(source)
        return match.group(1) if match else None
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
