"""The repository tools (capability: ``repositories``).

The read side of repository management, over three collaborators: the
repository config adapter (:mod:`mcp_gentoo.portage_repositories`), the remote
catalog reader (:mod:`mcp_gentoo.repo_catalog`), and — for a repository's tree
state — a directory walk of its location. The write and sync tools join this
module as the change proceeds; ``register`` adds what exists.

Two of the three read tools are config- or network-only and keep working while
a synchronization runs: ``list_repositories`` reads the configuration and
``list_available_repositories`` fetches the catalog. ``get_repository_info``
counts the tree, so it is guarded — it refuses with ``sync_in_progress`` while a
sync runs rather than report a tree mid-modification (query-conventions).

All Portage access goes through the typed adapter, so no untyped Portage object
crosses this boundary (ADR 0003). The tool handler's docstring is what MCP
clients see as the tool description — one source of truth for both.
"""

from __future__ import annotations

import logging
import os
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from mcp_gentoo import (
    interrupted_runs,
    portage_repositories,
    repo_catalog,
    repo_sync,
    repo_vcs,
    repos_conf,
    session_journal,
    sync_state,
    timestamps,
)
from mcp_gentoo.portage_repositories import RepositoryEntry
from mcp_gentoo.query_args import resolve_page
from mcp_gentoo.repo_catalog import CatalogEntry, CatalogStatus
from mcp_gentoo.sync_guard import guard_during_sync
from mcp_gentoo.sync_state import NewsSnapshot, NewsSnapshotStatus
from mcp_gentoo.tool_registry import register_tools

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

_NON_CATEGORY_DIRS = frozenset({"metadata", "profiles"})
"""Repository-root directories that never hold packages (the read adapter's set)."""


class TreeSyncState(StrEnum):
    """How materialized a repository's tree is on disk.

    ``unsynced`` is a configured repository with no tree yet (added but never
    synchronized); ``initialized`` has tree content but no sync timestamp;
    ``synced`` carries a last-sync timestamp.
    """

    UNSYNCED = "unsynced"
    INITIALIZED = "initialized"
    SYNCED = "synced"


@dataclass(frozen=True, slots=True)
class TreeState:
    """What a directory walk of one repository's location reveals.

    Attributes:
        sync_state: How materialized the tree is.
        last_sync: The last-sync time as host-local ISO-8601 with offset, or
            ``None`` when no timestamp file is present (approximate for git —
            design decision 6).
        repo_name: The tree's self-reported name (``profiles/repo_name``), or
            ``None``.
        categories: The category-directory count.
        packages: The package (``category/package``) count.
        versions: The ``.ebuild`` (version) count.
        is_git: Whether the tree carries a ``.git`` directory.
    """

    sync_state: TreeSyncState
    last_sync: str | None
    repo_name: str | None
    categories: int
    packages: int
    versions: int
    is_git: bool


# --- The tree-state walk: plain file I/O, no Portage ---------------------------


def _read_first_line(path: str) -> str:
    """The first line of *path*, stripped; ``""`` when unreadable or empty."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.readline().strip()
    except OSError:
        return ""


def _read_repo_name(location: str) -> str | None:
    """The tree's self-reported name from ``profiles/repo_name``, or ``None``."""
    name = _read_first_line(os.path.join(location, "profiles", "repo_name"))
    return name or None


def _parse_timestamp_chk(path: str) -> str | None:
    """Parse an rsync/webrsync ``timestamp.chk`` (RFC 2822) to host-local ISO-8601."""
    text = _read_first_line(path)
    if not text:
        return None
    try:
        moment = datetime.strptime(text, "%a, %d %b %Y %H:%M:%S %z")
    except ValueError:
        return None
    return timestamps.format_local(moment.timestamp())


def _parse_timestamp_x(path: str) -> str | None:
    """Parse a ``timestamp.x`` (epoch first field) to host-local ISO-8601."""
    text = _read_first_line(path)
    if not text:
        return None
    try:
        epoch = int(text.split()[0])
    except (ValueError, IndexError):
        return None
    return timestamps.format_local(epoch)


