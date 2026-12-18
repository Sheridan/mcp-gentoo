"""Unit tests for the mutation tools in ``mcp_gentoo.file_tools``
(add-filesystem-tools 6.1–6.7).

The contract under test: the two write paths (atomic replace on real
filesystems, in-place on pseudo — selected from a fixture mount table), the
protection pre-flight every mutation honours, the operation semantics
(create defaults, delete recursion, rename/copy overwrite flags, edit's
exactly-once replacements and returned diff, chown/chmod recursion), the
audit records, and the classified statuses. Everything lives under
``tmp_path``; the tests run as the invoking user, so ownership assertions
branch on the effective uid.
"""

from __future__ import annotations

import errno
import logging
import os
import re
import stat as stat_module
import time
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import anyio
import pytest

from mcp_gentoo import file_search, file_tools, fs_io, path_protection, repos_conf, sync_state

# Every test in this module calls the gated mutation handlers: the shared
# journal_session fixture opens the session the gate admits, and the
# mutations land in the temporary journal (add-session-history).
pytestmark = pytest.mark.usefixtures("journal_session")


@pytest.fixture(autouse=True)
def restore_protection() -> None:
    """Snapshot the protection state so each test starts from the built-ins."""
    original = path_protection.effective_patterns()
    original_own = path_protection.own_config_path()
    try:
        yield
    finally:
        path_protection.configure(original, own_config_path=original_own)


def protect(*patterns: str) -> None:
    path_protection.configure(tuple(re.compile(pattern) for pattern in patterns))


def run(awaitable_factory: Callable[[], Coroutine[Any, Any, Any]]) -> Any:
    return anyio.run(awaitable_factory)


def create(path: str, **kwargs: Any) -> dict[str, Any]:
    return run(lambda: file_tools.handle_create_path(path, **kwargs))


def delete(path: str, recursive: bool = False) -> dict[str, Any]:
    return run(lambda: file_tools.handle_delete_path(path, recursive=recursive))


def rename(source: str, destination: str, overwrite: bool = False) -> dict[str, Any]:
    return run(lambda: file_tools.handle_rename_path(source, destination, overwrite=overwrite))


def copy(source: str, destination: str, overwrite: bool = False) -> dict[str, Any]:
    return run(lambda: file_tools.handle_copy_path(source, destination, overwrite=overwrite))


def edit(path: str, **kwargs: Any) -> dict[str, Any]:
    return run(lambda: file_tools.handle_edit_file(path, **kwargs))


def chown(path: str, **kwargs: Any) -> dict[str, Any]:
    return run(lambda: file_tools.handle_chown_path(path, **kwargs))


def chmod(path: str, mode: int, recursive: bool = False) -> dict[str, Any]:
    return run(lambda: file_tools.handle_chmod_path(path, mode=mode, recursive=recursive))


# --- 6.1 the write path ---------------------------------------------------------


