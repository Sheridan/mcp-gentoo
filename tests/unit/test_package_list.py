"""Unit tests for the curated-list harness (add-package-info tasks 3.2, 3.3).

Pure string handling — no Gentoo, no Portage — which is why these live
under ``tests/unit`` while the harness is consumed by the integration
suite. The real list is parsed here too: reading a committed file needs
no host.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from package_list import (
    DEFAULT_LIST_PATH,
    PackageListError,
    UnsafeRemovalError,
    assert_removals_are_safe,
    load_package_list,
)


def write_list(tmp_path: Path, content: str) -> Path:
    path = tmp_path / "packages_for_tests"
    path.write_text(content, encoding="utf-8")
    return path


# --- task 3.2: parsing --------------------------------------------------------


def test_atoms_are_returned_in_file_order(tmp_path: Path) -> None:
    path = write_list(tmp_path, "app-editors/mg\nnet-misc/ipcalc-ng\napp-text/html2text\n")
    assert load_package_list(path) == ("app-editors/mg", "net-misc/ipcalc-ng", "app-text/html2text")


def test_comments_and_blank_lines_are_ignored(tmp_path: Path) -> None:
    path = write_list(
        tmp_path,
        "# a comment\n\napp-editors/mg  # inline comment\n   \nnet-misc/ipcalc-ng\n",
    )
    assert load_package_list(path) == ("app-editors/mg", "net-misc/ipcalc-ng")


@pytest.mark.parametrize(
    "bad_line",
    [
        "no-slash-here",  # no category
        "a/b/c",  # two slashes
        "app-editors/",  # empty package
        "/mg",  # empty category
        "app-editors/ mg",  # whitespace inside
        "app editors/mg",  # whitespace in the category
    ],
)
def test_malformed_lines_are_rejected_with_a_clear_message(tmp_path: Path, bad_line: str) -> None:
    """The message names the file, the line number, and the content."""
    path = write_list(tmp_path, f"app-editors/mg\n{bad_line}\n")
    with pytest.raises(PackageListError) as excinfo:
        load_package_list(path)
    message = str(excinfo.value)
    assert f"{path}:2" in message
    assert bad_line in message
    assert "category/package" in message


def test_missing_list_file_fails_loudly(tmp_path: Path) -> None:
    with pytest.raises(PackageListError, match="cannot read"):
        load_package_list(tmp_path / "does-not-exist")


def test_the_committed_list_parses() -> None:
    """The real file: committed, non-empty, every line a valid atom."""
    atoms = load_package_list(DEFAULT_LIST_PATH)
    assert atoms, "the curated list must not be empty"
    assert len(atoms) == len(set(atoms)), "no duplicate entries"
    for atom in atoms:
        assert "/" in atom


# --- task 3.3: the subset guard -----------------------------------------------


def test_guard_allows_a_removal_inside_the_list() -> None:
    allowed = ("app-editors/mg", "net-misc/ipcalc-ng")
    assert_removals_are_safe(("app-editors/mg",), allowed)  # no raise


def test_guard_aborts_for_a_package_outside_the_list() -> None:
    """The design decision 6 contract: a miscurated removal fails the run."""
    allowed = ("app-editors/mg",)
    with pytest.raises(UnsafeRemovalError, match="sys-apps/portage"):
        assert_removals_are_safe(("sys-apps/portage", "app-editors/mg"), allowed)


def test_guard_names_every_offender() -> None:
    with pytest.raises(UnsafeRemovalError) as excinfo:
        assert_removals_are_safe(("cat/two", "cat/one"), ("cat/zero",))
    message = str(excinfo.value)
    assert "cat/one" in message
    assert "cat/two" in message


def test_guard_accepts_the_empty_set() -> None:
    """A no-op removal is safe by definition."""
    assert_removals_are_safe((), ("app-editors/mg",))


def test_guard_is_order_and_duplicate_insensitive() -> None:
    allowed = ("a/one", "b/two")
    assert_removals_are_safe(("b/two", "a/one", "b/two"), allowed)  # no raise
