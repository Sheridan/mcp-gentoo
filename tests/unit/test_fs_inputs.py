"""Unit tests for ``mcp_gentoo.fs_inputs`` (add-filesystem-tools 3.2).

The contract under test: every malformed input raises :class:`FsInputError`
with the classified status and a readable reason, and every valid input
comes back normalized — absolute paths normalized, owner/group resolved to
ids, modes range-checked, patterns compiled under the length cap.
"""

from __future__ import annotations

import pwd

import pytest

from mcp_gentoo.config import PATTERN_MAX_LENGTH
from mcp_gentoo.fs_inputs import (
    FsInputError,
    compile_pattern,
    resolve_group,
    resolve_owner,
    validate_mode,
    validate_path,
)
from mcp_gentoo.fs_status import FsStatus


def test_trailing_and_doubled_separators_collapse() -> None:
    assert validate_path("/etc/portage/") == "/etc/portage"
    assert validate_path("/etc//portage") == "/etc/portage"


@pytest.mark.parametrize(
    "path",
    [
        "/etc/./portage",
        "/etc/../etc/portage",
        "/.",
        "/..",
        "/etc/portage/..",
        "/etc/./",
    ],
)
def test_dot_components_are_refused_never_collapsed(path: str) -> None:
    """Design decision 21: a path carrying a ``.`` or ``..`` component is
    crafted or careless — refused, so the trick is visible at the door
    instead of silently rewritten."""
    with pytest.raises(FsInputError) as excinfo:
        validate_path(path)
    assert excinfo.value.status is FsStatus.INVALID_PATH
    assert "component" in excinfo.value.reason


def test_a_dot_inside_a_name_is_not_a_component() -> None:
    assert validate_path("/etc/.hidden") == "/etc/.hidden"
    assert validate_path("/var/...") == "/var/..."


@pytest.mark.parametrize("path", ["etc/portage", "", "   ", "/etc/\0passwd", None, 5, ["a"]])
def test_invalid_paths_are_refused(path: object) -> None:
    with pytest.raises(FsInputError) as excinfo:
        validate_path(path)
    assert excinfo.value.status is FsStatus.INVALID_PATH
    assert excinfo.value.reason


def test_root_path_is_valid() -> None:
    assert validate_path("/") == "/"


def test_owner_resolution() -> None:
    assert resolve_owner(None) is None
    assert resolve_owner("root") == 0
    assert resolve_owner(1000) == 1000


@pytest.mark.parametrize("owner", ["no-such-user-xyz", -1, True, 1.5, ""])
def test_invalid_owner_is_refused(owner: object) -> None:
    with pytest.raises(FsInputError) as excinfo:
        resolve_owner(owner)
    assert excinfo.value.status is FsStatus.INVALID_OWNER
    assert excinfo.value.reason


def test_root_uid_resolves_to_root_name() -> None:
    # The name database the tools resolve against is the system's.
    assert resolve_owner("root") == pwd.getpwuid(0).pw_uid


def test_group_resolution() -> None:
    assert resolve_group(None) is None
    assert resolve_group("root") == 0
    assert resolve_group(1000) == 1000


@pytest.mark.parametrize("group", ["no-such-group-xyz", -1, True, 1.5])
def test_invalid_group_is_refused(group: object) -> None:
    with pytest.raises(FsInputError) as excinfo:
        resolve_group(group)
    assert excinfo.value.status is FsStatus.INVALID_OWNER
    assert excinfo.value.reason


@pytest.mark.parametrize("mode", [0, 0o644, 0o755, 0o7777, 0o4755])
def test_valid_modes_pass(mode: int) -> None:
    assert validate_mode(mode) == mode


@pytest.mark.parametrize("mode", [-1, 0o10000, True, "644", 1.5, None])
def test_invalid_modes_are_refused(mode: object) -> None:
    with pytest.raises(FsInputError) as excinfo:
        validate_mode(mode)
    assert excinfo.value.status is FsStatus.INVALID_MODE
    assert excinfo.value.reason


def test_pattern_compiles() -> None:
    compiled = compile_pattern(r"\.conf$")
    assert compiled.search("/etc/portage/package.use") is None
    assert compiled.search("/etc/portage/use.conf") is not None


@pytest.mark.parametrize("pattern", ["[unclosed", "a" * (PATTERN_MAX_LENGTH + 1), 5, None])
def test_invalid_patterns_are_refused(pattern: object) -> None:
    with pytest.raises(FsInputError) as excinfo:
        compile_pattern(pattern)
    assert excinfo.value.status is FsStatus.INVALID_PATTERN
    assert excinfo.value.reason


def test_pattern_at_the_cap_compiles() -> None:
    assert compile_pattern("a" * PATTERN_MAX_LENGTH) is not None
