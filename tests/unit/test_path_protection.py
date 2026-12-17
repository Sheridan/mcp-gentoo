"""Unit tests for ``mcp_gentoo.path_protection`` (add-filesystem-tools 2.3–2.5).

The contract under test: one shared predicate that refuses mutations of
protected paths — anchored, case-sensitive patterns over the literal and
resolved forms with the ancestor rule — plus the hard-coded root-directory,
own-configuration, and pseudo-filesystem rules, the special-file refusal,
and the protected-descendant walk for recursive operations. No test here
touches a real protected path: every pattern is scoped to ``tmp_path`` so
the suite never depends on — or threatens — the host.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from mcp_gentoo import path_protection
from mcp_gentoo.path_protection import (
    EntryKind,
    MutationRequest,
    check_mutation,
    classify,
    effective_patterns,
    protection_violation,
)


@pytest.fixture(autouse=True)
def restore_module_state() -> None:
    """Snapshot the module state so each test starts from the built-in minimum."""
    original_patterns = effective_patterns()
    original_own = path_protection.own_config_path()
    original_data = path_protection.data_dir()
    try:
        yield
    finally:
        path_protection.configure(
            original_patterns, own_config_path=original_own, data_dir=original_data
        )


def protect(*patterns: str) -> None:
    """Configure exactly *patterns* as the effective set (built-ins dropped)."""
    path_protection.configure(tuple(re.compile(pattern) for pattern in patterns))


def escaped(path: str) -> str:
    """The literal regex for *path*, for tmp_path-scoped patterns."""
    return re.escape(path)


# --- default state and the built-in minimum ---------------------------------


def test_default_state_serves_the_builtin_minimum() -> None:
    assert protection_violation("/etc/passwd") is not None
    assert protection_violation("/boot/grub/x") is not None
    assert protection_violation("/etc/hostname") is None


# --- 2.3: the pattern predicate ---------------------------------------------


def test_ancestor_rule_protects_the_whole_subtree() -> None:
    protect(escaped("/srv/protected"))
    assert protection_violation("/srv/protected") is not None
    assert protection_violation("/srv/protected/x") is not None
    assert protection_violation("/srv/protected/x/y") is not None
    assert protection_violation("/srv/protected-backup") is None


def test_matching_is_anchored_and_case_sensitive() -> None:
    protect(escaped("/etc/passwd"))
    assert protection_violation("/etc/passwd") is not None
    assert protection_violation("/etc/passwd-backup") is None
    assert protection_violation("/etc/Passwd") is None


def test_symlink_resolving_into_a_protected_file_is_protected(tmp_path: Path) -> None:
    protected_dir = tmp_path / "protected"
    protected_dir.mkdir()
    secret = protected_dir / "secret"
    secret.write_text("x", encoding="utf-8")
    protect(escaped(str(protected_dir)) + r"/.*")
    link = tmp_path / "link"
    link.symlink_to(secret)
    violation = protection_violation(str(link))
    assert violation is not None
    assert violation.rule == "protected_pattern"
    assert "resolved form" in violation.reason


def test_symlink_under_a_protected_directory_resolving_outward_is_protected(
    tmp_path: Path,
) -> None:
    protected_dir = tmp_path / "protected"
    protected_dir.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    protect(escaped(str(protected_dir)) + r"/.*")
    link = protected_dir / "link"
    link.symlink_to(outside)
    violation = protection_violation(str(link))
    assert violation is not None  # the literal form matches the ancestor rule


def test_traversal_segments_are_normalized(tmp_path: Path) -> None:
    protected_dir = tmp_path / "protected"
    protected_dir.mkdir()
    protect(escaped(str(protected_dir)) + r"/.*")
    secret = protected_dir / "secret"
    secret.write_text("x", encoding="utf-8")
    sneaky = str(protected_dir) + "/../protected/./secret"
    assert protection_violation(sneaky) is not None


# --- 2.4: the descendant walk ------------------------------------------------


def test_protected_descendants_are_found_and_named(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    (tree / "sub").mkdir(parents=True)
    (tree / "free.txt").write_text("a", encoding="utf-8")
    secret = tree / "sub" / "secret"
    secret.write_text("s", encoding="utf-8")
    protect(escaped(str(secret)))
    scan = path_protection.protected_descendants(str(tree))
    assert len(scan.violations) == 1
    assert not scan.truncated
    assert str(secret) in scan.violations[0].reason


def test_descendant_walk_does_not_follow_symlinked_directories(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "secret").write_text("s", encoding="utf-8")
    (tree / "linked").symlink_to(elsewhere, target_is_directory=True)
    protect(escaped(str(elsewhere / "secret")))
    scan = path_protection.protected_descendants(str(tree))
    assert scan.violations == ()
    assert not scan.truncated


def test_descendant_walk_prunes_protected_subdirectories(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    sub = tree / "sub"
    sub.mkdir(parents=True)
    for name in ("a", "b", "c"):
        (sub / name).write_text("x", encoding="utf-8")
    # A pattern matching the subdirectory itself protects the whole subtree:
    # the walk reports the directory once and prunes below it.
    protect(escaped(str(sub)) + r"(/.*)?")
    scan = path_protection.protected_descendants(str(tree))
    assert len(scan.violations) == 1
    assert str(sub) in scan.violations[0].reason


def test_descendant_walk_caps_and_reports_truncation(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    for index in range(path_protection.DESCENDANT_REPORT_LIMIT + 10):
        (tree / f"f{index}").write_text("x", encoding="utf-8")
    protect(escaped(str(tree)) + r"/.*")
    scan = path_protection.protected_descendants(str(tree))
    assert len(scan.violations) == path_protection.DESCENDANT_REPORT_LIMIT
    assert scan.truncated


# --- 2.5: the hard-coded rules -----------------------------------------------


def test_root_rule_covers_the_root_and_its_direct_children() -> None:
    assert path_protection.root_rule_violation("/") is not None
    assert path_protection.root_rule_violation("/opt") is not None
    assert path_protection.root_rule_violation("/opt-new") is not None
    assert path_protection.root_rule_violation("/etc") is not None
    assert path_protection.root_rule_violation("/etc/portage/make.conf") is None


def test_own_config_refuses_delete_and_rename_only(tmp_path: Path) -> None:
    config_file = tmp_path / "mcp-gentoo.toml"
    config_file.write_text("[server]\n", encoding="utf-8")
    path_protection.configure(path_protection.builtin_patterns(), own_config_path=str(config_file))
    assert path_protection.own_config_violation(str(config_file), "delete") is not None
    assert path_protection.own_config_violation(str(config_file), "rename") is not None
    assert path_protection.own_config_violation(str(config_file), "edit") is None
    assert path_protection.own_config_violation(str(config_file), "chmod") is None
    # A symlink to the configuration counts as the configuration.
    link = tmp_path / "link"
    link.symlink_to(config_file)
    assert path_protection.own_config_violation(str(link), "delete") is not None


def test_pseudo_filesystem_scope() -> None:
    assert path_protection.pseudo_filesystem_violation("/proc/sys/kernel/hostname") is None
    assert path_protection.pseudo_filesystem_violation("/sys/kernel/vm") is None
    assert path_protection.pseudo_filesystem_violation("/etc/hosts") is None
    # A regular file outside the mutable scope keeps the catch-all rule.
    # (/proc/version is a regular file on every Linux host; an existing
    # special file reports special_file — pinned by the tests below.)
    refusal = path_protection.pseudo_filesystem_violation("/proc/version")
    assert refusal is not None and refusal.rule == "pseudo_filesystem"
    assert path_protection.pseudo_filesystem_violation("/dev/sda") is not None
    assert path_protection.pseudo_filesystem_violation("/dev/shm/x") is not None


def test_special_files_under_the_pseudo_roots_report_special_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The requirement's specific clause: a device node, fifo, or socket
    # under the pseudo trees reports special_file — not the protected_path
    # catch-all. The monkeypatched root keeps the test host-independent.
    monkeypatch.setattr(path_protection, "_PSEUDO_FILESYSTEM_ROOTS", (str(tmp_path),))
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    for operation in ("chmod", "edit", "create", "delete"):
        refusal = check_mutation(MutationRequest(operation=operation, target=str(fifo)))
        assert refusal is not None, operation
        assert refusal.status == path_protection.SPECIAL_FILE, operation
        assert refusal.rule == "special_file", operation


def test_the_catch_all_still_refuses_non_special_paths_under_the_pseudo_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(path_protection, "_PSEUDO_FILESYSTEM_ROOTS", (str(tmp_path),))
    refusal = check_mutation(MutationRequest(operation="create", target=str(tmp_path / "new")))
    assert refusal is not None
    assert refusal.status == path_protection.PROTECTED_PATH
    assert refusal.rule == "pseudo_filesystem"


def test_a_real_device_node_under_dev_reports_special_file() -> None:
    # check_mutation only stats — it never touches the node. /dev/zero is a
    # character device on every Linux host.
    refusal = check_mutation(MutationRequest(operation="chmod", target="/dev/zero"))
    assert refusal is not None
    assert refusal.status == path_protection.SPECIAL_FILE


def test_classify_and_special_file_refusal(tmp_path: Path) -> None:
    regular = tmp_path / "f"
    regular.write_text("x", encoding="utf-8")
    directory = tmp_path / "d"
    directory.mkdir()
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    link = tmp_path / "link"
    link.symlink_to(regular)
    assert classify(str(regular), follow=False) is EntryKind.REGULAR
    assert classify(str(directory), follow=False) is EntryKind.DIRECTORY
    assert classify(str(link), follow=False) is EntryKind.SYMLINK
    assert classify(str(link), follow=True) is EntryKind.REGULAR
    assert classify(str(fifo), follow=False) is EntryKind.SPECIAL
    refusal = path_protection.special_file_violation(str(fifo), follow=False)
    assert refusal is not None
    assert refusal.status == path_protection.SPECIAL_FILE
    assert path_protection.special_file_violation(str(regular), follow=False) is None


# --- the orchestrator ---------------------------------------------------------


def test_check_mutation_refuses_create_directly_under_root() -> None:
    violation = check_mutation(MutationRequest(operation="create", target="/opt-new"))
    assert violation is not None
    assert violation.rule == "root_directory"


def test_check_mutation_refuses_edit_of_a_protected_file(tmp_path: Path) -> None:
    protected = tmp_path / "protected" / "file"
    protected.parent.mkdir()
    protected.write_text("x", encoding="utf-8")
    protect(escaped(str(protected.parent)) + r"/.*")
    violation = check_mutation(MutationRequest(operation="edit", target=str(protected)))
    assert violation is not None
    assert violation.rule == "protected_pattern"


def test_check_mutation_copy_source_protected_destination_open_is_allowed(
    tmp_path: Path,
) -> None:
    # A copy reads its source: protection guards mutations, not reads.
    protected = tmp_path / "protected" / "file"
    protected.parent.mkdir()
    protected.write_text("x", encoding="utf-8")
    destination = tmp_path / "copy"
    protect(escaped(str(protected.parent)) + r"/.*")
    assert (
        check_mutation(
            MutationRequest(operation="copy", target=str(protected), destination=str(destination))
        )
        is None
    )
    # The same copy with a protected destination refuses.
    protected_destination = tmp_path / "protected" / "copy"
    violation = check_mutation(
        MutationRequest(
            operation="copy", target=str(protected), destination=str(protected_destination)
        )
    )
    assert violation is not None


def test_check_mutation_recursive_delete_over_protected_descendant_refuses(
    tmp_path: Path,
) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "free.txt").write_text("a", encoding="utf-8")
    secret = tree / "secret"
    secret.write_text("s", encoding="utf-8")
    protect(escaped(str(secret)))
    violation = check_mutation(
        MutationRequest(operation="delete", target=str(tree), recursive=True)
    )
    assert violation is not None
    assert violation.rule == "protected_descendants"
    assert str(secret) in violation.reason
    # Without recursion there is no descendant walk; the tool's own
    # not-empty check reports the directory later.
    assert check_mutation(MutationRequest(operation="delete", target=str(tree))) is None


def test_check_mutation_directory_rename_walks_descendants(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    secret = tree / "secret"
    secret.write_text("s", encoding="utf-8")
    protect(escaped(str(secret)))
    violation = check_mutation(
        MutationRequest(operation="rename", target=str(tree), destination=str(tmp_path / "moved"))
    )
    assert violation is not None
    assert violation.rule == "protected_descendants"


def test_check_mutation_chown_recursive_over_protected_descendant_refuses(
    tmp_path: Path,
) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    secret = tree / "secret"
    secret.write_text("s", encoding="utf-8")
    protect(escaped(str(secret)))
    assert (
        check_mutation(MutationRequest(operation="chown", target=str(tree), recursive=True))
        is not None
    )
    # Non-recursive chown of the directory itself stays allowed.
    assert check_mutation(MutationRequest(operation="chown", target=str(tree))) is None


def test_check_mutation_delete_of_own_config_refuses(tmp_path: Path) -> None:
    config_file = tmp_path / "mcp-gentoo.toml"
    config_file.write_text("[server]\n", encoding="utf-8")
    path_protection.configure(path_protection.builtin_patterns(), own_config_path=str(config_file))
    violation = check_mutation(MutationRequest(operation="delete", target=str(config_file)))
    assert violation is not None
    assert violation.rule == "own_config"


def test_check_mutation_mutations_under_pseudo_filesystem_refuse_outside_scope(
    tmp_path: Path,
) -> None:
    violation = check_mutation(MutationRequest(operation="create", target="/proc/newfile"))
    assert violation is not None
    assert violation.rule == "pseudo_filesystem"
    # The kernel-tunable surface stays open at the protection layer.
    assert (
        check_mutation(MutationRequest(operation="edit", target="/proc/sys/kernel/hostname"))
        is None
    )


def test_check_mutation_rejects_unknown_operation() -> None:
    with pytest.raises(ValueError, match="unknown mutation operation"):
        check_mutation(MutationRequest(operation="launch-missiles", target="/etc/hosts"))


# --- 5.1: the data-directory rule (add-session-history) --------------------------


def test_data_directory_rule_covers_the_directory_and_its_subtree(tmp_path: Path) -> None:
    data = tmp_path / "mcp-data"
    path_protection.configure(path_protection.builtin_patterns(), data_dir=str(data))
    assert path_protection.data_dir() == str(data)
    for target in (
        str(data),
        str(data / "history"),
        str(data / "history" / "2026.12.14" / "14.30.05.000" / "tools_called.json"),
    ):
        violation = path_protection.data_dir_violation(target)
        assert violation is not None, target
        assert violation.rule == "data_directory"


def test_data_directory_rule_respects_anchoring(tmp_path: Path) -> None:
    data = tmp_path / "mcp-data"
    path_protection.configure(path_protection.builtin_patterns(), data_dir=str(data))
    sibling = str(tmp_path / "mcp-data-evil")
    assert path_protection.data_dir_violation(sibling) is None
    assert path_protection.data_dir_violation(sibling + "/x") is None


def test_the_rule_survives_every_configuration(tmp_path: Path) -> None:
    """Configuration adds protections; it never removes the data-directory rule."""
    data = tmp_path / "mcp-data"
    extra = re.compile(escaped(str(tmp_path / "extra")))
    path_protection.configure(path_protection.builtin_patterns() + (extra,), data_dir=str(data))
    assert path_protection.data_dir_violation(str(data / "x")) is not None


def test_repointing_the_data_directory_moves_the_rule(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    path_protection.configure(path_protection.builtin_patterns(), data_dir=str(first))
    assert path_protection.data_dir_violation(str(first / "x")) is not None
    assert path_protection.data_dir_violation(str(second / "x")) is None
    path_protection.configure(path_protection.builtin_patterns(), data_dir=str(second))
    assert path_protection.data_dir_violation(str(first / "x")) is None
    assert path_protection.data_dir_violation(str(second / "x")) is not None


def test_without_a_data_directory_there_is_no_rule(tmp_path: Path) -> None:
    path_protection.configure(path_protection.builtin_patterns())
    assert path_protection.data_dir() is None
    assert path_protection.data_dir_violation(str(tmp_path / "anything")) is None


def test_the_rule_checks_the_resolved_form(tmp_path: Path) -> None:
    data = tmp_path / "mcp-data"
    data.mkdir()
    inside = data / "journal.md"
    inside.write_text("x", encoding="utf-8")
    link = tmp_path / "link"
    link.symlink_to(inside)
    path_protection.configure(path_protection.builtin_patterns(), data_dir=str(data))
    assert path_protection.data_dir_violation(str(link)) is not None


def test_the_descendant_walk_flags_a_data_directory_inside_the_target(tmp_path: Path) -> None:
    parent = tmp_path / "var-lib"
    data = parent / "mcp-data"
    (data / "history").mkdir(parents=True)
    (data / "history" / "session.json").write_text("{}", encoding="utf-8")
    path_protection.configure(path_protection.builtin_patterns(), data_dir=str(data))
    scan = path_protection.protected_descendants(str(parent))
    assert any(violation.rule == "data_directory" for violation in scan.violations)


def test_check_mutation_refuses_an_edit_under_the_data_directory(tmp_path: Path) -> None:
    data = tmp_path / "mcp-data"
    path_protection.configure(path_protection.builtin_patterns(), data_dir=str(data))
    violation = check_mutation(
        MutationRequest(operation="edit", target=str(data / "history" / "x.md"))
    )
    assert violation is not None
    assert violation.rule == "data_directory"


def test_check_mutation_recursive_delete_over_a_data_directory_refuses(tmp_path: Path) -> None:
    parent = tmp_path / "var-lib"
    data = parent / "mcp-data"
    (data / "history").mkdir(parents=True)
    (data / "history" / "session.json").write_text("{}", encoding="utf-8")
    path_protection.configure(path_protection.builtin_patterns(), data_dir=str(data))
    violation = check_mutation(
        MutationRequest(operation="delete", target=str(parent), recursive=True)
    )
    # The walk reports it; check_mutation wraps walk hits under the
    # protected_descendants rule, naming the offending path in the reason.
    assert violation is not None
    assert violation.rule == "protected_descendants"
    assert str(data) in violation.reason