def _read_last_sync(location: str) -> str | None:
    """The last-sync time as host-local ISO-8601 with offset: ``timestamp.chk``,
    then ``timestamp.x``.

    ``emerge --info`` reads ``timestamp.chk``; for an rsync repository the syncer
    writes it (≈ sync time), for a git repository it is tracked CI content, so the
    value is approximate (design decision 6). ``timestamp.x`` is the fallback.
    """
    metadata = os.path.join(location, "metadata")
    return _parse_timestamp_chk(os.path.join(metadata, "timestamp.chk")) or _parse_timestamp_x(
        os.path.join(metadata, "timestamp.x")
    )


def _count_tree(location: str) -> tuple[int, int, int]:
    """Count ``(categories, packages, versions)`` with one directory walk.

    A category is a top-level directory that is not ``metadata``/``profiles``; a
    package is a subdirectory of a category; a version is a ``.ebuild`` file in a
    package. No universal package cache exists (``pkg_desc_index`` and
    ``md5-cache`` are both partial — design decision 5), so this walks the tree;
    an unreadable directory contributes nothing rather than failing the count.
    """
    categories = packages = versions = 0
    try:
        category_entries = [entry for entry in os.scandir(location) if entry.is_dir()]
    except OSError:
        return 0, 0, 0
    for category in category_entries:
        if category.name in _NON_CATEGORY_DIRS or category.name.startswith("."):
            continue
        categories += 1
        try:
            package_entries = [entry for entry in os.scandir(category.path) if entry.is_dir()]
        except OSError:
            continue
        for package in package_entries:
            packages += 1
            try:
                versions += sum(1 for version in os.scandir(package.path) if _is_ebuild(version))
            except OSError:
                continue
    return categories, packages, versions


def _is_ebuild(entry: os.DirEntry[str]) -> bool:
    """Whether a directory entry is a ``.ebuild`` file."""
    return entry.name.endswith(".ebuild") and entry.is_file()


def _read_tree_state(location: str | None) -> TreeState:
    """Read one repository's tree state from its location — the meta card's tree half.

    A missing or empty location is ``unsynced``; a location with a sync timestamp
    is ``synced``; one with tree content but no timestamp is ``initialized``.
    """
    if not location or not os.path.isdir(location):
        return TreeState(
            sync_state=TreeSyncState.UNSYNCED,
            last_sync=None,
            repo_name=None,
            categories=0,
            packages=0,
            versions=0,
            is_git=False,
        )
    last_sync = _read_last_sync(location)
    categories, packages, versions = _count_tree(location)
    repo_name = _read_repo_name(location)
    has_content = (
        bool(repo_name) or categories > 0 or os.path.isdir(os.path.join(location, "metadata"))
    )
    if last_sync is not None:
        sync_state = TreeSyncState.SYNCED
    elif has_content:
        sync_state = TreeSyncState.INITIALIZED
    else:
        sync_state = TreeSyncState.UNSYNCED
    return TreeState(
        sync_state=sync_state,
        last_sync=last_sync,
        repo_name=repo_name,
        categories=categories,
        packages=packages,
        versions=versions,
        is_git=os.path.isdir(os.path.join(location, ".git")),
    )


# --- response shaping ----------------------------------------------------------


def _repository_payload(entry: RepositoryEntry) -> dict[str, Any]:
    """One installed repository's config facts as a JSON-compatible dict."""
    return {
        "name": entry.name,
        "location": entry.location,
        "sync_type": entry.sync_type,
        "sync_uri": entry.sync_uri,
        "auto_sync": entry.auto_sync,
        "priority": entry.priority,
        "is_main": entry.is_main,
        "masters": list(entry.masters),
        "aliases": list(entry.aliases),
        "volatile": entry.volatile,
    }


def _catalog_payload(entry: CatalogEntry) -> dict[str, Any]:
    """One available-catalog entry as a JSON-compatible dict."""
    return {
        "name": entry.name,
        "description": entry.description,
        "source_type": entry.source_type,
        "source_uri": entry.source_uri,
    }


# --- the read tools ------------------------------------------------------------


def handle_list_repositories() -> dict[str, Any]:
    """List every repository configured on the host.

    Read only: no repository is added, removed, or synchronized. Each entry
    carries the repository's configuration facts — name, location, sync type,
    sync URI, auto-sync flag, priority, whether it is the main repository, its
    masters, aliases, and volatile flag — sorted by name. This tool reads the
    configuration, not the tree, so it keeps working while a synchronization
    runs.

    Returns:
        A JSON-compatible dict with ``repositories`` — a list of the configured
        repositories sorted by name.
    """
    entries = portage_repositories.list_repositories()
    payload = {"repositories": [_repository_payload(entry) for entry in entries]}
    logger.debug("listed %s repositories", len(payload["repositories"]))
    return payload


