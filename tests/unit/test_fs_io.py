"""Unit tests for ``mcp_gentoo.fs_io`` (add-filesystem-tools 3.3).

The contract under test: bounded reads complete within the bound or
surface the timeout — a silent pipe (the ``/proc/kmsg`` shape) never hangs
the caller — while regular files read unaffected and the byte cap is
honoured exactly.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from mcp_gentoo.fs_io import read_bounded, read_fd_bounded


def test_regular_file_reads_whole(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_bytes(b"hello world\n")
    data, timed_out = read_bounded(str(target), max_bytes=1024, timeout=1.0)
    assert data == b"hello world\n"
    assert not timed_out


def test_byte_cap_is_exact(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_bytes(b"0123456789")
    data, timed_out = read_bounded(str(target), max_bytes=4, timeout=1.0)
    assert data == b"0123"
    assert not timed_out


def test_silent_pipe_surfaces_the_timeout() -> None:
    # The /proc/kmsg shape: an open fd whose writer sends nothing. The wait
    # is bounded; the call returns instead of hanging.
    read_fd, write_fd = os.pipe()
    try:
        started = time.monotonic()
        data, timed_out = read_fd_bounded(read_fd, max_bytes=1024, timeout=0.1)
        elapsed = time.monotonic() - started
    finally:
        os.close(read_fd)
        os.close(write_fd)
    assert data == b""
    assert timed_out
    assert elapsed < 2.0


def test_pipe_with_data_then_silence_returns_data_and_timeout() -> None:
    # A stream that trickles: the available data comes back, and the next
    # wait surfaces the timeout instead of hanging.
    read_fd, write_fd = os.pipe()
    try:
        os.write(write_fd, b"partial")
        data, timed_out = read_fd_bounded(read_fd, max_bytes=1024, timeout=0.1)
    finally:
        os.close(read_fd)
        os.close(write_fd)
    assert data == b"partial"
    assert timed_out


def test_pipe_eof_ends_the_read_without_timeout() -> None:
    read_fd, write_fd = os.pipe()
    try:
        os.write(write_fd, b"eof-terminated")
        os.close(write_fd)
        write_fd = -1
        data, timed_out = read_fd_bounded(read_fd, max_bytes=1024, timeout=0.5)
    finally:
        os.close(read_fd)
        if write_fd >= 0:
            os.close(write_fd)
    assert data == b"eof-terminated"
    assert not timed_out


def test_read_bounded_closes_the_fd(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_bytes(b"x")
    read_bounded(str(target), max_bytes=16, timeout=1.0)
    # The fd was closed: a second open of the same path still works, and the
    # process descriptor table is not leaking (best effort, via /proc/self/fd).
    fds = os.listdir("/proc/self/fd")
    assert read_bounded(str(target), max_bytes=16, timeout=1.0)[0] == b"x"
    assert len(os.listdir("/proc/self/fd")) <= len(fds) + 1
