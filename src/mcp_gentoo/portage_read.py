"""Typed read adapter over Portage's database API.

This is the only module in the shipped package that imports ``portage``
(ADR 0003); an audit test in ``tests/unit`` enforces the boundary.
Everything Portage knows enters the codebase here and leaves here as
plain, fully annotated dataclasses: no ``portage.config`` objects, no
dbapi handles, no raw tuples cross the boundary.

The ``portage`` imports are deliberately lazy — inside the builder
functions below — so this module imports cleanly on a machine without
Portage and the unit suite stays independent of Gentoo (real-Portage
coverage lives in ``tests/integration``).

The API facts encoded here were verified against Portage 3.0.83 on the
target host. The traps that cost the original spike its time — and the
ones verified while building the dependency core — are recorded in
``docs/portage-api-traps.md`` and marked at their call sites.
"""

from __future__ import annotations

import logging
import os
import re
import threading
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

logger = logging.getLogger(__name__)

_PORTAGE_LOCK = threading.Lock()
"""Serializes every Portage access in the process.

Portage's module-level lazy state is not thread-safe: the legacy-global
proxies construct on first use and their construction in
``_get_legacy_global`` races (the ``portage._initializing_globals``
set/delete has no reentrancy guard — trap 7 in
``docs/portage-api-traps.md``), and every ``config`` construction clears
a module-level EAPI cache. The MCP server runs tool handlers in worker
threads, so concurrent cold calls race inside Portage itself. The reads
are fast; serializing them matches Portage's single-threaded assumption
and changes no result.
"""

_METADATA_KEYS = ("DESCRIPTION", "KEYWORDS", "IUSE")
"""The ebuild metadata fields the adapter reads, in response order."""

#: A CPV's version part must contain a hyphen followed by a digit,
#: preceded by at least one character — the package name (``pkg-1.0.3``,
#: ``pkg-9999``, ``pkg-1.0-r1``). ``category/package`` atoms such as
#: ``net-misc/ipcalc-ng`` do not, which is what makes the distinction
#: mechanical.
_CPV_VERSION_HINT = re.compile(r".-\d")


class InvalidCpvError(ValueError):
    """A string that is not a full ``category/package-version`` was passed.

    ``portdbapi.aux_get`` demands a full CPV and answers a
    ``category/package`` with an opaque ``InvalidPackageName`` (trap 2).
    The adapter validates first, so the failure names the shape it
    expected instead.
    """


class InspectionStatus(StrEnum):
    """The outcome of one package inspection."""

    FOUND = "found"
    PACKAGE_NOT_FOUND = "package_not_found"
    VERSION_NOT_FOUND = "version_not_found"


@dataclass(frozen=True, slots=True)
class VersionInfo:
    """Everything the tree and the installed database know about one version.

    Attributes:
        cpv: The full ``category/package-version`` identifier.
        description: The version's ``DESCRIPTION``; empty when the tree
            records none.
        architectures: The ``KEYWORDS`` exactly as the tree records them —
            masked (``-x86``) and unstable (``~amd64``) included, never
            filtered.
        available_use_flags: The version's ``IUSE`` flags, without the
            default-enabled ``+`` marker.
        enabled_use_flags: The supported flags whose bare name appears in
            the effective USE setting the server host carries.
        disabled_use_flags: The remaining supported flags.
        installed: Whether the version is present in the installed
            database.
        masked: Whether the masking lookup returned any reason for this
            version under the server host's own keyword and USE
            configuration.
    """

    cpv: str
    description: str
    architectures: tuple[str, ...]
    available_use_flags: tuple[str, ...]
    enabled_use_flags: tuple[str, ...]
    disabled_use_flags: tuple[str, ...]
    installed: bool
    masked: bool


@dataclass(frozen=True, slots=True)
class PackageInfo:
    """A package and the versions reported for it.

    Attributes:
        package: The ``category/package`` atom that was inspected.
        versions: One entry per reported version, sorted by Gentoo
            version semantics (oldest first).
    """

    package: str
    versions: tuple[VersionInfo, ...]


