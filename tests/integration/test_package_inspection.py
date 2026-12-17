"""Integration tests for the package information tool (add-package-info tasks
2.1–2.5 and 3.1; extend-package-inspection tasks 6.1–6.2).

Everything here runs against the real server subprocess and the real
Portage tree: the tool's contract is what the tree and the installed
database say, and a mock would only reproduce assumptions. The test
process reads the tree itself — through Portage directly, since the
integration suite is where real-Portage coverage lives — so assertions
compare the tool's answer against the tree rather than pinning absolute
masking or version values (design decision: the risk section).

Task 2.4's "lists the tool and calls it successfully with a valid
credential": every call below carries the configured bearer credential;
the gate itself is tested in ``test_server_live.py``.

``portage`` is imported lazily inside the fixtures and tests: a machine
without it must still be able to collect and run the base server suite
in this directory.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from conftest import LiveServer
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client


@pytest.fixture(scope="session")
def tree() -> tuple[Any, Any, Any]:
    """The test process's own Portage handles: ``(settings, portdb, vardb)``.

    The server answers from the same tree in its own process; these
    handles are how the tests check that answer against the tree without
    trusting the tool's word for it.
    """
    from portage import config as portage_config
    from portage.dbapi.porttree import portdbapi
    from portage.dbapi.vartree import vardbapi

    settings = portage_config(config_root="/", env=dict(os.environ))
    return settings, portdbapi(settings), vardbapi(settings)


def _call(server: LiveServer, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Call any tool on the live server; parse the JSON payload."""

    async def run() -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {server.token}"}
        async with httpx2.AsyncClient(headers=headers) as http:
            async with streamable_http_client(server.mcp_url, http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool(tool, arguments)
        assert not result.is_error
        return json.loads(result.content[0].text)

    return asyncio.run(run())


def call_tool(server: LiveServer, arguments: dict[str, Any]) -> dict[str, Any]:
    """Call ``inspect_package`` on the live server; parse the JSON payload."""
    return _call(server, "inspect_package", arguments)


def _unique_set_name(prefix: str) -> str:
    """A user-set name no run can collide with — leaked sets from a failed
    run never break the next one."""
    import uuid

    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _atom_with_most_versions(package_list: tuple[str, ...], portdb: Any) -> str:
    """The curated atom carrying the most versions — the multi-version case."""
    return max(package_list, key=lambda atom: len(portdb.cp_list(atom)))


def _atom_with_one_version(package_list: tuple[str, ...], portdb: Any) -> tuple[str, str]:
    """A curated atom carrying exactly one version, and that version."""
    for atom in package_list:
        cpvs = portdb.cp_list(atom)
        if len(cpvs) == 1:
            return atom, cpvs[0].rsplit("-", 1)[1]
    raise AssertionError(f"no single-version package in {package_list}")


# --- task 2.4: the tool is on the server -------------------------------------


def test_the_tool_is_listed_with_its_schema(start_server: Callable[..., LiveServer]) -> None:
    """A client discovers the tool, its schema, and calls it — the calls
    below are the "calls it successfully with a valid credential" half.

    The dependency tools (add-package-dependencies task 2.2), the USE-flag
    tools (add-use-flags task 2.2), the package search tool
    (add-package-search task 2.3), the package files tool
    (add-package-files-tool task 4.2), the package-set tools
    (add-package-sets task 3.2), the keyword-configuration tools
    (add-package-keywords task 3.1), the masking tools
    (add-package-masking task 3.1), the USE-flag configuration tools
    (add-use-flag-write-tools task 4.2), the environment tool
    (add-portage-environment task 2.2), the repository tools
    (add-repositories task 7.6), the filesystem tools plus the
    background-search tools (add-filesystem-tools task 7.1), the host
    information tools (add-host-information task 7.1), the news tools
    (add-news-tools task 3.2), the toolchain tools
    (add-toolchain-management task 4.2), the URL fetch tool
    (add-url-fetch task 5.2), the source extraction tool
    (add-source-extraction task 4.2), the package documentation tools
    (add-package-documentation tasks 3.2/4.3), the installation tools and
    the build-diagnostics maps (add-package-installation task 6.5), the
    three removal tools (add-package-removal task 4.3), the three
    profile tools (add-profile-management task 5.1), the config-file-update
    tools (add-config-file-updates task 3.1), and the package-env tools
    (add-package-env-read and add-package-env-write) ride on the same
    server; the list is pinned so a tool that silently disappears — or
    appears — is caught here.
    """
    server = start_server()

    async def run() -> Any:  # the SDK's list of MCPTool
        headers = {"Authorization": f"Bearer {server.token}"}
        async with httpx2.AsyncClient(headers=headers) as http:
            async with streamable_http_client(server.mcp_url, http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return (await session.list_tools()).tools

    tools = asyncio.run(run())
    by_name = {tool.name: tool for tool in tools}
    assert set(by_name) == {
        "inspect_package",
        "get_build_dependencies",
        "get_target_build_dependencies",
        "get_runtime_dependencies",
        "get_post_dependencies",
        "get_install_phase_dependencies",
        "get_use_flag_info",
        "find_packages_using_use_flag",
        "list_use_flags",
        "list_use_expand_flags",
        "search_packages",
        "list_package_files",
        "list_sets",
        "get_set",
        "create_set",
        "delete_set",
        "add_to_set",
        "remove_from_set",
        "add_keywords",
        "remove_keywords",
        "list_configured_keywords",
        "mask_package",
        "unmask_package",
        "list_configured_masks",
        "flag_on",
        "flag_off",
        "flag_rm",
        "accept_license",
        "decline_license",
        "accept_license_group",
        "decline_license_group",
        "list_licenses",
        "list_license_groups",
        "list_configured_licenses",
        "show_license",
        "show_license_group",
        "get_portage_environment",
        "list_profiles",
        "describe_profile",
        "set_profile",
        "list_repositories",
        "list_available_repositories",
        "get_repository_info",
        "add_repository",
        "add_repository_from_url",
        "remove_repository",
        "sync_repository",
        "sync_status",
        "stat_path",
        "list_directory",
        "read_file",
        "list_mounts",
        "create_path",
        "edit_file",
        "delete_path",
        "rename_path",
        "copy_path",
        "chown_path",
        "chmod_path",
        "search_files",
        "search_status",
        "get_os_info",
        "get_hardware_info",
        "get_storage_info",
        "get_storage_smart_info",
        "get_network_info",
        "list_news",
        "read_news",
        "mark_news_read",
        "mark_news_unread",
        "count_unread_news",
        "count_read_news",
        "list_toolchains",
        "set_toolchain_version",
        "fetch_url",
        "extract_package_source",
        "get_package_documentation",
        "read_package_documentation",
        # Unified (unify-install-tools): install_updates and
        # list_packages_updates were removed — install_packages is the
        # single start tool (atom and @-set targets, the scope flags,
        # planning through the pretend mode).
        "install_packages",
        "install_status",
        "cancel_install",
        "uninstall_packages_check",
        "uninstall_packages",
        "uninstall_status",
        "package_install_work_files",
        "package_ebuild",
        "start_session",
        "close_session",
        "list_sessions",
        "get_session_record",
        "get_session_meta",
        "get_session_comment",
        "add_session_comment",
        # Registered after this list was first pinned: the config-file-update
        # tools (add-config-file-updates) and the package-env tools
        # (add-package-env-read / add-package-env-write). The canary asserts the
        # complete registered set, so every tool-adding change pins them here.
        "list_config_files_updates",
        "get_config_update_diff",
        "get_config_update_draft",
        "update_package_configuration",
        "list_configured_envs",
        "inspect_env",
        "add_package_env",
        "remove_package_env",
        # Registered after the config-file-update and package-env tools:
        # the package-history tools (add-package-history). The canary
        # asserts the complete registered set, so every tool-adding change
        # pins them here.
        "package_install_history",
        "package_uninstall_history",
        # Registered after the package-history tools: the depclean tools
        # (add-package-depclean). The canary asserts the complete registered
        # set, so every tool-adding change pins them here.
        "depclean_check",
        "depclean",
        "depclean_status",
    }
    schema: dict[str, Any] = by_name["inspect_package"].input_schema
    assert schema["properties"]["package"]["type"] == "string"
    assert "version" in schema["properties"]
    assert schema.get("required") == ["package"]


# --- task 2.1: both naming forms ----------------------------------------------


def test_every_version_is_reported_when_no_version_is_named(
    start_server: Callable[..., LiveServer],
    package_list: tuple[str, ...],
    tree: tuple[Any, Any, Any],
) -> None:
    """Spec: package named without a version — every version in the tree."""
    server = start_server()
    _, portdb, _ = tree
    atom = _atom_with_most_versions(package_list, portdb)
    expected = list(portdb.cp_list(atom))

    payload = call_tool(server, {"package": atom})

    assert payload["status"] == "found"
    assert payload["package"] == atom
    assert payload["version"] is None
    assert {entry["cpv"] for entry in payload["versions"]} == set(expected)
    assert len(payload["versions"]) == len(expected)


def test_a_named_version_reports_only_that_version(
    start_server: Callable[..., LiveServer],
    package_list: tuple[str, ...],
    tree: tuple[Any, Any, Any],
) -> None:
    """Spec: package named with a version — that version only."""
    server = start_server()
    _, portdb, _ = tree
    atom, version = _atom_with_one_version(package_list, portdb)

    payload = call_tool(server, {"package": atom, "version": version})

    assert payload["status"] == "found"
    assert payload["package"] == atom
    assert payload["version"] == version
    assert [entry["cpv"] for entry in payload["versions"]] == [f"{atom}-{version}"]


# --- task 2.2 + extend-package-inspection 6.1: the full field contract ----------


def test_every_reported_field_agrees_with_the_tree_and_the_databases(
    start_server: Callable[..., LiveServer],
    package_list: tuple[str, ...],
    tree: tuple[Any, Any, Any],
) -> None:
    """Every field present; description, USE split, installed, masked, the
    tree metadata, the repository presence, and the installation facts each
    agree with what the tree and the host configuration say when the test
    process reads them directly. The curated packages are not installed by
    curation, so their installation facts are the null branch of the
    contract — the installed branch lives in
    ``test_installation_facts_agree_with_the_installed_record``."""
    server = start_server()
    settings, portdb, vardb = tree
    from portage import getmaskingstatus
    from portage.package.ebuild._config.helper import ordered_by_atom_specificity
    from portage.versions import _pkg_str

    atom = _atom_with_most_versions(package_list, portdb)
    payload = call_tool(server, {"package": atom})
    assert payload["status"] == "found"
    assert isinstance(payload["sets"], list)

    effective_use = set(settings["USE"].split())

    # The expected repository presence: the per-repository walk the
    # adapter performs, redone here against the tree handles.
    expected_repos: dict[str, list[str]] = {}
    for repo_path in portdb.porttrees:
        repo_name = str(portdb.getRepositoryName(repo_path))
        for cpv in portdb.cp_list(atom, mytree=repo_path):
            expected_repos.setdefault(str(cpv), []).append(repo_name)

    by_cpv = {entry["cpv"]: entry for entry in payload["versions"]}
    for cpv in portdb.cp_list(atom):
        cpv = str(cpv)
        entry = by_cpv[cpv]

        # Every field present and of the documented type.
        assert entry["cpv"] == cpv
        assert isinstance(entry["description"], str)
        assert isinstance(entry["architectures"], list)
        assert isinstance(entry["configured_keywords"], list)
        assert isinstance(entry["effective_keywords"], list)
        for field in ("available_use_flags", "enabled_use_flags", "disabled_use_flags"):
            assert isinstance(entry[field], list)
        assert isinstance(entry["installed"], bool)
        assert isinstance(entry["masked"], bool)
        assert isinstance(entry["repositories"], list)
        for field in ("license", "homepage", "slot", "required_use", "src_uri"):
            assert isinstance(entry[field], str)
        assert isinstance(entry["live"], bool)
        assert isinstance(entry["restricted"], list)

        # The description matches the tree, per version.
        (
            description,
            keywords,
            iuse,
            licenses,
            homepage,
            slot,
            properties,
            restrict,
            required_use,
            src_uri,
            tree_repository,
        ) = portdb.aux_get(
            cpv,
            (
                "DESCRIPTION",
                "KEYWORDS",
                "IUSE",
                "LICENSE",
                "HOMEPAGE",
                "SLOT",
                "PROPERTIES",
                "RESTRICT",
                "REQUIRED_USE",
                "SRC_URI",
                "repository",
            ),
        )
        assert entry["description"] == description

        # Architectures are reported as the tree records them.
        assert entry["architectures"] == keywords.split()

        # The keyword fields agree with the loader's own view of the host's
        # keyword configuration: ``configured_keywords`` is the merged view's
        # tokens for this version in specificity order, and
        # ``effective_keywords`` agrees with Portage's missing-keyword
        # computation — an empty effective list means keywords the host does
        # not accept, stated as a fact and never as a masking verdict
        # (traps 31–34 in docs/portage-api-traps.md).
        pkg = _pkg_str(cpv, slot=slot, repo=tree_repository or None)
        cpdict = settings.pkeywordsdict.get(pkg.cp) or {}
        expected_configured: list[str] = []
        for group in ordered_by_atom_specificity(cpdict, pkg) if cpdict else ():
            for token in group:
                if token not in expected_configured:
                    expected_configured.append(token)
        assert entry["configured_keywords"] == expected_configured, cpv

        missing = settings._keywords_manager.getMissingKeywords(
            cpv,
            slot,
            keywords,
            tree_repository,
            settings.get("ACCEPT_KEYWORDS", ""),
            "",
        )
        assert bool(entry["effective_keywords"]) == (missing == []), cpv

        # The USE split: available mirrors IUSE (without the + marker);
        # enabled/disabled mirror the host's effective USE.
        available = tuple(flag[1:] if flag.startswith("+") else flag for flag in iuse.split())
        assert tuple(entry["available_use_flags"]) == available
        assert tuple(entry["enabled_use_flags"]) == tuple(
            flag for flag in available if flag in effective_use
        )
        assert tuple(entry["disabled_use_flags"]) == tuple(
            flag for flag in available if flag not in effective_use
        )

        # The tree metadata fields are verbatim, and the structured ones
        # follow their documented presentation.
        assert entry["license"] == licenses
        assert entry["homepage"] == homepage
        assert entry["slot"] == slot
        assert entry["live"] == ("live" in properties.split())
        assert entry["restricted"] == restrict.split()
        assert entry["required_use"] == required_use
        assert entry["src_uri"] == src_uri

        # Installed and masked agree with the host's own databases —
        # masking included, which reflects the server's own configuration.
        installed = bool(vardb.cpv_exists(cpv))
        assert entry["installed"] == installed
        assert entry["masked"] == bool(getmaskingstatus(cpv, settings=settings, portdb=portdb))

        # The repository presence agrees with the per-repository walk.
        assert entry["repositories"] == sorted(expected_repos.get(cpv, []))

        # The installation facts are null for a version that is not
        # installed — the curated packages' branch of the contract.
        if not installed:
            for field in (
                "installed_from",
                "installed_use",
                "installed_at",
                "repo_revision",
                "inherited",
            ):
                assert entry[field] is None, field


def test_installation_facts_agree_with_the_installed_record(
    start_server: Callable[..., LiveServer],
    tree: tuple[Any, Any, Any],
) -> None:
    """Spec: the installation facts come from the installed database's
    record of the installation. The suite installs nothing, so the
    installed version is discovered from the VM's own vdb — the
    first installed package the tree carries — and every fact is compared
    against the test process's direct read of the same record."""
    from datetime import UTC, datetime

    from portage.versions import catpkgsplit

    server = start_server()
    _, portdb, vardb = tree

    target: str | None = None
    target_cp = ""
    for cpv in sorted(str(c) for c in vardb.cpv_all()):
        cat, pkg, _ver, _rev = catpkgsplit(cpv)
        if portdb.cp_list(f"{cat}/{pkg}"):
            target, target_cp = cpv, f"{cat}/{pkg}"
            break
    assert target is not None, "the test VM carries no installed package the tree has"

    payload = call_tool(server, {"package": target_cp})
    assert payload["status"] == "found"
    entry = {e["cpv"]: e for e in payload["versions"]}[target]
    assert entry["installed"] is True

    repository, use_record, build_time, revisions, inherited = vardb.aux_get(
        target, ("repository", "USE", "BUILD_TIME", "REPO_REVISIONS", "INHERITED")
    )
    assert entry["installed_from"] == (repository or None)
    assert entry["installed_use"] == use_record.split()
    if build_time.strip():
        # installed_at renders host-local with offset; the test VM's TZ is
        # pinned to UTC, so compare the instant it denotes (TZ-independent).
        assert datetime.fromisoformat(entry["installed_at"]) == datetime.fromtimestamp(
            int(build_time), tz=UTC
        )
    else:
        assert entry["installed_at"] is None
    assert entry["repo_revision"] == (json.loads(revisions) if revisions.strip() else None)
    assert entry["inherited"] == inherited.split()


# --- task 2.3: not-found is its own outcome ------------------------------------


def test_unknown_package_is_reported_not_found(start_server: Callable[..., LiveServer]) -> None:
    """Not-found, never an empty result that reads as "no versions"."""
    server = start_server()

    payload = call_tool(server, {"package": "cat/no-such-package-xyzzy"})

    assert payload["status"] == "package_not_found"
    assert payload["package"] == "cat/no-such-package-xyzzy"
    assert payload["versions"] == []


def test_unknown_version_is_reported_not_found(
    start_server: Callable[..., LiveServer],
    package_list: tuple[str, ...],
    tree: tuple[Any, Any, Any],
) -> None:
    """A named version the tree does not carry is reported, not substituted."""
    server = start_server()
    _, portdb, _ = tree
    atom = _atom_with_most_versions(package_list, portdb)

    payload = call_tool(server, {"package": atom, "version": "99999999"})

    assert payload["status"] == "version_not_found"
    assert payload["package"] == atom
    assert payload["version"] == "99999999"
    assert payload["versions"] == []


# --- extend-package-inspection 6.1: sets through the tool surface -----------------


def test_sets_reports_membership_of_a_user_set_created_through_the_tools(
    start_server: Callable[..., LiveServer],
    package_list: tuple[str, ...],
) -> None:
    """Spec: the sets field reports package-level membership through the
    public tool surface — a user set created and populated via the set
    tools shows up in the inspection of its member, and the sets outside
    the whitelist never surface, on the real registry."""
    server = start_server()
    atom = package_list[0]
    name = _unique_set_name("mcp-inspect")
    assert _call(server, "create_set", {"name": name})["status"] == "ok"
    try:
        assert _call(server, "add_to_set", {"name": name, "atoms": [atom]})["status"] == "ok"

        payload = call_tool(server, {"package": atom})
        assert payload["status"] == "found"
        assert name in payload["sets"]
        # The whitelist holds on the real registry: the derivable, the
        # dynamic, and the latency-excluded sets never surface.
        excluded = {"installed", "selected", "changed-deps", "module-rebuild"}
        assert not excluded & set(payload["sets"])
    finally:
        assert _call(server, "delete_set", {"name": name})["status"] == "ok"


# --- task 2.5 + extend-package-inspection 6.2: read only ---------------------------


def test_inspection_changes_nothing_and_holds_no_lock(
    start_server: Callable[..., LiveServer],
    package_list: tuple[str, ...],
) -> None:
    """Spec: no package state changes and no lock is held after the call.

    The whole installed database is snapshotted before and after calls
    for every curated package — calls that resolve the whitelisted sets
    for their package, the membership half of the tool — and the vdb
    write-path lock target, the config memory file, takes an exclusive
    non-blocking acquisition afterwards. To prove the resolution really
    runs, a user set carrying one curated atom is created before the
    snapshot loop (set files are not vdb) and its membership must appear
    in the matching payload. On a host where an unrelated merge runs
    concurrently the lock check could fail for that reason alone; the
    integration host is the controlled test machine.
    """
    server = start_server()
    from portage import const

    def vdb_snapshot() -> set[str]:
        root = Path("/") / const.VDB_PATH
        return {str(path.relative_to(root)) for path in root.glob("*/*/*") if path.is_dir()}

    member = package_list[0]
    name = _unique_set_name("mcp-readonly")
    assert _call(server, "create_set", {"name": name})["status"] == "ok"
    assert _call(server, "add_to_set", {"name": name, "atoms": [member]})["status"] == "ok"
    try:
        before = vdb_snapshot()
        for atom in package_list:
            payload = call_tool(server, {"package": atom})
            assert payload["status"] == "found"
            assert isinstance(payload["sets"], list)
            if atom == member:
                # The whitelist resolution ran and reported real membership.
                assert name in payload["sets"]
        after = vdb_snapshot()
        assert after == before, "the tool changed the installed database"

        confmem = Path("/") / const.CONFIG_MEMORY_FILE
        with confmem.open("r") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises if held
            fcntl.flock(handle, fcntl.LOCK_UN)
    finally:
        assert _call(server, "delete_set", {"name": name})["status"] == "ok"


# --- task 3.1: the curated list is real ----------------------------------------


def test_every_curated_package_exists_in_the_tree(
    package_list: tuple[str, ...],
    tree: tuple[Any, Any, Any],
) -> None:
    """The committed list must resolve against the real tree, or the
    curation has drifted."""
    _, portdb, _ = tree
    missing = [atom for atom in package_list if not portdb.cp_list(atom)]
    assert missing == [], f"curated packages absent from the tree: {missing}"