def handle_list_available_repositories(offset: int = 0, limit: int | None = None) -> dict[str, Any]:
    """List the repositories available to add, from the remote catalog.

    The catalog is fetched fresh under a hard timeout and never cached, so the
    result reflects the catalog as of this call. Read only, and network-bound
    rather than tree-bound, so it keeps working while a synchronization runs.
    Results paginate with ``offset``/``limit`` and report ``total``.

    Args:
        offset: How many catalog entries to skip (at least 0).
        limit: The page size (at least 1).

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``fetch_failed``,
        or ``invalid_page`` — the pagination arguments outside their
        domain), a ``repositories`` list (each ``{name, description,
        source_type, source_uri}``), ``total``, ``offset``, ``limit``, and
        ``reason`` (the fetch failure's explanation, advising a retry, or
        ``null`` when ok).
    """
    limit, refusal = resolve_page(offset, limit)
    if refusal is not None:
        return {"status": refusal[0], "reason": refusal[1]}
    result = repo_catalog.fetch_catalog()
    if result.status is not CatalogStatus.OK:
        return {
            "status": str(result.status),
            "repositories": [],
            "total": 0,
            "offset": offset,
            "limit": limit,
            "reason": result.reason,
        }
    total = len(result.entries)
    page = result.entries[offset : offset + limit]
    payload = {
        "status": "ok",
        "repositories": [_catalog_payload(entry) for entry in page],
        "total": total,
        "offset": offset,
        "limit": limit,
        "reason": None,
    }
    logger.debug("listed %s of %s available repositories", len(page), total)
    return payload


@guard_during_sync
def handle_get_repository_info(name: str) -> dict[str, Any]:
    """Report one installed repository's meta as a card.

    The card combines the repository's configuration facts with what a walk of
    its tree reveals: a sync state (``unsynced``, ``initialized``, or
    ``synced``), the last-sync time when determinable, the tree's self-reported
    name, counts of categories, packages, and versions, and whether the tree is
    a git checkout. It reads the tree, so it refuses with ``sync_in_progress``
    while a synchronization runs.

    Args:
        name: The repository name.

    Returns:
        A JSON-compatible dict with ``status`` (``found`` or
        ``repository_not_found``), the requested ``repository``, the
        configuration facts, the tree-state fields, and ``reason`` — an
        unsynced repository is noted as needing a sync, ``null`` otherwise.
    """
    entry = portage_repositories.get_repository(name)
    if entry is None:
        return {
            "status": "repository_not_found",
            "repository": name,
            "reason": f"no repository named {name!r} is configured on this host",
        }
    tree = _read_tree_state(entry.location)
    payload: dict[str, Any] = {
        "status": "found",
        "repository": name,
        **_repository_payload(entry),
        "tree_state": str(tree.sync_state),
        "last_sync": tree.last_sync,
        "repo_name": tree.repo_name,
        "categories": tree.categories,
        "packages": tree.packages,
        "versions": tree.versions,
        "is_git": tree.is_git,
    }
    if tree.sync_state is TreeSyncState.UNSYNCED:
        payload["reason"] = (
            "the repository is configured but its tree is absent or empty; "
            "synchronize it before it carries packages"
        )
    else:
        payload["reason"] = None
    logger.debug("reported repository info for %s (%s)", name, tree.sync_state)
    return payload


# --- the write tools: adding ----------------------------------------------------


class AddStatus(StrEnum):
    """The outcome of one add_repository call.

    ``ok`` configured the repository. The refusals are the distinct outcomes the
    spec separates: the name is ``already_configured``, absent from the catalog
    (``not_found``), the host lacks the VCS tool its sync type needs
    (``no_tool``), the catalog could not be fetched (``fetch_failed``), the URI
    did not confirm a repository (``probe_failed``), or an http(s) URI carried no
    sync type to infer (``unsupported``).
    """

    OK = "ok"
    ALREADY_CONFIGURED = "already_configured"
    NOT_FOUND = "not_found"
    NO_TOOL = "no_tool"
    FETCH_FAILED = "fetch_failed"
    PROBE_FAILED = "probe_failed"
    UNSUPPORTED = "unsupported"


