"""Audit: only the typed adapter may import ``portage`` (task 1.7).

ADR 0003 puts the whole untyped Portage surface behind one module. This
test fails when a second module in the shipped package imports it, so
the boundary is enforced by the suite rather than by review alone.

Scope is the shipped package (``src/mcp_gentoo``). Two sanctioned
consumers live outside it and are deliberately not audited: ``tools/
check_env.py`` — the preflight whose job is importing ``portage`` to
verify the environment — and ``tests/integration``, which the openspec
rules reserve for real-Portage coverage. Unit tests are audited
separately below: they must stay independent of Portage.
"""

from __future__ import annotations

import ast
from pathlib import Path

import mcp_gentoo

PACKAGE_DIR = Path(mcp_gentoo.__file__).parent
ADAPTER_FILE = "portage_read.py"
UNIT_TEST_DIR = Path(__file__).parent


def _imports_portage(source: str) -> bool:
    """Whether the source contains an ``import portage...`` anywhere."""
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "portage" or alias.name.startswith("portage."):
                    return True
        elif isinstance(node, ast.ImportFrom):
            if node.module == "portage" or (node.module or "").startswith("portage."):
                return True
    return False


def test_detects_both_import_forms() -> None:
    """The scanner itself: plain, from-import, submodule, and the
    function-level lazy import the adapter uses."""
    assert _imports_portage("import portage")
    assert _imports_portage("from portage import config")
    assert _imports_portage("from portage.dbapi.porttree import portdbapi")
    assert _imports_portage("def f():\n    import portage.versions\n")
    assert not _imports_portage("import os\nfrom mcp_gentoo import x")
    # A same-prefix name that is not the portage package must not match.
    assert not _imports_portage("import portageutils")


def test_only_the_adapter_imports_portage() -> None:
    """No module outside the adapter imports ``portage`` directly; the
    test fails when a second module does."""
    offenders = sorted(
        path.name
        for path in PACKAGE_DIR.rglob("*.py")
        if path.name != ADAPTER_FILE and _imports_portage(path.read_text(encoding="utf-8"))
    )
    assert offenders == [], (
        f"modules outside the typed adapter import portage directly: {offenders}; "
        f"route the access through {ADAPTER_FILE} (ADR 0003)"
    )


def test_unit_tests_do_not_import_portage() -> None:
    """The unit suite stays independent of Gentoo and Portage; real
    coverage belongs in ``tests/integration``."""
    offenders = sorted(
        path.name
        for path in UNIT_TEST_DIR.rglob("*.py")
        if _imports_portage(path.read_text(encoding="utf-8"))
    )
    assert offenders == [], (
        f"unit tests import portage directly: {offenders}; move the real-Portage "
        "coverage to tests/integration"
    )
