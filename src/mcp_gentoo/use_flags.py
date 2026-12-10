"""The USE-flag tools (capability: ``use-flags``).

Four read-only tools over the USE-flag core of the typed adapter
(:mod:`mcp_gentoo.portage_read`): the flag metadata report with its
three description tiers and host state, the package scan for packages that
declare or reference a flag, the union flag-name listing, and the
USE_EXPAND variable listing. Every tool is read only: no package state
changes and no database lock is held when the call returns (spec: flag
tools never change the system).

The request and response conventions live in the ``query-conventions``
capability and are enforced here: flag names follow the PMS grammar,
search strings are case-sensitive regular expressions with search
semantics, package-atom parameters are validated by Portage itself, and
unbounded lists paginate with ``offset``/``limit`` (default 512) and a
``total``. Output hides nothing: unreadable packages are listed with a
reason, description sources are identified, and truncation exists only
through pagination.

The three scanning tools are async handlers: the blocking facade call
runs on a worker thread while a reporter task forwards the scan's
progress counters through the request ``Context`` — a no-op when the
client requested no progress — and a client disconnect aborts the scan
cooperatively so the Portage lock is released (design decisions 11 and
13 of the ``add-use-flags`` change, verified against SDK 2.3.0).

All Portage access goes through the typed adapter, so no untyped Portage
object crosses this boundary (ADR 0003). The response shape is
documented in ``docs/use-flags.md``; the tool handler's docstring is what
MCP clients see as the tool description — one source of truth for both.
"""

from __future__ import annotations

import functools
import logging
import re
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

import anyio
from mcp.server.mcpserver import Context

from mcp_gentoo import portage_read
from mcp_gentoo.portage_read import (
    FlagPackageEntry,
    UseFlagInfo,
    UseFlagStatus,
    VersionCoverage,
)

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 512
"""The page size every paginated tool defaults to (query-conventions)."""

_PROGRESS_TICK_SECONDS = 0.25
"""How often the reporter task reads the scan's progress counters."""

_FLAG_NAME = re.compile(r"[A-Za-z0-9+_@-]+\Z")
"""The PMS USE-flag-name grammar (query-conventions): letters, digits,
and the characters ``+``, ``_``, ``@``, ``-``."""


class _ScanControls:
    """The shared state between a scan's worker thread and its reporter.

    The scan thread is the single writer of ``done``/``total`` and the
    event loop the single writer of ``aborted``; plain attribute access is
    atomic under the GIL, so no lock is needed. ``aborted`` is the
    cooperative stop the scan core polls (design decision 13): worker
    threads are not cancellable, so cancellation is a request the scan
    honours at its next poll, not a command.
    """

    def __init__(self) -> None:
        self.done = 0
        self.total = 0
        self.finished = False
        self.aborted = False

    def progress(self, done: int, total: int) -> None:
        self.done = done
        self.total = total

    def should_abort(self) -> bool:
        return self.aborted

    def request_abort(self) -> None:
        self.aborted = True


async def _run_scan(
    scan: Callable[..., Any],
    controls: _ScanControls,
    ctx: Context,
    *,
    message: str,
) -> Any:
    """Run a blocking facade scan on a worker thread, with progress and abort.

    The reporter task reads the scan's counters every tick and forwards
    them through ``ctx.report_progress`` — a no-op when the client
    requested no progress (SDK 2.3.0). When the call is cancelled — the
    transport cancels the request scope on client disconnect — ``aborted``
    is requested so the still-running worker thread stops at its next
    poll and releases the Portage lock (design decision 13).
    """

    async def _report() -> None:
        # Report first, sleep after: a client sees "starting" immediately
        # even for a scan that finishes inside one tick, and every tick
        # carries the freshest counters the scan thread has written.
        while not controls.finished:
            await ctx.report_progress(
                controls.done, controls.total if controls.total else None, message
            )
            await anyio.sleep(_PROGRESS_TICK_SECONDS)

    try:
        async with anyio.create_task_group() as tg:
            tg.start_soon(_report)
            try:
                return await anyio.to_thread.run_sync(
                    functools.partial(
                        scan, progress=controls.progress, should_abort=controls.should_abort
                    ),
                    # abandon_on_cancel is what makes cancellation work at
                    # all: the anyio default defers the CancelledError until
                    # the thread finishes naturally (up to minutes), so the
                    # abort flag would never be set in time. Abandoning the
                    # await raises immediately; the thread then stops at its
                    # next poll and releases the Portage lock.
                    abandon_on_cancel=True,
                )
            finally:
                controls.finished = True
    except BaseException:
        controls.request_abort()
        raise


