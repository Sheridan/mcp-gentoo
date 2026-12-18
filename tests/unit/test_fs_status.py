"""Unit tests for ``mcp_gentoo.fs_status`` (add-filesystem-tools 3.1).

The contract under test: the status set the spec fixes, and the errno
table that maps OS errors onto it — mapped statuses for the seven named
errnos, ``io_error`` for everything else, carrying the OS message.
"""

from __future__ import annotations

import errno
import os

import pytest

from mcp_gentoo.fs_status import FsStatus, reason_for_error, status_for_error


@pytest.mark.parametrize(
    ("err", "expected"),
    [
        (errno.EROFS, FsStatus.READ_ONLY_FS),
        (errno.EACCES, FsStatus.PERMISSION_DENIED),
        (errno.EPERM, FsStatus.PERMISSION_DENIED),
        (errno.ENOENT, FsStatus.NOT_FOUND),
        (errno.EEXIST, FsStatus.TARGET_EXISTS),
        (errno.ENOTEMPTY, FsStatus.NOT_EMPTY_DIRECTORY),
        (errno.ENOTDIR, FsStatus.NOT_A_DIRECTORY),
    ],
)
def test_mapped_errnos(err: int, expected: FsStatus) -> None:
    assert status_for_error(OSError(err, os.strerror(err))) is expected


@pytest.mark.parametrize("err", [errno.ENOSPC, errno.ELOOP, errno.ENAMETOOLONG, errno.EXDEV])
def test_unmapped_errnos_are_io_error(err: int) -> None:
    assert status_for_error(OSError(err, os.strerror(err))) is FsStatus.IO_ERROR


def test_error_without_errno_is_io_error() -> None:
    assert status_for_error(OSError("something odd")) is FsStatus.IO_ERROR


def test_reason_carries_the_os_message() -> None:
    exc = OSError(errno.EROFS, os.strerror(errno.EROFS), "/etc/portage/make.conf")
    reason = reason_for_error(exc)
    assert "Read-only file system" in reason
    assert str(errno.EROFS) in reason


def test_status_set_matches_the_spec() -> None:
    # The spec (filesystem-tools) fixes the set; a rename is a breaking change.
    assert {status.value for status in FsStatus} == {
        "protected_path",
        "not_found",
        "target_exists",
        "not_empty_directory",
        "not_a_directory",
        "is_binary",
        "invalid_encoding",
        "invalid_pattern",
        "invalid_path",
        "invalid_owner",
        "invalid_mode",
        "invalid_kind",
        "invalid_payload",
        "special_file",
        "read_timeout",
        "file_too_large",
        "no_match",
        "ambiguous_match",
        "read_only_fs",
        "permission_denied",
        "io_error",
    }