def _refusal(status: StrEnum, name: str, reason: str) -> dict[str, Any]:
    """A refusal payload: the status, the requested repository, and the reason."""
    return {"status": str(status), "repository": name, "reason": reason}


def _already_configured(name: str) -> dict[str, Any] | None:
    """The ``already_configured`` refusal when *name* is installed, else ``None``.

    Checked first so a configured repository never costs a catalog fetch.
    """
    if portage_repositories.get_repository(name) is not None:
        return _refusal(
            AddStatus.ALREADY_CONFIGURED,
            name,
            f"a repository named {name!r} is already configured on this host",
        )
    return None


def _check_tool(name: str, sync_type: str | None) -> dict[str, Any] | None:
    """The ``no_tool`` refusal when the host lacks *sync_type*'s VCS tool, else ``None``.

    Writing a configuration that could never synchronize would be worse than not
    adding, so both add paths check this before writing.
    """
    if repo_vcs.tool_present(sync_type):
        return None
    tool = repo_vcs.tool_for(sync_type)
    need = (
        f"the sync type {sync_type!r} needs the {tool!r} tool"
        if tool is not None
        else f"the sync type {sync_type!r} has no known tool"
    )
    return _refusal(
        AddStatus.NO_TOOL,
        name,
        f"{need}, which is not present on this host; the repository was not added",
    )


def _write_config(name: str, sync_type: str | None, sync_uri: str | None) -> dict[str, Any]:
    """Write the ``[name]`` section and report ``ok`` — the tail of both add paths.

    The location is under the configured base (:func:`repos_conf.new_repo_location`).
    Adding does not synchronize, so the tree stays empty until ``sync_repository``
    runs, and ``reason`` says so.
    """
    location = repos_conf.new_repo_location(name)
    # Materialize the (empty) tree location. Portage lists a repository in
    # settings.repositories only when its location directory exists, so without
    # this the just-added repository would be invisible to list_repositories and
    # get_repository_info until its first sync fills the tree. An empty directory
    # reads as tree_state "unsynced" — configured, not yet populated.
    repos_conf.materialize_tree(location)
    repos_conf.add_section(
        repos_conf.default_repos_conf_path(),
        name,
        {"location": location, "sync-type": str(sync_type), "sync-uri": str(sync_uri)},
    )
    logger.debug("added repository %s (%s -> %s)", name, sync_type, location)
    return {
        "status": str(AddStatus.OK),
        "repository": name,
        "location": location,
        "sync_type": sync_type,
        "sync_uri": sync_uri,
        "reason": "configured but not synchronized; the tree is empty until sync_repository runs",
    }


@session_journal.session_gated
def handle_add_repository(name: str) -> dict[str, Any]:
    """Add a repository from the available catalog by name.

    Looks *name* up in the remote catalog, refuses when it is already configured
    or absent from the catalog, checks the host has the VCS tool the catalog's
    sync type needs, then writes the repository's configuration into the
    server-owned repos.conf subfile — without synchronizing it, so the tree stays
    empty until ``sync_repository`` runs. This tool writes configuration rather
    than reading the tree, so it works while a synchronization runs.

    Args:
        name: The repository name, as it appears in the available catalog.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``no_active_session``,
        ``already_configured``,
        ``not_found``, ``no_tool``, or ``fetch_failed``), the requested
        ``repository``, and ``reason`` — a refusal's explanation, or for ``ok`` a
        note that the repository is configured but not yet synchronized. An ``ok``
        result also carries ``location``, ``sync_type``, and ``sync_uri``.
    """
    session = session_journal.active_session()
    refusal = _already_configured(name)
    if refusal is not None:
        return refusal
    catalog = repo_catalog.fetch_catalog()
    if catalog.status is not CatalogStatus.OK:
        return _refusal(
            AddStatus.FETCH_FAILED, name, catalog.reason or "the catalog is unavailable"
        )
    entry = next((candidate for candidate in catalog.entries if candidate.name == name), None)
    if entry is None:
        return _refusal(
            AddStatus.NOT_FOUND,
            name,
            f"{name!r} is not in the available repository catalog; list the available repositories to see the names you can add",
        )
    tool_refusal = _check_tool(name, entry.source_type)
    if tool_refusal is not None:
        return tool_refusal
    payload = _write_config(name, entry.source_type, entry.source_uri)
    session_journal.record_mutation(
        "add_repository",
        {"name": name},
        payload,
        session=session,
        success_status=str(AddStatus.OK),
    )
    return payload


