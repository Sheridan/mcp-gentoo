"""The repository adapter: reads of Portage repository configuration.

This is the third sanctioned Portage-access module beside
:mod:`mcp_gentoo.portage_read` and :mod:`mcp_gentoo.portage_sets` (ADR 0003);
the boundary audit in ``tests/unit/test_portage_boundary.py`` sanctions
exactly these files, and an unlisted importer fails the suite. Repository
*writes* (adding and removing a repos.conf section) are configuration edits,
not Portage reads, and live in :mod:`mcp_gentoo.repos_conf` — plain atomic
file surgery in the ADR 0009 mould, importing no Portage at all
(ADR 0010). Sync is an ``emerge`` subprocess (ADR 0003), owned by
:mod:`mcp_gentoo.repo_sync`.

The surface here is the read side of repository management: the installed
repositories and their configuration facts, drawn from ``settings.repositories``
(a ``RepoConfigLoader``). The facts are copied into frozen dataclasses so no
untyped Portage object crosses the boundary (ADR 0003).

The API facts encoded here were verified against Portage 3.0.83 on the target
host: ``settings.repositories`` is iterable and exposes ``mainRepo()``; each
``RepoConfig`` carries ``name``, ``location``, ``sync_type``, ``sync_uri``,
``auto_sync`` (a ``'yes'``/``'no'``/``'true'``/``'false'`` string or ``None``),
``priority`` (an int or ``None``), ``masters`` (a tuple of ``RepoConfig``),
``aliases`` (a space-separated string or ``None``), and ``volatile`` (a bool or
``None``). The main repository is identified by ``mainRepo()``, not by the
``main_repo`` attribute, which is ``None`` on the main repo itself.

The ``portage`` import is deliberately lazy — inside the builder function
below — so this module imports cleanly on a machine without Portage and the
unit suite stays independent of Gentoo (real-Portage coverage lives in
``tests/integration``).
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any

# The lock is portage_read's: every Portage call in the process serializes on
# it (trap 7), repository reads included. It is private to the read adapter and
# reused across modules by design (the portage_sets precedent). The config-root
# constants travel with it: the seam the integration suite sets, and the root
# that applies when it is unset.
from mcp_gentoo.portage_read import (
    _PORTAGE_LOCK,
    CONFIG_ROOT_ENV_VAR,
    DEFAULT_CONFIG_ROOT,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RepositoryEntry:
    """One installed repository and its configuration facts.

    Every field is a plain value copied off Portage's ``RepoConfig`` so no
    untyped object crosses the boundary. ``is_main`` marks the main repository
    (gentoo), which removal guards protect. ``masters`` and ``aliases`` are
    name tuples; ``masters`` is what the removal guard reads to refuse
    deleting a repository another one inherits from.

    Attributes:
        name: The repository name, exactly as Portage keys it.
        location: The tree's path on disk, or ``None`` when unset.
        sync_type: The syncer (``git``, ``rsync``, …) or ``None`` when the
            repository does not sync.
        sync_uri: The sync address, or ``None``.
        auto_sync: The raw ``auto-sync`` setting (``'yes'``/``'no'``/``'true'``/
            ``'false'``) or ``None`` when unset; ``emerge --sync`` with no
            argument synchronizes the repositories whose value is yes/true.
        priority: The resolution priority (lower wins; gentoo is ``-1000``) or
            ``None`` for the default.
        is_main: Whether this is the main repository.
        masters: The names of the repositories this one inherits from.
        aliases: The repository's alternative names.
        volatile: Whether local changes are tolerated, or ``None`` when unset.
    """

    name: str
    location: str | None
    sync_type: str | None
    sync_uri: str | None
    auto_sync: str | None
    priority: int | None
    is_main: bool
    masters: tuple[str, ...]
    aliases: tuple[str, ...]
    volatile: bool | None


def _build_settings() -> Any:
    """Construct the Portage settings snapshot the repository list is read from.

    The shape the spike verified: the config root with the process environment,
    the same construction the read adapter uses — including its
    :data:`~mcp_gentoo.portage_read.CONFIG_ROOT_ENV_VAR` seam, so an
    isolated-root integration run redirects the repository enumeration the way
    it redirects every other Portage read (the profile tools scan the
    repositories' trees and must see the isolated world). Unset — production —
    the daemon's real ``/`` config root applies. Returns an untyped
    ``portage.config``; the caller holds :data:`_PORTAGE_LOCK`.
    """
    import portage

    config_root = os.environ.get(CONFIG_ROOT_ENV_VAR, DEFAULT_CONFIG_ROOT)
    return portage.config(config_root=config_root, env=dict(os.environ))


def _aliases(value: Any) -> tuple[str, ...]:
    """Normalize ``RepoConfig.aliases`` to a name tuple — pure.

    Portage carries aliases as a space-separated string (``None`` when unset);
    a non-string is coerced defensively so a shape change cannot crash a read.
    """
    if value is None:
        return ()
    if isinstance(value, str):
        return tuple(value.split())
    return tuple(str(item) for item in value)


def _entry(repo: Any, main_name: str | None) -> RepositoryEntry:
    """Copy one ``RepoConfig``'s facts into a :class:`RepositoryEntry` — pure
    over duck-typed attributes, so the unit suite feeds it fakes.

    ``main_name`` is the main repository's name (or ``None``); ``is_main`` is
    this repository's name matching it. ``masters`` are read off the nested
    ``RepoConfig`` objects as their names.
    """
    masters_raw = getattr(repo, "masters", None) or ()
    name = str(getattr(repo, "name", ""))
    return RepositoryEntry(
        name=name,
        location=getattr(repo, "location", None),
        sync_type=getattr(repo, "sync_type", None),
        sync_uri=getattr(repo, "sync_uri", None),
        auto_sync=getattr(repo, "auto_sync", None),
        priority=getattr(repo, "priority", None),
        is_main=main_name is not None and name == main_name,
        masters=tuple(str(master.name) for master in masters_raw),
        aliases=_aliases(getattr(repo, "aliases", None)),
        volatile=getattr(repo, "volatile", None),
    )


def _main_name(loader: Any) -> str | None:
    """The main repository's name from a ``RepoConfigLoader``, or ``None``.

    ``mainRepo()`` returns the main ``RepoConfig`` or ``None``; a loader that
    cannot resolve one (no main repo configured) yields ``None`` rather than
    raising, so a read degrades to "no main repository" instead of failing.
    """
    main_repo = loader.mainRepo()
    return str(main_repo.name) if main_repo is not None else None


def list_repositories() -> tuple[RepositoryEntry, ...]:
    """List every repository configured on the host, sorted by name.

    Read only: no repository is added, removed, or synchronized, and no
    database lock is held when the call returns. The list is rebuilt per call
    (ADR 0008: stateless, reflecting the host as of the call).

    Returns:
        The entries sorted by name, each carrying the repository's
        configuration facts.

    Raises:
        Exception: A failure inside Portage itself propagates unchanged.

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK` (trap 7).
    """
    with _PORTAGE_LOCK:
        loader = _build_settings().repositories
        main_name = _main_name(loader)
        entries = tuple(_entry(repo, main_name) for repo in loader)
    ordered = tuple(sorted(entries, key=lambda entry: entry.name))
    logger.debug("listed %s repositories", len(ordered))
    return ordered


def get_repository(name: str) -> RepositoryEntry | None:
    """Read one repository's configuration facts by name.

    Read only, like :func:`list_repositories`. Returns ``None`` when no
    configured repository carries *name* — the not-found outcome the
    ``get_repository_info`` and ``remove_repository`` tools report.

    Args:
        name: The repository name.

    Returns:
        The entry, or ``None`` when the host has no such repository.

    Raises:
        Exception: A failure inside Portage itself propagates unchanged.

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK` (trap 7).
    """
    with _PORTAGE_LOCK:
        loader = _build_settings().repositories
        main_name = _main_name(loader)
        for repo in loader:
            if str(getattr(repo, "name", "")) == name:
                return _entry(repo, main_name)
    logger.debug("repository %s not found", name)
    return None


def master_dependents(entries: tuple[RepositoryEntry, ...], name: str) -> tuple[str, ...]:
    """The repositories that name *name* as a master — pure.

    The removal guard's master check: deleting *name* would leave each
    dependent pointing at a missing master, which makes Portage print
    "Unavailable repository … referenced by masters entry" on every config
    load. The dependent names are sorted for a deterministic reason.
    """
    dependents = [entry.name for entry in entries if name in entry.masters]
    return tuple(sorted(dependents))
