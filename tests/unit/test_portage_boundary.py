"""Audit: only the typed adapters may import ``portage`` (task 1.7).

ADR 0003 puts the whole untyped Portage surface behind a thin, fully
type-annotated adapter layer. This test fails when a module in the shipped
package outside the sanctioned adapters imports ``portage``, so the
the boundary is enforced by the suite rather than by review alone. The
sanctioned set is exactly eleven files: ``portage_read.py`` (the read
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
``portage_masks.py`` (the mask-configuration adapter of
``add-package-masking``, whose write boundary follows the same ADR 0009
precedent for the ``package.mask`` and ``package.unmask`` families), and
``portage_use_flags.py`` (the USE-flag-configuration adapter of
``add-use-flag-write-tools``, whose per-package writes follow the ADR 0009
precedent for the ``package.use`` family with the loader's own atom grammar
for validation — trap 36 — and whose global ``make.conf`` target is bounded
by ADR 0017 of the same change), and ``portage_licenses.py`` (the
license-configuration adapter of ``add-package-license``, whose write
boundary follows the same ADR 0009 precedent for the ``package.license``
family with the loader's own atom grammar for validation — trap 44 — and
whose reads reuse ``LicenseManager``'s accept algebra and group expansion,
traps 45–47), and ``portage_env.py`` (the env-configuration adapter of
``add-package-env-management``, whose write boundary is recorded in ADR
0028: ``package.env`` edited by direct atomic file writes and the
``/etc/portage/env`` files it references created and orphan-deleted by the
same module, with the loader's own atom grammar less USE brackets, trap
62). The last sanctioned file is
``portage_compat.py`` — the startup compatibility gate of
``add-portage-compat-gate`` (ADR 0023): it imports ``portage`` lazily for
exactly two purposes, the one settings probe behind its ``SETTINGS_MEMBER``
entries and the version string its report carries. It cannot route through
the adapters — the gate diagnoses them, so it must stand outside what it
checks — and it never calls the API to serve a request.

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
        "portage_use_flags.py",
        "portage_licenses.py",
        "portage_env.py",
        "portage_compat.py",
    }
)
UNIT_TEST_DIR = Path(__file__).parent

MAKE_CONF_WRITER = "portage_make_conf.py"
"""The one sanctioned make.conf writer (ADR 0017 of add-use-flag-write-tools)."""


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


def _docstring_constants(tree: ast.AST) -> set[int]:
    """The ids of every docstring string node — prose, never a path reference."""
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                docstrings.add(id(body[0].value))
    return docstrings


def _references_make_conf_path(source: str) -> bool:
    """Whether the code (docstrings excluded) constructs or names a make.conf path.

    The boundary heuristic of ADR 0017, deliberately stricter than the write
    rule: a string constant that looks like a path and contains ``make.conf``
    (a ``/`` in the value), or an ``os.path.join`` call with a ``make.conf``
    argument. Docstrings are prose — tool descriptions and module docs
    legitimately name the file. A separator-less label (the read adapter's
    ``EnvironmentSource.MAKE_CONF``) is a report label, not a path.
    """
    tree = ast.parse(source)
    docstrings = _docstring_constants(tree)
    for node in ast.walk(tree):
        if id(node) in docstrings:
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if "/" in node.value and "make.conf" in node.value:
                return True
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "join":
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and arg.value == "make.conf":
                        return True
    return False


def test_only_the_writer_module_references_a_make_conf_path() -> None:
    """The make.conf write boundary is enforced by the suite (ADR 0017).

    Any code-level make.conf path reference outside the sanctioned writer
    module fails: every such reference is either a write — the boundary's
    subject — or a raw read that would bypass the settings snapshot the
    read tools report. The permitted-tool list (initially exactly
    ``flag_on``, ``flag_off``, ``flag_rm`` in global mode) lives in the
    ADR; a future tool that needs make.conf joins the list through its own
    change.
    """
    offenders = sorted(
        path.name
        for path in PACKAGE_DIR.rglob("*.py")
        if path.name != MAKE_CONF_WRITER
        and _references_make_conf_path(path.read_text(encoding="utf-8"))
    )
    assert offenders == [], (
        f"modules other than {MAKE_CONF_WRITER} reference make.conf paths "
        f"in code: {offenders}; route every make.conf edit through the "
        "sanctioned writer (ADR 0017)"
    )


CONFIG_UPDATES_WRITER = "config_updates.py"
"""The one sanctioned conflict-resolution writer (ADR 0027 of
add-config-file-updates)."""


def _references_cfg_pattern(source: str) -> bool:
    """Whether the code (docstrings excluded) names the ``._cfg`` family.

    The boundary heuristic of ADR 0027: a string constant containing the
    ``._cfg`` prefix is a reference to Portage's conflict-file family —
    either the scanner's glob or a resolution write. Docstrings are prose;
    tool descriptions and module docs legitimately name the files.
    """
    tree = ast.parse(source)
    docstrings = _docstring_constants(tree)
    for node in ast.walk(tree):
        if id(node) in docstrings:
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if "._cfg" in node.value:
                return True
    return False


def test_only_the_writer_module_references_a_cfg_pattern() -> None:
    """The conflict-resolution write boundary is enforced by the suite (ADR 0027).

    Any code-level ``._cfg`` reference outside the sanctioned writer module
    fails: every such reference is either a resolution write — the
    boundary's subject — or a scan that would duplicate the capability's
    semantics. The permitted-tool list (exactly the capability's four
    tools) lives in the ADR; a future tool that needs the conflict family
    joins the list through its own change.
    """
    offenders = sorted(
        path.name
        for path in PACKAGE_DIR.rglob("*.py")
        if path.name != CONFIG_UPDATES_WRITER
        and _references_cfg_pattern(path.read_text(encoding="utf-8"))
    )
    assert offenders == [], (
        f"modules other than {CONFIG_UPDATES_WRITER} reference ._cfg paths "
        f"in code: {offenders}; route every conflict resolution through the "
        "sanctioned writer (ADR 0027)"
    )


ENV_WRITER = "portage_env.py"
"""The one sanctioned env-configuration writer (ADR 0028 of
add-package-env-management)."""


def _references_env_path(source: str) -> bool:
    """Whether the code (docstrings excluded) references an env-config path.

    The boundary heuristic of ADR 0028: a path-like string constant carrying
    ``package.env`` (a ``/`` in the value, so prose never trips it), an
    ``os.path.join`` call with a ``package.env`` argument (the configuration
    family), or an ``os.path.join`` call with both ``portage`` and ``env``
    arguments (the ``etc/portage/env`` directory). ``env.d`` is a distinct
    string and ``configdict.get("env")`` is a dict key, not a path join, so
    neither false-positives. Docstrings are prose — tool descriptions and
    module docs legitimately name the paths.
    """
    tree = ast.parse(source)
    docstrings = _docstring_constants(tree)
    for node in ast.walk(tree):
        if id(node) in docstrings:
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if "/" in node.value and "package.env" in node.value:
                return True
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "join":
                args = {
                    arg.value
                    for arg in node.args
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                }
                if "package.env" in args or ("portage" in args and "env" in args):
                    return True
    return False


def test_only_the_writer_module_references_an_env_path() -> None:
    """The env write boundary is enforced by the suite (ADR 0028).

    Any code-level ``package.env`` or ``/etc/portage/env`` reference outside
    the sanctioned writer module fails: every such reference is either a
    write — the boundary's subject — or a scan that would duplicate the
    capability's semantics. The permitted-tool list (exactly ``add_package_env``
    and ``remove_package_env``) lives in the ADR; a future tool that needs the
    env family joins the list through its own change.
    """
    offenders = sorted(
        path.name
        for path in PACKAGE_DIR.rglob("*.py")
        if path.name != ENV_WRITER and _references_env_path(path.read_text(encoding="utf-8"))
    )
    assert offenders == [], (
        f"modules other than {ENV_WRITER} reference env-config paths in code: "
        f"{offenders}; route every package.env / /etc/portage/env edit through "
        "the sanctioned writer (ADR 0028)"
    )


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
