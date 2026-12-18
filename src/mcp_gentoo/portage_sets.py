"""The package-set adapter: enumeration and management of Portage sets.

This is the second sanctioned Portage-access module beside
:mod:`mcp_gentoo.portage_read` (ADR 0003); the boundary audit in
``tests/unit/test_portage_boundary.py`` sanctions exactly these two files,
and a third importer fails the suite. The sets surface is kept apart from
the read adapter because its write side is a different boundary: set reads
go through ``portage._sets.load_default_config``, and user-set writes are
plain atomic file edits of the one-atom-per-line files under the usersets
directory — never the ``emerge`` subprocess, which cannot create or delete a
set at all (ADR 0009).

The API facts encoded here were verified against Portage 3.0.83 on the
target host; the traps that shape this module — the root-level trees dict
``load_default_config`` demands, the ``creator`` section-name signal, the
redefinition shadowing, the silent ``_nonatoms`` park, and the loader's skip
rules — are recorded in ``docs/portage-api-traps.md`` (traps 13–16) and
marked at their call sites.

The ``portage`` imports are deliberately lazy — inside the builder functions
below — so this module imports cleanly on a machine without Portage and the
unit suite stays independent of Gentoo (real-Portage coverage lives in
``tests/integration``).
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from mcp_gentoo import portage_read

# The lock and the lock-free atom validator are portage_read's: the set
# tools serialize on the same lock every other Portage call holds (trap 7),
# and the atom grammar is reused, not reimplemented, so input atoms and file
# lines are judged by exactly one definition (query-conventions). Both are
# private to the read adapter; the cross-module reuse is the design's (see
# design decision 4 and 2 of this change). The set-scoped search composes
# the same way: resolution lives here, the filtered tree scan is
# portage_read's (design decision 3 of extend-package-search-to-sets).
from mcp_gentoo.portage_read import (
    _PORTAGE_LOCK,
    SearchMatch,
    SearchUnreadable,
    _build_atom_validator,
)
from mcp_gentoo.query_args import resolve_default_limit

logger = logging.getLogger(__name__)

USERSET_SECTION = "usersets"
"""The sets.conf section name that builds Portage's user sets.

A set whose ``creator`` is this section comes from the ``usersets``
multiset — one file per set under the usersets directory — and is the only
kind this module writes. Every other creator (the global ``world``/
``system``/``security`` sections, a repository's own sets.conf section such
as ``mva sets``) marks a system set, which is read-only here (design
decision 3).
"""

CONFIG_ROOT_ENV_VAR = "MCP_GENTOO_PORTAGE_CONFIG_ROOT"
"""Overrides the Portage config root the set tools build their registry from.