@dataclass(frozen=True, slots=True)
class InspectionResult:
    """The outcome of one inspection.

    ``FOUND`` carries the package with its versions; a not-found status
    carries ``None``. An empty version tuple is never substituted for
    "not found", so "unknown package" and "package with no versions"
    cannot be confused (spec: unknown packages are reported as unknown).

    Attributes:
        status: What happened.
        package: The inspected package, present only when ``status`` is
            :attr:`InspectionStatus.FOUND`.
    """

    status: InspectionStatus
    package: PackageInfo | None


class DepType(StrEnum):
    """The five Gentoo dependency variables the dependency tools report.

    Each value doubles as the ebuild aux key ``aux_get`` reads, so one
    tool per type reports exactly one variable and never mixes in another
    (spec: dependencies are reported per type).
    """

    BDEPEND = "BDEPEND"
    DEPEND = "DEPEND"
    RDEPEND = "RDEPEND"
    PDEPEND = "PDEPEND"
    IDEPEND = "IDEPEND"


class DependencyStatus(StrEnum):
    """The outcome of one dependency report.

    The four failure statuses are distinct outcomes the spec separates:
    a package absent from the tree, a package with no version for the
    host architecture, a package whose versions are all masked, and a
    named version that does not exist.
    """

    FOUND = "found"
    PACKAGE_NOT_FOUND = "package_not_found"
    VERSION_NOT_FOUND = "version_not_found"
    NO_VERSION_FOR_ARCHITECTURE = "no_version_for_architecture"
    ALL_VERSIONS_MASKED = "all_versions_masked"


@dataclass(frozen=True, slots=True)
class DependencyResult:
    """The outcome of one dependency report.

    ``FOUND`` carries the resolved version with its dependency entries;
    a failure status carries ``None`` and no entries, and ``reason`` is
    phrased to be understood and relayed by an LLM client (design
    decision 5) — the status remains the stable machine contract.

    Attributes:
        status: What happened.
        version: The resolved ``category/package-version`` the report
            describes — the named version, or the newest unmasked one;
            ``None`` unless ``status`` is :attr:`DependencyStatus.FOUND`.
        dependencies: Structured entries — ``{"atom": ...}`` for a
            declared atom, ``{"or": [...]}`` for an OR group,
            ``{"blocker": ...}`` for a blocker (design decision 4);
            empty unless ``status`` is ``FOUND``.
        reason: The explanation for a failure status; ``None`` when
            ``status`` is ``FOUND``.
    """

    status: DependencyStatus
    version: str | None
    dependencies: tuple[dict[str, Any], ...]
    reason: str | None


