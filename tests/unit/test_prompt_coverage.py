"""The manual prompt set stays consistent with the tool registry.

The prompts under ``tests/prompts/`` are the manual-run tier: operators paste
them into an LLM chat connected to a running server. Nothing executes them
mechanically — the only property this test can hold to, and the one it holds
to, is the mapping prompt ↔ registry, in both directions (add-manual-prompt-
testing task 4.1, design decision 4):

- **C1 no stale names** — every tool name in any ``Covers:`` block is a
  registered tool;
- **C2 no gaps** — the union of the ``Covers:`` blocks covers the registry;
- **C3 per-module** — every tool of a module appears in that module's group
  file;
- **C4 global totality** — ``global.md`` covers the registry exactly;
- **C5 read-only exactness** — ``read-only.md`` covers the registry minus
  the write tools, exactly.

Only the ``Covers:`` blocks are read — prose in the prompt files is never
machine-parsed. The registry comes from the modules' own ``TOOL_NAME``/
``TOOL_NAMES`` constants (the same pattern ``test_server.py`` uses), so the
test imports no Portage and needs no Gentoo.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import ModuleType

import pytest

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

PROMPTS = Path(__file__).resolve().parents[1] / "prompts"
"""The prompt directory the test reads."""

GLOBAL = PROMPTS / "global.md"
READ_ONLY = PROMPTS / "read-only.md"
GROUPS = PROMPTS / "groups"

_MODULE_GROUP_FILES: dict[ModuleType, str] = {
    package_info: "package-inspection.md",
    package_search: "package-search.md",
    package_files: "package-files.md",
    portage_environment: "portage-environment.md",
    profiles: "profiles.md",
    package_dependencies: "package-dependencies.md",
    use_flags: "use-flags.md",
    host_info: "host-information.md",
    package_sets: "package-sets.md",
    package_keywords: "package-keywords.md",
    package_masks: "package-masking.md",
    package_licenses: "package-license.md",
    package_env: "package-env.md",
    package_use_flags: "package-use-flags.md",
    repositories: "repositories.md",
    file_tools: "filesystem-tools.md",
    file_search: "file-search.md",
    news: "news.md",
    toolchains: "toolchains.md",
    url_fetch: "url-fetch.md",
    package_source_extraction: "package-source-extraction.md",
    package_documentation: "package-documentation.md",
    package_install: "package-installation.md",
    package_uninstall: "package-removal.md",
    package_depclean: "package-depclean.md",
    package_build_diagnostics: "package-build-diagnostics.md",
    config_updates: "config-file-updates.md",
    session_history: "session-history.md",
    package_history: "package-history.md",
}
"""Each tool module and the group file that must cover it (design decision 4)."""

WRITE_TOOLS = frozenset(
    {
        # The package-set mutators (ADR 0009: the sets write boundary).
        "create_set",
        "delete_set",
        "add_to_set",
        "remove_from_set",
        # The keyword-configuration mutators (the ADR 0009 precedent applied
        # to package.accept_keywords — add-package-keywords) —
        # list_configured_keywords is a read and is not here.
        "add_keywords",
        "remove_keywords",
        # The masking mutators (the same ADR 0009 precedent applied to
        # package.mask and package.unmask — add-package-masking) —
        # list_configured_masks is a read and is not here.
        "mask_package",
        "unmask_package",
        # The license mutators (the same ADR 0009 precedent applied to
        # package.license — add-package-license): the four accept/decline
        # tools write the license configuration; list_licenses,
        # list_license_groups, list_configured_licenses, show_license, and
        # show_license_group are reads and are not here.
        "accept_license",
        "decline_license",
        "accept_license_group",
        "decline_license_group",
        # The env-configuration mutators (the ADR 0028 write boundary —
        # add-package-env-write): add_package_env and remove_package_env
        # write package.env and create / delete the /etc/portage/env files it
        # references; list_configured_envs and inspect_env are reads and are
        # not here.
        "add_package_env",
        "remove_package_env",
        # The USE-flag mutators (ADR 0017: the make.conf write boundary —
        # add-use-flag-write-tools): flag_on/flag_off/flag_rm write
        # package.use per package and make.conf globally; the capability
        # has no listing tool.
        "flag_on",
        "flag_off",
        "flag_rm",
        # The repository mutators (ADR 0010: the repositories write
        # boundary) — sync_status is a read and is not here.
        "add_repository",
        "add_repository_from_url",
        "remove_repository",
        "sync_repository",
        # The news mutators (ADR 0015: the news write boundary) — the list,
        # read, and count tools are reads and are not here.
        "mark_news_read",
        "mark_news_unread",
        # The toolchain mutator (ADR 0016: the toolchain orchestration
        # subprocess boundary) — list_toolchains is a read and is not here.
        "set_toolchain_version",
        # The profile mutator (ADR 0020: the profile-management boundary —
        # the eselect subprocess switch) — list_profiles and describe_profile
        # are reads and are not here.
        "set_profile",
        # The filesystem mutators — the destructive_hint annotations in the
        # file_tools registration are the authoritative source for these.
        "create_path",
        "edit_file",
        "delete_path",
        "rename_path",
        "copy_path",
        "chown_path",
        "chmod_path",
        # The source extractor (add-source-extraction): it writes under the
        # scratch root and downloads through emerge — a write tool by any
        # reading, though the destructive_hint annotation is False (it
        # never overwrites or deletes existing data).
        "extract_package_source",
        # The journal writers (ADR 0021 in ``add-session-history``): they
        # change the machine's state — the durable journal — so a read-only
        # run may not call them; the four readers (list_sessions,
        # get_session_record, get_session_meta, get_session_comment) are
        # reads and are not here.
        "start_session",
        "close_session",
        "add_session_comment",
        # The installation mutators (ADR 0024 in ``add-package-installation``,
        # unified in ``unify-install-tools``): the start tool merges packages
        # onto the host (and upgrades them under ``update``), and the cancel
        # kills a running process group; install_status is a read and is not
        # here, and neither are the two build-diagnostics maps.
        "install_packages",
        "cancel_install",
        # The removal mutators (ADR 0025 in ``add-package-removal``): the
        # uninstall removes packages and their recorded files from the host;
        # the check is a journal writer — its record is durable machine
        # state, the session-journal precedent above — so a read-only run
        # may not call it either; uninstall_status is a read and is not
        # here.
        "uninstall_packages_check",
        "uninstall_packages",
        # The depclean mutators (ADR 0030 in ``add-package-depclean``): the
        # executor unmerges the checked set from the host, and the check is
        # a journal writer — its deferred record is durable machine state,
        # the removal precedent above — so neither belongs here;
        # depclean_status is a read and is not here.
        "depclean_check",
        "depclean",
        # The config-update resolver and its draft generator (ADR 0027 in
        # ``add-config-file-updates``): the resolver rewrites the live
        # config and deletes the pending ``._cfg`` files inside a session;
        # the draft generator writes under the scratch root — a write tool
        # by the source-extraction precedent above, though its
        # destructive_hint annotation is False. The listing and the diff
        # are reads and are not here.
        "get_config_update_draft",
        "update_package_configuration",
    }
)
"""The 42 write tools, hardcoded by design decision 4.

