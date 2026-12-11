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
    try:
        yield
    finally:
        path_protection.configure(original_patterns, own_config_path=original_own)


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
    refusal = path_protection.pseudo_filesystem_violation("/proc/kmsg")
    assert refusal is not None and refusal.rule == "pseudo_filesystem"
    assert path_protection.pseudo_filesystem_violation("/dev/sda") is not None
    assert path_protection.pseudo_filesystem_violation("/dev/shm/x") is not None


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
