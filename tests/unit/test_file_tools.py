"""Unit tests for the read tools in ``mcp_gentoo.file_tools`` (add-filesystem-tools 4.1–4.4).

The contract under test: the response shapes and statuses of ``stat_path``,
``list_directory``, ``read_file``, and ``list_mounts`` over real ``tmp_path``
trees — the handlers delegate to the OS, so the file system under test is the
host's own, confined to temporary directories. Async tests run under
``anyio.run`` — the runtime the SDK hosts the handlers in (the convention
``test_use_flags`` establishes). Protection never restricts a read: the tests
assert that explicitly where the spec says so.
"""

from __future__ import annotations

import os
import pwd
import re
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import anyio
import pytest

from mcp_gentoo import file_tools, fs_io, path_protection, query_args


def run(awaitable_factory: Callable[[], Coroutine[Any, Any, Any]]) -> Any:
    """Run a handler on the anyio runtime, as the SDK would."""
    return anyio.run(awaitable_factory)


def stat_path(path: str) -> dict[str, Any]:
    return run(lambda: file_tools.handle_stat_path(path))


def list_directory(path: str, offset: int = 0, limit: int = 512) -> dict[str, Any]:
    return run(lambda: file_tools.handle_list_directory(path, offset=offset, limit=limit))


def read_file(
    path: str, mode: str = "full", lines: int = 20, start_line: int | None = None
) -> dict[str, Any]:
    return run(
        lambda: file_tools.handle_read_file(path, mode=mode, lines=lines, start_line=start_line)
    )


def list_mounts(offset: int = 0, limit: int = 512) -> dict[str, Any]:
    return run(lambda: file_tools.handle_list_mounts(offset=offset, limit=limit))


# --- 4.1 stat_path -------------------------------------------------------------