def inspect_package(atom: str, version: str | None = None) -> InspectionResult:
    """Inspect *atom*, reporting every version or the one named.

    One ``portage.config`` is constructed per call and passed through, so
    every version in the result is evaluated against the same view of the
    system (design decision 7). The call is read only: no package state
    changes and no database lock is held when it returns.

    Args:
        atom: A ``category/package`` atom.
        version: A version; when named, only that version is reported and
            a version the tree does not carry is reported as not found
            rather than substituted.

    Returns:
        The :class:`InspectionResult`.

    Raises:
        InvalidCpvError: If a Portage entry point is reached with a string
            that is not a full CPV — a programming error, given the
            adapter resolves versions through ``cp_list`` first.
        Exception: A failure inside Portage itself (for example, a masking
            lookup that raises) propagates unchanged. Every version in a
            successful result states a definitive masked value; guessing a
            flag instead of reporting one would not.

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK`:
        Portage's lazy global state is not thread-safe (trap 7).
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        portdb = _build_portdb(settings)
        vardb = _build_vardb(settings)
        result = _collect(
            atom,
            version,
            settings=settings,
            portdb=portdb,
            vardb=vardb,
            masking_lookup=_build_masking_lookup(settings, portdb),
            cpv_sort_key=_build_cp_sort_key(),
        )
    logger.debug(
        "inspected %s (version=%s): %s",
        atom,
        version,
        result.status.value,
    )
    return result


def get_dependencies(atom: str, version: str | None, dep_type: DepType) -> DependencyResult:
    """Report the declared dependencies of *atom* for one dependency type.

    One ``portage.config`` and one tree handle are constructed per call
    and passed through, so the resolved version and its dependencies are
    evaluated against the same view of the system (design decision 6).
    The call is read only: no package state changes and no database lock
    is held when it returns.

    Args:
        atom: A ``category/package`` atom.
        version: A version; when named, it is validated against the
            tree's version list and reported even when masked, and a
            version the tree does not carry is reported as not found
            rather than substituted. When omitted, the newest version
            unmasked for the host architecture is resolved by descending
            from the highest (design decision 3).
        dep_type: Which dependency variable to report — only that type's
            entries are returned (spec: dependencies are reported per
            type).

    Returns:
        The :class:`DependencyResult`.

    Raises:
        InvalidCpvError: If a Portage entry point is reached with a string
            that is not a full CPV — a programming error, given the
            adapter resolves versions through ``cp_list`` first.
        Exception: A failure inside Portage itself (for example, a masking
            lookup that raises) propagates unchanged.

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK`:
        Portage's lazy global state is not thread-safe (trap 7).
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        portdb = _build_portdb(settings)
        result = _resolve_dependencies(
            atom,
            version,
            dep_type,
            settings=settings,
            portdb=portdb,
            masking_lookup=_build_masking_lookup(settings, portdb),
            cpv_sort_key=_build_cp_sort_key(),
            use_reduce=_build_use_reduce(),
        )
    logger.debug(
        "dependencies of %s (%s, version=%s): %s",
        atom,
        dep_type.value,
        version,
        result.status.value,
    )
    return result


# --- Portage wiring: the only place ``portage`` is imported -------------


def _build_settings() -> Any:
    """Construct the one settings snapshot every version in a call uses.

    Trap-free: ``config_root="/"`` with the process environment is the
    shape the spike verified; the returned object carries the host's
    effective USE and keyword state.
    """
    import portage

    return portage.config(config_root="/", env=dict(os.environ))


def _build_portdb(settings: Any) -> Any:
    """Open the package tree database.

    Trap 1: the class is ``portdbapi`` and lives in the module
    ``porttree`` — the obvious ``portage.porttree`` import fails.
    """
    from portage.dbapi.porttree import portdbapi

    return portdbapi(settings)


def _build_vardb(settings: Any) -> Any:
    """Open the installed-database.

    Trap 1 again: the class is ``vardbapi`` and lives in ``vartree``.
    Trap 7: bind settings as a keyword — ``vardbapi``'s first positional
    parameter is an unused legacy ``categories``, so a positional call
    silently discards the settings snapshot and falls back to the global
    legacy-settings proxy, which races on cold concurrent starts.
    """
    from portage.dbapi.vartree import vardbapi

    return vardbapi(settings=settings)


def _build_masking_lookup(settings: Any, portdb: Any) -> Callable[[str], list[str]]:
    """Bind the masking entry point to this call's settings and tree.

    Trap 3: ``getmaskingstatus`` takes the CPV as its first positional
    argument; the obvious keyword order raises ``AttributeError``. The
    returned callable takes only a CPV and yields the masking reasons —
    an empty list means unmasked.
    """
    from portage import getmaskingstatus

    def lookup(cpv: str) -> list[str]:
        # getmaskingstatus is untyped (no stubs by design); coerce so the
        # declared return type holds and the flag logic sees a real list.
        return list(getmaskingstatus(cpv, settings=settings, portdb=portdb))

    return lookup


def _build_cp_sort_key() -> Any:
    """Build the version-ordering key for ``sorted``.

    ``cpv_sort_key`` is a factory — call it, then hand the key object to
    ``sorted`` — and orders by Gentoo version semantics, so ``1.0.2``
    precedes ``1.0.10``.
    """
    from portage.versions import cpv_sort_key

    return cpv_sort_key()


def _build_use_reduce() -> Any:
    """Bind Portage's USE-conditional evaluator.

    The evaluator is the design's contract for "what this package declares
    it needs on this host" (design decision 1). Trap 5: it must be called
    with ``flat=False`` — the call site in :func:`_extract_dependencies`
    passes it, and a unit test pins it. The return is typed ``Any`` like
    the other builders: ``portage`` ships no type information.
    """
    from portage.dep import use_reduce

    return use_reduce


# --- The testable core: injected handles, no Portage import --------------


def _collect(
    atom: str,
    version: str | None,
    *,
    settings: Any,
    portdb: Any,
    vardb: Any,
    masking_lookup: Callable[[str], list[str]],
    cpv_sort_key: Any,
) -> InspectionResult:
    """Assemble the inspection from injected handles.

    Every Portage object arrives from the builders above; nothing here
    imports Portage, which is what lets the unit suite exercise the whole
    path with fakes.
    """
    cpvs = tuple(sorted(portdb.cp_list(atom), key=cpv_sort_key))
    if not cpvs:
        return InspectionResult(status=InspectionStatus.PACKAGE_NOT_FOUND, package=None)

    if version is not None:
        cpv = f"{atom}-{version}"
        if cpv not in cpvs:
            return InspectionResult(status=InspectionStatus.VERSION_NOT_FOUND, package=None)
        selected: Iterable[str] = (cpv,)
    else:
        selected = cpvs

    # One settings snapshot per call: the effective USE every version in
    # this result is evaluated against is read once, here.
    effective_use = settings["USE"]
    versions = tuple(
        _version_info(
            cpv,
            portdb=portdb,
            vardb=vardb,
            masking_lookup=masking_lookup,
            effective_use=effective_use,
        )
        for cpv in selected
    )
    return InspectionResult(
        status=InspectionStatus.FOUND,
        package=PackageInfo(package=atom, versions=versions),
    )


def _version_info(
    cpv: str,
    *,
    portdb: Any,
    vardb: Any,
    masking_lookup: Callable[[str], list[str]],
    effective_use: str,
) -> VersionInfo:
    """Read the seven reported fields for one CPV.

    Each field maps to one Portage entry point with its own signature and
    failure mode (design decision 2), so a breakage names the field it
    came from.
    """
    _require_cpv(cpv)  # trap 2 guard: aux_get demands a full CPV
    description, keywords, iuse = portdb.aux_get(cpv, _METADATA_KEYS)

    available = _strip_use_defaults(iuse.split())
    enabled, disabled = _split_use_flags(available, effective_use)

    return VersionInfo(
        cpv=cpv,
        description=description,
        architectures=tuple(keywords.split()),
        available_use_flags=available,
        enabled_use_flags=enabled,
        disabled_use_flags=disabled,
        installed=bool(vardb.cpv_exists(cpv)),
        masked=bool(masking_lookup(cpv)),
    )


def _require_cpv(cpv: str) -> None:
    """Guard the ``aux_get`` CPV trap with a clear error.

    ``aux_get`` requires a full ``category/package-version``; passing a
    ``category/package`` raises ``InvalidPackageName`` with no guidance.
    The adapter resolves versions through ``cp_list`` first, so this guard
    only fires on a programming error — and then it names the shape it
    expected.
    """
    if cpv.count("/") == 1:
        category, _, package_version = cpv.partition("/")
        if category and package_version and _CPV_VERSION_HINT.search(package_version):
            return
    raise InvalidCpvError(
        f"{cpv!r} is not a package version; expected 'category/package-version' "
        "— aux_get requires a full CPV, and category/package raises an "
        "opaque InvalidPackageName"
    )


def _strip_use_defaults(flags: Sequence[str]) -> tuple[str, ...]:
    """Drop the default-enabled ``+`` marker from IUSE tokens.

    ``+curl`` in IUSE means "curl, default on"; the flag itself is
    ``curl``. The enabled/disabled split is governed by the effective USE
    setting, not by the default marker.
    """
    return tuple(flag[1:] if flag.startswith("+") else flag for flag in flags)


def _split_use_flags(
    available: Sequence[str], effective_use: str
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Split the supported flags into currently enabled and disabled.

    A flag is enabled when its bare name appears in the effective USE
    setting — the server host's own configuration, which is also why the
    masking flag reflects that configuration. Tree order is preserved; a
    ``-flag`` token in USE matches nothing here, so the flag stays in the
    disabled list, which is what it means.
    """
    enabled_names = set(effective_use.split())
    enabled = tuple(flag for flag in available if flag in enabled_names)
    disabled = tuple(flag for flag in available if flag not in enabled_names)
    return enabled, disabled


# --- The dependency core: injected handles, no Portage import ---------------


#: The token ``use_reduce(flat=False)`` emits before an OR group's
#: alternatives (design decision 4; trap 5 in
#: ``docs/portage-api-traps.md``).
_OR_MARKER = "||"

#: A ``getmaskingstatus`` keyword reason — ``~amd64 keyword``,
#: ``-arm keyword``, ``missing keyword`` (design decision 5).
_KEYWORD_REASON = re.compile(r"^([~\-]?)([A-Za-z0-9_]+) keyword$")


def _resolve_dependencies(
    atom: str,
    version: str | None,
    dep_type: DepType,
    *,
    settings: Any,
    portdb: Any,
    masking_lookup: Callable[[str], list[str]],
    cpv_sort_key: Any,
    use_reduce: Callable[..., Any],
) -> DependencyResult:
    """Resolve the version and read the dependencies from injected handles.

    Every Portage object arrives from the builders above; nothing here
    imports Portage, which is what lets the unit suite exercise the whole
    path with fakes.
    """
    cpvs = tuple(sorted(portdb.cp_list(atom), key=cpv_sort_key))
    if not cpvs:
        return DependencyResult(
            status=DependencyStatus.PACKAGE_NOT_FOUND,
            version=None,
            dependencies=(),
            reason=f"the tree carries no package matching {atom!r}",
        )

    if version is not None:
        cpv = f"{atom}-{version}"
        if cpv not in cpvs:
            return DependencyResult(
                status=DependencyStatus.VERSION_NOT_FOUND,
                version=None,
                dependencies=(),
                reason=(f"{atom} has no version {version} in the tree; no version was substituted"),
            )
    else:
        # Descend from the highest (design decision 3); collect the
        # masking reasons on the way so the unresolvable case below can
        # phrase them without a second pass over the tree.
        reasons: dict[str, list[str]] = {}
        resolved: str | None = None
        for candidate in reversed(cpvs):
            lookup = masking_lookup(candidate)
            reasons[candidate] = lookup
            if not lookup:
                resolved = candidate
                break
        if resolved is None:
            return _unresolvable(atom, cpvs, reasons)
        cpv = resolved

    return DependencyResult(
        status=DependencyStatus.FOUND,
        version=cpv,
        dependencies=_extract_dependencies(
            cpv, dep_type, settings=settings, portdb=portdb, use_reduce=use_reduce
        ),
        reason=None,
    )


def _unresolvable(
    atom: str, cpvs: Sequence[str], reasons: dict[str, list[str]]
) -> DependencyResult:
    """The failure result when no version resolves (design decision 5).

    ``getmaskingstatus``'s ``missing keyword`` reason is exactly the
    signal that a version carries no keyword for the host architecture at
    all; a version masked for anything else — ``package.mask``, an
    unaccepted testing keyword — does carry the architecture. So "no
    version for the architecture" is when *every* version reports
    ``missing keyword``, and "all versions masked" is otherwise.
    """
    count = len(cpvs)
    plural = "s" if count != 1 else ""
    masked = [(cpv, reasons[cpv]) for cpv in reversed(cpvs)]
    with_arch = [(cpv, why) for cpv, why in masked if "missing keyword" not in why]
    if not with_arch:
        return DependencyResult(
            status=DependencyStatus.NO_VERSION_FOR_ARCHITECTURE,
            version=None,
            dependencies=(),
            reason=(
                f"{atom} is in the tree, but none of its {count} version{plural} "
                "carries a keyword for this host's architecture"
            ),
        )
    cpv, why = with_arch[0]  # newest-first: the newest carrying the architecture
    return DependencyResult(
        status=DependencyStatus.ALL_VERSIONS_MASKED,
        version=None,
        dependencies=(),
        reason=(
            f"every one of {atom}'s {count} version{plural} is masked for this "
            f"host; the newest carrying a host-architecture keyword ({cpv}) is "
            f"masked: {_phrase_reasons(why)}"
        ),
    )


def _phrase_reasons(reasons: Sequence[str]) -> str:
    """Phrase ``getmaskingstatus`` reasons for an LLM client.

    The raw reasons are internal strings the project does not guarantee;
    the phrasing keeps their content — which keyword, which mask — but
    not their form (design decision 5). Anything outside the
    keyword/package.mask vocabulary — LICENSE, PROPERTIES, RESTRICT,
    invalid — passes through unchanged.
    """
    phrases: list[str] = []
    for reason in reasons:
        match = _KEYWORD_REASON.match(reason)
        if reason == "package.mask":
            phrases.append("package.mask")
        elif reason == "missing keyword":
            phrases.append("no keyword for this host's architecture")
        elif match is not None and match.group(1) == "~":
            phrases.append(f"unaccepted testing keyword {match.group(2)}")
        elif match is not None and match.group(1) == "-":
            phrases.append(f"keyword explicitly masked ({reason.split()[0]})")
        else:
            phrases.append(reason)
    return ", ".join(phrases)


def _extract_dependencies(
    cpv: str,
    dep_type: DepType,
    *,
    settings: Any,
    portdb: Any,
    use_reduce: Callable[..., Any],
) -> tuple[dict[str, Any], ...]:
    """Read one CPV's dependency string and reduce it to structured entries.

    ``aux_get`` returns the raw string — operators, slots, USE
    conditionals, blockers, and OR groups included; ``use_reduce``
    evaluates the USE conditionals against the host's effective USE, the
    design's contract for "what this package declares it needs on this
    host" (design decision 1). Trap 5: ``flat=False`` is what keeps
    OR-group extents unambiguous, and the EAPI read alongside the dep key
    keeps the evaluator as strict as the ebuild demands.
    """
    _require_cpv(cpv)  # trap 2 guard: aux_get demands a full CPV
    raw, eapi = portdb.aux_get(cpv, (dep_type.value, "EAPI"))
    reduced = use_reduce(
        raw,
        uselist=settings["USE"].split(),
        eapi=eapi.strip() or None,
        flat=False,
    )
    return tuple(_dependency_entries(reduced))


def _dependency_entries(tokens: Sequence[Any]) -> list[dict[str, Any]]:
    """Collapse a ``use_reduce(flat=False)`` token list into entries.

    The ``||`` marker is followed by its alternatives as a nested list;
    it becomes an ``or`` entry wrapping them, parsed the same way
    (design decision 4). A ``!``/``!!`` token is a blocker and keeps its
    markers, as declared. Everything else is a declared atom, kept
    exactly as written — operators (``>=``), slots (``:0=``, ``:=``), and
    package-side USE deps (``[ssl]``) included (spec: declared atoms are
    returned, not resolved versions).
    """
    entries: list[dict[str, Any]] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == _OR_MARKER:
            entries.append({"or": _dependency_entries(tokens[index + 1])})
            index += 2
        elif isinstance(token, str) and token.startswith("!"):
            entries.append({"blocker": token})
            index += 1
        else:
            entries.append({"atom": token})
            index += 1
    return entries