#: URL scheme → sync type, for inferring the type from an unambiguous scheme.
#: http(s) is deliberately absent: it is ambiguous (git-over-https or a plain
#: tarball), so it needs an explicit type rather than a guess.
_SCHEME_SYNC_TYPE = {
    "git": "git",
    "rsync": "rsync",
    "svn": "svn",
    "hg": "hg",
    "mercurial": "hg",
    "cvs": "cvs",
}


def _resolve_sync_type(url: str, explicit: str | None) -> tuple[str | None, str | None]:
    """Resolve the sync type for *url*; return ``(sync_type, refusal_reason)``.

    An explicit *explicit* wins. Otherwise the type is inferred from an
    unambiguous URL scheme. http(s) is ambiguous and an unknown scheme cannot be
    inferred, so those return ``(None, reason)`` and the caller refuses as
    unsupported rather than guessing (design decision 11).
    """
    if explicit is not None:
        return explicit, None
    scheme = urlparse(url).scheme.lower()
    inferred = _SCHEME_SYNC_TYPE.get(scheme)
    if inferred is not None:
        return inferred, None
    if scheme in ("http", "https"):
        return None, (
            "an http(s) URI is ambiguous (git-over-https or a plain tarball); "
            "specify the sync type — it may be git"
        )
    return None, f"cannot infer the sync type from a {scheme!r} URI; specify the sync type"


@session_journal.session_gated
def handle_add_repository_from_url(
    name: str, url: str, sync_type: str | None = None
) -> dict[str, Any]:
    """Add a repository from a sync URI supplied by the caller.

    The sync type comes from *sync_type* when given, else is inferred from an
    unambiguous URL scheme (``git://``, ``rsync://``, ``svn://``); an http(s) URI
    without an explicit type is refused as unsupported rather than guessed. The
    tool then probes the URI to confirm a repository lives there (git and rsync
    are probed; other types skip the probe), checks the host has the VCS tool,
    and writes the configuration — without synchronizing. This tool writes
    configuration rather than reading the tree, so it works while a sync runs.

    Args:
        name: The repository name to configure.
        url: The sync URI (``git://…``, ``rsync://…``, ``https://….git``, …).
        sync_type: An explicit sync type; inferred from the URL scheme when omitted.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``no_active_session``,
        ``already_configured``,
        ``no_tool``, ``probe_failed``, or ``unsupported``), the requested
        ``repository``, and ``reason`` — a refusal's explanation, or for ``ok`` a
        note that the repository is configured but not yet synchronized. An ``ok``
        result also carries ``location``, ``sync_type``, and ``sync_uri``.
    """
    session = session_journal.active_session()
    refusal = _already_configured(name)
    if refusal is not None:
        return refusal
    resolved_type, reason = _resolve_sync_type(url, sync_type)
    if resolved_type is None:
        return _refusal(AddStatus.UNSUPPORTED, name, reason or "the sync type cannot be determined")
    tool_refusal = _check_tool(name, resolved_type)
    if tool_refusal is not None:
        return tool_refusal
    probe = repo_vcs.probe(resolved_type, url)
    if probe.status is repo_vcs.ProbeStatus.FAILED:
        return _refusal(
            AddStatus.PROBE_FAILED, name, probe.reason or "the URI does not confirm a repository"
        )
    payload = _write_config(name, resolved_type, url)
    session_journal.record_mutation(
        "add_repository_from_url",
        {"name": name, "url": url, "sync_type": sync_type},
        payload,
        session=session,
        success_status=str(AddStatus.OK),
    )
    return payload


# --- the write tools: removing --------------------------------------------------


class RemoveStatus(StrEnum):
    """The outcome of one remove_repository call.

    ``ok`` removed the repository. The refusals are the distinct outcomes the
    spec separates: no such repository (``not_found``), the main repository
    (``main_repository``), a repository another installed repository names as a
    master (``is_master``), and a repository a synchronization is writing
    (``syncing``).
    """

    OK = "ok"
    NOT_FOUND = "not_found"
    MAIN_REPOSITORY = "main_repository"
    IS_MASTER = "is_master"
    SYNCING = "syncing"


