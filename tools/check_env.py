#!/usr/bin/env python3
"""Preflight environment check for mcp-gentoo.

Verifies that the current interpreter can support the project:

1. ``portage`` is importable — it must come from the system site-packages,
   never from PyPI (see ``docs/adr/0001-portage-system-site-packages.md``).
2. ``PORTAGE_BASE_PATH`` and ``PORTAGE_BIN_PATH`` resolve to real directories
   that live outside the virtual environment.
3. ``GLOBAL_CONFIG_PATH`` exists.
4. The installed Portage satisfies the call-contract manifest the server's
   startup gate checks (``mcp_gentoo.portage_compat``, ADR 0023) — the same
   symbols, contracts, and report, so an administrator sees signature drift
   in the development environment before it becomes a refusal to start.

Exits non-zero with an actionable message when the environment cannot support
the project. Run it via ``make doctor``.

This is a CLI helper whose whole job is reporting to stdout; that is why
``tools/`` is exempt from ruff's ``T20`` rule (design decision 5).
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

VENV_HINT = (
    "The system `portage` package is not importable from this interpreter. "
    "The development venv must be created with --system-site-packages. "
    "Fix with: make install"
)

PYPI_PORTAGE_HINT = (
    "{name} resolves inside the virtual environment ({path}). "
    "That is a PyPI-installed `portage`, not the system one: its data paths "
    "point at directories that do not exist. Fix with: make install"
)


@dataclass(frozen=True)
class CheckResult:
    """Outcome of a single preflight check."""

    name: str
    passed: bool
    message: str


def in_virtualenv() -> bool:
    """Return whether the current interpreter runs inside a virtualenv."""
    return sys.prefix != sys.base_prefix


def inside_prefix(path: Path, prefix: str) -> bool:
    """Return whether *path* resolves under the given environment prefix."""
    return path.resolve().is_relative_to(Path(prefix).resolve())


def import_portage_const() -> tuple[ModuleType | None, str]:
    """Import ``portage.const``; return ``(module, error_message)``."""
    try:
        from portage import const as portage_const
    except ImportError as exc:
        return None, f"import portage failed: {exc}"
    const_module: ModuleType = portage_const
    return const_module, ""


def _as_path(name: str, raw_value: object) -> Path | None:
    """Coerce a Portage path constant to ``Path``, or ``None`` if unset."""
    if not isinstance(raw_value, str) or not raw_value:
        return None
    return Path(raw_value)


def check_directory(name: str, raw_value: object) -> CheckResult:
    """Validate a Portage path that must be a real directory outside the venv."""
    path = _as_path(name, raw_value)
    if path is None:
        return CheckResult(name, False, f"{name} is not set to a path (got {raw_value!r})")
    if not path.is_dir():
        return CheckResult(name, False, f"{name} does not resolve to a real directory: {path}")
    if in_virtualenv() and inside_prefix(path, sys.prefix):
        return CheckResult(name, False, PYPI_PORTAGE_HINT.format(name=name, path=path))
    return CheckResult(name, True, f"{name} = {path}")


def check_exists(name: str, raw_value: object) -> CheckResult:
    """Validate that a Portage path exists (file or directory)."""
    path = _as_path(name, raw_value)
    if path is None:
        return CheckResult(name, False, f"{name} is not set to a path (got {raw_value!r})")
    if not path.exists():
        return CheckResult(name, False, f"{name} does not exist: {path}")
    return CheckResult(name, True, f"{name} = {path}")


def check_paths(const_module: ModuleType) -> list[CheckResult]:
    """Run the path-resolution checks against an imported ``portage.const``."""
    return [
        check_directory("PORTAGE_BASE_PATH", getattr(const_module, "PORTAGE_BASE_PATH", None)),
        check_directory("PORTAGE_BIN_PATH", getattr(const_module, "PORTAGE_BIN_PATH", None)),
        check_exists("GLOBAL_CONFIG_PATH", getattr(const_module, "GLOBAL_CONFIG_PATH", None)),
    ]


def check_api_contracts() -> tuple[CheckResult, str]:
    """Verify the installed Portage against the shared call-contract manifest.

    The gate is the server's startup gate — the same module, the same
    report (``add-portage-compat-gate``, ADR 0023); doctor is where the
    drift becomes visible before deployment. The import is lazy so the
    module stays loadable — and testable with stubbed ``portage`` — without
    the shipped package.

    Returns:
        ``(result, report)`` — the ``CheckResult`` for the summary line,
        and the discrepancy report (empty on pass, ready for stdout on
        failure).
    """
    from mcp_gentoo import portage_compat

    discrepancies = portage_compat.check()
    if not discrepancies:
        enforced = sum(
            1
            for entry in portage_compat.MANIFEST
            if entry.kind is not portage_compat.EntryKind.INSTANCE_MEMBER
        )
        return (
            CheckResult(
                "PORTAGE_API_CONTRACTS",
                True,
                f"{enforced} manifest entries verified against the installed Portage",
            ),
            "",
        )
    report = portage_compat.render_report(discrepancies, portage_compat.host_portage_version())
    return (
        CheckResult(
            "PORTAGE_API_CONTRACTS",
            False,
            f"{len(discrepancies)} discrepancy(ies) between the call-contract "
            "manifest and the installed Portage — report below",
        ),
        report,
    )


def main() -> int:
    """Run every check, print the report, and return the process exit code."""
    const_module, import_error = import_portage_const()
    if const_module is None:
        print("FAIL import portage")
        print(f"       {import_error}")
        print(f"       {VENV_HINT}")
        return 1

    results = check_paths(const_module)
    width = max(len(result.name) for result in results)
    for result in results:
        status = "PASS" if result.passed else "FAIL"
        print(f"{status} {result.name:<{width}}  {result.message}")

    failed = [result for result in results if not result.passed]
    if failed:
        print()
        print(f"{len(failed)} check(s) failed: this environment cannot support mcp-gentoo.")
        print("See README.md ('Gentoo only') and docs/adr/0001-portage-system-site-packages.md.")
        return 1

    # The paths resolve — now the API surface. The compatibility report only
    # makes sense on a sound environment, so it runs last and on its own.
    contracts, contract_report = check_api_contracts()
    print(f"{'PASS' if contracts.passed else 'FAIL'} {contracts.name}  {contracts.message}")
    if not contracts.passed:
        print()
        print(contract_report)
        print()
        print("1 check(s) failed: this environment cannot support mcp-gentoo.")
        print("See docs/adr/0023-portage-compat-gate.md and docs/portage-api-traps.md.")
        return 1

    print()
    print(
        "Environment OK: system Portage is importable, every path resolves, "
        "and the installed Portage satisfies the call-contract manifest."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