def test_mount_fstype_picks_the_longest_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = tmp_path / "mountinfo"
    fake.write_text(
        f"21 20 259:0 / / rw - ext4 /dev/sda1 rw\n22 21 0:0 / {tmp_path} rw - sysfs sys rw\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(file_tools, "MOUNTINFO_PATH", str(fake))
    # A path under the tmp_path mount is sysfs; anything else falls to /.
    assert file_tools._mount_fstype(str(tmp_path / "file")) == "sysfs"
    assert file_tools._is_pseudo_filesystem(str(tmp_path / "file"))
    assert file_tools._mount_fstype("/etc/portage/make.conf") == "ext4"
    assert not file_tools._is_pseudo_filesystem("/etc/portage/make.conf")


def test_write_target_selects_the_path_by_mount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        file_tools, "_write_atomic", lambda path, data, info: calls.append("atomic")
    )
    monkeypatch.setattr(file_tools, "_write_in_place", lambda path, data: calls.append("in-place"))
    info = os.stat(__file__)
    fake = tmp_path / "mountinfo"
    fake.write_text(
        f"21 20 259:0 / / rw - ext4 /dev/sda1 rw\n22 21 0:0 / {tmp_path} rw - proc proc rw\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(file_tools, "MOUNTINFO_PATH", str(fake))
    file_tools._write_target(str(tmp_path / "file"), b"x", info)
    assert calls == ["in-place"]
    file_tools._write_target("/etc/hosts", b"x", info)
    assert calls == ["in-place", "atomic"]


def test_atomic_write_preserves_mode_and_owner(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("old content\n", encoding="utf-8")
    os.chmod(target, 0o640)
    before = os.stat(target)
    file_tools._write_atomic(str(target), b"new content\n", before)
    after = os.stat(target)
    assert target.read_text(encoding="utf-8") == "new content\n"
    assert stat_module.S_IMODE(after.st_mode) == 0o640
    assert after.st_uid == before.st_uid
    # No leftover temporary file.
    assert [p.name for p in tmp_path.iterdir()] == ["file"]


def test_failed_atomic_write_leaves_the_original_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "file"
    target.write_text("original\n", encoding="utf-8")

    def exploding_replace(src: str, dst: str) -> None:
        raise OSError(errno.EIO, os.strerror(errno.EIO), dst)

    monkeypatch.setattr(file_tools.os, "replace", exploding_replace)
    with pytest.raises(OSError):
        file_tools._write_atomic(str(target), b"replacement\n", os.stat(target))
    assert target.read_text(encoding="utf-8") == "original\n"
    assert [p.name for p in tmp_path.iterdir()] == ["file"]  # temp removed


# --- 6.2 create_path ------------------------------------------------------------


def test_create_file_defaults_are_umask_independent(tmp_path: Path) -> None:
    previous = os.umask(0o077)
    try:
        target = tmp_path / "new-file"
        result = create(str(target))
    finally:
        os.umask(previous)
    assert result["status"] == "ok"
    assert result["mode"] == "0644"
    assert stat_module.S_IMODE(target.stat().st_mode) == 0o644


def test_create_directory_is_recursive_with_default_modes(tmp_path: Path) -> None:
    previous = os.umask(0o077)
    try:
        target = tmp_path / "a" / "b" / "c"
        result = create(str(target), kind="directory")
    finally:
        os.umask(previous)
    assert result["status"] == "ok"
    assert result["mode"] == "0755"
    assert target.is_dir()
    for level in (tmp_path / "a", tmp_path / "a" / "b", target):
        assert stat_module.S_IMODE(level.stat().st_mode) == 0o755


def test_create_with_explicit_mode_and_owner(tmp_path: Path) -> None:
    target = tmp_path / "owned"
    result = create(str(target), mode=0o600, owner=os.geteuid())
    assert result["status"] == "ok"
    assert result["mode"] == "0600"
    assert target.stat().st_mode & 0o777 == 0o600
    if os.geteuid() == 0:
        assert result["notes"] == []
    else:
        assert result["notes"] == []  # chown to self always works


def test_create_default_ownership_attempts_root_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The spec default is root:root, attempted explicitly — the result must
    # not depend on the daemon's inherited identity (design decision 8).
    target = tmp_path / "default"
    attempts: list[tuple[str, int, int]] = []
    real_chown = os.chown

    def capture_chown(path_arg: object, uid: int, gid: int, *rest: object, **kw: object) -> None:
        attempts.append((os.fspath(str(path_arg)), uid, gid))
        real_chown(path_arg, uid, gid, *rest, **kw)  # type: ignore[call-arg]

    monkeypatch.setattr(file_tools.os, "chown", capture_chown)
    result = create(str(target))
    assert result["status"] == "ok"
    assert (str(target), 0, 0) in attempts
    if os.geteuid() == 0:
        assert target.stat().st_uid == 0
        assert target.stat().st_gid == 0
    else:
        # The dev fallback: chown(0, 0) hits EPERM, the path keeps the
        # inherited ownership, and no note is raised — the default is not
        # a request the daemon failed.
        assert target.stat().st_uid == os.geteuid()
        assert result["notes"] == []


def test_create_default_ownership_falls_back_when_chown_is_denied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A non-root daemon cannot grant root:root: the fallback keeps the
    # inherited ownership, the call still reports ok, and no note is raised
    # — the concession is a debug log, not a surfaced failure.
    target = tmp_path / "fallback"
    real_chown = os.chown

    def deny_root_chown(path_arg: object, uid: int, gid: int, *rest: object, **kw: object) -> None:
        if uid == 0 and gid == 0:
            raise PermissionError(errno.EPERM, os.strerror(errno.EPERM), os.fspath(str(path_arg)))
        real_chown(path_arg, uid, gid, *rest, **kw)  # type: ignore[call-arg]

    monkeypatch.setattr(file_tools.os, "chown", deny_root_chown)
    result = create(str(target))
    assert result["status"] == "ok"
    assert result["notes"] == []
    assert target.stat().st_uid == os.geteuid()
    assert target.stat().st_gid == os.getegid()


def test_create_granting_root_to_a_non_root_daemon_is_a_note(tmp_path: Path) -> None:
    target = tmp_path / "owned"
    result = create(str(target), owner="root")
    assert result["status"] == "ok"
    if os.geteuid() != 0:
        # A non-root daemon cannot grant root — the note says so, and the
        # path keeps its inherited ownership (output hides nothing).
        assert any("could not be set" in note for note in result["notes"])
        assert target.stat().st_uid == os.geteuid()
    else:
        assert result["notes"] == []
        assert target.stat().st_uid == 0


def test_create_over_existing_target_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("x", encoding="utf-8")
    result = create(str(target))
    assert result["status"] == "target_exists"


def test_create_directly_under_root_is_refused() -> None:
    result = create("/mcp-gentoo-test-top-level")
    assert result["status"] == "protected_path"
    assert "root-directory" in result["reason"]
    assert not os.path.exists("/mcp-gentoo-test-top-level")


def test_create_under_a_protected_path_is_refused(tmp_path: Path) -> None:
    protected = tmp_path / "protected"
    protected.mkdir()
    protect(re.escape(str(protected)) + r"/.*")
    result = create(str(protected / "new-file"))
    assert result["status"] == "protected_path"
    assert not (protected / "new-file").exists()


def test_create_file_with_missing_parent_is_not_found(tmp_path: Path) -> None:
    result = create(str(tmp_path / "missing" / "file"))
    assert result["status"] == "not_found"


def test_create_relative_path_is_invalid() -> None:
    assert create("relative/file")["status"] == "invalid_path"


def test_create_bad_kind_is_rejected(tmp_path: Path) -> None:
    result = create(str(tmp_path / "x"), kind="symlink")
    assert result["status"] == "invalid_kind"
    assert "kind must be 'file' or 'directory'" in result["reason"]
    assert not (tmp_path / "x").exists()


# --- 6.3 delete_path ------------------------------------------------------------


def test_delete_file_returns_what_was_removed(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("x", encoding="utf-8")
    result = delete(str(target))
    assert result["status"] == "ok"
    assert result["deleted"] == [str(target)]
    assert not target.exists()


def test_delete_recursive_lists_the_whole_tree(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    (tree / "sub").mkdir(parents=True)
    (tree / "file").write_text("x", encoding="utf-8")
    (tree / "sub" / "inner").write_text("y", encoding="utf-8")
    result = delete(str(tree), recursive=True)
    assert result["status"] == "ok"
    assert set(result["deleted"]) == {
        str(tree / "file"),
        str(tree / "sub" / "inner"),
        str(tree / "sub"),
        str(tree),
    }
    assert not tree.exists()


def test_delete_non_empty_directory_without_flag_is_refused(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "file").write_text("x", encoding="utf-8")
    result = delete(str(tree))
    assert result["status"] == "not_empty_directory"
    assert tree.exists()


def test_delete_empty_directory_succeeds(tmp_path: Path) -> None:
    tree = tmp_path / "empty"
    tree.mkdir()
    result = delete(str(tree))
    assert result["status"] == "ok"
    assert result["deleted"] == [str(tree)]


def test_delete_symlink_leaves_the_target_intact(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.write_text("keep me", encoding="utf-8")
    link = tmp_path / "link"
    link.symlink_to(target)
    result = delete(str(link))
    assert result["status"] == "ok"
    assert not os.path.lexists(link)
    assert target.read_text(encoding="utf-8") == "keep me"


def test_delete_special_file_is_refused(tmp_path: Path) -> None:
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    result = delete(str(fifo))
    assert result["status"] == "special_file"
    assert fifo.exists()


def test_delete_protected_file_is_refused(tmp_path: Path) -> None:
    secret = tmp_path / "protected" / "secret"
    secret.parent.mkdir()
    secret.write_text("x", encoding="utf-8")
    protect(re.escape(str(secret)))
    result = delete(str(secret))
    assert result["status"] == "protected_path"
    assert secret.exists()


def test_delete_recursive_over_protected_descendant_refuses_whole(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    (tree / "sub").mkdir(parents=True)
    (tree / "free").write_text("x", encoding="utf-8")
    secret = tree / "sub" / "secret"
    secret.write_text("x", encoding="utf-8")
    protect(re.escape(str(secret)))
    result = delete(str(tree), recursive=True)
    assert result["status"] == "protected_path"
    assert str(secret) in result["reason"]
    # Nothing was removed: the whole operation refused.
    assert (tree / "free").exists()
    assert secret.exists()
    # The unprotected child goes individually.
    individual = delete(str(tree / "free"))
    assert individual["status"] == "ok"


def test_delete_root_is_refused() -> None:
    result = delete("/")
    assert result["status"] == "protected_path"


def test_delete_recursive_does_not_follow_symlinked_directories(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("x", encoding="utf-8")
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "file").write_text("x", encoding="utf-8")
    (tree / "linked").symlink_to(outside, target_is_directory=True)
    result = delete(str(tree), recursive=True)
    assert result["status"] == "ok"
    assert not tree.exists()
    assert (outside / "keep").read_text(encoding="utf-8") == "x"


def test_delete_missing_is_not_found() -> None:
    assert delete("/nonexistent/path/xyz")["status"] == "not_found"


# --- 10.3 deletion safety: literal paths, resolved transparency --------------


def test_delete_reports_the_resolved_destination(tmp_path: Path) -> None:
    """A symlinked directory component lands the deletion elsewhere — the
    response says where, before and after the fact (design decision 22)."""
    real = tmp_path / "real"
    real.mkdir()
    (real / "file").write_text("x", encoding="utf-8")
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    result = delete(str(link / "file"))
    assert result["status"] == "ok"
    assert result["resolved"] == str(real / "file")
    assert not (real / "file").exists()


def test_delete_wildcard_path_not_found_explains_no_expansion(tmp_path: Path) -> None:
    result = delete(str(tmp_path / "report*.log"))
    assert result["status"] == "not_found"
    assert "no glob or pattern expansion" in result["reason"]
    assert result["resolved"] == str(tmp_path / "report*.log")


def test_delete_file_literally_named_with_wildcard(tmp_path: Path) -> None:
    """Literal semantics cut both ways: a file whose name really carries
    ``*`` is deletable by its full literal path."""
    odd = tmp_path / "report*.pdf"
    odd.write_text("x", encoding="utf-8")
    result = delete(str(odd))
    assert result["status"] == "ok"
    assert not odd.exists()


def test_delete_audit_records_the_resolved_path(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / "file").write_text("x", encoding="utf-8")
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    with caplog.at_level(logging.INFO, logger="mcp_gentoo.file_tools"):
        delete(str(link / "file"))
    records = [r.getMessage() for r in caplog.records if "mutation" in r.getMessage()]
    assert any("resolved" in record and str(real / "file") in record for record in records)


def test_delete_with_a_dotdot_component_is_refused(tmp_path: Path) -> None:
    """The component refusal is pinned at the tool level too: the crafted
    path never reaches the filesystem."""
    result = delete(str(tmp_path / "a" / ".." / "b"))
    assert result["status"] == "invalid_path"
    assert "component" in result["reason"]


# --- 6.4 rename_path / copy_path ------------------------------------------------


def test_rename_moves_the_entry(tmp_path: Path) -> None:
    source = tmp_path / "old"
    source.write_text("data", encoding="utf-8")
    destination = tmp_path / "new"
    result = rename(str(source), str(destination))
    assert result["status"] == "ok"
    assert result["atomic"] is True
    assert destination.read_text(encoding="utf-8") == "data"
    assert not source.exists()


def test_rename_existing_destination_without_flag_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "old"
    source.write_text("data", encoding="utf-8")
    destination = tmp_path / "new"
    destination.write_text("other", encoding="utf-8")
    result = rename(str(source), str(destination))
    assert result["status"] == "target_exists"
    assert destination.read_text(encoding="utf-8") == "other"


def test_rename_with_overwrite_replaces(tmp_path: Path) -> None:
    source = tmp_path / "old"
    source.write_text("data", encoding="utf-8")
    destination = tmp_path / "new"
    destination.write_text("other", encoding="utf-8")
    result = rename(str(source), str(destination), overwrite=True)
    assert result["status"] == "ok"
    assert destination.read_text(encoding="utf-8") == "data"
    assert not source.exists()


def test_rename_cross_device_falls_back_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "old"
    source.write_text("data", encoding="utf-8")
    destination = tmp_path / "new"

    def exploding_replace(src: str, dst: str) -> None:
        raise OSError(errno.EXDEV, os.strerror(errno.EXDEV), dst)

    monkeypatch.setattr(file_tools.os, "replace", exploding_replace)
    result = rename(str(source), str(destination))
    assert result["status"] == "ok"
    assert result["atomic"] is False
    assert any("not atomic" in note for note in result["notes"])
    assert destination.read_text(encoding="utf-8") == "data"
    assert not source.exists()


def test_rename_protected_source_is_refused(tmp_path: Path) -> None:
    secret = tmp_path / "secret"
    secret.write_text("x", encoding="utf-8")
    protect(re.escape(str(secret)))
    result = rename(str(secret), str(tmp_path / "moved"))
    assert result["status"] == "protected_path"
    assert secret.exists()


def test_rename_protected_destination_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "old"
    source.write_text("x", encoding="utf-8")
    protected_dir = tmp_path / "protected"
    protected_dir.mkdir()
    protect(re.escape(str(protected_dir)) + r"/.*")
    result = rename(str(source), str(protected_dir / "new"))
    assert result["status"] == "protected_path"
    assert source.exists()


def test_rename_own_configuration_is_refused(tmp_path: Path) -> None:
    config = tmp_path / "mcp-gentoo.toml"
    config.write_text("[server]\n", encoding="utf-8")
    path_protection.configure(path_protection.builtin_patterns(), own_config_path=str(config))
    result = rename(str(config), str(tmp_path / "moved"))
    assert result["status"] == "protected_path"
    assert "own configuration" in result["reason"]


def test_rename_directory_with_protected_descendant_refuses(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    secret = tree / "secret"
    secret.write_text("x", encoding="utf-8")
    protect(re.escape(str(secret)))
    result = rename(str(tree), str(tmp_path / "moved"))
    assert result["status"] == "protected_path"
    assert tree.exists()


def test_copy_file_preserves_content_and_mode(tmp_path: Path) -> None:
    source = tmp_path / "old"
    source.write_text("data\n", encoding="utf-8")
    os.chmod(source, 0o640)
    destination = tmp_path / "new"
    result = copy(str(source), str(destination))
    assert result["status"] == "ok"
    assert destination.read_text(encoding="utf-8") == "data\n"
    assert stat_module.S_IMODE(destination.stat().st_mode) == 0o640


def test_copy_resolves_single_file_symlinks_to_content(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.write_text("content\n", encoding="utf-8")
    link = tmp_path / "link"
    link.symlink_to(target)
    destination = tmp_path / "copy"
    result = copy(str(link), str(destination))
    assert result["status"] == "ok"
    assert destination.read_text(encoding="utf-8") == "content\n"
    assert not destination.is_symlink()


def test_copy_tree_preserves_symlinked_directories_without_cycling(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    (tree / "sub").mkdir(parents=True)
    (tree / "sub" / "file").write_text("x", encoding="utf-8")
    (tree / "cycle").symlink_to(tree, target_is_directory=True)
    destination = tmp_path / "copy"
    result = copy(str(tree), str(destination))
    assert result["status"] == "ok"
    assert (destination / "sub" / "file").read_text(encoding="utf-8") == "x"
    assert (destination / "cycle").is_symlink()


def test_copy_existing_destination_without_flag_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "old"
    source.write_text("data", encoding="utf-8")
    destination = tmp_path / "new"
    destination.write_text("other", encoding="utf-8")
    result = copy(str(source), str(destination))
    assert result["status"] == "target_exists"


def test_copy_protected_source_with_open_destination_is_allowed(tmp_path: Path) -> None:
    # A copy's source is a read: protection guards mutations only.
    secret = tmp_path / "protected" / "file"
    secret.parent.mkdir()
    secret.write_text("x", encoding="utf-8")
    protect(re.escape(str(secret.parent)) + r"/.*")
    destination = tmp_path / "copy"
    result = copy(str(secret), str(destination))
    assert result["status"] == "ok"
    assert destination.read_text(encoding="utf-8") == "x"


def test_copy_protected_destination_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "old"
    source.write_text("x", encoding="utf-8")
    protected_dir = tmp_path / "protected"
    protected_dir.mkdir()
    protect(re.escape(str(protected_dir)) + r"/.*")
    result = copy(str(source), str(protected_dir / "new"))
    assert result["status"] == "protected_path"


def test_copy_missing_source_is_not_found(tmp_path: Path) -> None:
    assert copy(str(tmp_path / "missing"), str(tmp_path / "new"))["status"] == "not_found"


def test_copy_special_file_is_refused(tmp_path: Path) -> None:
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    result = copy(str(fifo), str(tmp_path / "new"))
    assert result["status"] == "special_file"


# --- 6.5 edit_file ---------------------------------------------------------------


def test_edit_replacement_returns_the_diff(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("line1\nline2\nline3\n", encoding="utf-8")
    result = edit(str(target), replacements=[{"old": "line2", "new": "line-two"}])
    assert result["status"] == "ok"
    assert result["written"] is True
    assert target.read_text(encoding="utf-8") == "line1\nline-two\nline3\n"
    assert "-line2" in result["diff"]
    assert "+line-two" in result["diff"]
    assert result["diff"].startswith("--- ")


def test_edit_full_content_replacement(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("old\n", encoding="utf-8")
    result = edit(str(target), content="brand new\n")
    assert result["status"] == "ok"
    assert target.read_text(encoding="utf-8") == "brand new\n"
    assert "-old" in result["diff"]
    assert "+brand new" in result["diff"]


def test_edit_sequential_replacements_see_preceding_results(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("a c\n", encoding="utf-8")
    result = edit(
        str(target),
        replacements=[{"old": "a", "new": "b"}, {"old": "c", "new": "d"}],
    )
    assert result["status"] == "ok"
    assert target.read_text(encoding="utf-8") == "b d\n"


def test_edit_ambiguous_old_is_refused_without_writing(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("x y x\n", encoding="utf-8")
    result = edit(str(target), replacements=[{"old": "x", "new": "z"}])
    assert result["status"] == "ambiguous_match"
    assert "2 times" in result["reason"]
    assert target.read_text(encoding="utf-8") == "x y x\n"


def test_edit_absent_old_is_refused_without_writing(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("hello\n", encoding="utf-8")
    result = edit(str(target), replacements=[{"old": "absent", "new": "z"}])
    assert result["status"] == "no_match"
    assert target.read_text(encoding="utf-8") == "hello\n"


def test_edit_no_op_returns_empty_diff_without_rewriting(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("same\n", encoding="utf-8")
    before = target.stat()
    result = edit(str(target), replacements=[{"old": "same", "new": "same"}])
    assert result["status"] == "ok"
    assert result["written"] is False
    assert result["diff"] == ""
    after = target.stat()
    assert after.st_ino == before.st_ino  # the inode was not replaced


def test_edit_preserves_mode(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("x\n", encoding="utf-8")
    os.chmod(target, 0o640)
    result = edit(str(target), content="y\n")
    assert result["status"] == "ok"
    assert stat_module.S_IMODE(target.stat().st_mode) == 0o640


def test_edit_binary_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "bin"
    target.write_bytes(b"\x00\x01binary")
    result = edit(str(target), content="text")
    assert result["status"] == "is_binary"
    assert target.read_bytes() == b"\x00\x01binary"


def test_edit_invalid_encoding_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "latin"
    target.write_bytes(b"caf\xe9")
    result = edit(str(target), content="text")
    assert result["status"] == "invalid_encoding"


def test_edit_too_large_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fs_io, "FULL_READ_MAX_BYTES", 8)
    target = tmp_path / "big"
    target.write_text("x" * 50, encoding="utf-8")
    result = edit(str(target), content="y")
    assert result["status"] == "file_too_large"


def test_edit_diff_truncation_reports_the_total(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(file_tools, "DIFF_MAX_LINES", 3)
    target = tmp_path / "file"
    target.write_text("a\nb\nc\nd\ne\n", encoding="utf-8")
    result = edit(str(target), content="1\n2\n3\n4\n5\n")
    assert result["status"] == "ok"
    assert result["diff_truncated"] is True
    assert result["diff_lines_total"] > 3


def test_edit_protected_path_is_refused(tmp_path: Path) -> None:
    secret = tmp_path / "protected" / "file"
    secret.parent.mkdir()
    secret.write_text("x\n", encoding="utf-8")
    protect(re.escape(str(secret.parent)) + r"/.*")
    result = edit(str(secret), content="y\n")
    assert result["status"] == "protected_path"
    assert secret.read_text(encoding="utf-8") == "x\n"


def test_edit_special_file_is_refused(tmp_path: Path) -> None:
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    result = edit(str(fifo), content="x")
    assert result["status"] == "special_file"


def test_edit_requires_exactly_one_mode(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("x", encoding="utf-8")
    neither = edit(str(target))
    assert neither["status"] == "invalid_payload"
    assert "exactly one" in neither["reason"]
    both = edit(str(target), content="y", replacements=[{"old": "x", "new": "y"}])
    assert both["status"] == "invalid_payload"
    assert "exactly one" in both["reason"]
    assert target.read_text(encoding="utf-8") == "x"


def test_edit_rejects_malformed_replacements(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("x", encoding="utf-8")
    result = edit(str(target), replacements=[{"old": "x"}])
    assert result["status"] == "invalid_payload"
    assert "replacements[0]" in result["reason"]
    assert target.read_text(encoding="utf-8") == "x"


def test_edit_missing_path_is_not_found() -> None:
    assert edit("/nonexistent/path/xyz", content="x")["status"] == "not_found"


# --- 6.6 chown_path / chmod_path ------------------------------------------------


def test_chmod_sets_the_mode(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("x", encoding="utf-8")
    result = chmod(str(target), 0o600)
    assert result["status"] == "ok"
    assert result["mode"] == "0600"
    assert target.stat().st_mode & 0o777 == 0o600


def test_chmod_recursive_applies_to_the_subtree(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    (tree / "sub").mkdir(parents=True)
    (tree / "file").write_text("x", encoding="utf-8")
    (tree / "sub" / "inner").write_text("y", encoding="utf-8")
    result = chmod(str(tree), 0o750, recursive=True)
    assert result["status"] == "ok"
    assert tree.stat().st_mode & 0o777 == 0o750
    assert (tree / "file").stat().st_mode & 0o777 == 0o750
    assert (tree / "sub" / "inner").stat().st_mode & 0o777 == 0o750


def test_chmod_invalid_mode_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("x", encoding="utf-8")
    result = chmod(str(target), 0o10000)
    assert result["status"] == "invalid_mode"


def test_chmod_protected_path_is_refused(tmp_path: Path) -> None:
    secret = tmp_path / "secret"
    secret.write_text("x", encoding="utf-8")
    protect(re.escape(str(secret)))
    result = chmod(str(secret), 0o600)
    assert result["status"] == "protected_path"


def test_chmod_recursive_over_protected_descendant_refuses(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    secret = tree / "secret"
    secret.write_text("x", encoding="utf-8")
    protect(re.escape(str(secret)))
    result = chmod(str(tree), 0o777, recursive=True)
    assert result["status"] == "protected_path"
    assert str(secret) in result["reason"]


def test_chmod_root_is_refused() -> None:
    assert chmod("/", 0o755)["status"] == "protected_path"


def test_chmod_symlink_acts_on_the_target(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.write_text("x", encoding="utf-8")
    link = tmp_path / "link"
    link.symlink_to(target)
    result = chmod(str(link), 0o600)
    assert result["status"] == "ok"
    assert target.stat().st_mode & 0o777 == 0o600
    assert link.is_symlink()


def test_chmod_special_file_is_refused(tmp_path: Path) -> None:
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    assert chmod(str(fifo), 0o600)["status"] == "special_file"


def test_chmod_recursive_skips_symlinks_and_says_so(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "file").write_text("x", encoding="utf-8")
    (tree / "link").symlink_to(tree / "file")
    result = chmod(str(tree), 0o600, recursive=True)
    assert result["status"] == "ok"
    assert any("skipped" in note for note in result["notes"])


def test_chown_to_self_succeeds(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("x", encoding="utf-8")
    result = chown(str(target), owner=os.geteuid(), group=os.getegid())
    assert result["status"] == "ok"
    assert target.stat().st_uid == os.geteuid()


def test_chown_unknown_user_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("x", encoding="utf-8")
    result = chown(str(target), owner="no-such-user-xyz")
    assert result["status"] == "invalid_owner"


def test_chown_without_owner_or_group_is_rejected(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("x", encoding="utf-8")
    result = chown(str(target))
    assert result["status"] == "invalid_owner"
    assert "owner and/or a group" in result["reason"]


def test_chown_recursive_over_protected_descendant_refuses(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    secret = tree / "secret"
    secret.write_text("x", encoding="utf-8")
    protect(re.escape(str(secret)))
    result = chown(str(tree), owner=os.geteuid(), recursive=True)
    assert result["status"] == "protected_path"


def test_chown_missing_path_is_not_found() -> None:
    assert chown("/nonexistent/path/xyz", owner=os.geteuid())["status"] == "not_found"


# --- 7.2 the path-scoped sync guard -------------------------------------------


def test_mutations_under_the_repository_base_refuse_during_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "repos"
    base.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file").write_text("x\n", encoding="utf-8")
    monkeypatch.setattr(sync_state, "is_syncing", lambda: True)
    monkeypatch.setenv(repos_conf.REPOS_BASE_ENV_VAR, str(base))
    # An edit under the base refuses — even for a path that does not exist.
    result = edit(str(base / "gentoo" / "file"), content="y\n")
    assert result["status"] == "sync_in_progress"
    assert "synchronization" in result["reason"]
    # A rename whose source is under the base refuses.
    source = base / "src"
    source.write_text("x", encoding="utf-8")
    assert rename(str(source), str(outside / "dst"))["status"] == "sync_in_progress"
    # A copy whose destination is under the base refuses.
    assert copy(str(outside / "file"), str(base / "dst"))["status"] == "sync_in_progress"
    # A mutation outside the base proceeds normally.
    assert edit(str(outside / "file"), content="y\n")["status"] == "ok"


def test_mutations_proceed_when_no_sync_runs(tmp_path: Path) -> None:
    # The guard is inert outside a synchronization: the real predicate says
    # idle, and every mutation above runs under exactly this condition.
    target = tmp_path / "file"
    target.write_text("x\n", encoding="utf-8")
    assert edit(str(target), content="y\n")["status"] == "ok"


# --- 6.7 audit logging -----------------------------------------------------------


def test_successful_edit_is_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    target = tmp_path / "file"
    target.write_text("x\n", encoding="utf-8")
    with caplog.at_level(logging.INFO, logger="mcp_gentoo.file_tools"):
        result = edit(str(target), content="y\n")
    assert result["status"] == "ok"
    records = [r.getMessage() for r in caplog.records if "mutation" in r.getMessage()]
    assert any(str(target) in message and "edit" in message for message in records)


def test_refused_edit_is_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    secret = tmp_path / "secret"
    secret.write_text("x\n", encoding="utf-8")
    protect(re.escape(str(secret)))
    with caplog.at_level(logging.INFO, logger="mcp_gentoo.file_tools"):
        result = edit(str(secret), content="y\n")
    assert result["status"] == "protected_path"
    records = [r.getMessage() for r in caplog.records if "mutation" in r.getMessage()]
    assert any("protected_path" in message for message in records)


def test_search_lifecycle_is_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    directory = tmp_path / "tree"
    directory.mkdir()
    (directory / "file").write_text("needle\n", encoding="utf-8")
    with caplog.at_level(logging.INFO, logger="mcp_gentoo.file_search"):
        launched = file_search.handle_search_files([str(directory)], content="needle")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if file_search.handle_search_status(launched["search_id"])["phase"] != "running":
                break
            time.sleep(0.005)
    messages = [r.getMessage() for r in caplog.records]
    assert any("launched" in message for message in messages)
    assert any("completed" in message for message in messages)
