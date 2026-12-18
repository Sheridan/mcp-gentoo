"""The profile management tools (capability: ``profiles``).

Three tools over the host's Portage profile layer: ``list_profiles`` reports
the settable profile targets of every configured repository, ``describe_profile``
reports one profile's declared facts, resolved hierarchy, ``make.defaults``
variables as written, and its mask and configuration files, and ``set_profile``
switches the host's selection.

The read side imports no ``portage`` and shells out to nothing: the parsers are
pure text I/O (the ``repos_conf.py`` precedent), repository locations come from
the repositories facade, and every Portage read — the architecture, the
hierarchy resolution, the ``make.defaults`` parse — crosses the
``portage_read.py`` typed facade (ADR 0003). Hierarchy resolution delegates to
Portage's own ``LocationsManager`` through that facade, so cross-repository
``repo:profile`` parent references resolve exactly as Portage resolves them.

The write side runs ``eselect profile set`` as a subprocess under a fixed
command form with the target validated first — the switch boundary recorded in
ADR 0020, following the ADR 0016 confirmation rule: the outcome is the exit
status plus a re-read of the selection, never parsed output. eselect's stderr
is captured (ADR 0019), logged on failure, and never parsed; the
experimental and deprecated warnings the result carries come from the
server's own data.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from mcp_gentoo import portage_read, portage_repositories, session_journal, sync_state
from mcp_gentoo.path_protection import MutationRequest, check_mutation
from mcp_gentoo.portage_read import CONFIG_ROOT_ENV_VAR, DEFAULT_CONFIG_ROOT
from mcp_gentoo.query_args import require_page, resolve_default_limit
from mcp_gentoo.sync_guard import guard_during_sync

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

SWITCH_TIMEOUT_SECONDS: int | None = None
"""The ``eselect profile set`` timeout. The switch is a symlink swap and
finishes in milliseconds; the budget is the toolchains' generosity, bounded
(ADR 0020).