def _require_page(offset: int, limit: int) -> None:
    """Reject pagination arguments outside the query-conventions domain.

    ``offset`` at least 0 and ``limit`` at least 1 is the accepted domain;
    anything else is caller misuse, reported as a tool error rather than
    silently corrected — the conventions promise the domain, not a repair.
    """
    if offset < 0:
        raise ValueError(f"offset must be at least 0, got {offset}")
    if limit < 1:
        raise ValueError(f"limit must be at least 1, got {limit}")


def _invalid_pattern_response(pattern: str, exc: re.error, **extra: Any) -> dict[str, Any]:
    """The ``invalid_pattern`` response: every key of the tool's shape present.

    The semantics are query-conventions': a search string is a
    case-sensitive regular expression with search (substring) semantics; a
    pattern that cannot compile never reaches the scan.
    """
    return {
        "status": str(UseFlagStatus.INVALID_PATTERN),
        "reason": f"the pattern {pattern!r} is not a valid regular expression: {exc}",
        **extra,
    }


def _invalid_flag_response(flag: str, **extra: Any) -> dict[str, Any]:
    """The ``invalid_flag`` response: every key of the tool's shape present."""
    return {
        "status": str(UseFlagStatus.INVALID_FLAG),
        "flag": flag,
        "reason": (
            f"{flag!r} is not a USE-flag name: the grammar is letters, digits, "
            "and the characters + _ @ -"
        ),
        **extra,
    }


def _shape_coverage(coverage: VersionCoverage) -> dict[str, Any]:
    return {"all_versions": coverage.all_versions, "versions": list(coverage.versions)}


def _shape_entry(entry: FlagPackageEntry) -> dict[str, Any]:
    return {
        "package": entry.package,
        "repository": entry.repository,
        "declared": _shape_coverage(entry.declared),
        "referenced": _shape_coverage(entry.referenced),
    }


def _shape_unreadable(result: Any) -> list[dict[str, str]]:
    return [{"cpv": entry.cpv, "reason": entry.reason} for entry in result.unreadable]


def _shape_flag_info(result: UseFlagInfo) -> dict[str, Any]:
    return {
        "status": str(result.status),
        "flag": result.flag,
        "reason": result.reason,
        "description": result.description,
        "repository_descriptions": [
            {"repository": item.repository, "description": item.description}
            for item in result.repositories
        ],
        "package_descriptions": [
            {
                "package": item.package,
                "repository": item.repository,
                "description": item.description,
                "restrict": item.restrict,
            }
            for item in result.packages
        ],
        "enabled_on_host": result.enabled_on_host,
        "forced": result.forced,
        "masked": result.masked,
        "expand": result.expand,
    }


async def handle_get_use_flag_info(flag: str, *, ctx: Context) -> dict[str, Any]:
    """Report one USE flag's metadata: what it means and the host's state for it.

    The description comes in three tiers: the global description (what all
    repositories that define the flag agree on), per-repository descriptions
    when the repositories disagree, and every package that describes the
    flag in its own metadata — listed with its repository and version
    ``restrict``, without comparison to the other tiers. Host state: whether
    the flag is enabled in the effective USE setting, whether configuration
    forces or masks it, and which USE_EXPAND variable it is a documented
    value of.

    Statuses: ``found`` (a ``reason`` accompanies a found flag that no
    description source records), ``used_but_not_found`` (the flag appears in
    the host's USE setting but no profile file describes it and no package
    declares it), ``flag_not_found`` (mentioned nowhere), and ``invalid_flag``
    (the name violates the flag grammar).

    Read only: nothing is installed, removed, merged, unmerged, or synced,
    and no package database lock is held when the call returns.

    Args:
        flag: A USE-flag name (letters, digits, and ``+ _ @ -``).

    Returns:
        A JSON-compatible dict with ``status``, ``flag``, ``reason``
        (``null`` when a fully described flag is found), ``description``
        (the global tier, ``null`` when no profile file describes the flag
        or the repositories disagree), ``repository_descriptions`` (list of
        ``{repository, description}``, present only on disagreement),
        ``package_descriptions`` (list of ``{package, repository,
        description, restrict}``), ``enabled_on_host``, ``forced``,
        ``masked``, and ``expand`` (the USE_EXPAND variable name or
        ``null``).
    """
    if not _FLAG_NAME.fullmatch(flag):
        return _invalid_flag_response(
            flag,
            description=None,
            repository_descriptions=[],
            package_descriptions=[],
            enabled_on_host=False,
            forced=False,
            masked=False,
            expand=None,
        )
    controls = _ScanControls()
    result: UseFlagInfo = await _run_scan(
        functools.partial(portage_read.get_flag_info, flag),
        controls,
        ctx,
        message=f"collecting metadata for {flag}",
    )
    return _shape_flag_info(result)