def test_stat_regular_file(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("x", encoding="utf-8")
    os.chmod(target, 0o640)
    result = stat_path(str(target))
    assert result["status"] == "ok"
    assert result["path"] == str(target)
    assert result["type"] == "file"
    assert result["size"] == 1
    assert result["mode"] == "0640"
    assert result["owner"] == pwd.getpwuid(os.stat(target).st_uid).pw_name
    assert result["owner_id"] == os.stat(target).st_uid
    assert result["group"] is not None or result["group_id"] is not None
    assert result["modified"]  # ISO 8601
    assert result["reason"] is None


def test_stat_symlink_describes_the_target(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.write_text("content", encoding="utf-8")
    link = tmp_path / "link"
    link.symlink_to(target)
    result = stat_path(str(link))
    assert result["status"] == "ok"
    assert result["type"] == "file"
    assert result["size"] == len("content")


def test_stat_protected_path_works() -> None:
    # Reads are never restricted: /etc/passwd is in the built-in minimum.
    result = stat_path("/etc/passwd")
    assert result["status"] == "ok"
    assert result["type"] == "file"


def test_stat_fifo_reports_type(tmp_path: Path) -> None:
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    result = stat_path(str(fifo))
    assert result["status"] == "ok"
    assert result["type"] == "fifo"


def test_stat_missing_path_is_not_found() -> None:
    result = stat_path("/nonexistent/path/xyz")
    assert result["status"] == "not_found"
    assert result["reason"]


def test_stat_relative_path_is_invalid() -> None:
    result = stat_path("relative/path")
    assert result["status"] == "invalid_path"
    assert result["reason"]


def test_stat_root_works() -> None:
    result = stat_path("/")
    assert result["status"] == "ok"
    assert result["type"] == "directory"


# --- 4.2 list_directory --------------------------------------------------------


def test_list_directory_entries_sorted_with_pagination(tmp_path: Path) -> None:
    for name in ("b.txt", "a.txt", "c.txt"):
        (tmp_path / name).write_text("data", encoding="utf-8")
    (tmp_path / "subdir").mkdir()
    result = list_directory(str(tmp_path))
    assert result["status"] == "ok"
    assert result["total"] == 4
    assert [entry["name"] for entry in result["entries"]] == [
        "a.txt",
        "b.txt",
        "c.txt",
        "subdir",
    ]
    by_name = {entry["name"]: entry for entry in result["entries"]}
    assert by_name["a.txt"]["type"] == "file"
    assert by_name["a.txt"]["size"] == 4
    assert by_name["subdir"]["type"] == "directory"
    assert by_name["subdir"]["size"] is None
    assert all(entry["reason"] is None for entry in result["entries"])


def test_list_directory_page_and_offset_bounds(tmp_path: Path) -> None:
    for index in range(5):
        (tmp_path / f"f{index}").write_text("x", encoding="utf-8")
    page = list_directory(str(tmp_path), offset=1, limit=2)
    assert [entry["name"] for entry in page["entries"]] == ["f1", "f2"]
    assert page["total"] == 5
    beyond = list_directory(str(tmp_path), offset=99, limit=2)
    assert beyond["entries"] == []
    assert beyond["total"] == 5


def test_unconfigured_default_limit_faults_the_server_not_the_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bridge test (explicit-config-defaults task 10.1): an unconfigured
    resolver surfaces a server fault — a ``RuntimeError`` from the bridge
    global — never an ``invalid_page``-style caller refusal (query-conventions:
    a fault is not a refusal)."""
    monkeypatch.setattr(query_args, "CONFIGURED_DEFAULT_LIMIT", None)
    directory = tmp_path / "dir"
    directory.mkdir()
    with pytest.raises(RuntimeError, match="not configured"):
        run(lambda: file_tools.handle_list_directory(str(directory)))


def test_list_directory_on_protected_path_works(tmp_path: Path) -> None:
    directory = tmp_path / "protected"
    directory.mkdir()
    (directory / "secret").write_text("x", encoding="utf-8")
    path_protection.configure(
        tuple(re.compile(pattern) for pattern in [re.escape(str(directory)) + r"/.*"])
    )
    try:
        result = list_directory(str(directory))
        assert result["status"] == "ok"
        assert result["total"] == 1
    finally:
        path_protection.configure(path_protection.builtin_patterns())


def test_list_directory_on_file_is_not_a_directory(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("x", encoding="utf-8")
    result = list_directory(str(target))
    assert result["status"] == "not_a_directory"
    assert result["reason"]


def test_list_directory_missing_is_not_found() -> None:
    result = list_directory("/nonexistent/path/xyz")
    assert result["status"] == "not_found"


def test_list_directory_root_works() -> None:
    # / is listing-only: listing stays callable on it.
    result = list_directory("/")
    assert result["status"] == "ok"
    assert result["total"] > 0


def test_list_directory_shows_special_files(tmp_path: Path) -> None:
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    result = list_directory(str(tmp_path))
    assert result["status"] == "ok"
    entry = next(item for item in result["entries"] if item["name"] == "fifo")
    assert entry["type"] == "fifo"


# --- 4.3 read_file -------------------------------------------------------------


def test_read_file_full(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("hello\nworld\n", encoding="utf-8")
    result = read_file(str(target))
    assert result["status"] == "ok"
    assert result["mode"] == "full"
    assert result["content"] == "hello\nworld\n"
    assert result["bytes_read"] == 12


def test_read_file_head_and_tail(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("l1\nl2\nl3\nl4\nl5\n", encoding="utf-8")
    head = read_file(str(target), mode="head", lines=2)
    assert head["status"] == "ok"
    assert head["lines"] == ["l1", "l2"]
    assert head["lines_returned"] == 2
    assert head["more_exists"] is True
    tail = read_file(str(target), mode="tail", lines=2)
    assert tail["status"] == "ok"
    assert tail["lines"] == ["l4", "l5"]
    assert tail["more_exists"] is True


def test_read_file_tail_of_small_file_has_no_more(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("only\n", encoding="utf-8")
    tail = read_file(str(target), mode="tail", lines=20)
    assert tail["status"] == "ok"
    assert tail["lines"] == ["only"]
    assert tail["more_exists"] is False


def test_read_file_tail_without_trailing_newline(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("a\nb\nc", encoding="utf-8")
    tail = read_file(str(target), mode="tail", lines=2)
    assert tail["status"] == "ok"
    assert tail["lines"] == ["b", "c"]


def test_read_file_tail_of_large_file_reads_backward(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("".join(f"line{i}\n" for i in range(5000)), encoding="utf-8")
    tail = read_file(str(target), mode="tail", lines=3)
    assert tail["status"] == "ok"
    assert tail["lines"] == ["line4997", "line4998", "line4999"]
    assert tail["more_exists"] is True
    # Backward with a small step: only the tail chunk was read, not the file.
    assert tail["bytes_read"] < 8192
    assert tail["bytes_read"] < 43890


def test_read_file_head_exact_count_has_no_more(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("a\nb\n", encoding="utf-8")
    head = read_file(str(target), mode="head", lines=5)
    assert head["lines"] == ["a", "b"]
    assert head["more_exists"] is False


# --- 10.1 read_file range mode -------------------------------------------------


def _ten_line_file(tmp_path: Path) -> Path:
    target = tmp_path / "file"
    target.write_text("".join(f"l{i}\n" for i in range(1, 11)), encoding="utf-8")
    return target


def test_read_file_middle_range(tmp_path: Path) -> None:
    target = _ten_line_file(tmp_path)
    result = read_file(str(target), mode="range", lines=3, start_line=4)
    assert result["status"] == "ok"
    assert result["lines"] == ["l4", "l5", "l6"]
    assert result["lines_returned"] == 3
    assert result["first_line"] == 4
    assert result["last_line"] == 6
    assert result["more_before"] is True
    assert result["more_exists"] is True


def test_read_file_range_at_the_start_has_nothing_before(tmp_path: Path) -> None:
    target = _ten_line_file(tmp_path)
    result = read_file(str(target), mode="range", lines=2, start_line=1)
    assert result["lines"] == ["l1", "l2"]
    assert result["first_line"] == 1
    assert result["more_before"] is False
    assert result["more_exists"] is True


def test_read_file_range_at_the_end_has_nothing_after(tmp_path: Path) -> None:
    target = _ten_line_file(tmp_path)
    result = read_file(str(target), mode="range", lines=5, start_line=9)
    assert result["lines"] == ["l9", "l10"]
    assert result["last_line"] == 10
    assert result["more_before"] is True
    assert result["more_exists"] is False


def test_read_file_range_past_the_end_is_empty_with_the_line_count(tmp_path: Path) -> None:
    target = _ten_line_file(tmp_path)
    result = read_file(str(target), mode="range", lines=5, start_line=99)
    assert result["status"] == "ok"
    assert result["lines"] == []
    assert result["lines_returned"] == 0
    assert result["first_line"] == 99
    assert result["last_line"] is None
    assert result["more_before"] is False
    assert result["more_exists"] is False
    assert "10 lines" in result["reason"]


def test_read_file_range_beyond_the_scan_cap_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The cap fires when the scan consumes its bound without reaching the
    # start line — so the file must outlive one chunk and the start must
    # lie beyond the (monkeypatched) cap.
    target = tmp_path / "file"
    target.write_text("".join(f"line{i:05d}\n" for i in range(20000)), encoding="utf-8")
    monkeypatch.setattr(file_tools, "RANGE_SCAN_MAX_BYTES", 1024)
    result = read_file(str(target), mode="range", lines=3, start_line=10000)
    assert result["status"] == "file_too_large"
    assert "range scan cap" in result["reason"]
    assert result["lines"] is None


def test_read_file_range_binary_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_bytes(b"l1\nl2\x00binary\n")
    result = read_file(str(target), mode="range", lines=3, start_line=1)
    assert result["status"] == "is_binary"
    assert result["reason"]


def test_read_file_range_invalid_encoding_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_bytes(b"ok\n" + bytes([0xFF, 0xFE]) + b"\nnext\n")
    result = read_file(str(target), mode="range", lines=3, start_line=2)
    assert result["status"] == "invalid_encoding"
    assert result["reason"]


def test_read_file_range_without_trailing_newline(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("a\nb\nc", encoding="utf-8")
    result = read_file(str(target), mode="range", lines=5, start_line=3)
    assert result["lines"] == ["c"]
    assert result["last_line"] == 3
    assert result["more_exists"] is False


def test_read_file_range_long_line_flagged_truncated(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("short\n" + "x" * 5000 + "\nlast\n", encoding="utf-8")
    result = read_file(str(target), mode="range", lines=3, start_line=2)
    assert result["lines"][0] == "x" * 4096
    assert result["line_truncated"] is True
    assert result["lines"][-1] == "last"


def test_read_file_range_validation(tmp_path: Path) -> None:
    target = _ten_line_file(tmp_path)
    missing = read_file(str(target), mode="range")
    assert missing["status"] == "invalid_chunk"
    assert "requires start_line" in missing["reason"]
    zero = read_file(str(target), mode="range", start_line=0)
    assert zero["status"] == "invalid_chunk"
    assert "at least 1" in zero["reason"]
    other = read_file(str(target), mode="head", start_line=3)
    assert other["status"] == "invalid_chunk"
    assert "range mode only" in other["reason"]


def test_configure_read_limits_installs_the_loader_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The startup bridge installs the loader's validated values into the
    bridge globals, which start unset (ADR 0033)."""
    monkeypatch.setattr(file_tools, "RANGE_SCAN_MAX_BYTES", 64 * 1024 * 1024)
    monkeypatch.setattr(file_tools, "MOUNTINFO_MAX_BYTES", 4 * 1024 * 1024)
    monkeypatch.setattr(file_tools, "DIFF_MAX_LINES", 2000)
    file_tools.configure_read_limits(
        range_scan_max_bytes=4096, mountinfo_max_bytes=8192, diff_max_lines=100
    )
    assert file_tools.RANGE_SCAN_MAX_BYTES == 4096
    assert file_tools.MOUNTINFO_MAX_BYTES == 8192
    assert file_tools.DIFF_MAX_LINES == 100


def test_read_file_binary_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "bin"
    target.write_bytes(b"\x7fELF\x00\x01\x02text")
    result = read_file(str(target))
    assert result["status"] == "is_binary"
    assert result["reason"]


def test_read_file_invalid_encoding_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "latin"
    target.write_bytes(b"caf\xe9 raw bytes")
    result = read_file(str(target))
    assert result["status"] == "invalid_encoding"
    assert result["reason"]


def test_read_file_too_large_reports_size(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fs_io, "FULL_READ_MAX_BYTES", 16)
    target = tmp_path / "big"
    target.write_text("x" * 50, encoding="utf-8")
    result = read_file(str(target))
    assert result["status"] == "file_too_large"
    assert "50 bytes" in result["reason"]
    # Head and tail stay available for the same file.
    head = read_file(str(target), mode="head", lines=2)
    assert head["status"] == "ok"
    assert len(head["lines"]) == 1  # one 50-byte line, capped and flagged
    assert head["more_exists"] is True


def test_read_file_long_lines_flagged_truncated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fs_io, "LINE_MAX_BYTES", 5)
    target = tmp_path / "long"
    target.write_text("abcdefgh\nshort\n", encoding="utf-8")
    head = read_file(str(target), mode="head", lines=10)
    assert head["status"] == "ok"
    assert head["line_truncated"] is True
    assert head["lines"][0] == "abcde"
    assert head["lines"][1] == "short"


def test_read_file_special_file_is_refused(tmp_path: Path) -> None:
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    result = read_file(str(fifo))
    assert result["status"] == "special_file"
    assert result["reason"]


def test_read_file_directory_is_io_error(tmp_path: Path) -> None:
    result = read_file(str(tmp_path))
    assert result["status"] == "io_error"
    assert "directory" in result["reason"].lower()


def test_read_file_missing_is_not_found() -> None:
    result = read_file("/nonexistent/path/xyz")
    assert result["status"] == "not_found"


def test_read_file_relative_is_invalid() -> None:
    result = read_file("relative/path")
    assert result["status"] == "invalid_path"


def test_read_file_follows_symlinks(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.write_text("through\n", encoding="utf-8")
    link = tmp_path / "link"
    link.symlink_to(target)
    result = read_file(str(link))
    assert result["status"] == "ok"
    assert result["content"] == "through\n"


def test_read_file_timeout_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A blocking pseudo-file shape: the bounded read surfaces the timeout.
    def fake_read_bounded(path: str, **kwargs: Any) -> tuple[bytes, bool]:
        return b"", True

    monkeypatch.setattr(file_tools, "read_bounded", fake_read_bounded)
    target = tmp_path / "file"
    target.write_text("x", encoding="utf-8")
    result = read_file(str(target))
    assert result["status"] == "read_timeout"
    assert result["reason"]


def test_configured_full_read_cap_is_honored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bridge test (explicit-config-defaults task 6.1): a small
    configured ``full_read_max_bytes`` makes ``file_too_large`` fire early —
    the served bound is the bridge global's value, not a code default."""
    monkeypatch.setattr(fs_io, "FULL_READ_MAX_BYTES", 8 * 1024 * 1024)
    monkeypatch.setattr(fs_io, "LINE_MAX_BYTES", 4096)
    monkeypatch.setattr(fs_io, "READ_TIMEOUT_SECONDS", 5)
    fs_io.configure_read_limits(full_read_max_bytes=16, line_max_bytes=4096, read_timeout_seconds=5)
    target = tmp_path / "big"
    target.write_text("x" * 50, encoding="utf-8")
    result = read_file(str(target))
    assert result["status"] == "file_too_large"
    assert "16-byte full-read limit" in result["reason"]


def test_configured_read_timeout_surfaces(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A small configured ``read_timeout_seconds`` surfaces ``read_timeout``
    — and the reason names the configured bound, not a code default."""

    def fake_read_bounded(path: str, **kwargs: Any) -> tuple[bytes, bool]:
        return b"", True

    monkeypatch.setattr(file_tools, "read_bounded", fake_read_bounded)
    monkeypatch.setattr(fs_io, "FULL_READ_MAX_BYTES", 8 * 1024 * 1024)
    monkeypatch.setattr(fs_io, "LINE_MAX_BYTES", 4096)
    monkeypatch.setattr(fs_io, "READ_TIMEOUT_SECONDS", 5)
    fs_io.configure_read_limits(
        full_read_max_bytes=8 * 1024 * 1024, line_max_bytes=4096, read_timeout_seconds=2
    )
    target = tmp_path / "file"
    target.write_text("x", encoding="utf-8")
    result = read_file(str(target))
    assert result["status"] == "read_timeout"
    assert "2-second bound" in result["reason"]


def test_read_file_utf8_split_at_scan_cap_is_not_a_decode_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A multi-byte character cut by the scan cap must withhold, not raise.
    monkeypatch.setattr(fs_io, "FULL_READ_MAX_BYTES", 8)
    target = tmp_path / "utf"
    target.write_text("a\nb\nпривет\n", encoding="utf-8")
    head = read_file(str(target), mode="head", lines=2)
    assert head["status"] == "ok"
    assert head["more_exists"] is True


# --- 4.4 list_mounts -----------------------------------------------------------

MOUNTINFO_FIXTURE = """21 20 259:0 / / rw,noatime shared:1 - ext4 /dev/nvme0n1p2 rw,errors=remount-ro
22 21 0:0 / /proc rw,nosuid,nodev,noexec shared:2 - proc proc rw
23 21 0:0 / /sys rw,nosuid,nodev,noexec shared:3 - sysfs sys rw
24 21 0:0 / /mnt/old\\040disk ro,nosuid shared:4 - vfat /dev/sdb1 ro,uid=1000
25 21 0:0 / broken line without a separator
"""


def test_parse_mountinfo_fixture() -> None:
    mounts = file_tools.parse_mountinfo(MOUNTINFO_FIXTURE)
    assert len(mounts) == 4  # the malformed line is skipped
    root = mounts[0]
    assert root == {
        "mountpoint": "/",
        "source": "/dev/nvme0n1p2",
        "fstype": "ext4",
        "read_only": False,
    }
    escaped = mounts[3]
    assert escaped["mountpoint"] == "/mnt/old disk"  # \040 unescaped
    assert escaped["read_only"] is True


def test_list_mounts_reads_the_table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fixture = tmp_path / "mountinfo"
    fixture.write_text(MOUNTINFO_FIXTURE, encoding="utf-8")
    monkeypatch.setattr(file_tools, "MOUNTINFO_PATH", str(fixture))
    result = list_mounts()
    assert result["status"] == "ok"
    assert result["total"] == 4
    assert result["mounts"][0]["mountpoint"] == "/"
    page = list_mounts(offset=2, limit=2)
    assert [mount["mountpoint"] for mount in page["mounts"]] == ["/sys", "/mnt/old disk"]
    assert page["total"] == 4


def test_list_mounts_real_host_table() -> None:
    # The host's own mount table parses and paginates; / is always mounted.
    result = list_mounts()
    assert result["status"] == "ok"
    assert result["total"] >= 1
    assert any(mount["mountpoint"] == "/" for mount in result["mounts"])


def test_list_mounts_bad_page_arguments() -> None:
    negative = list_mounts(offset=-1)
    assert negative["status"] == "invalid_page"
    assert "offset must be at least 0, got -1" in negative["reason"]
    zero = list_mounts(limit=0)
    assert zero["status"] == "invalid_page"
    assert "limit must be at least 1, got 0" in zero["reason"]


def test_read_file_bad_mode_and_lines() -> None:
    mode = read_file("/etc/hostname", mode="middle")
    assert mode["status"] == "invalid_chunk"
    assert "mode must be one of full, head, tail, range" in mode["reason"]
    lines = read_file("/etc/hostname", mode="head", lines=0)
    assert lines["status"] == "invalid_chunk"
    assert "lines must be at least 1, got 0" in lines["reason"]