The default is ``/`` — the daemon's config root, so production behaviour is
unchanged. Setting it (the integration suite does) points the set tools at
an isolated config root, so mutation tests exercise the real registry and
the real file-edit path without ever touching the host's ``/etc/portage/sets``
(the isolation this change adopts — design risk 2). Only the set adapter
honors this variable; the read adapter (:mod:`mcp_gentoo.portage_read`)
always uses ``/``.
"""

DEFAULT_CONFIG_ROOT = "/"
"""The config root in effect when :data:`CONFIG_ROOT_ENV_VAR` is unset."""


class SetKind(StrEnum):
    """Whether a set belongs to the host's users or its system configuration.

    ``user`` sets are the files under the usersets directory and are the
    only kind this capability creates, deletes, or edits; ``system`` sets
    are everything else and are read-only (spec: system sets are read-only).
    """

    SYSTEM = "system"
    USER = "user"


class SetStatus(StrEnum):
    """The outcome of one set-management call.

    ``ok`` is success. The four failure statuses are the distinct outcomes
    the spec separates: a system set offered to a write (``system_set``), a
    name no set carries (``set_not_found``), a name that would collide with
    an existing set (``set_exists``), and a name the grammar rejects
    (``invalid_set_name``).
    """

    OK = "ok"
    SYSTEM_SET = "system_set"
    SET_NOT_FOUND = "set_not_found"
    SET_EXISTS = "set_exists"
    INVALID_SET_NAME = "invalid_set_name"


class RejectionReason(StrEnum):
    """Why one atom of a list was not applied.

    One enum for both edit tools; which values a tool emits depends on the
    operation (design decision 7). ``invalid_atom`` is the query-conventions
    grammar rejecting the string; ``already_in_set`` and ``not_in_set`` are
    the membership outcomes on add and remove respectively.
    """

    INVALID_ATOM = "invalid_atom"
    ALREADY_IN_SET = "already_in_set"
    NOT_IN_SET = "not_in_set"


@dataclass(frozen=True, slots=True)
class SetEntry:
    """One set in the listing: its name and kind.

    Attributes:
        name: The set name, exactly as the registry keys it.
        kind: Whether the set is ``system`` or ``user``.
    """

    name: str
    kind: SetKind


@dataclass(frozen=True, slots=True)
class RejectedAtom:
    """One atom of a list that was not applied, with the reason why.

    Attributes:
        atom: The atom string as the caller passed it.
        reason: Why it was not applied.
    """

    atom: str
    reason: RejectionReason


@dataclass(frozen=True, slots=True)
class SetMutationResult:
    """The outcome of one create/delete/add/remove call.

    ``applied`` and ``rejected`` are empty for create and delete (they act
    on the set as a whole, not per atom) and carry the per-atom outcome for
    add and remove. ``reason`` explains a non-``ok`` status, or a successful
    delete whose file was already absent; it is ``None`` otherwise.

    Attributes:
        status: What happened at the set level.
        reason: The explanation for a failure status or an informational
            success; ``None`` when the call is uneventfully ``ok``.
        applied: The atoms actually added or removed, in input order.
        rejected: The atoms not applied, each with its reason.
    """

    status: SetStatus
    reason: str | None = None
    applied: tuple[str, ...] = ()
    rejected: tuple[RejectedAtom, ...] = ()


class GetSetStatus(StrEnum):
    """The outcome of one ``get_set`` membership read.

    ``found`` carries the set's resolved members; ``set_not_found`` means no
    set carries the name. A set whose load fails propagates rather than
    becoming a status here (design decision 10) — the read tools' convention.
    """

    FOUND = "found"
    SET_NOT_FOUND = "set_not_found"


@dataclass(frozen=True, slots=True)
class SetMembershipResult:
    """The outcome of one ``get_set`` call.

    ``atoms`` is one page of the set's resolved members — stringified, sorted,
    deterministic — with ``total`` counting every member so a client can page.
    ``kind`` is the set's classification, ``None`` when the set was not found.

    Attributes:
        status: What happened.
        set: The requested set name.
        kind: ``system`` or ``user``; ``None`` when ``status`` is not found.
        atoms: One page of the resolved member atoms, sorted.
        total: Every member, across all pages.
        offset: The page's starting offset.
        limit: The page size the caller asked for.
        reason: The explanation for ``set_not_found``; ``None`` when found.
    """

    status: GetSetStatus
    set: str
    kind: SetKind | None = None
    atoms: tuple[str, ...] = ()
    total: int = 0
    offset: int = 0
    limit: int = 0
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class _SetRegistry:
    """One snapshot of the host's set configuration, as plain values plus
    the untyped Portage objects the mutation and membership paths use.

    Attributes:
        config: The ``SetConfig`` object — ``getSetAtoms`` (the resolved
            membership ``get_set`` reports) is read through it; untyped.
            ``None`` for a registry built without it (the mutation paths do
            not need it).
        sets: The registry mapping — set name to Portage set object (untyped;
            ``creator`` and ``_filename`` are read off it).
        settings: The Portage settings snapshot the usersets directory is
            resolved from (untyped).
        errors: The ``SetConfig`` configuration notes (redefinitions, broken
            sections), as plain strings — logged, never in tool output.
    """

    sets: Mapping[str, Any]
    settings: Any
    errors: tuple[str, ...]
    config: Any = None


# --- The read side: enumeration ------------------------------------------------


def _config_root() -> str:
    """The Portage config root the set registry is built from.

    :data:`CONFIG_ROOT_ENV_VAR` when set, else :data:`DEFAULT_CONFIG_ROOT`
    (``/``). This is the integration suite's isolation seam: a tmp config
    root redirects the usersets directory (and the registry) away from the
    real ``/etc/portage`` (design risk 2).
    """
    return os.environ.get(CONFIG_ROOT_ENV_VAR, DEFAULT_CONFIG_ROOT)


def _build_set_registry() -> _SetRegistry:
    """Load the host's set registry. The caller holds :data:`_PORTAGE_LOCK`.

    Trap 13: ``load_default_config`` demands the **root-level** trees dict
    from ``portage.create_trees`` (``trees["/"]``, keyed ``porttree`` /
    ``vartree`` / ``bintree``) — a bare ``portage.config`` plus dbapi
    construction raises ``AttributeError`` then ``KeyError`` inside it. Set
    construction is cheap; the expensive parts (``OwnerSet`` file walks, GLSA
    loads) live in lazy ``load()`` calls this module never makes, so the
    scan-per-call strategy of ADR 0008 needs no warm-up.
    """
    import portage
    from portage._sets import load_default_config

    trees = portage.create_trees(config_root=_config_root(), env=dict(os.environ))
    root = trees["/"]
    settings = root["porttree"].dbapi.settings
    config = load_default_config(settings, root)
    return _SetRegistry(
        sets=config.getSets(),
        settings=settings,
        errors=tuple(str(error) for error in config.errors),
        config=config,
    )


def _log_registry_errors(registry: _SetRegistry) -> None:
    """Record the registry's configuration notes on the stderr log (ADR 0002).

    Trap 14 lives here: a duplicate set name only lands in ``SetConfig.errors``
    and ``psets.update()`` lets the later definition shadow the earlier, so a
    user file named ``world`` would silently replace the system set. The
    listing stays name+kind (product scope); the diagnostics go to the log,
    where an administrator can see a shadowing or a broken section.
    """
    for error in registry.errors:
        logger.warning("set configuration: %s", error)


def _assemble_set_entries(rows: Iterable[tuple[str, str | None]]) -> tuple[SetEntry, ...]:
    """Assemble the sorted listing from ``(name, creator)`` rows — pure.

    The classification is the whole of decision 3: ``creator == "usersets"``
    is ``user``, everything else (including ``None``) is ``system``. Sorting
    by name makes the listing deterministic so a client can page or diff it.
    Kept free of Portage so the unit suite exercises it with fake rows.
    """
    entries = tuple(
        SetEntry(
            name=name,
            kind=SetKind.USER if creator == USERSET_SECTION else SetKind.SYSTEM,
        )
        for name, creator in rows
    )
    return tuple(sorted(entries, key=lambda entry: entry.name))


def list_sets() -> tuple[SetEntry, ...]:
    """List every package set the host's Portage configuration knows.

    Read only: no set is created, modified, or deleted, and no database lock
    is held when the call returns. Each entry carries the set's name and its
    ``system``/``user`` kind (spec: list_sets enumerates every set with its
    kind). The registry is built per call (ADR 0008: stateless, results
    reflect the host as of the call).

    Returns:
        The entries sorted by name.

    Raises:
        Exception: A failure inside Portage itself propagates unchanged.

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK` (trap 7).
    """
    with _PORTAGE_LOCK:
        registry = _build_set_registry()
        rows = [
            (name, getattr(set_obj, "creator", None)) for name, set_obj in registry.sets.items()
        ]
    _log_registry_errors(registry)
    entries = _assemble_set_entries(rows)
    logger.debug(
        "listed %s sets (%s user)", len(entries), sum(1 for e in entries if e.kind is SetKind.USER)
    )
    return entries


def _paginate(members: Sequence[str], offset: int, limit: int) -> tuple[tuple[str, ...], int]:
    """Slice the already-sorted *members* into one page; return ``(page, total)``.

    Pure, so the unit suite pins the pagination contract (query-conventions:
    ``offset`` advances through the sorted list and an offset past the end
    yields an empty page with the same total). Python slicing already handles
    ``offset >= total`` as empty.
    """
    return tuple(members[offset : offset + limit]), len(members)


def get_set(name: str, offset: int = 0, limit: int | None = None) -> SetMembershipResult:
    """Report the resolved membership of the set named *name*.

    Read only: it creates, modifies, and deletes nothing, and it is offered
    for system sets too — read-only forbids modification, not listing (spec:
    get_set shows a set's membership). Membership is **resolved** through
    Portage's own ``SetConfig.getSetAtoms`` (design decision 10): a reference
    body like ``world``'s ``@profile @selected @system`` is expanded, so a set
    defined by references reports its true members rather than an empty
    literal body. ``getSetAtoms`` hands back ``Atom`` objects that do not
    order with ``<``; the adapter stringifies and sorts them, so pages are
    deterministic.

    The result paginates the members with ``offset``/``limit`` and reports the
    ``total``; the caller validates the pagination domain (query-conventions).

    Args:
        name: The set name.
        offset: How many members to skip (at least 0; caller-validated).
        limit: The page size (at least 1; the server-configured default —
            64 in the shipped configuration — when omitted;
            caller-validated).

    Returns:
        The :class:`SetMembershipResult` — ``found`` with one page and the
        total, or ``set_not_found`` with a reason.

    Raises:
        Exception: A failure inside Portage — including a set whose load fails
            — propagates unchanged rather than becoming a status.

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK` (trap 7).
        Resolving some system sets (``preserved-rebuild``, ``security``) loads
        their data, so a call can take a moment; membership is re-read per
        call (ADR 0008, no caching).
    """
    if limit is None:
        limit = resolve_default_limit()
    with _PORTAGE_LOCK:
        registry = _build_set_registry()
        _log_registry_errors(registry)
        set_obj = registry.sets.get(name)
        if set_obj is None:
            return SetMembershipResult(
                status=GetSetStatus.SET_NOT_FOUND,
                set=name,
                reason=f"no set named {name!r} exists on this host",
            )
        creator = getattr(set_obj, "creator", None)
        kind = SetKind.USER if creator == USERSET_SECTION else SetKind.SYSTEM
        # Resolved membership: getSetAtoms expands @-references and returns
        # Atom objects that do not order with < — stringify, then sort for a
        # deterministic page order (design decision 10).
        members = sorted(str(atom) for atom in registry.config.getSetAtoms(name))
    page, total = _paginate(members, offset, limit)
    logger.debug("get_set %s (%s): %s of %s members", name, kind, len(page), total)
    return SetMembershipResult(
        status=GetSetStatus.FOUND,
        set=name,
        kind=kind,
        atoms=page,
        total=total,
        offset=offset,
        limit=limit,
    )


# --- The read side: the set-scoped search --------------------------------------------


class SetSearchStatus(StrEnum):
    """The outcome of one set-scoped search.

    ``found`` carries the scan result. ``set_not_found`` is the defensive
    path for a set that disappears between the handler's existence check
    and this module's resolution — the handler shapes the same status it
    produces for its own pre-scan check (design decision 6 of
    ``extend-package-search-to-sets``).
    """

    FOUND = "found"
    SET_NOT_FOUND = "set_not_found"


@dataclass(frozen=True, slots=True)
class SetMember:
    """One resolved member of a package set.

    Attributes:
        atom: The member as the set writes it, stringified — an operator
            form keeps its operator, so the ``not_in_tree`` accounting is
            honest about the set's content.
        cp: The bare ``category/package`` the member names — Portage's own
            ``Atom.cp``, with operator, version, slot, and USE suffixes
            removed (design decision 4 of ``extend-package-search-to-sets``).
            Tree membership is tested by this.
    """

    atom: str
    cp: str


@dataclass(frozen=True, slots=True)
class SetSearchResult:
    """The outcome of one set-scoped search (the ``@set`` scope).

    Attributes:
        status: What happened.
        matches: The matching ``(repository, package)`` pairs, sorted by
            (package, repository) — the tree scan's deterministic order.
        unreadable: The members' versions whose metadata could not be read,
            sorted by (cpv, repository) — surfaced, never silently dropped.
        absent: The set members the configured trees do not carry, sorted
            by (cp, atom) — the ``not_in_tree`` accounting.
        reason: The explanation for a ``FOUND`` result with no matches;
            ``None`` when at least one pair matched. ``None`` for
            ``SET_NOT_FOUND`` — the handler owns that status's wording.
    """

    status: SetSearchStatus
    matches: tuple[SearchMatch, ...]
    unreadable: tuple[SearchUnreadable, ...]
    absent: tuple[SetMember, ...]
    reason: str | None


def set_exists(name: str) -> bool:
    """Whether the host's set registry carries a set named *name*.

    The cheap existence half of the set scope (design decision 6 of
    ``extend-package-search-to-sets``): the registry is built per call — set
    construction is cheap and the expensive parts of set loading are lazy
    (ADR 0008's rationale) — while the full member resolution lives in
    :func:`resolve_set_members` and runs inside the scan thread. Read only:
    no set is created, modified, or deleted, and no lock is held when the
    call returns.

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK` (trap 7).
    """
    with _PORTAGE_LOCK:
        registry = _build_set_registry()
    _log_registry_errors(registry)
    return name in registry.sets


def resolve_set_members(name: str) -> tuple[SetMember, ...] | None:
    """Resolve *name*'s members to ``(atom as written, bare CP)`` pairs.

    Membership is the set's **resolved** members — references to other sets
    expanded — through Portage's own ``SetConfig.getSetAtoms``, the same
    resolution ``get_set`` reports. Each member's bare ``category/package``
    comes from the ``Atom`` object's ``cp`` — Portage's parser, never string
    parsing (design decision 4 of ``extend-package-search-to-sets``) — so
    an operator form like ``>=sys-apps/baselayout-2`` names
    ``sys-apps/baselayout``.

    Args:
        name: The set name, without any ``@`` prefix.

    Returns:
        The members sorted by ``(cp, atom)`` for a deterministic order, or
        ``None`` when no set of that name exists on the host.

    Raises:
        Exception: A failure inside Portage — including a set whose load
            fails — propagates unchanged rather than becoming a status.

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK` (trap 7).
        Resolving reference-bearing sets walks profile data, so a call can
        take a moment; membership is re-read per call (ADR 0008, no caching).
    """
    with _PORTAGE_LOCK:
        registry = _build_set_registry()
        _log_registry_errors(registry)
        if name not in registry.sets:
            return None
        atoms = registry.config.getSetAtoms(name)
    # The Atom objects do not order with < — stringify, take the bare CP,
    # and sort for a deterministic order (the get_set precedent).
    members = tuple(SetMember(atom=str(atom), cp=str(atom.cp)) for atom in atoms)
    return tuple(sorted(members, key=lambda member: (member.cp, member.atom)))


def _select_absent_members(
    members: Sequence[SetMember],
    tree_cps: frozenset[str],
    pattern: re.Pattern[str] | None,
) -> tuple[SetMember, ...]:
    """The set members the configured trees do not carry — pure.

    Absent means the member's bare CP is in no repository's enumeration
    (design decision 5 of ``extend-package-search-to-sets``). With a
    pattern, only the absent members whose CP matches the pattern are
    selected — the result answers the query; without one (list-all), every
    absent member is selected. Kept Portage-free so the unit suite pins the
    selection rules with fake members.
    """
    selected = [member for member in members if member.cp not in tree_cps]
    if pattern is not None:
        selected = [member for member in selected if pattern.search(member.cp) is not None]
    return tuple(sorted(selected, key=lambda member: (member.cp, member.atom)))


def _set_no_match_reason(name: str, pattern: re.Pattern[str] | None) -> str:
    """The set scope's no-match reason.

    The tree scan's generic wording replaced with set-aware phrasing: the
    reason must answer the query that was asked (the response echoes the
    scope)."""
    if pattern is None:
        return f"no member of set @{name} is present in the configured repositories"
    return f"no member of set @{name} — atom or version description — matches {pattern.pattern!r}"


def search_packages_in_set(
    pattern: re.Pattern[str] | None,
    name: str,
    *,
    progress: Callable[[int, int], None] | None = None,
    should_abort: Callable[[], bool] | None = None,
) -> SetSearchResult:
    """Search the tree restricted to one set's resolved members.

    The set scope's blocking core (design decisions 2 and 7 of
    ``extend-package-search-to-sets``): resolve the set's members, run the
    membership-filtered tree scan, and account for the members the trees do
    not carry — one blocking call the scan runner executes on the worker
    thread, so member resolution (which walks profile data for
    reference-bearing sets) never runs on the event loop. Read only: nothing
    is created, modified, or deleted, and no package database lock is held
    when the call returns.

    Args:
        pattern: A compiled search pattern, or ``None`` to list every
            member present in the tree; the caller validated it.
        name: The set name, without the ``@`` prefix.
        progress: Called periodically as ``(done, total)`` while the scan
            runs.
        should_abort: Polled periodically; when it returns true the scan
            stops early and the partial result is returned.

    Returns:
        The :class:`SetSearchResult` — ``found`` with the matches, the
        unreadable members' versions, and the absent members, or
        ``set_not_found`` for a set that disappeared after the handler's
        existence check.

    Raises:
        Exception: A failure inside Portage itself propagates unchanged.

    Note:
        The set registry and the tree scan each take :data:`_PORTAGE_LOCK`
        in turn — sequentially, never nested, so no deadlock path exists.
    """
    members = resolve_set_members(name)
    if members is None:
        return SetSearchResult(
            status=SetSearchStatus.SET_NOT_FOUND,
            matches=(),
            unreadable=(),
            absent=(),
            reason=None,
        )
    result = portage_read.search_packages(
        pattern,
        member_filter=frozenset(member.cp for member in members),
        progress=progress,
        should_abort=should_abort,
    )
    absent = _select_absent_members(members, result.tree_cps, pattern)
    reason = _set_no_match_reason(name, pattern) if result.reason is not None else None
    logger.debug(
        "searched set @%s: %s matches, %s absent, %s unreadable",
        name,
        len(result.matches),
        len(absent),
        len(result.unreadable),
    )
    return SetSearchResult(
        status=SetSearchStatus.FOUND,
        matches=result.matches,
        unreadable=result.unreadable,
        absent=absent,
        reason=reason,
    )


# --- The read side: membership — which sets a package belongs to ----------------


def _is_portage_module(module: str) -> bool:
    """Whether a set class's module comes from the Portage package itself.

    The provenance guard (trap 20 in ``docs/portage-api-traps.md``): a set's
    class can come from third-party code — the target host's
    ``smart-live-rebuild`` set does — and ``getSetAtoms`` runs that code
    inside this process; as root it may mutate the tree (trap 21). A class
    with no readable ``__module__`` counts as foreign: the guard fails safe.
    """
    return module == "portage" or module.startswith("portage.")


def _is_membership_set(
    name: str, creator: str | None, *, file_based: bool, portage_implemented: bool
) -> bool:
    """The membership whitelist — pure, so the unit suite pins it without Portage.

    A set is resolved only when its class comes from Portage (the provenance
    guard) **and** one whitelist rule matches (design decision 6 of
    ``extend-package-inspection``): user sets by the trap-14 ``creator``
    signal, file-based repository sets, the three named global sets, and the
    ``*-rebuild`` family — except ``module-rebuild``, excluded by name for
    its measured 22.6 s cost (trap 21). The whitelist — not a blacklist — is
    the load-bearing shape: a set Portage adds in a future release stays
    unresolved until someone widens the rule deliberately.
    """
    if not portage_implemented:
        return False
    if name == "module-rebuild":
        return False
    if creator == USERSET_SECTION:
        return True
    if name in ("world", "system", "security"):
        return True
    if name.endswith("-rebuild"):
        return True
    return file_based


def _sets_containing(
    package: str,
    rows: Sequence[tuple[str, str | None, bool, bool]],
    members_of: Callable[[str], Sequence[str]],
) -> tuple[str, ...]:
    """The pure membership core: the sorted whitelisted names *package* belongs to.

    Each row is ``(name, creator, file_based, portage_implemented)`` as the
    wiring computes them. A set's members arrive through *members_of* as bare
    ``category/package`` strings — the ``Atom.cp`` comparison the set search
    scope established — so operator- and slot-form atoms name their package.
    The ``and`` short-circuits: *members_of* is never called for a
    non-whitelisted set, because resolution is the expensive, side-effect
    bearing half (trap 21).
    """
    found = [
        name
        for name, creator, file_based, portage_implemented in rows
        if _is_membership_set(
            name, creator, file_based=file_based, portage_implemented=portage_implemented
        )
        and any(cp == package for cp in members_of(name))
    ]
    return tuple(sorted(found))


def _membership_rows(sets: Mapping[str, Any]) -> list[tuple[str, str | None, bool, bool]]:
    """Compute the whitelist inputs for every registry set — the wiring half.

    ``file_based`` is the ``StaticFileSet`` class test — imported lazily from
    ``portage._sets.files``, because the ``portage._sets`` package does not
    re-export it (trap 20). ``creator`` reads off the set object exactly as
    ``list_sets`` reads it.
    """
    from portage._sets.files import StaticFileSet

    rows: list[tuple[str, str | None, bool, bool]] = []
    for name, set_obj in sets.items():
        module = str(getattr(type(set_obj), "__module__", ""))
        rows.append(
            (
                name,
                getattr(set_obj, "creator", None),
                isinstance(set_obj, StaticFileSet),
                _is_portage_module(module),
            )
        )
    return rows


def _member_cps(config: Any, name: str) -> list[str]:
    """One set's resolved members as bare ``category/package`` strings.

    ``getSetAtoms`` is the same resolution ``get_set`` reports; the ``Atom``
    objects are stringified through their ``cp`` — Portage's parser, never
    string parsing (the ``SetMember.cp`` precedent).
    """
    return [str(atom.cp) for atom in config.getSetAtoms(name)]


def list_sets_containing(package: str) -> tuple[str, ...]:
    """Report the sorted names of the whitelisted sets *package* belongs to.

    The membership read behind the inspection tool's ``sets`` field (design
    decision 6 of ``extend-package-inspection``). Only the whitelisted,
    Portage-implemented sets are resolved: the provenance guard keeps
    third-party set code out of this process, and the whitelist rules keep
    the expensive and mutating sets out (traps 20–21). Membership is judged
    at package level through ``Atom.cp``, so an operator- or slot-form atom
    names its package. Read only: no set is created, modified, or deleted,
    and no package database lock is held when the call returns.

    Resolving the whitelist is the cost — ~4 s measured on the target
    host, the ``security`` GLSA cycle dominating — inside one lock hold. A
    whitelisted set whose load fails propagates rather than becoming a
    result: the read tools' convention (no guessing).

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK` (trap 7).
    """
    with _PORTAGE_LOCK:
        registry = _build_set_registry()
        rows = _membership_rows(registry.sets)
        found = _sets_containing(package, rows, lambda name: _member_cps(registry.config, name))
    _log_registry_errors(registry)
    logger.debug("sets containing %s: %s whitelist matches", package, len(found))
    return found


# --- The name grammar and collision predicates ---------------------------------


def _set_name_error(name: str) -> str | None:
    """Why *name* is not a usable user-set name; ``None`` when it is — pure.

    The rules are the spec's grammar plus the three forms the usersets
    multiset loader skips (design decision 6, trap 16): accepting them would
    create a set that Portage — and ``list_sets`` — never shows, violating
    the spec requirement that a created set is listed.

    - empty;
    - contains a path separator (``/``) — a set name is one path component;
    - begins with ``@`` — that syntax references another set, not names one;
    - begins with ``.`` — the loader skips dotfiles (this also rejects ``.``
      and ``..``, so no ``..`` component can reach the filesystem);
    - ends with ``~`` — the loader skips backup files;
    - ends with ``.metadata`` — that suffix is reserved for set metadata.

    A dotted name such as ``foo.bar`` is accepted: the loader names a set by
    its full relative filename, dots included.
    """
    if not name:
        return "the set name is empty"
    if "/" in name:
        return "the set name contains a path separator ('/')"
    if name.startswith("@"):
        return "the set name begins with '@' — that syntax references another set"
    if name.startswith("."):
        return "the set name begins with '.' — the usersets loader skips dotfiles"
    if name.endswith("~"):
        return "the set name ends with '~' — the usersets loader skips backup files"
    if name.endswith(".metadata"):
        return "the set name ends with '.metadata' — that suffix is reserved for set metadata"
    return None


def _usersets_dir(settings: Any) -> str:
    """The directory the usersets multiset reads — the create target.

    The same construction Portage's ``multiBuilder`` falls back to:
    ``<PORTAGE_CONFIGROOT>/etc/portage/sets`` (``USER_CONFIG_PATH`` is
    ``etc/portage``). On the default host that is ``/etc/portage/sets``. An
    administrator who redefines the ``usersets`` directory in a sets.conf is
    out of scope; the standard location is what this writes.
    """
    from portage.const import USER_CONFIG_PATH

    return os.path.join(str(settings["PORTAGE_CONFIGROOT"]), USER_CONFIG_PATH, "sets")


# --- The mutation core: pure file logic, no Portage ----------------------------


def _read_set_lines(path: str) -> list[str]:
    """Read a set file's lines; a missing file reads as empty.

    Plain I/O — no Portage. ``errors="replace"`` so a non-UTF-8 byte survives
    as a preserved non-member line rather than failing the edit.
    """
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read().splitlines()
    except FileNotFoundError:
        return []


def _write_set_file(path: str, lines: Sequence[str]) -> None:
    """Write *lines* to *path* atomically (tempfile + ``os.replace``).

    The tempfile lives in the same directory so the replace is atomic on one
    filesystem; a failure removes it rather than leaving litter. This is the
    same atomic path Portage's ``EditablePackageSet.write()`` uses (ADR
    0009). The parent directory is created when absent.
    """
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".mcp-gentoo-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            for line in lines:
                handle.write(line + "\n")
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _member_lines(lines: Sequence[str], validate: Callable[[str], bool]) -> set[str]:
    """The trimmed text of *lines* that are valid package atoms — pure.

    A line is a member line when its trimmed text passes *validate* (the
    query-conventions grammar). Comments, blanks, ``@``-references, repository
    atoms, and unparseable lines are **not** members and are preserved
    byte-for-byte on every write (design decision 5).
    """
    members: set[str] = set()
    for line in lines:
        stripped = line.strip()
        if stripped and validate(stripped):
            members.add(stripped)
    return members


def _apply_atoms(
    path: str,
    atoms: Sequence[str],
    validate: Callable[[str], bool],
    *,
    adding: bool,
) -> tuple[tuple[str, ...], tuple[RejectedAtom, ...]]:
    """Partially apply *atoms* to the set file at *path* — the edit core.

    Reads the file, judges every atom against *validate* and the file's member
    lines, and writes the new content atomically **only when something
    applied** (spec: an entirely rejected list leaves the file unchanged).
    Returns ``(applied, rejected)`` in input order.

    Matching is exact-after-trim against member lines (design decision 5): on
    add, an atom already a member is ``already_in_set``; on remove, a valid
    atom the set does not carry is ``not_in_set``. An atom *validate* rejects
    is ``invalid_atom`` and never blocks the others. Input duplicates are
    deduped keeping first occurrence. Non-member lines are preserved verbatim;
    on remove, every member line equal to a removed atom is dropped (set
    semantics — duplicates included).
    """
    lines = _read_set_lines(path)
    members = _member_lines(lines, validate)
    applied: list[str] = []
    rejected: list[RejectedAtom] = []
    to_add: list[str] = []
    to_remove: set[str] = set()
    for atom in dict.fromkeys(atoms):
        if not validate(atom):
            rejected.append(RejectedAtom(atom, RejectionReason.INVALID_ATOM))
        elif adding and atom in members:
            rejected.append(RejectedAtom(atom, RejectionReason.ALREADY_IN_SET))
        elif adding:
            applied.append(atom)
            to_add.append(atom)
            members.add(atom)
        elif atom in members:
            applied.append(atom)
            to_remove.add(atom)
            members.discard(atom)
        else:
            rejected.append(RejectedAtom(atom, RejectionReason.NOT_IN_SET))
    if to_add or to_remove:
        new_lines = [line for line in lines if line.strip() not in to_remove]
        new_lines.extend(to_add)
        _write_set_file(path, new_lines)
    return tuple(applied), tuple(rejected)


def _create_set_file(path: str) -> None:
    """Create an empty user-set file at *path*, making the parent directory.

    Exclusive create (``"x"``): a race with a concurrent writer raises
    ``FileExistsError``, which the caller reports as ``set_exists`` rather
    than clobbering.
    """
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    with open(path, "x", encoding="utf-8"):
        pass


def _delete_set_file(path: str) -> bool:
    """Delete the set file at *path*; ``False`` when it was already absent."""
    try:
        os.remove(path)
        return True
    except FileNotFoundError:
        return False


# --- The mutation entry points: wiring -----------------------------------------


def _resolve_user_set(registry: _SetRegistry, name: str) -> str | SetMutationResult:
    """Resolve *name* to the path of a user set, or the failure result.

    A name no set carries is ``set_not_found``; a name whose registry object
    was not built by the ``usersets`` section is ``system_set`` (system sets
    are read-only). A user set's path is the registry object's own
    ``_filename`` when it carries one (design decision 3), else the
    constructed ``<usersets dir>/<name>``.
    """
    set_obj = registry.sets.get(name)
    if set_obj is None:
        return SetMutationResult(
            SetStatus.SET_NOT_FOUND,
            reason=f"no set named {name!r} exists on this host",
        )
    if getattr(set_obj, "creator", None) != USERSET_SECTION:
        return SetMutationResult(
            SetStatus.SYSTEM_SET,
            reason=f"the set {name!r} is a system set; system sets are read-only",
        )
    path = getattr(set_obj, "_filename", None)
    if isinstance(path, str) and path:
        return path
    return os.path.join(_usersets_dir(registry.settings), name)


def create_set(name: str) -> SetMutationResult:
    """Create an empty user set named *name*.

    The name grammar is checked first (``invalid_set_name``); then a name
    that collides with any existing set — system or user — or with a
    filesystem entry at the target path is refused (``set_exists``), so a
    created set never shadows a system set (trap 14). Success creates the
    usersets directory when absent and writes an empty file; a created set is
    listed by :func:`list_sets` with kind ``user``.

    Args:
        name: The set name (one path component, not ``@``/``.``-prefixed, not
            ``~``-suffixed, not ``.metadata``).

    Returns:
        The :class:`SetMutationResult` — ``ok``, or the failure status with a
        reason naming the rule or the collision.
    """
    error = _set_name_error(name)
    if error is not None:
        return SetMutationResult(SetStatus.INVALID_SET_NAME, reason=error)
    with _PORTAGE_LOCK:
        registry = _build_set_registry()
        _log_registry_errors(registry)
        directory = _usersets_dir(registry.settings)
        path = os.path.join(directory, name)
        if name in registry.sets:
            return SetMutationResult(
                SetStatus.SET_EXISTS,
                reason=f"a set named {name!r} already exists; creating it would shadow that set",
            )
        if os.path.exists(path):
            return SetMutationResult(
                SetStatus.SET_EXISTS,
                reason=f"a filesystem entry already exists at {path}",
            )
        try:
            _create_set_file(path)
        except FileExistsError:
            return SetMutationResult(
                SetStatus.SET_EXISTS,
                reason=f"a set named {name!r} already exists; creating it would shadow that set",
            )
    logger.debug("created user set %s", name)
    return SetMutationResult(SetStatus.OK)


def delete_set(name: str) -> SetMutationResult:
    """Delete the user set named *name*.

    A name no set carries is ``set_not_found``; a system set is refused
    (``system_set``, read-only). Deleting a user set removes its file; the
    set then disappears from :func:`list_sets`.

    Args:
        name: The set name.

    Returns:
        The :class:`SetMutationResult` — ``ok``, or the failure status with a
        reason.
    """
    with _PORTAGE_LOCK:
        registry = _build_set_registry()
        _log_registry_errors(registry)
        resolved = _resolve_user_set(registry, name)
        if isinstance(resolved, SetMutationResult):
            return resolved
        existed = _delete_set_file(resolved)
    logger.debug("deleted user set %s (file %s)", name, "removed" if existed else "already absent")
    reason = None if existed else "the set file was already absent; the set is gone"
    return SetMutationResult(SetStatus.OK, reason=reason)


def add_to_set(name: str, atoms: Sequence[str]) -> SetMutationResult:
    """Add a list of atoms to the user set named *name*.

    Partial application (design decision 5): every valid atom the set does
    not already carry is added in one atomic write; each atom not applied is
    reported with a reason — ``invalid_atom`` (the grammar rejects it) or
    ``already_in_set`` (the set already carried it). One invalid atom never
    blocks the others. A system set is refused (``system_set``); an unknown
    name is ``set_not_found``.

    Args:
        name: The user-set name.
        atoms: The package atoms to add (query-conventions grammar).

    Returns:
        The :class:`SetMutationResult` carrying ``applied`` and ``rejected``.
    """
    return _edit_set(name, atoms, adding=True)


def remove_from_set(name: str, atoms: Sequence[str]) -> SetMutationResult:
    """Remove a list of atoms from the user set named *name*.

    Partial application, symmetric to :func:`add_to_set`: every valid atom the
    set carries is removed in one atomic write; each atom not removed is
    reported with a reason — ``invalid_atom`` or ``not_in_set`` (the set does
    not carry it). A system set is refused (``system_set``); an unknown name
    is ``set_not_found``.

    Args:
        name: The user-set name.
        atoms: The package atoms to remove (query-conventions grammar).

    Returns:
        The :class:`SetMutationResult` carrying ``applied`` and ``rejected``.
    """
    return _edit_set(name, atoms, adding=False)


def _edit_set(name: str, atoms: Sequence[str], *, adding: bool) -> SetMutationResult:
    """The shared add/remove wiring: resolve, then edit under one lock hold.

    The atom validator is the lock-free ``Atom`` closure (design decision 4):
    calling the locking ``portage_read.is_valid_atom`` while holding the
    non-reentrant :data:`_PORTAGE_LOCK` would self-deadlock, so the lock-free
    validator judges both the input atoms and the file's member lines, under
    the single hold.
    """
    with _PORTAGE_LOCK:
        registry = _build_set_registry()
        _log_registry_errors(registry)
        resolved = _resolve_user_set(registry, name)
        if isinstance(resolved, SetMutationResult):
            return resolved
        validate = _build_atom_validator()
        applied, rejected = _apply_atoms(resolved, atoms, validate, adding=adding)
    verb = "added to" if adding else "removed from"
    logger.debug("%s set %s: %s applied, %s rejected", verb, name, len(applied), len(rejected))
    return SetMutationResult(SetStatus.OK, applied=applied, rejected=rejected)