async def handle_find_packages_using_use_flag(
    flag: str,
    package: str | None = None,
    offset: int = 0,
    limit: int = DEFAULT_LIMIT,
    *,
    ctx: Context,
) -> dict[str, Any]:
    """Find the packages that declare a USE flag or reference it in their dependencies.

    A package "uses" the flag in two ways, reported per entry: it **declares**
    the flag in its declared flags (IUSE — the flag can be toggled for it),
    and it **references** it in its dependencies — a ``flag?`` conditional or
    a ``pkg[flag]`` USE-dependency, modifiers included, across all five
    dependency types. The manner of a reference is deliberately not reported.
    Per dimension, the entry states whether every version of the package
    satisfies it or exactly which versions do; a package with an unreadable
    version never claims "all versions". Each entry names the repository
    providing it — for a package present in several repositories, the one
    whose version wins.

    Statuses: ``found`` (a ``reason`` accompanies a found flag that no
    package uses — empty is never an error), ``flag_not_found`` (described
    nowhere, declared nowhere, referenced nowhere — the host USE setting is
    not consulted by this tool), ``invalid_flag``, and ``invalid_atom`` (the
    ``package`` filter is not an atom Portage accepts).

    Results paginate: ``total`` counts every matching package, ``offset`` and
    ``limit`` (default 512) select one page, and the order is deterministic.
    Every page reflects the tree as of its own call. Versions whose metadata
    cannot be read are listed under ``unreadable`` with a reason, never
    silently dropped.

    Read only: nothing is installed, removed, merged, unmerged, or synced,
    and no package database lock is held when the call returns.

    Args:
        flag: A USE-flag name (letters, digits, and ``+ _ @ -``).
        package: An optional package-atom filter in the PMS subset Portage
            validates: ``category/package``, ``=category/package-version``
            (a version glob after a digit is allowed), operator forms, slot
            suffixes, USE-dependency suffixes. Name globs (``category/*``)
            and bare category names are rejected as ``invalid_atom``. When
            omitted, the whole tree is scanned; when named, only matching
            versions are considered and granularity is computed within them.
        offset: How many packages to skip (at least 0).
        limit: The page size (at least 1, default 512, no hard maximum).

    Returns:
        A JSON-compatible dict with ``status``, ``flag``, ``reason``
        (``null`` when packages were found), ``packages`` — the page, each
        entry ``{package, repository, declared: {all_versions, versions},
        referenced: {all_versions, versions}}`` — ``unreadable`` (list of
        ``{cpv, reason}``), ``total``, ``offset``, and ``limit``.
    """
    if not _FLAG_NAME.fullmatch(flag):
        return _invalid_flag_response(
            flag, packages=[], unreadable=[], total=0, offset=offset, limit=limit
        )
    if package is not None and not portage_read.is_valid_atom(package):
        return {
            "status": str(UseFlagStatus.INVALID_ATOM),
            "flag": flag,
            "reason": (
                f"{package!r} is not a package atom Portage accepts: expected "
                "category/package, =category/package-version (a version glob "
                "after a digit is allowed), an operator form, a slot suffix, or "
                "a USE-dependency suffix — name globs like category/* and bare "
                "category names are rejected"
            ),
            "packages": [],
            "unreadable": [],
            "total": 0,
            "offset": offset,
            "limit": limit,
        }
    _require_page(offset, limit)
    controls = _ScanControls()
    result = await _run_scan(
        functools.partial(portage_read.find_flag_packages, flag, atom_filter=package),
        controls,
        ctx,
        message=f"scanning the tree for {flag}",
    )
    packages: Sequence[Any] = result.packages
    return {
        "status": str(result.status),
        "flag": result.flag,
        "reason": result.reason,
        "packages": [_shape_entry(entry) for entry in packages[offset : offset + limit]],
        "unreadable": _shape_unreadable(result),
        "total": len(packages),
        "offset": offset,
        "limit": limit,
    }


