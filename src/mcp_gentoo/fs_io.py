"""Bounded reads for the filesystem tools (add-filesystem-tools 3.3).

The helper the read tools and the search worker share: reads complete
within the bound or surface ``read_timeout`` — a blocking pseudo-file such
as ``/proc/kmsg`` never hangs the caller (verified on the target host,
design decision 2). The helpers are synchronous and run **off** the event
loop: callers wrap them in ``asyncio.to_thread`` or a search job thread so
a slow or blocking read cannot stall the single uvicorn worker (design
decision 3).

The bound is a per-wait one: every wait for data gets *timeout* seconds,
so a file that trickles data still reads, while a file that goes silent
surfaces the timeout. Callers classify the entry (regular file or symlink
to one) before opening it — opening a fifo blocks, and the special-file
refusal is the tool's job, not this helper's.
"""

from __future__ import annotations

import os
import select

DEFAULT_READ_TIMEOUT_SECONDS = 5.0
"""How long one wait for data may take before ``read_timeout``.

Tunable without changing the behavior contract: the spec promises the
status, not the number.
"""

FULL_READ_MAX_BYTES = 8 * 1024 * 1024
"""The size above which a full ``read_file`` refuses with ``file_too_large``.

Head, tail, and range modes stay available for larger files — they read only
what they return. The range scan cap lives with the configuration
(``[read_limits].range_scan_max_bytes``, default in
:mod:`mcp_gentoo.config`), not here.
"""

LINE_MAX_BYTES = 4096
"""The per-line cap; longer lines come back truncated with an explicit flag."""

BINARY_PROBE_BYTES = 64 * 1024
"""The first-chunk probe for binary detection.

A NUL byte inside the first ``BINARY_PROBE_BYTES`` of what a call reads
marks the content binary (``is_binary``) — the standard heuristic, and the
only size-free one: procfs sizes lie (design decision 2, verified on the
target host).
"""

_READ_CHUNK = 65536
"""The read granularity under the bound."""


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


def read_bounded(
    path: str,
    *,
    max_bytes: int = FULL_READ_MAX_BYTES,
    timeout: float = DEFAULT_READ_TIMEOUT_SECONDS,
) -> tuple[bytes, bool]:
    """The bounded read of *path*; the caller has classified the entry regular.

    Returns ``(data, timed_out)`` exactly as :func:`read_fd_bounded`, with
    the fd opened and closed here.
    """
    fd = os.open(path, os.O_RDONLY)
    try:
        return read_fd_bounded(fd, max_bytes=max_bytes, timeout=timeout)
    finally:
        os.close(fd)