def _remove_tree(location: str | None) -> bool:
    """Delete a repository's tree; return whether a directory was removed.

    A missing or non-directory location means there was no tree to remove (the
    repository was configured but never synchronized). The main-repository guard
    has already run, so this never targets the main tree.
    """
    if not location or not os.path.isdir(location):
        return False
    shutil.rmtree(location)
    return True


@session_journal.session_gated
def handle_remove_repository(name: str) -> dict[str, Any]:
    """Remove a repository: its configuration section and its tree.

    Refuses to remove the main repository (every overlay inherits from it), a
    repository another installed repository names as a master (removing it would
    leave them pointing at a missing master), or a repository a synchronization
    is writing. Otherwise it deletes the repository's section from repos.conf and
    removes its tree. Packages installed from it are not uninstalled — they become
    orphaned and are left to the other tools. This tool works while a
    synchronization runs, except for the repository being synchronized.

    Args:
        name: The repository name.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``no_active_session``,
        ``not_found``,
        ``main_repository``, ``is_master``, or ``syncing``), the requested
        ``repository``, ``reason``, and on ``ok`` a ``tree_removed`` flag.
    """
    session = session_journal.active_session()
    entries = portage_repositories.list_repositories()
    entry = next((candidate for candidate in entries if candidate.name == name), None)
    if entry is None:
        return _refusal(
            RemoveStatus.NOT_FOUND, name, f"no repository named {name!r} is configured on this host"
        )
    if entry.is_main:
        return _refusal(
            RemoveStatus.MAIN_REPOSITORY,
            name,
            "the main repository cannot be removed; every other repository inherits from it",
        )
    dependents = portage_repositories.master_dependents(entries, name)
    if dependents:
        return _refusal(
            RemoveStatus.IS_MASTER,
            name,
            f"{name!r} is the master of {', '.join(dependents)}; "
            "removing it would leave them referencing a missing master",
        )
    if sync_state.is_syncing_repository(name):
        return _refusal(
            RemoveStatus.SYNCING,
            name,
            "a synchronization is writing this repository's tree; remove it once the sync completes",
        )
    repos_conf.remove_section(repos_conf.default_repos_conf_path(), name)
    tree_removed = _remove_tree(entry.location)
    logger.debug("removed repository %s (tree %s)", name, "removed" if tree_removed else "absent")
    payload = {
        "status": str(RemoveStatus.OK),
        "repository": name,
        "tree_removed": tree_removed,
        "reason": (
            "the repository and its tree are removed; packages installed from it "
            "remain installed and are now orphaned, left to the other tools"
        ),
    }
    session_journal.record_mutation(
        "remove_repository",
        {"name": name},
        payload,
        session=session,
        success_status=str(RemoveStatus.OK),
    )
    return payload


# --- the sync tools ------------------------------------------------------------


@session_journal.session_gated
def handle_sync_repository(repositories: list[str] | None = None) -> dict[str, Any]:
    """Start a repository synchronization in the background and return at once.

    With no repository named, ``emerge --sync`` synchronizes the auto-sync
    repositories; with names, it synchronizes those regardless of their auto-sync
    flag. The sync runs on a background thread — this call does not wait for it —
    so a client is free to do other work and poll ``sync_status`` for progress.
    Only one sync runs at a time: a second call while one is in flight reports
    ``already_running`` and starts nothing. A sync is never aborted.

    Args:
        repositories: The repository names to sync; omitted or empty for the
            auto-sync set.

    Returns:
        A JSON-compatible dict with ``status`` (``started``,
        ``no_active_session``, or ``already_running``),
        ``reason``, and — when started — the requested ``repositories``, or — when
        already running — the ``syncing`` repositories and ``elapsed`` so far.
    """
    session = session_journal.active_session()
    repos = tuple(repositories or ())
    existing = repo_sync.start_sync(repos)
    if existing is not None:
        return {
            "status": "already_running",
            "syncing": list(existing.repositories),
            "elapsed": existing.elapsed,
            "reason": "a synchronization is already in progress; poll sync_status for its progress",
        }
    scope = ", ".join(repos) if repos else "the auto-sync repositories"
    payload = {
        "status": "started",
        "repositories": list(repos),
        "reason": f"synchronization of {scope} started in the background; poll sync_status for progress",
    }
    # The deferred record (design decision 7): the call is journaled
    # unfinished with its immediate result; sync_status finalizes it in place
    # when it first observes the finished synchronization, through the journal
    # reference attached to the sync tracker.
    record_id = session_journal.record_success(
        "sync_repository",
        {"repositories": list(repos)},
        payload,
        session=session,
        finished=False,
    )
    if record_id is not None:
        sync_state.attach_journal(session, record_id)
    logger.debug("sync_repository started; session journal record %s", record_id)
    return payload


