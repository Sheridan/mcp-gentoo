"""The filesystem tool statuses and the OS-error mapping (add-filesystem-tools 3.1).

Every failed filesystem operation returns a status from this set with a
human- and LLM-readable reason (query-conventions: tool output hides
nothing). The shared ``sync_in_progress`` refusal is not restated here — it
belongs to :mod:`mcp_gentoo.sync_state` and the query-conventions
convention; the two carry the same string by construction.
"""

from __future__ import annotations

import errno
from enum import StrEnum

OK = "ok"
"""The success status every filesystem tool reports.

Not a member of :class:`FsStatus`: that set is the *failure* statuses the
spec fixes, and a success needs no classification.
"""


class FsStatus(StrEnum):
    """The classified failure statuses the filesystem tools report.

    The spec (``filesystem-tools``) fixes the set; each status exists so a
    refusal names its cause in one token an LLM client can branch on, with
    the detail in the accompanying reason.
    """

    PROTECTED_PATH = "protected_path"
    NOT_FOUND = "not_found"
    TARGET_EXISTS = "target_exists"
    NOT_EMPTY_DIRECTORY = "not_empty_directory"
    NOT_A_DIRECTORY = "not_a_directory"
    IS_BINARY = "is_binary"
    INVALID_ENCODING = "invalid_encoding"
    INVALID_PATTERN = "invalid_pattern"
    INVALID_PATH = "invalid_path"
    INVALID_OWNER = "invalid_owner"
    INVALID_MODE = "invalid_mode"
    INVALID_KIND = "invalid_kind"
    INVALID_PAYLOAD = "invalid_payload"
    SPECIAL_FILE = "special_file"
    READ_TIMEOUT = "read_timeout"
    FILE_TOO_LARGE = "file_too_large"
    NO_MATCH = "no_match"
    AMBIGUOUS_MATCH = "ambiguous_match"
    READ_ONLY_FS = "read_only_fs"
    PERMISSION_DENIED = "permission_denied"
    IO_ERROR = "io_error"


_ERRNO_STATUS: dict[int, FsStatus] = {
    errno.EROFS: FsStatus.READ_ONLY_FS,
    errno.EACCES: FsStatus.PERMISSION_DENIED,
    errno.EPERM: FsStatus.PERMISSION_DENIED,
    errno.ENOENT: FsStatus.NOT_FOUND,
    errno.EEXIST: FsStatus.TARGET_EXISTS,
    errno.ENOTEMPTY: FsStatus.NOT_EMPTY_DIRECTORY,
    errno.ENOTDIR: FsStatus.NOT_A_DIRECTORY,
}
"""The errno table the spec fixes; everything else is an ``io_error``."""


def status_for_error(exc: OSError) -> FsStatus:
    """The status an :exc:`OSError` maps onto; unmapped errors are ``io_error``."""
    err = exc.errno
    if err is None:
        return FsStatus.IO_ERROR
    return _ERRNO_STATUS.get(err, FsStatus.IO_ERROR)


def reason_for_error(exc: OSError) -> str:
    """The OS message carried as the refusal reason, errno included."""
    return str(exc)
