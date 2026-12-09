"""Integration harness for the curated test package list (tasks 3.2, 3.3).

Reads ``tests/packages_for_tests`` — the committed list of packages the
integration suite may operate on — and exposes it to tests. The module is
pure string handling: parsing needs neither Gentoo nor Portage, which is
why its unit tests live under ``tests/unit`` while the harness itself is
consumed by the integration suite.

The guard (:func:`assert_removals_are_safe`) is the mechanical protection
design decision 6 describes: curation is a human act and humans err, so
before any destructive operation the removal set is checked against the
list, and a run whose set falls outside it aborts instead of removing
something the host needs. This change performs no destructive operation —
inspection is read only — but the guard lands now so the first destructive
change inherits it instead of building its own.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

DEFAULT_LIST_PATH = Path(__file__).resolve().parent / "packages_for_tests"
"""The committed list, resolved next to this module — never relative to the CWD."""

#: A package atom: ``category/package``, no operators, no whitespace.
#: Entries are curated as plain package atoms; the guard compares atom
#: strings exactly, so an entry names exactly one removal target.
_ATOM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9+\-.]*/[A-Za-z0-9][A-Za-z0-9+\-.@]*$")


class PackageListError(ValueError):
    """The list file is missing, or a line is not a valid package atom."""


class UnsafeRemovalError(RuntimeError):
    """A destructive operation targeted a package outside the curated list."""


def load_package_list(path: Path = DEFAULT_LIST_PATH) -> tuple[str, ...]:
    """Read and validate the curated list.

    Args:
        path: The list file; the committed one by default.

    Returns:
        The atoms, in file order, with comments and blank lines removed.

    Raises:
        PackageListError: If the file cannot be read, or a line is not a
            ``category/package`` atom. The message names the file, the
            line number, and the offending content.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PackageListError(f"cannot read the test package list {path}: {exc}") from exc

    atoms: list[str] = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if not _ATOM_RE.match(line):
            raise PackageListError(
                f"{path}:{lineno}: not a valid package atom: {raw.strip()!r}; "
                "expected 'category/package', one atom per line"
            )
        atoms.append(line)
    return tuple(atoms)


def assert_removals_are_safe(removals: Iterable[str], allowed: Iterable[str]) -> None:
    """Abort when *removals* is not a subset of *allowed* (design decision 6).

    Call this before any destructive operation, with the removal set and
    the curated list. A set that falls outside the list raises
    :class:`UnsafeRemovalError` naming every offender, so a miscurated
    entry fails the run loudly instead of removing something the host
    depends on.

    Args:
        removals: The package atoms the operation is about to remove.
        allowed: The curated list — normally :func:`load_package_list`.

    Raises:
        UnsafeRemovalError: If any removal is not in *allowed*.
    """
    allowed_set = set(allowed)
    outside = sorted(set(removals) - allowed_set)
    if outside:
        raise UnsafeRemovalError(
            "refusing to remove packages outside tests/packages_for_tests: "
            f"{', '.join(outside)}; the list is the only sanctioned removal surface"
        )
