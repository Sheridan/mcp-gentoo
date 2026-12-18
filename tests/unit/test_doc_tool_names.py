"""The documentation corpus names tools exactly as the registry registers them.

The S1-1 consistency audit (2026-12) found 80 hyphenated tool-name references
across the live specs and the change archives — ``sync-status`` for
``sync_status``, ``list-mounts`` for ``list_mounts``, and two semantic drifts
(``repository-info`` for ``get_repository_info``, ``add-repository-by-url``
for ``add_repository_from_url``) that a blind hyphen-to-underscore rewrite
would not have caught. The same scan of the sources found three more in
handler docstrings and comments. The code registered underscore names from
the start; only the prose drifted — and prose is what LLM readers consume:
specs and archives as the contract, handler docstrings as the client-facing
tool descriptions and documentation pages, prompts as the manual tour. A
hyphenated variant anywhere in that corpus invites the reader to believe the
hyphenated form is the tool.

Three properties hold the corpus to the registry:

- **C1 no hyphenated variants** — no maximal hyphenated token in the corpus
  underscores to a registered tool name. Maximal-token extraction keeps the
  audit's known traps inert: ``unread-news`` is prose (not ``read_news``), and
  change slugs like ``add-package-env-read`` are not ``add_package_env``.
- **C2 known defect forms stay gone** — the nine corrected forms are pinned,
  including the two semantic drifts C1 cannot derive (their underscore forms
  are not registered names). Corrective prose describes a defect, never quotes
  one: the corpus stays free of the strings themselves.
- **C3 the module list tracks the server** — the registry is assembled from an
  explicit module list; were ``server.py`` to register a module the list
  misses, C1 and C2 would silently under-enforce. This test fails until the
  list is extended.

The registry comes from the modules' own ``TOOL_NAME``/``TOOL_NAMES``
constants — the same pattern ``test_prompt_coverage.py`` uses, so the test
imports no Portage and needs no Gentoo.

The corpus is the project's LLM-facing prose: ``openspec/`` (specs, changes,
archives), ``docs/``, ``tests/prompts/``, the root ``README.md``, ``AGENTS.md``,
``DEVELOPMENT.md``, and ``INSTALL.md``, and the Python sources (``src/``,
``tools/``) whose docstrings become tool descriptions and documentation pages.
Excluded by decision: ``TODO.md`` (the owner's personal notes), ``review.md``
and ``todo-tmp.md`` (gitignored scratch), the test code outside the prompt set
(it may quote defect forms when exercising guards, and is not product prose),
and the captured fixtures under ``tests/integration/`` (data, not prose).
"""

from __future__ import annotations

import re
from pathlib import Path
from types import ModuleType

from mcp_gentoo import (
    config_updates,
    file_search,
    file_tools,
    host_info,
    news,
    package_build_diagnostics,
    package_depclean,
    package_dependencies,
    package_documentation,
    package_env,
    package_files,
    package_history,
    package_info,
    package_install,
    package_keywords,
    package_licenses,
    package_masks,
    package_search,
    package_sets,
    package_source_extraction,
    package_uninstall,
    package_use_flags,
    portage_environment,
    profiles,
    repositories,
    session_history,
    toolchains,
    url_fetch,
    use_flags,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
"""The repository root the corpus is resolved against."""

TOOL_MODULES: tuple[ModuleType, ...] = (
    config_updates,
    file_search,
    file_tools,
    host_info,
    news,
    package_build_diagnostics,
    package_depclean,
    package_dependencies,
    package_documentation,
    package_env,
    package_files,
    package_history,
    package_info,
    package_install,
    package_keywords,
    package_licenses,
    package_masks,
    package_search,
    package_sets,
    package_source_extraction,
    package_uninstall,
    package_use_flags,
    portage_environment,
    profiles,
    repositories,
    session_history,
    toolchains,
    url_fetch,
    use_flags,
)
"""Every module that registers tools, mirroring the server's registration block."""

CORPUS_GLOBS: tuple[str, ...] = (
    "openspec/**/*.md",
    "docs/**/*.md",
    "tests/prompts/**/*.md",
    "src/**/*.py",
    "tools/**/*.py",
)
"""Glob patterns selecting the corpus, relative to the repository root."""

ROOT_DOCS: tuple[str, ...] = (
    "README.md",
    "AGENTS.md",
    "DEVELOPMENT.md",
    "INSTALL.md",
)
"""The root-level documentation files that join the corpus."""

_HYPHEN_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)+")
"""A maximal hyphenated token — extraction is maximal, so ``unread-news``
never yields ``read-news`` and a change slug never yields a bare prefix."""