Authoritative sources: the ``destructive_hint`` annotations on the
filesystem capability, and the write-boundary records for sets (ADR 0009),
repositories (ADR 0010), news (ADR 0015), toolchains (ADR 0016), the
keyword configuration (the ADR 0009 precedent applied in
``add-package-keywords``), the masking configuration (the same precedent in
``add-package-masking``), the license configuration (the same precedent in
``add-package-license``), the USE-flag configuration (the make.conf
write boundary of ADR 0017 in ``add-use-flag-write-tools``), the
profile switch (ADR 0020 in ``add-profile-management``), the session
journal (ADR 0021 in ``add-session-history``), the installation run model
(ADR 0024 in ``add-package-installation``), the two-phase removal contract
(ADR 0025 in ``add-package-removal``), and the config-update resolution
(ADR 0027 in ``add-config-file-updates``). A new write tool breaks C5
until it is classified here — an explicit, visible decision, which is the
point.
"""

_COVERS_HEADING = "## Covers"
_COVERS_ENTRY = re.compile(r"- `(\w+)`")


def _tools(module: ModuleType) -> frozenset[str]:
    """A module's client-facing tool names, whether it exposes one or many."""
    names = getattr(module, "TOOL_NAMES", None)
    if names is None:
        return frozenset({module.TOOL_NAME})
    return frozenset(names)