Unset until the entry point bridges ``[timeouts].profile_switch`` at
startup (ADR 0033); :func:`resolve_switch_timeout` fails loudly when
unconfigured.
"""


def configure_switch_timeout(seconds: int) -> None:
    """Bridge the configured profile-switch timeout; called once at startup.

    The loader has already validated the value (positive — the same domain
    call-time enforcement uses), so this only installs it.
    """
    global SWITCH_TIMEOUT_SECONDS
    SWITCH_TIMEOUT_SECONDS = seconds


def resolve_switch_timeout() -> int:
    """The configured profile-switch timeout.

    Raises:
        RuntimeError: When unconfigured — a programming error surfacing as
            a server fault, never as a caller refusal.
    """
    if SWITCH_TIMEOUT_SECONDS is None:
        raise RuntimeError(
            "the profile switch timeout is not configured — the entry point "
            "must bridge [timeouts].profile_switch before serving"
        )
    return SWITCH_TIMEOUT_SECONDS


_FAMILY_FILES = frozenset(
    {
        "package.mask",
        "package.unmask",
        "package.provided",
        "package.accept_keywords",
        "package.keywords",
        "package.license",
        "package.deprecated",
        "package.move",
        "package.use",
        "package.use.mask",
        "package.use.stable.mask",
        "package.use.force",
        "package.use.stable.force",
        "use.mask",
        "use.force",
        "use.stable.mask",
        "use.stable.force",
        "license.group.mask",
        "packages",
        "packages.build",
        "profile.bashrc",
        "package.bashrc",
    }
)
"""The profile directory's mask and configuration family — the line-based
files the profile system consumes (the PMS families, extended with what the
target host's trees actually carry: ``packages``, ``packages.build``,
``package.license``, ``package.deprecated``, the bashrc pair). A family entry
may be a regular file or, in a portage-1 layout, a directory of them."""

_FACT_FILES = frozenset(
    {
        "make.defaults",
        "parent",
        "eapi",
        "deprecated",
    }
)
"""The profile directory's fact files — reported through their own sections
(the variables, the hierarchy, the EAPI, the deprecation), never through the
family scan and never hidden in ``other_files``."""


@dataclass(frozen=True, slots=True)
class DescEntry:
    """One ``profiles.desc`` declaration line.

    Attributes:
        arch: The architecture token the profile is declared for (``amd64``).
        profile: The declared profile path, relative to the repository's
            ``profiles/`` directory (``default/linux/amd64/23.0/desktop``).
        status: The declared status token (``stable``, ``exp``, ``dev``, …).
    """

    arch: str
    profile: str
    status: str


def parse_profiles_desc(text: str) -> tuple[DescEntry, ...]:
    """Parse one repository's ``profiles/profiles.desc``.

    The grammar is eselect's own ``sed`` match: a line of at least three
    whitespace-separated tokens — ``arch profile status``, anything after the
    status ignored. Comment lines (first token starting with ``#``) and blank
    lines are skipped; a line with fewer than three tokens never matches
    eselect's pattern either, so it is skipped the same way. Every declared
    architecture is kept — the caller filters by the host's.

    Args:
        text: The file's content.

    Returns:
        The declaration lines in file order; duplicates are kept (eselect's
        numbered list carries them too).
    """
    entries: list[DescEntry] = []
    for line in text.splitlines():
        tokens = line.split()
        if not tokens or tokens[0].startswith("#") or len(tokens) < 3:
            continue
        entries.append(DescEntry(arch=tokens[0], profile=tokens[1], status=tokens[2]))
    return tuple(entries)


@dataclass(frozen=True, slots=True)
class ProfileFileReport:
    """One family file of a profile directory: its lines, or the read failure.

    Attributes:
        name: The file's name within the profile directory.
        path: Its path on disk.
        lines: The file's non-blank lines as written — comments included —
            in file order; ``None`` when the read failed.
        error: The read failure's reason when ``lines`` is ``None``.
    """

    name: str
    path: str
    lines: tuple[str, ...] | None
    error: str | None


@dataclass(frozen=True, slots=True)
class ProfileDirectoryScan:
    """A profile directory's contents, classified.

    Attributes:
        family: The existing mask and configuration family files, sorted by
            name, each with its lines or its read failure.
        other: Every other entry of the directory by name, sorted — fact
            files excluded (they carry their own sections). The report names
            them so it hides nothing.
    """

    family: tuple[ProfileFileReport, ...]
    other: tuple[str, ...]


def _read_family_lines(path: str, *, is_directory: bool) -> tuple[str, ...]:
    """The non-blank lines of one family entry, as written.

    A directory (the portage-1 layout) contributes the sorted regular files
    beneath it, each file's lines in its own order — the concatenation is the
    report's, the ordering deterministic.
    """
    if is_directory:
        lines: list[str] = []
        for root, _dirs, files in os.walk(path):
            for name in sorted(files):
                candidate = os.path.join(root, name)
                if not os.path.isfile(candidate):
                    continue
                with open(candidate, encoding="utf-8", errors="replace") as handle:
                    lines.extend(line for line in handle.read().splitlines() if line.strip())
        return tuple(lines)
    with open(path, encoding="utf-8", errors="replace") as handle:
        return tuple(line for line in handle.read().splitlines() if line.strip())


def scan_profile_directory(profile_dir: str) -> ProfileDirectoryScan:
    """Classify one profile directory's entries into the family scan.

    The directory must exist and be readable — existence is the caller's
    precondition (the description validates the target first). A family entry
    that cannot be read is reported with its failure instead of disappearing;
    everything that is not a known family or fact file is named under
    :attr:`ProfileDirectoryScan.other`.

    Args:
        profile_dir: The profile directory to scan.

    Returns:
        The classified scan; family entries sorted by name, ``other`` sorted.
    """
    family: list[ProfileFileReport] = []
    other: list[str] = []
    for name in sorted(os.listdir(profile_dir)):
        path = os.path.join(profile_dir, name)
        if name in _FACT_FILES:
            continue
        if name not in _FAMILY_FILES:
            other.append(name)
            continue
        is_directory = os.path.isdir(path)
        try:
            lines = _read_family_lines(path, is_directory=is_directory)
        except OSError as exc:
            family.append(
                ProfileFileReport(
                    name=name,
                    path=path,
                    lines=None,
                    error=f"could not read {path}: {exc.strerror or exc}",
                )
            )
            continue
        family.append(ProfileFileReport(name=name, path=path, lines=lines, error=None))
    return ProfileDirectoryScan(family=tuple(family), other=tuple(other))


def profile_link_path(config_root: str) -> str:
    """The ``make.profile`` link path the profile manager writes under *config_root*.

    Mirrors ``profile.eselect``'s ``get_symlink_location``: the canonical
    ``<root>/etc/portage/make.profile``, or the deprecated
    ``<root>/etc/make.profile`` when only the legacy link exists (when both
    exist, eselect warns and uses the canonical one — the same choice is
    made silently here, the canonical path being what Portage reads first).
    Existence follows symlinks, exactly like eselect's ``-e`` test, so a
    broken link does not select the legacy path.

    Args:
        config_root: The config root in effect — the same value the Portage
            facade reads (``MCP_GENTOO_PORTAGE_CONFIG_ROOT``, default ``/``),
            and the same value the eselect subprocess receives as
            ``PORTAGE_CONFIGROOT`` (ADR 0020).

    Returns:
        The link path, absolute and separator-normalized.
    """
    root = config_root.rstrip("/") or "/"
    canonical = os.path.join(root, "etc", "portage", "make.profile")
    legacy = os.path.join(root, "etc", "make.profile")
    if os.path.exists(legacy) and not os.path.exists(canonical):
        return legacy
    return canonical


# --- The listing: list_profiles -----------------------------------------------------------


class ListStatus(StrEnum):
    """The outcome one ``list_profiles`` call reports."""

    OK = "ok"
    """The targets were listed."""

    ARCHITECTURE_UNDETERMINED = "architecture_undetermined"
    """The host's configuration defines no usable ``ARCH``, so the
    architecture-filtered target set cannot be determined; the call reports
    the failure rather than guessing (eselect dies the same way)."""


@dataclass(frozen=True, slots=True)
class ListedProfile:
    """One settable profile target of one configured repository.

    Attributes:
        profile: The declared profile path, relative to the repository's
            ``profiles/`` directory.
        repository: The declaring repository's name — every entry carries it,
            main repository or overlay.
        status: The entry's recorded ``profiles.desc`` status token.
        selected: Whether the host's profile link resolves into this entry.
    """

    profile: str
    repository: str
    status: str
    selected: bool


@dataclass(frozen=True, slots=True)
class SelectedProfile:
    """The host's selected profile as the listing reports it.

    Attributes:
        path: The resolved directory the profile link points at.
        profile: The name relative to the owning repository's ``profiles/``
            directory, or ``None`` when no configured repository owns the
            path (or it is the ``profiles`` directory itself).
        repository: The owning repository's name, or ``None`` likewise.
    """

    path: str
    profile: str | None
    repository: str | None


def _config_root() -> str:
    """The config root in effect — the same seam the Portage facade reads, so
    the link path and every Portage read address one root (ADR 0020)."""
    return os.environ.get(CONFIG_ROOT_ENV_VAR, DEFAULT_CONFIG_ROOT)


def _selected_path(config_root: str) -> str | None:
    """The resolved directory of the host's profile link, or ``None`` when no
    link exists. A broken link still resolves (to its normalized target) —
    eselect's marking compares canonicalized paths the same way."""
    link = profile_link_path(config_root)
    if not os.path.lexists(link):
        return None
    return os.path.realpath(link)


def _read_desc(repo_location: str) -> str | None:
    """One repository's ``profiles/profiles.desc`` content, or ``None`` when
    the repository does not contribute entries — no file, unreadable, or
    unreadable-as-text (eselect skips such repositories the same way)."""
    path = os.path.join(repo_location, "profiles", "profiles.desc")
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return None


def _collect_listed(
    repositories: tuple[portage_repositories.RepositoryEntry, ...],
    arch: str,
    selected: str | None,
) -> tuple[ListedProfile, ...]:
    """Every architecture-matching ``profiles.desc`` entry of every configured
    repository, in repository-name then file order — the deterministic order
    the pages stay stable under."""
    listed: list[ListedProfile] = []
    for repo in repositories:
        if not repo.location:
            continue
        text = _read_desc(repo.location)
        if text is None:
            continue
        for entry in parse_profiles_desc(text):
            if entry.arch != arch:
                continue
            listed.append(
                ListedProfile(
                    profile=entry.profile,
                    repository=repo.name,
                    status=entry.status,
                    selected=selected is not None
                    and os.path.realpath(os.path.join(repo.location, "profiles", entry.profile))
                    == selected,
                )
            )
    return tuple(listed)


def _attribute_selected(
    repositories: tuple[portage_repositories.RepositoryEntry, ...],
    selected: str | None,
) -> SelectedProfile | None:
    """The selected profile with its repository attribution — eselect's
    ``do_show`` rule: the canonicalized link against each repository's
    canonicalized ``profiles`` directory. A path no repository owns is still
    reported, with the attribution fields ``None``."""
    if selected is None:
        return None
    for repo in repositories:
        if not repo.location:
            continue
        base = os.path.join(os.path.realpath(repo.location), "profiles")
        if selected.startswith(base + os.sep):
            return SelectedProfile(
                path=selected,
                profile=selected[len(base) + 1 :],
                repository=repo.name,
            )
    return SelectedProfile(path=selected, profile=None, repository=None)


def _shape_listed(entry: ListedProfile) -> dict[str, Any]:
    """Shape one listing entry."""
    return {
        "profile": entry.profile,
        "repository": entry.repository,
        "status": entry.status,
        "selected": entry.selected,
    }


def _shape_active(active: SelectedProfile | None) -> dict[str, Any] | None:
    """Shape the selected-profile report, or ``None`` when no link exists."""
    if active is None:
        return None
    return {"path": active.path, "profile": active.profile, "repository": active.repository}


@guard_during_sync
def handle_list_profiles(offset: int = 0, limit: int | None = None) -> dict[str, Any]:
    """List the settable Portage profile targets of every configured repository.

    Read only: nothing is modified, and each call re-reads the host — an
    edit to a ``profiles.desc`` or the profile link shows up on the next
    call. The targets are the entries declared in each configured
    repository's ``profiles/profiles.desc`` for the host's architecture —
    the same set ``eselect profile list`` offers, overlay repositories
    included; a repository without a readable ``profiles.desc`` contributes
    nothing. Every entry carries its declaring repository and the entry's
    recorded status; the host's selected profile is marked, and reported even
    when it is not a listed entry. The result paginates with
    ``offset``/``limit`` and ``total`` in a deterministic order. Refuses with
    ``sync_in_progress`` while a repository synchronization runs: the
    descriptors are tree data.

    Args:
        offset: How many entries to skip (at least 0).
        limit: The page size (at least 1; the server-configured default —
            64 in the shipped configuration — when omitted; no hard maximum).

    Returns:
        A JSON-compatible dict with ``status`` (``ok``,
        ``architecture_undetermined``, or ``invalid_page`` — the pagination
        arguments outside their domain), ``profiles`` — a page of
        ``{"profile", "repository", "status", "selected"}`` dicts, ``active``
        (``{"path", "profile", "repository"}`` for the selected profile, or
        ``null`` when no profile link exists), ``total`` (every matching
        entry), ``offset``, ``limit``, and ``reason`` (``null`` when ``ok``).
    """
    if limit is None:
        limit = resolve_default_limit()
    refusal = require_page(offset, limit)
    if refusal is not None:
        return {"status": refusal[0], "reason": refusal[1]}
    try:
        arch = portage_read.get_architecture()
    except ValueError as exc:
        logger.warning("profile listing refused: %s", exc)
        return {
            "status": str(ListStatus.ARCHITECTURE_UNDETERMINED),
            "profiles": [],
            "active": None,
            "total": 0,
            "offset": offset,
            "limit": limit,
            "reason": str(exc),
        }
    repositories = portage_repositories.list_repositories()
    selected = _selected_path(_config_root())
    listed = _collect_listed(repositories, arch, selected)
    active = _attribute_selected(repositories, selected)
    page = listed[offset : offset + limit]
    logger.debug("listed %s profile target(s), %s on the page", len(listed), len(page))
    return {
        "status": str(ListStatus.OK),
        "profiles": [_shape_listed(entry) for entry in page],
        "active": _shape_active(active),
        "total": len(listed),
        "offset": offset,
        "limit": limit,
        "reason": None,
    }


# --- The description: describe_profile ------------------------------------------------------


class DescribeStatus(StrEnum):
    """The outcome one ``describe_profile`` call reports."""

    OK = "ok"
    """The profile was described."""

    PROFILE_NOT_FOUND = "profile_not_found"
    """The target names no profile directory in its repository — including
    the default target when no profile is selected or the selection sits
    outside every configured repository."""

    REPOSITORY_NOT_FOUND = "repository_not_found"
    """The target names no configured repository, or one without a location."""

    INVALID_PROFILE = "invalid_profile"
    """The ``profile`` argument is malformed — empty, absolute, carrying a
    ``..`` component, qualified inline while the ``repository`` parameter
    is given too, or carrying a malformed inline qualification. A
    well-formed name that resolves to nothing stays
    :attr:`PROFILE_NOT_FOUND` (query-conventions: argument misuse refuses
    with a status, never as an exception)."""


@dataclass(frozen=True, slots=True)
class ProfileTarget:
    """A resolved describe/switch target.

    Attributes:
        profile: The profile name, relative to the repository's ``profiles/``
            directory.
        repository: The repository's name — resolved from the bare name's
            main-repo default or the caller's qualification.
        location: The repository's configured location.
        directory: The profile directory's path on disk.
    """

    profile: str
    repository: str
    location: str
    directory: str


def _find_repository(
    repositories: tuple[portage_repositories.RepositoryEntry, ...], name: str
) -> portage_repositories.RepositoryEntry | None:
    """The configured repository named *name*, or ``None``."""
    return next((repo for repo in repositories if repo.name == name), None)


def _main_repository(
    repositories: tuple[portage_repositories.RepositoryEntry, ...],
) -> portage_repositories.RepositoryEntry | None:
    """The configured main repository — what a bare profile name resolves
    against (the real main repo, not eselect's hardcoded ``gentoo``)."""
    return next((repo for repo in repositories if repo.is_main), None)


def _read_first_line(path: str) -> str | None:
    """The file's first line, stripped — how eselect reads ``deprecated``
    (``sed 1q``) and how the ``eapi`` file carries its value. ``None`` when
    the file is absent, empty, or unreadable: these are auxiliary facts, and
    the family scan carries the read failures that matter."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                return line.strip()
    except OSError:
        return None
    return None


def _declared_status(repo_location: str, profile: str) -> str | None:
    """The ``profiles.desc`` status of *profile* in one repository — the
    first entry declaring it, whatever architecture that entry names — or
    ``None`` when no entry declares it."""
    text = _read_desc(repo_location)
    if text is None:
        return None
    for entry in parse_profiles_desc(text):
        if entry.profile == profile:
            return entry.status
    return None


def _map_repository(
    path: str, repositories: tuple[portage_repositories.RepositoryEntry, ...]
) -> str | None:
    """The configured repository whose location owns *path* — the longest
    prefix wins — or ``None`` when no repository owns it (a resolved path
    outside every tree)."""
    best: tuple[int, str] | None = None
    for repo in repositories:
        if not repo.location:
            continue
        base = os.path.realpath(repo.location)
        if (path == base or path.startswith(base + os.sep)) and (
            best is None or len(base) > best[0]
        ):
            best = (len(base), repo.name)
    return best[1] if best else None


def _resolve_target(
    profile: str | None,
    repository: str | None,
    repositories: tuple[portage_repositories.RepositoryEntry, ...],
    selected: str | None,
) -> tuple[ProfileTarget | None, tuple[DescribeStatus, str] | None]:
    """Resolve the call's target, or the (status, reason) pair that replaces it.

    With no arguments the target is the selected profile — its attribution
    from the profile link. An explicit target is ``repo:profile`` inline or
    ``(profile, repository)``; a bare name resolves against the main
    repository. The profile directory must exist; existence is checked here
    so the report never describes a path Portage could not resolve. A
    malformed ``profile`` argument refuses ``invalid_profile`` before the
    resolution — the grammar check, never a crash (query-conventions). Each
    tool shapes the rejection pair into its own response contract.
    """
    if profile is None and repository is None:
        if selected is None:
            return None, (
                DescribeStatus.PROFILE_NOT_FOUND,
                "no profile is selected: the make.profile link is unset",
            )
        active = _attribute_selected(repositories, selected)
        if active is None or active.profile is None or active.repository is None:
            return None, (
                DescribeStatus.PROFILE_NOT_FOUND,
                f"the selected profile {selected!r} is not under any configured "
                "repository's profiles/ directory; name the profile explicitly "
                "to describe it",
            )
        profile, repository = active.profile, active.repository
    if profile is None or not profile:
        return None, (DescribeStatus.INVALID_PROFILE, "profile must not be empty")
    if os.path.isabs(profile) or ".." in profile.split("/"):
        # os.path.join would drop the repository prefix on an absolute name
        # (and walk out of the tree on a ``..`` component) — eselect's string
        # concatenation cannot, and neither may this resolution.
        return None, (
            DescribeStatus.INVALID_PROFILE,
            f"profile names are repository-relative paths: {profile!r} is not one",
        )
    if repository is not None and ":" in profile:
        return None, (
            DescribeStatus.INVALID_PROFILE,
            "the profile is qualified inline and a repository parameter was "
            "given too — qualify it one way or the other",
        )
    if ":" in profile:
        repository, _, profile = profile.partition(":")
        if not repository or not profile:
            return None, (
                DescribeStatus.INVALID_PROFILE,
                f"malformed inline profile qualification {profile!r}",
            )
    if repository is None:
        main = _main_repository(repositories)
        if main is None:
            return None, (
                DescribeStatus.PROFILE_NOT_FOUND,
                "no main repository is configured to resolve the bare profile name against",
            )
        repository = main.name
    repo = _find_repository(repositories, repository)
    if repo is None:
        names = ", ".join(entry.name for entry in repositories) or "(none)"
        return None, (
            DescribeStatus.REPOSITORY_NOT_FOUND,
            f"{repository!r} is not a configured repository; configured: {names}",
        )
    if not repo.location:
        return None, (
            DescribeStatus.REPOSITORY_NOT_FOUND,
            f"the configured repository {repository!r} has no location",
        )
    directory = os.path.join(repo.location, "profiles", profile)
    if not os.path.isdir(directory):
        return None, (
            DescribeStatus.PROFILE_NOT_FOUND,
            f"no profile directory for {profile!r} in {repository!r}: {directory} does not exist",
        )
    return (
        ProfileTarget(
            profile=profile,
            repository=repo.name,
            location=repo.location,
            directory=directory,
        ),
        None,
    )


def _refusal(
    status: DescribeStatus,
    reason: str,
    *,
    profile: str | None = None,
    repository: str | None = None,
) -> dict[str, Any]:
    """The single refusal shape: every field present and empty, so clients
    parse one shape for every outcome (the masking writer's pattern)."""
    return {
        "status": str(status),
        "reason": reason,
        "profile": profile,
        "repository": repository,
        "selected": False,
        "declared_status": None,
        "eapi": None,
        "deprecated": None,
        "hierarchy": [],
        "hierarchy_error": None,
        "variables": [],
        "masks": [],
        "other_files": [],
    }


def _shape_hierarchy(
    nodes: tuple[portage_read.ProfileNode, ...],
    repositories: tuple[portage_repositories.RepositoryEntry, ...],
) -> list[dict[str, Any]]:
    """Shape the resolved hierarchy: every member with its path, owning
    repository, and EAPI — in Portage's resolution order, duplicates kept
    (the order is the merge order)."""
    return [
        {
            "path": node.location,
            "repository": _map_repository(node.location, repositories),
            "eapi": node.eapi,
        }
        for node in nodes
    ]


def _collect_variables(
    nodes: tuple[portage_read.ProfileNode, ...],
    repositories: tuple[portage_repositories.RepositoryEntry, ...],
) -> list[dict[str, Any]]:
    """Parse every hierarchy member's ``make.defaults`` with Portage's own
    parser, values as written (ADR 0020). Members without the file carry no
    entry — the hierarchy names them; one unreadable or unparseable file is
    reported per entry and never sinks the rest."""
    variables: list[dict[str, Any]] = []
    seen: set[str] = set()
    for node in nodes:
        if node.location in seen:
            continue
        seen.add(node.location)
        make_defaults = os.path.join(node.location, "make.defaults")
        if not os.path.exists(make_defaults):
            continue
        entry_repo = _map_repository(node.location, repositories)
        try:
            parsed = portage_read.parse_make_defaults(
                make_defaults, recursive=node.portage1_directories
            )
        except portage_read.MakeDefaultsParseError as exc:
            variables.append(
                {
                    "path": make_defaults,
                    "repository": entry_repo,
                    "status": "unparseable",
                    "variables": None,
                    "reason": str(exc),
                }
            )
            continue
        except OSError as exc:
            variables.append(
                {
                    "path": make_defaults,
                    "repository": entry_repo,
                    "status": "unreadable",
                    "variables": None,
                    "reason": f"could not read {make_defaults}: {exc.strerror or exc}",
                }
            )
            continue
        variables.append(
            {
                "path": make_defaults,
                "repository": entry_repo,
                "status": "ok",
                "variables": parsed,
                "reason": None,
            }
        )
    return variables


def _describe(profile: str | None, repository: str | None) -> dict[str, Any]:
    """The description assembly — the core behind :func:`handle_describe_profile`."""
    repositories = portage_repositories.list_repositories()
    selected = _selected_path(_config_root())
    target, rejection = _resolve_target(profile, repository, repositories, selected)
    if rejection is not None:
        return _refusal(rejection[0], rejection[1])
    assert target is not None  # resolution returns exactly one of the two
    directory = target.directory
    is_selected = selected is not None and os.path.realpath(directory) == selected
    nodes: tuple[portage_read.ProfileNode, ...] = ()
    try:
        nodes = (
            portage_read.get_selected_profile_hierarchy()
            if is_selected
            else portage_read.resolve_profile_hierarchy(directory)
        )
    except portage_read.ProfileResolutionError as exc:
        hierarchy: list[dict[str, Any]] = []
        hierarchy_error: str | None = str(exc)
    else:
        hierarchy = _shape_hierarchy(nodes, repositories)
        hierarchy_error = None
    scan = scan_profile_directory(directory)
    deprecated_path = os.path.join(directory, "deprecated")
    deprecated = (
        {"recommended_upgrade": _read_first_line(deprecated_path)}
        if os.path.exists(deprecated_path)
        else None
    )
    return {
        "status": str(DescribeStatus.OK),
        "reason": None,
        "profile": target.profile,
        "repository": target.repository,
        "selected": is_selected,
        "declared_status": _declared_status(target.location, target.profile),
        "eapi": _read_first_line(os.path.join(directory, "eapi")),
        "deprecated": deprecated,
        "hierarchy": hierarchy,
        "hierarchy_error": hierarchy_error,
        "variables": _collect_variables(nodes, repositories),
        "masks": [
            {
                "name": report.name,
                "path": report.path,
                "lines": list(report.lines) if report.lines is not None else None,
                "error": report.error,
            }
            for report in scan.family
        ],
        "other_files": list(scan.other),
    }


@guard_during_sync
def handle_describe_profile(
    profile: str | None = None, repository: str | None = None
) -> dict[str, Any]:
    """Describe one Portage profile — by default the host's selected one.

    Read only: nothing is modified, and each call re-reads the host. The
    report carries the profile's repository and ``profiles.desc`` status (an
    explicit absence when no entry declares it), the EAPI its ``eapi`` file
    declares, the ``deprecated`` marker with the recommended upgrade its file
    names, the resolved parent hierarchy in Portage's own resolution order —
    cross-repository ``repo:profile`` references included, every member with
    its owning repository — the ``make.defaults`` variables of every hierarchy
    member parsed by Portage's own parser with values exactly as written
    (quotes removed, ``${...}`` references intact, never expanded), the
    profile's mask and configuration family files with their non-blank lines,
    and the names of every other file in the profile directory. The selected
    profile is marked. A broken parent chain degrades the hierarchy section
    with a reason while the rest of the report stands; an unparseable
    ``make.defaults`` is reported per file the same way. Refuses with
    ``sync_in_progress`` while a repository synchronization runs.

    Args:
        profile: The profile to describe, relative to its repository's
            ``profiles/`` directory — either alone (resolved against the main
            repository), qualified inline as ``repository:profile``, or
            omitted together with *repository*, which describes the selected
            profile.
        repository: The declaring repository's name; omitted, a bare *profile*
            resolves against the main repository.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``profile_not_found``,
        ``repository_not_found``, or ``invalid_profile`` — the ``profile``
        argument is malformed), ``reason``, ``profile``, ``repository``,
        ``selected``, ``declared_status``, ``eapi``, ``deprecated``,
        ``hierarchy``, ``hierarchy_error``, ``variables``, ``masks``, and
        ``other_files`` — every field present on every outcome.
    """
    payload = _describe(profile, repository)
    logger.debug("described profile %s", payload["profile"])
    return payload


# --- The switch: set_profile (the ADR 0020 boundary) ----------------------------------------


class SetStatus(StrEnum):
    """The outcome one ``set_profile`` call reports."""

    SWITCHED = "switched"
    """The switch ran and the re-read selection matches the target."""

    INVALID_TARGET = "invalid_target"
    """The target's profile directory exists but no ``profiles.desc`` entry
    declares it for the host architecture — the validation eselect's
    non-force path performs; there is no force override (ADR 0020)."""

    ARCHITECTURE_UNDETERMINED = "architecture_undetermined"
    """The host's configuration defines no usable ``ARCH``, so the target
    cannot be validated against it; the call refuses rather than guessing."""

    LINK_NOT_A_SYMLINK = "link_not_a_symlink"
    """The profile link path exists but is not a symlink — eselect refuses
    the same shape, and so do we, before changing anything."""

    PROTECTED_PATH = "protected_path"
    """The profile link path matches a protection rule; the switch refuses
    with the rule's reason and changes nothing."""

    UNAVAILABLE = "unavailable"
    """``eselect`` is not installed on this host, so the switch cannot run;
    ``suggested_package`` names what to install (the ``host-information``
    convention)."""

    SWITCH_FAILED = "switch_failed"
    """The management tool ran and failed: a non-zero exit status, a spawn
    failure, or a timeout. Its captured stderr is logged, never parsed."""

    CONFIRMATION_FAILED = "confirmation_failed"
    """The management tool exited successfully but the re-read selection does
    not match the target — the result reports the failure, not the exit code
    (the ADR 0016 confirmation rule)."""

    INVALID_PROFILE = "invalid_profile"
    """The ``profile`` argument is malformed — empty, absolute, carrying a
    ``..`` component, qualified inline while the ``repository`` parameter
    is given too, or carrying a malformed inline qualification. The switch
    refuses before resolving, changing nothing (query-conventions: argument
    misuse refuses with a status, never as an exception)."""


ESELECT_PACKAGE = "app-admin/eselect"
"""The package providing ``eselect`` — the ``unavailable`` suggestion."""


def _is_declared(repo_location: str, profile: str, arch: str) -> str | None:
    """The ``profiles.desc`` status declaring *profile* for *arch* in one
    repository, or ``None`` when no entry declares it — the reverse lookup
    eselect's non-force path performs, read through the same grammar."""
    text = _read_desc(repo_location)
    if text is None:
        return None
    for entry in parse_profiles_desc(text):
        if entry.arch == arch and entry.profile == profile:
            return entry.status
    return None


def _spawn(command: list[str], env: dict[str, str]) -> subprocess.Popen[bytes]:
    """Spawn *command* under *env*, capturing its streams; the unit suite
    replaces this (the ``toolchains._spawn`` seam, ADR 0012/0016). Both
    streams are assigned explicitly — ADR 0019."""
    return subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)


@dataclass(frozen=True, slots=True)
class SwitchOutcome:
    """The transport-level result of one ``eselect profile set`` invocation.

    Attributes:
        ok: Whether the command ran to completion with exit status zero.
        reason: The failure description when ``ok`` is false.
    """

    ok: bool
    reason: str | None = None


def _run_switch(command: list[str], config_root: str) -> SwitchOutcome:
    """Run one fixed-argv switch under the shared timeout. The exit status is
    the verdict; the command's human-oriented output is captured, logged on
    failure, and never parsed (ADR 0016/0019/0020). The subprocess receives
    ``PORTAGE_CONFIGROOT`` from the same seam every facade read uses, so the
    validation and the switch address one config root."""
    env = {**os.environ, "PORTAGE_CONFIGROOT": config_root}
    try:
        process = _spawn(command, env)
    except FileNotFoundError:
        return SwitchOutcome(False, "eselect is not installed on this host")
    except OSError as exc:
        return SwitchOutcome(False, f"could not run eselect: {exc.strerror or exc}")
    try:
        _stdout, stderr = process.communicate(timeout=resolve_switch_timeout())
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        return SwitchOutcome(
            False, f"eselect did not finish within {resolve_switch_timeout():g} seconds"
        )
    if process.returncode != 0:
        logger.warning(
            "eselect profile set exited %s: %s",
            process.returncode,
            (stderr or b"").decode(errors="replace").strip() or "(no output)",
        )
        return SwitchOutcome(False, f"eselect exited with code {process.returncode}")
    return SwitchOutcome(True)


def _set_response(
    status: SetStatus | DescribeStatus | str,
    reason: str | None,
    *,
    profile: str | None = None,
    repository: str | None = None,
    selected: str | None = None,
    warnings: tuple[str, ...] = (),
    suggested_package: str | None = None,
) -> dict[str, Any]:
    """The single switch-response shape: every field present on every
    outcome, so clients parse one shape for every call."""
    return {
        "status": str(status),
        "reason": reason,
        "profile": profile,
        "repository": repository,
        "selected": selected,
        "warnings": list(warnings),
        "suggested_package": suggested_package,
    }


def _switch(profile: str, repository: str | None) -> dict[str, Any]:
    """The switch assembly — the core behind :func:`handle_set_profile`.

    Validation runs before the management tool, mirroring eselect's non-force
    path: the target resolves, is declared for the host architecture, and the
    existing link is a symlink or absent. The link path then passes the
    protection rules before anything is touched (ADR 0020). The outcome is
    the exit status plus a re-read of the selection; the experimental and
    deprecated warnings come from the server's own data.
    """
    repositories = portage_repositories.list_repositories()
    config_root = _config_root()
    link = profile_link_path(config_root)
    selected = _selected_path(config_root)
    target, rejection = _resolve_target(profile, repository, repositories, selected)
    if rejection is not None:
        status, reason = rejection
        return _set_response(status, reason, selected=selected)
    assert target is not None  # resolution returns exactly one of the two
    target_fields: dict[str, Any] = {"profile": target.profile, "repository": target.repository}

    try:
        arch = portage_read.get_architecture()
    except ValueError as exc:
        return _set_response(
            SetStatus.ARCHITECTURE_UNDETERMINED, str(exc), **target_fields, selected=selected
        )

    declared = _is_declared(target.location, target.profile, arch)
    if declared is None:
        return _set_response(
            SetStatus.INVALID_TARGET,
            f"{target.profile!r} in {target.repository!r} is not declared in "
            f"profiles/profiles.desc for {arch!r}; the switch offers no force "
            "override — declare the target or pick a listed one",
            **target_fields,
            selected=selected,
        )
    if os.path.lexists(link) and not os.path.islink(link):
        return _set_response(
            SetStatus.LINK_NOT_A_SYMLINK,
            f"{link} exists but is not a symlink",
            **target_fields,
            selected=selected,
        )
    for operation in ("delete", "create"):
        violation = check_mutation(MutationRequest(operation=operation, target=link))
        if violation is not None:
            return _set_response(
                SetStatus.PROTECTED_PATH,
                f"the profile link {link!r} is a protected path — the switch "
                f"refuses to change it: {violation.reason}",
                **target_fields,
                selected=selected,
            )
    if shutil.which("eselect") is None:
        return _set_response(
            SetStatus.UNAVAILABLE,
            "eselect is not installed on this host, so the profile selection cannot be switched",
            suggested_package=ESELECT_PACKAGE,
            **target_fields,
            selected=selected,
        )

    # The fixed command form: always the explicit ``repo:profile``
    # qualification, so eselect's hardcoded default repository never matters
    # (ADR 0020). Never a caller-built string.
    outcome = _run_switch(
        ["eselect", "profile", "set", f"{target.repository}:{target.profile}"], config_root
    )
    after = _selected_path(config_root)
    if not outcome.ok:
        return _set_response(
            SetStatus.SWITCH_FAILED,
            f"the switch to {target.repository}:{target.profile} failed: {outcome.reason}",
            **target_fields,
            selected=after,
        )
    expected = os.path.realpath(target.directory)
    if after != expected:
        return _set_response(
            SetStatus.CONFIRMATION_FAILED,
            "eselect exited successfully but the selected profile is now "
            f"{after!r}, not {expected!r}",
            **target_fields,
            selected=after,
        )

    warnings: list[str] = []
    if declared == "exp":
        warnings.append(
            f"the target {target.profile!r} is recorded as experimental in "
            f"{target.repository}'s profiles.desc"
        )
    deprecated_path = os.path.join(target.directory, "deprecated")
    if os.path.exists(deprecated_path):
        upgrade = _read_first_line(deprecated_path)
        warnings.append(
            f"the target profile {target.profile!r} is deprecated"
            + (f"; the profiles tree recommends upgrading to {upgrade!r}" if upgrade else "")
        )
    logger.info("switched the selected profile to %s:%s", target.repository, target.profile)
    return _set_response(
        SetStatus.SWITCHED,
        None,
        **target_fields,
        selected=after,
        warnings=tuple(warnings),
    )


def handle_set_profile(profile: str, repository: str | None = None) -> dict[str, Any]:
    """Switch the host's selected Portage profile to a declared target.

    This is a write: it replaces the host's ``make.profile`` selection
    through ``eselect profile set`` under a fixed command form with the
    target validated first — the switch boundary recorded in ADR 0020. Only
    a target whose profile directory exists and whose repository's
    ``profiles/profiles.desc`` declares it for the host architecture is
    accepted; anything else is refused with a reason and changes nothing —
    there is no force override. The validation reads repository tree data, so
    like the listing and the description the switch refuses with
    ``sync_in_progress`` while a repository synchronization runs
    (query-conventions), after the session gate and before the management tool
    is spawned. The profile link path passes the server's protected-path rules
    before anything is touched. On success the result
    carries the selection re-read after the switch, plus warnings the server
    itself computed when the target is recorded as experimental or its
    profile directory carries a ``deprecated`` file (naming the recommended
    upgrade); the management tool's own output is never parsed. A failed or
    unconfirmed switch reports the failure and the actually selected
    profile.

    Args:
        profile: The profile to switch to, relative to its repository's
            ``profiles/`` directory — either alone (resolved against the
            main repository) or qualified inline as ``repository:profile``.
        repository: The declaring repository's name; omitted, a bare
            *profile* resolves against the main repository.

    Returns:
        A JSON-compatible dict with ``status`` (``switched``,
        ``no_active_session``, ``sync_in_progress``, ``invalid_target``,
        ``architecture_undetermined``,
        ``link_not_a_symlink``, ``protected_path``, ``unavailable`` (with
        ``suggested_package``), ``switch_failed``, ``confirmation_failed``,
        ``profile_not_found``, ``repository_not_found``, or
        ``invalid_profile`` — the ``profile`` argument is malformed),
        ``reason``, ``profile``, ``repository``, ``selected`` (the selection
        as re-read at the end of the call), ``warnings``, and
        ``suggested_package`` — every field present on every outcome.
    """
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    guard = sync_state.guard_response()
    if guard is not None:
        return guard
    payload = _switch(profile, repository)
    session_journal.record_mutation(
        "set_profile",
        {"profile": profile, "repository": repository},
        payload,
        session=session,
        success_status=str(SetStatus.SWITCHED),
    )
    return payload


# --- Registration --------------------------------------------------------------------------

_TOOL_HANDLERS: tuple[tuple[str, Callable[..., Any]], ...] = (
    ("list_profiles", handle_list_profiles),
    ("describe_profile", handle_describe_profile),
    ("set_profile", handle_set_profile),
)
"""Each tool's client-facing name and handler; the handler's docstring is the
client-facing description (the ``toolchains`` pattern)."""

TOOL_NAMES: tuple[str, ...] = tuple(name for name, _ in _TOOL_HANDLERS)
"""The MCP tool names clients see."""


def register(server: MCPServer[None]) -> None:
    """Register the profile tools on *server*.

    No description string is passed: the SDK takes each handler's docstring,
    keeping the client-facing description and the API reference in sync.
    """
    for name, handler in _TOOL_HANDLERS:
        server.add_tool(handler, name=name)
        logger.debug("registered tool %s", name)