_REGISTER_CALL = re.compile(r"^    (\w+)\.register\(server\)$", re.MULTILINE)
"""The registration lines of the server build function, for the C3 guard."""

_KNOWN_DEFECT_FORMS: dict[str, str] = {
    # The nine forms the S1-1 audit corrected (2026-12). Pinned so a regression
    # fails here even if a future rename retires the registered name C1 would
    # match against; the two semantic drifts have no C1 counterpart at all,
    # since their underscore forms are not tool names.
    "add-repository": "add_repository",
    "add-repository-by-url": "add_repository_from_url",
    "list-available-repositories": "list_available_repositories",
    "list-repositories": "list_repositories",
    "list-mounts": "list_mounts",
    "remove-repository": "remove_repository",
    "repository-info": "get_repository_info",
    "sync-repository": "sync_repository",
    "sync-status": "sync_status",
}
"""Defect form -> the registered name that replaced it."""


def _tools(module: ModuleType) -> frozenset[str]:
    """A module's client-facing tool names, whether it exposes one or many."""
    names = getattr(module, "TOOL_NAMES", None)
    if names is None:
        return frozenset({module.TOOL_NAME})
    return frozenset(names)


REGISTRY = frozenset().union(*(_tools(module) for module in TOOL_MODULES))
"""Every tool name the server registers, from the modules' own constants."""


def _corpus_files() -> list[Path]:
    """The scanned files: corpus globs plus the root documents, sorted."""
    files = sorted(path for pattern in CORPUS_GLOBS for path in REPO_ROOT.glob(pattern))
    files.extend(REPO_ROOT / name for name in ROOT_DOCS)
    assert files, "the corpus is empty — CORPUS_GLOBS or ROOT_DOCS are wrong"
    return files


def _scan() -> tuple[list[str], list[str]]:
    """The corpus findings, split by kind: (hyphen variants, defect forms).

    Each offending token yields exactly one finding: the defect-form pin wins
    over the registry-driven check, so the more specific message is the one the
    author reads.
    """
    hyphenated: list[str] = []
    defect: list[str] = []
    for path in _corpus_files():
        text = path.read_text(encoding="utf-8")
        for match in _HYPHEN_TOKEN.finditer(text):
            token = match.group(0)
            line = text.count("\n", 0, match.start()) + 1
            where = f"{path.relative_to(REPO_ROOT)}:{line}"
            if token in _KNOWN_DEFECT_FORMS:
                correct = _KNOWN_DEFECT_FORMS[token]
                defect.append(f"{where}: {token!r} is a known defect form — write {correct!r}")
                continue
            registered = token.replace("-", "_")
            if registered in REGISTRY:
                hyphenated.append(
                    f"{where}: {token!r} hyphenates the registered tool {registered!r}"
                )
    return hyphenated, defect


def test_no_hyphenated_tool_names() -> None:
    """C1: the corpus never writes a hyphenated variant of a registered tool.

    Registry-driven: it catches drift for every tool, present or future — a
    spec that starts saying ``install-packages`` fails here the day it is
    written.
    """
    hyphenated, _ = _scan()
    assert not hyphenated, (
        "the documentation corpus hyphenates registered tool names:\n  " + "\n  ".join(hyphenated)
    )


def test_known_defect_forms_never_reappear() -> None:
    """C2: the nine corrected defect forms stay gone, and the pin stays true.

    The pin's registered names are checked against the registry first: a tool
    renamed away would leave the map pointing at a name no client can call,
    and the failure says so.
    """
    stale = sorted(set(_KNOWN_DEFECT_FORMS.values()) - REGISTRY)
    assert not stale, f"the defect-form map names tools the registry no longer has: {stale}"
    _, defect = _scan()
    assert not defect, (
        "a corrected defect form reappeared in the documentation corpus:\n  " + "\n  ".join(defect)
    )


def test_tool_module_list_tracks_server_registrations() -> None:
    """C3: the module list behind the registry matches the server's registrations.

    A module registered by the server but missing from the list would leave its
    tools unenforced by C1 and C2 without a single error — the guard makes that
    drift loud. The registration lines are the source of truth: if the server
    ever registers in another shape, this fails and the list is revisited
    deliberately.
    """
    source = (REPO_ROOT / "src" / "mcp_gentoo" / "server.py").read_text(encoding="utf-8")
    registered = set(_REGISTER_CALL.findall(source))
    listed = {module.__name__.rpartition(".")[2] for module in TOOL_MODULES}
    assert registered == listed, (
        "test_doc_tool_names.py drifted from server.py's registrations — "
        f"in the server only: {sorted(registered - listed)}, "
        f"in the list only: {sorted(listed - registered)}"
    )