def _news_payload(snapshot: NewsSnapshot | None) -> dict[str, Any]:
    """Shape the post-sync news block — the documented response shape.

    ``unavailable`` covers both failure modes: the count failing (the
    snapshot carries the reason) and the finish→snapshot gap of a poll that
    landed before the runner recorded the snapshot (design decision 1).
    """
    if snapshot is None:
        return {
            "status": str(NewsSnapshotStatus.UNAVAILABLE),
            "reason": "no news snapshot was recorded for this sync; poll again",
        }
    if snapshot.status is NewsSnapshotStatus.UNREAD_NEWS:
        return {
            "status": str(snapshot.status),
            "unread_total": snapshot.unread_total,
            "by_repository": [
                {"repository": row.repository, "unread": row.unread} for row in snapshot.rows
            ],
            "reason": (
                f"{snapshot.unread_total} unread news item(s) are on the host "
                "after this synchronization — use list_news to see them, "
                "read_news to read one, and mark_news_read to acknowledge"
            ),
        }
    if snapshot.status is NewsSnapshotStatus.NO_UNREAD_NEWS:
        return {
            "status": str(snapshot.status),
            "unread_total": 0,
            "by_repository": [],
            "reason": "this synchronization brought no unread news",
        }
    return {
        "status": str(NewsSnapshotStatus.UNAVAILABLE),
        "reason": snapshot.reason or "the unread-news count could not be taken",
    }


def _failure_reason(status: sync_state.SyncStatus) -> str:
    """Shape a failed sync's human- and LLM-readable reason (query-conventions).

    The sync's subprocess pipe is its only diagnostic record, so the capped
    tail *is* the reason rather than a violation of the no-tails rule that
    governs ``install_status`` (design decision 2). A spawn failure carries
    the ``OSError`` text. A failed sync whose subprocess exited non-zero but
    wrote nothing to either stream falls back to a plain statement rather than
    an empty reason (tool output hides nothing).
    """
    tail = status.failure_tail
    if tail:
        return f"the synchronization failed; the last output was: {tail}"
    return "the synchronization failed; the subprocess reported no diagnostic output"