REGISTRY = frozenset().union(*(_tools(module) for module in _MODULE_GROUP_FILES))
"""Every tool name the server registers, from the modules' own constants."""


def _covers(path: Path) -> frozenset[str]:
    """The tool names in a prompt file's single ``## Covers`` block.

    Only the block's bullets are read — one backtick-quoted tool name per
    line. A bullet that is not exactly ``- `tool_name`` fails the read: the
    format is self-enforcing, so a name added without the quoting cannot
    slip through uncounted.
    """
    names: set[str] = set()
    in_block = False
    headings = 0
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.startswith(_COVERS_HEADING):
            headings += 1
            in_block = True
            continue
        if in_block and line.startswith("## "):
            in_block = False
        if in_block and line.startswith("- "):
            match = _COVERS_ENTRY.fullmatch(line)
            if match is None:
                pytest.fail(
                    f"{path.name}:{lineno}: a Covers bullet must be exactly "
                    f"'- `tool_name`', got {line!r}"
                )
            names.add(match.group(1))
    if headings != 1:
        pytest.fail(
            f"{path.name}: expected exactly one {_COVERS_HEADING!r} section, found {headings}"
        )
    return frozenset(names)


def _all_covers() -> frozenset[str]:
    """The union of every prompt file's Covers block."""
    union: set[str] = set(_covers(GLOBAL)) | set(_covers(READ_ONLY))
    for filename in _MODULE_GROUP_FILES.values():
        union |= set(_covers(GROUPS / filename))
    return frozenset(union)


def test_no_stale_names() -> None:
    """C1: a prompt never names a tool the server does not register.

    A rename or a removal leaves the old name behind; this fails until the
    prompt is updated (the planning rule in openspec/config.yaml requires
    it).
    """
    stale = _all_covers() - REGISTRY
    assert not stale, f"prompts name unregistered tools: {sorted(stale)}"


def test_no_gaps() -> None:
    """C2: every registered tool appears in at least one prompt."""
    missing = REGISTRY - _all_covers()
    assert not missing, f"tools no prompt covers: {sorted(missing)}"


def test_per_module_coverage() -> None:
    """C3: every tool of a module appears in that module's group file.

    A tool added to global.md alone still fails here — it must live in its
    module file too.
    """
    for module, filename in _MODULE_GROUP_FILES.items():
        missing = _tools(module) - _covers(GROUPS / filename)
        assert not missing, f"{filename} does not cover {sorted(missing)} of {module.__name__}"


def test_global_covers_everything() -> None:
    """C4: global.md's Covers equals the registry exactly.

    The user-facing rule "the global tour covers all tools", made
    mechanical — a new tool that no group file claims still fails here
    until global.md names it.
    """
    assert _covers(GLOBAL) == REGISTRY


def test_read_only_exactness() -> None:
    """C5: read-only.md's Covers equals the registry minus the write tools.

    Equality in both directions: a new read-only tool that read-only.md
    omits fails, and so does a write tool it names. The write tuple itself
    is checked against the registry — a renamed write tool leaves a stale
    name here, and this fails until the tuple is updated.
    """
    stale_writes = WRITE_TOOLS - REGISTRY
    assert not stale_writes, (
        f"WRITE_TOOLS names unregistered tools (renamed or removed?): {sorted(stale_writes)}"
    )
    covered = _covers(READ_ONLY)
    expected = REGISTRY - WRITE_TOOLS
    assert covered == expected, (
        f"read-only.md covers {sorted(expected ^ covered)} wrongly "
        f"(missing: {sorted(expected - covered)}, "
        f"extra: {sorted(covered - expected)})"
    )
