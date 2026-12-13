"""Audit: only the typed adapters may import ``portage`` (task 1.7).

ADR 0003 puts the whole untyped Portage surface behind a thin, fully
type-annotated adapter layer. This test fails when a module in the shipped
package outside the sanctioned adapters imports ``portage``, so the
the boundary is enforced by the suite rather than by review alone. The
sanctioned set is exactly seven files: ``portage_read.py`` (the read
adapter), ``portage_sets.py`` (the package-set adapter of
``add-package-sets``, whose write boundary is recorded in ADR 0009),
``portage_repositories.py`` (the repository read adapter of
``add-repositories``, whose mixed write boundary is recorded in ADR 0010),
``portage_files.py`` (the package-files adapter of
``add-package-files-tool``, whose systemd boundary is recorded in ADR 0012),
``portage_news.py`` (the news adapter of ``add-news-tools``, whose write
boundary is recorded in ADR 0015), ``portage_keywords.py`` (the
keyword-configuration adapter of ``add-package-keywords``, whose write
boundary follows the ADR 0009 precedent: configuration data edited by
direct atomic file writes, the loader's own atom grammar for validation),
and ``portage_masks.py`` (the mask-configuration adapter of
``add-package-masking``, whose write boundary follows the same ADR 0009
precedent for the ``package.mask`` and ``package.unmask`` families).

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
ADAPTER_FILES = frozenset(
    {
        "portage_read.py",
        "portage_sets.py",
        "portage_repositories.py",
        "portage_files.py",
        "portage_news.py",
        "portage_keywords.py",
        "portage_masks.py",
    }
)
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


def test_only_the_adapters_import_portage() -> None:
    """No module outside the sanctioned adapters imports ``portage``
    directly; the test fails when an unlisted module does."""
    offenders = sorted(
        path.name
        for path in PACKAGE_DIR.rglob("*.py")
        if path.name not in ADAPTER_FILES and _imports_portage(path.read_text(encoding="utf-8"))
    )
    assert offenders == [], (
        f"modules outside the typed adapters import portage directly: {offenders}; "
        f"route the access through a sanctioned adapter {sorted(ADAPTER_FILES)} (ADR 0003)"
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
