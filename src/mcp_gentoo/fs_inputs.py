"""Input validation for the filesystem tools (add-filesystem-tools 3.2).

The helpers every tool runs before touching the filesystem: the
absolute-path requirement, owner/group resolution, octal mode validation,
and pattern compilation. Each raises :class:`FsInputError` carrying the
classified status and the LLM-readable reason; handlers catch it and shape
their tool-specific response — the conventions promise the domain, not a
repair.
"""

from __future__ import annotations

import grp
import os
import pwd
import re

from mcp_gentoo.config import PATTERN_MAX_LENGTH
from mcp_gentoo.fs_status import FsStatus


class FsInputError(Exception):
    """One input the tool cannot use, carrying its status and reason.

    Attributes:
        status: The classified status (``invalid_path``, ``invalid_owner``,
            ``invalid_mode``, ``invalid_pattern``, ``invalid_kind``,
            ``invalid_payload``).
        reason: The human- and LLM-readable reason.
    """

    def __init__(self, status: FsStatus, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


def validate_path(path: object) -> str:
    """Return *path* normalized, refusing anything that is not an absolute path.

    The daemon's working directory is not a meaningful base, so relative,
    empty, or NUL-containing arguments are refused as ``invalid_path``. A
    path carrying a ``.`` or ``..`` component is refused as well: such a
    path is crafted or at least careless, and collapsing it silently would
    hide what the caller actually asked for — the refusal makes every
    traversal attempt visible at the door (design decision 21). Trailing
    slashes and doubled separators carry no traversal intent and keep
    collapsing, so every later check sees one canonical form.
    """
    if not isinstance(path, str):
        raise FsInputError(
            FsStatus.INVALID_PATH,
            f"a path argument must be a string, got {type(path).__name__}",
        )
    if not path.strip():
        raise FsInputError(FsStatus.INVALID_PATH, "the path argument must be a non-empty string")
    if "\0" in path:
        raise FsInputError(FsStatus.INVALID_PATH, "the path argument contains a NUL byte")
    if not path.startswith("/"):
        raise FsInputError(
            FsStatus.INVALID_PATH,
            f"the path {path!r} is not absolute — the server requires absolute paths",
        )
    for component in path.split("/"):
        if component in (".", ".."):
            raise FsInputError(
                FsStatus.INVALID_PATH,
                f"the path {path!r} carries a {component!r} component — paths must be "
                "fully specified: '.' and '..' are refused, never silently collapsed",
            )
    return os.path.normpath(path)


def resolve_owner(owner: object) -> int | None:
    """The uid for *owner*: a name through the user database, or a numeric id.

    ``None`` means "not specified" — callers keep the existing owner. An
    unresolvable name or a malformed value is ``invalid_owner``.
    """
    if owner is None:
        return None
    if isinstance(owner, str):
        try:
            return pwd.getpwnam(owner).pw_uid
        except KeyError:
            raise FsInputError(FsStatus.INVALID_OWNER, f"no such user: {owner!r}") from None
    if isinstance(owner, bool) or not isinstance(owner, int):
        raise FsInputError(
            FsStatus.INVALID_OWNER, f"owner must be a user name or numeric id, got {owner!r}"
        )
    if owner < 0:
        raise FsInputError(FsStatus.INVALID_OWNER, f"owner id must not be negative, got {owner}")
    return owner


def resolve_group(group: object) -> int | None:
    """The gid for *group*: a name through the group database, or a numeric id.

    ``None`` means "not specified" — callers keep the existing group. An
    unresolvable name or a malformed value is ``invalid_owner``.
    """
    if group is None:
        return None
    if isinstance(group, str):
        try:
            return grp.getgrnam(group).gr_gid
        except KeyError:
            raise FsInputError(FsStatus.INVALID_OWNER, f"no such group: {group!r}") from None
    if isinstance(group, bool) or not isinstance(group, int):
        raise FsInputError(
            FsStatus.INVALID_OWNER, f"group must be a group name or numeric id, got {group!r}"
        )
    if group < 0:
        raise FsInputError(FsStatus.INVALID_OWNER, f"group id must not be negative, got {group}")
    return group


def validate_mode(mode: object) -> int:
    """The octal mode, refusing anything outside 0–07777.

    The accepted range covers the ordinary permission bits plus the
    setuid/setgid/sticky bits; a bool is a wrong type, not a mode.
    """
    if isinstance(mode, bool) or not isinstance(mode, int):
        raise FsInputError(FsStatus.INVALID_MODE, f"mode must be an integer in octal, got {mode!r}")
    if not 0 <= mode <= 0o7777:
        raise FsInputError(
            FsStatus.INVALID_MODE, f"mode {mode:o} is outside the valid octal range 0–07777"
        )
    return mode


def compile_pattern(pattern: object, *, name: str = "pattern") -> re.Pattern[str]:
    """Compile a tool-supplied regular expression under the length cap.

    The grammar is query-conventions': case-sensitive with search
    (unanchored) semantics. An over-long pattern or one that cannot compile
    is ``invalid_pattern`` — the cap bounds the backtracking engine's
    ReDoS surface (design decision 5).
    """
    if not isinstance(pattern, str):
        raise FsInputError(
            FsStatus.INVALID_PATTERN,
            f"the {name} must be a string, got {type(pattern).__name__}",
        )
    if len(pattern) > PATTERN_MAX_LENGTH:
        raise FsInputError(
            FsStatus.INVALID_PATTERN,
            f"the {name} exceeds the {PATTERN_MAX_LENGTH}-character cap",
        )
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise FsInputError(
            FsStatus.INVALID_PATTERN,
            f"the {name} {pattern!r} is not a valid regular expression: {exc}",
        ) from exc