async def handle_list_use_flags(
    pattern: str | None = None,
    offset: int = 0,
    limit: int = DEFAULT_LIMIT,
    *,
    ctx: Context,
) -> dict[str, Any]:
    """List every USE-flag name known to the system — names only.

    The set is the union of the documented flags (every configured
    repository's profile description files) and the tree flags (every
    version's declared flags across all repositories): thousands of tree
    flags are documented nowhere and dozens of documented flags are absent
    from the tree, so only the union is complete. An optional ``pattern``
    filters the names as a case-sensitive regular expression with search
    (substring) semantics; omitted, the full set is returned.

    Statuses: ``found`` and ``invalid_pattern`` (the pattern cannot
    compile). Results paginate: ``total`` counts every matching name,
    ``offset`` and ``limit`` (default 512) select one page, and the order
    is alphabetical. Versions whose metadata cannot be read contribute no
    flags; the package scan reports those packages explicitly.

    Read only: nothing is installed, removed, merged, unmerged, or synced,
    and no package database lock is held when the call returns.

    Args:
        pattern: An optional case-sensitive regular expression (search
            semantics) filtering the flag names.
        offset: How many names to skip (at least 0).
        limit: The page size (at least 1, default 512, no hard maximum).

    Returns:
        A JSON-compatible dict with ``status``, ``flags`` (the page),
        ``total``, ``offset``, ``limit``, and ``reason`` (``null`` on
        success).
    """
    compiled: re.Pattern[str] | None = None
    if pattern is not None:
        try:
            compiled = re.compile(pattern)
        except re.error as exc:
            return _invalid_pattern_response(
                pattern, exc, flags=[], total=0, offset=offset, limit=limit
            )
    _require_page(offset, limit)
    controls = _ScanControls()
    result = await _run_scan(
        portage_read.list_flag_names, controls, ctx, message="collecting flag names"
    )
    names: Sequence[str] = result.flags
    if compiled is not None:
        names = tuple(name for name in names if compiled.search(name))
    return {
        "status": str(result.status),
        "flags": list(names[offset : offset + limit]),
        "total": len(names),
        "offset": offset,
        "limit": limit,
        "reason": result.reason,
    }


def handle_list_use_expand_flags(pattern: str | None = None) -> dict[str, Any]:
    """List every USE_EXPAND variable with its documented values.

    For each of the USE_EXPAND variables the host configuration knows, the
    result lists its documented values (from the repositories'
    ``profiles/desc/<variable>.desc`` files) with each value's description
    and whether the host's effective configuration enables it. A variable
    no repository documents is reported with an empty value list, never
    omitted. An optional ``pattern`` filters as a case-sensitive regular
    expression with search semantics: a variable is included when its own
    name matches (all of its values are then returned) or when any of its
    value names match (only those values are returned). The listing is
    bounded by the set of USE_EXPAND variables and needs no tree scan, so
    it is returned in full — no pagination.

    Statuses: ``found`` and ``invalid_pattern`` (the pattern cannot
    compile).

    Read only: nothing is installed, removed, merged, unmerged, or synced,
    and no package database lock is held when the call returns.

    Args:
        pattern: An optional case-sensitive regular expression (search
            semantics) matching variable names and value names.

    Returns:
        A JSON-compatible dict with ``status``, ``expands`` — a list of
        ``{variable, values: [{value, flag, description, enabled_on_host}]}``
        — and ``reason`` (``null`` on success).
    """
    compiled: re.Pattern[str] | None = None
    if pattern is not None:
        try:
            compiled = re.compile(pattern)
        except re.error as exc:
            return _invalid_pattern_response(pattern, exc, expands=[])
    result = portage_read.list_use_expands()
    expands: list[dict[str, Any]] = []
    for entry in result.expands:
        if compiled is None or compiled.search(entry.variable):
            keeps: Sequence[Any] = entry.values
            include = True
        else:
            keeps = tuple(
                value
                for value in entry.values
                if compiled.search(value.value) or compiled.search(value.flag)
            )
            include = bool(keeps)
        if include:
            expands.append(
                {
                    "variable": entry.variable,
                    "values": [
                        {
                            "value": value.value,
                            "flag": value.flag,
                            "description": value.description,
                            "enabled_on_host": value.enabled_on_host,
                        }
                        for value in keeps
                    ],
                }
            )
    return {
        "status": str(result.status),
        "expands": expands,
        "reason": result.reason,
    }


_TOOL_HANDLERS: tuple[tuple[str, Callable[..., Any]], ...] = (
    ("get_use_flag_info", handle_get_use_flag_info),
    ("find_packages_using_use_flag", handle_find_packages_using_use_flag),
    ("list_use_flags", handle_list_use_flags),
    ("list_use_expand_flags", handle_list_use_expand_flags),
)
"""Each tool's client-facing name paired with its handler.

The names follow the ``handle_*`` → tool-name convention ``package_info``
establishes; the handler's docstring is what MCP clients see as the
description, so the name carries the capability, not the module's
internal prefix.
"""

TOOL_NAMES: tuple[str, ...] = tuple(name for name, _ in _TOOL_HANDLERS)
"""The four MCP tool names clients see."""


def register(server: MCPServer[None]) -> None:
    """Register the four USE-flag tools on *server*.

    No description string is passed: the SDK takes each handler's
    docstring, which keeps the client-facing description and the API
    reference in sync by construction. The scanning handlers carry a
    ``Context`` parameter the SDK injects at call time and keeps out of
    the tool's JSON schema.
    """
    for name, handler in _TOOL_HANDLERS:
        server.add_tool(handler, name=name)
        logger.debug("registered tool %s", name)
