"""Parsers and collectors for the OS report sections
(capability: ``host-information``).

The text of the sources ``get_os_info`` reports — the os-release fields,
the kernel command line, uptime, load average, taint, and the loaded
module table — is parsed here. Every parser is a pure function over
text and raises :class:`ValueError` with a human- and LLM-readable
reason on content it cannot parse; :func:`mcp_gentoo.host_info.read_section`
and :func:`mcp_gentoo.host_info.collect_section` map that to the
``unparseable`` status and an ``OSError`` to ``io_error``. Nothing in
this module reads a file except the two collectors, whose roots are
parameters so the unit suite runs on fixtures.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def collect_os_release(etc: Path) -> dict[str, Any]:
    """The parsed os-release fields plus the gentoo-release text.

    ``<etc>/os-release`` is required — an unreadable file propagates its
    ``OSError`` to the section mapping. ``<etc>/gentoo-release`` is a
    companion: absent or unreadable yields a null ``gentoo_release`` and,
    when it exists but could not be read, a ``gentoo_release_error``
    carrying the reason (query-conventions: tool output hides nothing).
    """
    fields = parse_os_release((etc / "os-release").read_text(encoding="utf-8"))
    result: dict[str, Any] = {"fields": fields, "gentoo_release": None}
    gentoo_path = etc / "gentoo-release"
    if gentoo_path.exists():
        try:
            result["gentoo_release"] = gentoo_path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            result["gentoo_release_error"] = f"could not read {gentoo_path}: {exc.strerror or exc}"
    return result


def parse_os_release(text: str) -> dict[str, str]:
    """The ``KEY=VALUE`` fields of an os-release file.

    Comments and blank lines are skipped; matching surrounding single or
    double quotes are stripped from values. A line without ``=`` is
    skipped — os-release is generated, and tolerance beats brittleness
    here. Content that yields no fields at all is an ``unparseable``
    reason, not silence.
    """
    fields: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        fields[key.strip()] = value
    if not fields:
        raise ValueError("no KEY=VALUE fields found")
    return fields


def parse_uptime(text: str) -> float:
    """The uptime in seconds — the first field of ``/proc/uptime``."""
    fields = text.split()
    if not fields:
        raise ValueError("empty uptime content")
    try:
        return float(fields[0])
    except ValueError:
        raise ValueError(f"malformed uptime field: {fields[0]!r}") from None


def parse_loadavg(text: str) -> dict[str, float]:
    """The 1/5/15-minute load averages — the first three fields of
    ``/proc/loadavg``."""
    fields = text.split()
    if len(fields) < 3:
        raise ValueError(f"expected at least three load fields, got {len(fields)}")
    try:
        return {"1m": float(fields[0]), "5m": float(fields[1]), "15m": float(fields[2])}
    except ValueError:
        raise ValueError(f"malformed load average among {fields[:3]!r}") from None


def parse_taint(text: str) -> int:
    """The raw kernel taint value (``/proc/sys/kernel/tainted``); 0 means
    the kernel is untainted. The value is reported as the kernel prints
    it — no bit decoding (the tool reports, not interprets)."""
    token = text.strip()
    try:
        return int(token)
    except ValueError:
        raise ValueError(f"malformed taint value: {token!r}") from None


def parse_modules(text: str) -> list[dict[str, Any]]:
    """The loaded-module table of ``/proc/modules``.

    Each entry carries the module ``name``, its ``size_bytes`` (the second
    column — the kernel prints the total loaded size in bytes), and
    ``used_by``: the usage count when the third column starts with an
    integer, ``None`` when it carries no count (the column can hold
    ``[permanent],`` markers and dependency lists). The remaining columns
    (dependencies, state, address, taint flags) are outside the spec's
    field list and are not reported.
    """
    modules: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        fields = line.split()
        if len(fields) < 3:
            raise ValueError(f"malformed module line: {line!r}")
        try:
            size = int(fields[1])
        except ValueError:
            raise ValueError(f"malformed module size in line: {line!r}") from None
        count_token = fields[2].split(",")[0]
        try:
            used_by: int | None = int(count_token)
        except ValueError:
            used_by = None
        modules.append({"name": fields[0], "size_bytes": size, "used_by": used_by})
    return modules
