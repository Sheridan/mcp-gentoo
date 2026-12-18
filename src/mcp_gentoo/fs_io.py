"""Bounded reads for the filesystem tools (add-filesystem-tools 3.3).

The helper the read tools and the search worker share: reads complete
within the bound or surface ``read_timeout`` — a blocking pseudo-file such
as ``/proc/kmsg`` never hangs the caller (verified on the target host,
design decision 2). The helpers are synchronous and run **off** the event
loop: callers wrap them in ``asyncio.to_thread`` or a search job thread so
a slow or blocking read cannot stall the single uvicorn worker (design
decision 3).

The bound is a per-wait one: every wait for data gets the configured
timeout seconds, so a file that trickles data still reads, while a file
that goes silent surfaces the timeout. Callers classify the entry (regular
file or symlink to one) before opening it — opening a fifo blocks, and the
special-file refusal is the tool's job, not this helper's.

The bounds are the configured ``[read_limits]`` values (ADR 0033): the
bridge globals start unset, the entry point installs them at startup
(:func:`configure_read_limits`), and the resolver functions fail loudly
when unconfigured — a server fault, never a caller refusal.
"""

from __future__ import annotations

import os
import select

FULL_READ_MAX_BYTES: int | None = None
"""The size above which a full ``read_file`` refuses with ``file_too_large``.

Unset until the entry point bridges ``[read_limits].full_read_max_bytes``
at startup. Head, tail, and range modes stay available for larger files —
they read only what they return. The range scan cap lives with the file
tools (``[read_limits].range_scan_max_bytes``), not here.
"""

LINE_MAX_BYTES: int | None = None
"""The per-line cap; longer lines come back truncated with an explicit flag.

Unset until the entry point bridges ``[read_limits].line_max_bytes`` at
startup.
"""

READ_TIMEOUT_SECONDS: int | None = None
"""How long one wait for data may take before ``read_timeout``.

Unset until the entry point bridges ``[read_limits].read_timeout_seconds``
at startup. Tunable without changing the behavior contract: the spec
promises the status, not the number.
"""

BINARY_PROBE_BYTES = 64 * 1024
"""The first-chunk probe for binary detection.

A NUL byte inside the first ``BINARY_PROBE_BYTES`` of what a call reads
marks the content binary (``is_binary``) — the standard heuristic, and the
only size-free one: procfs sizes lie (design decision 2, verified on the
target host). A mechanics constant: not configurable, not bridged.
"""

_READ_CHUNK = 65536
"""The read granularity under the bound.

A mechanics constant: not configurable, not bridged.
"""


def configure_read_limits(
    *, full_read_max_bytes: int, line_max_bytes: int, read_timeout_seconds: int
) -> None:
    """Bridge the loader's read limits; called once at startup.

    The loader has already validated every value (byte counts and the
    timeout through the unit-suffix parser, all at least 1 — the same
    domains call-time enforcement uses), so this only installs them.
    """
    global FULL_READ_MAX_BYTES, LINE_MAX_BYTES, READ_TIMEOUT_SECONDS
    FULL_READ_MAX_BYTES = full_read_max_bytes
    LINE_MAX_BYTES = line_max_bytes
    READ_TIMEOUT_SECONDS = read_timeout_seconds


def resolve_full_read_max_bytes() -> int:
    """The configured full-read cap.

    Raises:
        RuntimeError: When unconfigured — a programming error surfacing as
            a server fault, never as a caller refusal.
    """
    if FULL_READ_MAX_BYTES is None:
        raise RuntimeError(
            "the full-read cap is not configured — the entry point must "
            "bridge [read_limits].full_read_max_bytes before serving"
        )
    return FULL_READ_MAX_BYTES


def resolve_line_max_bytes() -> int:
    """The configured per-line cap.

    Raises:
        RuntimeError: When unconfigured — a programming error surfacing as
            a server fault, never as a caller refusal.
    """
    if LINE_MAX_BYTES is None:
        raise RuntimeError(
            "the per-line cap is not configured — the entry point must "
            "bridge [read_limits].line_max_bytes before serving"
        )
    return LINE_MAX_BYTES


def resolve_read_timeout_seconds() -> int:
    """The configured per-wait read timeout.

    Raises:
        RuntimeError: When unconfigured — a programming error surfacing as
            a server fault, never as a caller refusal.
    """
    if READ_TIMEOUT_SECONDS is None:
        raise RuntimeError(
            "the read timeout is not configured — the entry point must "
            "bridge [read_limits].read_timeout_seconds before serving"
        )
    return READ_TIMEOUT_SECONDS


def read_fd_bounded(
    fd: int,
    *,
    max_bytes: int,
    timeout: float,
    chunk: int = _READ_CHUNK,
) -> tuple[bytes, bool]:
    """Read at most *max_bytes* from *fd*, bounding each wait for data.

    Returns ``(data, timed_out)``. ``timed_out`` is True when a wait for
    more data exceeded *timeout* seconds — possibly after returning some
    data first; the caller surfaces ``read_timeout``. Reaching *max_bytes*
    or EOF ends the read with ``timed_out`` False. The fd is not closed
    here; the caller owns it.
    """
    chunks: list[bytes] = []
    total = 0
    while total < max_bytes:
        ready, _, _ = select.select([fd], [], [], timeout)
        if not ready:
            return b"".join(chunks), True
        data = os.read(fd, min(chunk, max_bytes - total))
        if not data:
            break  # EOF: the writer closed
        chunks.append(data)
        total += len(data)
    return b"".join(chunks), False


def read_bounded(path: str, *, max_bytes: int, timeout: float) -> tuple[bytes, bool]:
    """The bounded read of *path*; the caller has classified the entry regular.

    Returns ``(data, timed_out)`` exactly as :func:`read_fd_bounded`, with
    the fd opened and closed here.

    *max_bytes* and *timeout* are required: the import-time parameter
    defaults face the same binding problem as tool signatures (ADR 0033) —
    a default bound at import time could never see the bridged
    configuration. Callers pass the resolved values explicitly.
    """
    fd = os.open(path, os.O_RDONLY)
    try:
        return read_fd_bounded(fd, max_bytes=max_bytes, timeout=timeout)
    finally:
        os.close(fd)