def handle_sync_status() -> dict[str, Any]:
    """Report the current or most recent synchronization.

    Read only, and the pull-style window into a background sync: it stays
    callable while a synchronization runs, reporting its state, the
    repositories it covers, how long it has been going, and — once finished —
    a result per repository. It reads no tree, so a sync guard never refuses
    it. Every response carries ``observed_at`` — the server's clock at the
    response moment, in every state (the status convention).

    Before any synchronization since the daemon started, the tool consults
    the interrupted-run pointer: a synchronization the previous daemon's
    shutdown terminated is reported as ``interrupted`` — new vocabulary for
    this tool — with the targeted repositories and the recovery line
    (restart the synchronization), until a new synchronization replaces it.

    Returns:
        A JSON-compatible dict with ``status`` (``idle``, ``running``,
        ``completed``, ``failed``, or ``interrupted`` — the explicit
        outcome), ``observed_at``
        (the server's clock at the response moment), ``running``,
        ``repositories``, ``started_at`` and ``finished_at`` (host-local
        ISO-8601 with UTC offset; ``finished_at`` is ``null`` while a sync
        runs), ``elapsed`` in seconds, and ``results`` — one ``{repository,
        returncode, ok}`` per repository, empty until the sync finishes. When
        ``status`` is ``completed`` the result also carries a ``news`` block:
        the unread-news snapshot taken once at sync completion —
        ``unread_news`` with ``unread_total``, a ``by_repository`` breakdown,
        and a reason directing the client to the news tools; ``no_unread_news``;
        or ``unavailable`` with a reason when the count could not be taken. A
        ``failed`` result carries a ``reason`` with a capped tail of the sync's
        subprocess output — the pipe being the sync's only diagnostic record.
        An ``interrupted`` result carries ``interrupted_at``, the ``reason``,
        and the ``recovery`` line.
    """
    status = sync_state.status()
    observed_at = timestamps.format_local(time.time())
    if status.phase is sync_state.SyncPhase.IDLE:
        interrupted = interrupted_runs.sync_report(observed_at)
        if interrupted is not None:
            return interrupted
    payload: dict[str, Any] = {
        "status": str(status.phase),
        "observed_at": observed_at,
        "running": status.phase is sync_state.SyncPhase.RUNNING,
        "repositories": list(status.repositories),
        "started_at": timestamps.format_local(status.started_at),
        "finished_at": timestamps.format_local(status.finished_at),
        "elapsed": status.elapsed,
        "results": [
            {"repository": result.repository, "returncode": result.returncode, "ok": result.ok}
            for result in status.results
        ],
    }
    if payload["status"] == "completed":
        payload["news"] = _news_payload(status.news)
    if payload["status"] == "failed":
        payload["reason"] = _failure_reason(status)
    if payload["status"] == "interrupted":
        payload["reason"] = interrupted_runs.INTERRUPTED_REASON
        payload["recovery"] = interrupted_runs.SYNC_RECOVERY
    _finalize_journal(status, payload)
    return payload


def _finalize_journal(status: sync_state.SyncStatus, payload: dict[str, Any]) -> None:
    """Finalize the deferred journal record when a finished sync is observed.

    Design decision 7 of ``add-session-history``: the first observation
    finalizes in place — ``finished`` true with the final result — exactly
    once, because the journal's own ``finished`` flag is the dedup guard. The
    finalization targets the initiating session's journal even when that
    session has closed, and never reactivates it; a daemon death before any
    observation leaves the record ``finished: false`` — the visible signal
    that the work never concluded. The status tool stays read-only with
    respect to the host: this journal write is its one side effect, and a
    journal that cannot be written never breaks the status report.

    On a failed sync the stored result also carries the failure ``reason``
    (design decision 7 of ``standardize-status-tools``): the journal is the
    audit trail, and the sync's pipe is its only diagnostic record, so the
    reason survives the ephemeral ``sync_status`` response here too.

    An ``interrupted`` sync is the shutdown interrupt's to finalize — the
    hook wrote the interrupted result at the stop — so this path skips that
    phase; a status observation never rewrites the interruption.
    """
    if status.journal is None:
        return
    if status.phase in (
        sync_state.SyncPhase.IDLE,
        sync_state.SyncPhase.RUNNING,
        sync_state.SyncPhase.INTERRUPTED,
    ):
        return
    session, record_id = status.journal
    result: dict[str, Any] = {
        "status": payload["status"],
        "repositories": payload["repositories"],
        "results": payload["results"],
    }
    if payload["status"] == "failed":
        result["reason"] = payload["reason"]
    try:
        session_journal.finalize_record(session, record_id, result)
    except session_journal.SessionNotFound:
        logger.warning(
            "journal session %s is gone; sync record %s stays unfinished", session, record_id
        )
    except OSError as exc:
        logger.warning("could not finalize journal record %s: %s", record_id, exc)


# --- registration --------------------------------------------------------------


_TOOL_HANDLERS: tuple[tuple[str, Callable[..., dict[str, Any]]], ...] = (
    ("list_repositories", handle_list_repositories),
    ("list_available_repositories", handle_list_available_repositories),
    ("get_repository_info", handle_get_repository_info),
    ("add_repository", handle_add_repository),
    ("add_repository_from_url", handle_add_repository_from_url),
    ("remove_repository", handle_remove_repository),
    ("sync_repository", handle_sync_repository),
    ("sync_status", handle_sync_status),
)
"""Each repository tool's client-facing name paired with its handler."""

TOOL_NAMES: tuple[str, ...] = tuple(name for name, _ in _TOOL_HANDLERS)
"""The MCP tool names clients see."""


def register(server: MCPServer[None]) -> None:
    """Register the repository tools on *server*."""
    register_tools(server, _TOOL_HANDLERS)
