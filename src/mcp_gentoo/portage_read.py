"""Typed read adapter over Portage's database API.

This is one of the sanctioned typed adapters that may import ``portage``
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

import functools
import json
import logging
import os
import re
import threading
from collections.abc import Callable, Container, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from mcp_gentoo import timestamps
from mcp_gentoo.portage_compat import warn_if_drift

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

CONFIG_ROOT_ENV_VAR = "MCP_GENTOO_PORTAGE_CONFIG_ROOT"
"""The config-root override the integration suite sets to isolate the host.

Shared with the keyword-configuration, package-set, and repos.conf adapters
so one variable redirects all of them, and with the repository read adapter
whose enumeration the profile tools scan; unset, the daemon's real ``/`` config
root applies (design decision 9 of ``add-package-keywords`` — the keyword
fields of the inspection must see the same configuration the write tools
edit).
"""

DEFAULT_CONFIG_ROOT = "/"
"""The config root in effect when :data:`CONFIG_ROOT_ENV_VAR` is unset."""

_METADATA_KEYS = (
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
)
"""The ebuild metadata fields the adapter reads, in response order.

One ``aux_get`` call serves all of them from the same md5-cache entry, so
the fields beyond the original three are close to free (design decision 5
of ``extend-package-inspection``). The trailing ``repository`` is the
tree-resolved repository the keyword-configuration matching needs — the
copy's repo is what ``::repo``-suffixed configuration atoms match against
(``add-package-keywords`` design decision 9).
"""

_VDB_KEYS = ("repository", "USE", "BUILD_TIME", "REPO_REVISIONS", "INHERITED")
"""The installed-database record fields the adapter reads, in response order.

One ``vardb.aux_get`` per installed version serves all five; Portage 3.x
consolidates the tree-backed ones in the vdb metadata file, and the
individual files (``REPO_REVISIONS`` especially — not consolidated) are
served through the same entry point (verified on Portage 3.0.83; trap 19
in ``docs/portage-api-traps.md`` records the field coverage and the
``SIZE`` unit inconsistency that defers installed size).
"""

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
    INVALID_ATOM = "invalid_atom"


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
        configured_keywords: The keyword tokens the host's configuration
            records for this version — the ``package.accept_keywords`` and
            legacy ``package.keywords`` entries that match it, Portage's own
            matching (version pins, operators, slots, wildcards) and the
            "~arch" materialisation of a tokenless record included (traps
            32–33 of ``docs/portage-api-traps.md``); empty when nothing is
            configured for the version.
        effective_keywords: The tokens by which this version is accepted on
            the server host — its tree ``KEYWORDS`` resolved against the
            host's ``ACCEPT_KEYWORDS`` and the configured tokens, in
            ``getmaskingstatus``'s own order (traps 31 and 34); empty when
            no accepted token covers it. A fact about keyword acceptance,
            never a masking verdict — ``masked`` and ``masking_reasons``
            remain the masking fields.
        envs: The env files that apply to this version on the server host —
            the env names of every ``package.env`` record matching it, in
            cumulative application order (least-to-most specific, the ``*/*``
            global record first), matched as Portage itself matches
            configuration atoms to versions (trap 62); empty when no env
            applies, and the version is still reported. These report *which*
            env files apply — the USE-flag fields stay the host baseline and
            no per-package USE resolution is introduced.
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
        masking_reasons: The reasons this version is masked on the server
            host, phrased for LLM clients — ``package.mask`` for a
            mask-configuration or profile mask, the dependency tools'
            keyword vocabulary, other mechanisms (LICENSE, PROPERTIES,
            RESTRICT, EAPI) passed through as reported. Empty exactly
            when ``masked`` is false — the two agree by construction, and
            the ``package.mask`` label does not attribute a user or
            profile source.
        repositories: Every configured repository carrying this version,
            sorted by name. The order carries no priority semantics; when
            several repositories carry the version, the metadata fields
            above describe the highest-priority copy (trap 10 — declared
            in the spec, design decision 2 of ``extend-package-inspection``).
        license: The version's ``LICENSE`` exactly as the tree records it;
            empty when the tree records none.
        homepage: The version's ``HOMEPAGE`` verbatim; empty when the tree
            records none.
        slot: The version's ``SLOT`` verbatim (``0``, ``0/4``).
        live: Whether the tree records the version as a live ebuild
            (``live`` among ``PROPERTIES``).
        restricted: The version's ``RESTRICT`` tokens (``mirror``,
            ``strip``, …); empty when none are recorded.
        required_use: The ``REQUIRED_USE`` constraints exactly as recorded,
            unparsed — the syntax is free-form and the contract reports it
            verbatim.
        src_uri: The ``SRC_URI`` exactly as recorded, verbatim and however
            long.
        installed_from: The repository the installation came from, as the
            installed database records it; ``None`` when the version is
            not installed or the record names no repository.
        installed_use: The USE flags recorded for the installation —
            host-derived flags (``abi_*``, ``elibc_*``) included, as the
            record carries them; ``None`` when the version is not
            installed.
        installed_at: The build time rendered host-local ISO-8601 with offset;
            ``None`` when the version is not installed.
        repo_revision: The repository → commit map recorded at build time;
            ``None`` when the record carries no mapping or the version is
            not installed.
        inherited: The eclasses recorded as inherited at build time;
            ``None`` when the version is not installed.
    """

    cpv: str
    description: str
    architectures: tuple[str, ...]
    configured_keywords: tuple[str, ...]
    effective_keywords: tuple[str, ...]
    envs: tuple[str, ...]
    available_use_flags: tuple[str, ...]
    enabled_use_flags: tuple[str, ...]
    disabled_use_flags: tuple[str, ...]
    installed: bool
    masked: bool
    masking_reasons: tuple[str, ...]
    repositories: tuple[str, ...]
    license: str
    homepage: str
    slot: str
    live: bool
    restricted: tuple[str, ...]
    required_use: str
    src_uri: str
    installed_from: str | None
    installed_use: tuple[str, ...] | None
    installed_at: str | None
    repo_revision: dict[str, str] | None
    inherited: tuple[str, ...] | None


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
        reason: The human- and LLM-readable reason for a non-found
            status; ``None`` when found. For ``INVALID_ATOM`` it names
            the accepted forms (query-conventions).
    """

    status: InspectionStatus
    package: PackageInfo | None
    reason: str | None = None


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
    named version that does not exist. ``INVALID_ATOM`` is the
    query-conventions refusal: a form Portage rejects, reported with a
    reason and never silently widened.
    """

    FOUND = "found"
    PACKAGE_NOT_FOUND = "package_not_found"
    VERSION_NOT_FOUND = "version_not_found"
    NO_VERSION_FOR_ARCHITECTURE = "no_version_for_architecture"
    ALL_VERSIONS_MASKED = "all_versions_masked"
    INVALID_ATOM = "invalid_atom"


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
    if not is_valid_atom(atom):
        # query-conventions: a form Portage rejects is reported with the
        # accepted forms, never silently widened. Validation precedes the
        # lock — is_valid_atom takes the lock itself.
        return InspectionResult(
            status=InspectionStatus.INVALID_ATOM,
            package=None,
            reason=_invalid_atom_reason(atom),
        )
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
            keyword_facts=_build_keyword_facts(settings),
            env_facts=_build_env_facts(),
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
    if not is_valid_atom(atom):
        # query-conventions refusal — see inspect_package; validation
        # precedes the lock (is_valid_atom takes it itself).
        return DependencyResult(
            status=DependencyStatus.INVALID_ATOM,
            version=None,
            dependencies=(),
            reason=_invalid_atom_reason(atom),
        )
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

    Trap-free: the config root with the process environment is the shape the
    spike verified; the returned object carries the host's effective USE and
    keyword state. The config root comes from :data:`CONFIG_ROOT_ENV_VAR`
    (default ``/``) — the test seam shared with the keyword-configuration,
    package-set, and repos.conf adapters, so an isolated-root integration run
    exercises the real code path instead of the host's configuration
    (design decision 9 of ``add-package-keywords``).
    """
    import portage

    config_root = os.environ.get(CONFIG_ROOT_ENV_VAR, DEFAULT_CONFIG_ROOT)
    return portage.config(config_root=config_root, env=dict(os.environ))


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


def _build_keyword_facts(
    settings: Any,
) -> Callable[[str, str, str, str | None], tuple[tuple[str, ...], tuple[str, ...]]]:
    """Bind the keyword-facts lookup to this call's settings snapshot.

    The facts are Portage's own: ``portage_keywords.keyword_facts_for_version``
    reads ``settings.pkeywordsdict``, ``settings._getKeywords``, and
    ``getPKeywords`` — traps 31–34 of ``docs/portage-api-traps.md``. The
    import is lazy inside the closure: ``portage_keywords`` imports this
    module's lock, so a top-level import here would cycle (the same reason
    every other ``portage`` import in this module is lazy).
    """

    def facts(
        cpv: str, slot: str, keywords: str, repository: str | None
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        from mcp_gentoo.portage_keywords import keyword_facts_for_version

        return keyword_facts_for_version(settings, cpv, slot, keywords, repository)

    return facts


def _build_env_facts() -> Callable[[str, str, str | None], tuple[str, ...]]:
    """Bind the env-facts lookup for this call.

    The facts are the adapter's own: ``portage_env.env_facts_for_version`` scans
    ``package.env`` and matches a version with Portage's
    ``ordered_by_atom_specificity`` (trap 62). Unlike the keyword facts this
    needs no settings snapshot — the record source is the adapter's scan, not
    ``settings._penvdict``. The import is lazy inside the closure, like every
    other Portage touch in the read path; the caller holds ``_PORTAGE_LOCK``.
    """

    def facts(cpv: str, slot: str, repository: str | None) -> tuple[str, ...]:
        from mcp_gentoo.portage_env import env_facts_for_version

        return env_facts_for_version(cpv, slot, repository)

    return facts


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
    keyword_facts: Callable[[str, str, str, str | None], tuple[tuple[str, ...], tuple[str, ...]]],
    env_facts: Callable[[str, str, str | None], tuple[str, ...]],
    cpv_sort_key: Any,
) -> InspectionResult:
    """Assemble the inspection from injected handles.

    Every Portage object arrives from the builders above; nothing here
    imports Portage, which is what lets the unit suite exercise the whole
    path with fakes.
    """
    cpvs = tuple(sorted(portdb.cp_list(atom), key=cpv_sort_key))
    if not cpvs:
        return InspectionResult(
            status=InspectionStatus.PACKAGE_NOT_FOUND,
            package=None,
            reason=f"the tree carries no package matching {atom!r}",
        )

    if version is not None:
        cpv = f"{atom}-{version}"
        if cpv not in cpvs:
            return InspectionResult(
                status=InspectionStatus.VERSION_NOT_FOUND,
                package=None,
                reason=(f"{atom} has no version {version} in the tree; no version was substituted"),
            )
        selected: Iterable[str] = (cpv,)
    else:
        selected = cpvs

    # One settings snapshot per call: the effective USE every version in
    # this result is evaluated against is read once, here.
    effective_use = settings["USE"]
    repositories = _repositories_by_cpv(atom, portdb)
    versions = tuple(
        _version_info(
            cpv,
            portdb=portdb,
            vardb=vardb,
            masking_lookup=masking_lookup,
            keyword_facts=keyword_facts,
            env_facts=env_facts,
            effective_use=effective_use,
            repositories=repositories.get(cpv, ()),
        )
        for cpv in selected
    )
    return InspectionResult(
        status=InspectionStatus.FOUND,
        package=PackageInfo(package=atom, versions=versions),
    )


def _repositories_by_cpv(atom: str, portdb: Any) -> dict[str, tuple[str, ...]]:
    """Map each version of *atom* to every configured repository carrying it.

    The per-repository walk is the ``package_search`` pattern: ``cp_list``
    with ``mytree`` enumerates one repository's versions — empty for a
    repository that does not carry the atom, never an error (verified on
    Portage 3.0.83) — and ``getRepositoryName`` names the repository. The
    names are sorted per version: the order carries no priority semantics,
    so nothing is implied about which copy's metadata was read (design
    decision 3 of ``extend-package-inspection``).
    """
    by_cpv: dict[str, list[str]] = {}
    for repo_path in portdb.porttrees:
        repo_name = str(portdb.getRepositoryName(repo_path))
        for cpv in portdb.cp_list(atom, mytree=repo_path):
            by_cpv.setdefault(str(cpv), []).append(repo_name)
    return {cpv: tuple(sorted(names)) for cpv, names in by_cpv.items()}


def _version_info(
    cpv: str,
    *,
    portdb: Any,
    vardb: Any,
    masking_lookup: Callable[[str], list[str]],
    keyword_facts: Callable[[str, str, str, str | None], tuple[tuple[str, ...], tuple[str, ...]]],
    env_facts: Callable[[str, str, str | None], tuple[str, ...]],
    effective_use: str,
    repositories: tuple[str, ...],
) -> VersionInfo:
    """Read the reported tree fields for one CPV.

    Each field maps to one Portage entry point with its own signature and
    failure mode (design decision 2), so a breakage names the field it
    came from. The eleven metadata keys ride one ``aux_get`` read of the
    version's md5-cache entry; the keyword facts — the host's configured
    and effective keyword tokens — come through the injected ``keyword_facts``
    closure (the ``_build_keyword_facts`` pattern: Portage's configuration
    view stays behind one seam).
    """
    _require_cpv(cpv)  # trap 2 guard: aux_get demands a full CPV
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
    ) = portdb.aux_get(cpv, _METADATA_KEYS)

    available = _strip_use_defaults(iuse.split())
    enabled, disabled = _split_use_flags(available, effective_use)

    installed = bool(vardb.cpv_exists(cpv))
    if installed:
        (repository, use_record, build_time, revisions, inherited) = vardb.aux_get(cpv, _VDB_KEYS)
    else:
        repository = use_record = build_time = revisions = inherited = ""

    # The tree-resolved repository is what ``::repo``-suffixed configuration
    # atoms match against (trap 33); the vdb's ``installed_from`` above is a
    # different field with a different question.
    configured_keywords, effective_keywords = keyword_facts(
        cpv, slot, keywords, tree_repository or None
    )
    # The env files that apply to this version — the adapter's own package.env
    # scan matched with Portage's ordered_by_atom_specificity (trap 62). The
    # tree-resolved repository is what ::repo-suffixed env atoms match against.
    envs = env_facts(cpv, slot, tree_repository or None)

    # One lookup feeds both masking fields — the boolean flag and the
    # phrased reasons agree by construction (add-package-masking design
    # decision 9).
    raw_masking = masking_lookup(cpv)

    return VersionInfo(
        cpv=cpv,
        description=description,
        architectures=tuple(keywords.split()),
        configured_keywords=configured_keywords,
        effective_keywords=effective_keywords,
        envs=envs,
        available_use_flags=available,
        enabled_use_flags=enabled,
        disabled_use_flags=disabled,
        installed=installed,
        masked=bool(raw_masking),
        masking_reasons=tuple(_phrase_reason_list(raw_masking)),
        repositories=repositories,
        license=licenses,
        homepage=homepage,
        slot=slot,
        live="live" in properties.split(),
        restricted=tuple(restrict.split()),
        required_use=required_use,
        src_uri=src_uri,
        installed_from=repository or None,
        installed_use=None if not installed else tuple(use_record.split()),
        installed_at=_iso_utc(build_time) if installed else None,
        repo_revision=_repo_revisions(revisions) if installed else None,
        inherited=None if not installed else tuple(inherited.split()),
    )


def _iso_utc(epoch: str) -> str | None:
    """Render a vdb ``BUILD_TIME`` epoch as host-local ISO-8601 with offset;
    empty → ``None``.

    An empty record means the installation wrote no build time; ``None``
    reports that definitively. A record that is not an integer is
    corruption, and corruption propagates rather than becoming a guessed
    timestamp — every version in a successful result states a definitive
    value (the masking convention).
    """
    record = epoch.strip()
    if not record:
        return None
    return timestamps.format_local(int(record))


def _repo_revisions(raw: str) -> dict[str, str] | None:
    """Parse the vdb ``REPO_REVISIONS`` JSON into a repository → commit map.

    An empty record means the installation carried no revision mapping —
    289 of the 2172 packages on the target host lack it — and ``None``
    reports that definitively. Malformed JSON is corruption and propagates
    for the same reason ``_iso_utc`` propagates a broken epoch.
    """
    record = raw.strip()
    if not record:
        return None
    parsed: Any = json.loads(record)
    return {str(repo): str(rev) for repo, rev in parsed.items()}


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


def _phrase_reason_list(reasons: Sequence[str]) -> list[str]:
    """Phrase each ``getmaskingstatus`` reason for an LLM client — one phrase per reason.

    The raw reasons are internal strings the project does not guarantee;
    the phrasing keeps their content — which keyword, which mask — but
    not their form (design decision 5). Anything outside the
    keyword/package.mask vocabulary — LICENSE, PROPERTIES, RESTRICT,
    invalid — passes through unchanged. ``inspect_package`` reports the
    list as ``masking_reasons``; the dependencies tool joins it.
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
    return phrases


def _phrase_reasons(reasons: Sequence[str]) -> str:
    """The phrased reasons as one sentence — the dependencies tool's join."""
    return ", ".join(_phrase_reason_list(reasons))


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


# --- The USE-flag core: types --------------------------------------------------


class UseFlagStatus(StrEnum):
    """The outcome of one USE-flag tool call.

    Each tool reports a subset of these statuses: the metadata tool uses
    all four of its own (``found``, ``used_but_not_found``,
    ``flag_not_found``, ``invalid_flag``); the package tool uses ``found``,
    ``flag_not_found``, and the grammar/validation statuses ``invalid_flag``
    and ``invalid_atom``; the two list tools use ``found`` and
    ``invalid_pattern``. The validation statuses are shaped by the handler
    layer from the query-conventions grammars — the facade only produces
    ``found``, ``used_but_not_found``, and ``flag_not_found``.
    """

    FOUND = "found"
    USED_BUT_NOT_FOUND = "used_but_not_found"
    FLAG_NOT_FOUND = "flag_not_found"
    INVALID_FLAG = "invalid_flag"
    INVALID_PATTERN = "invalid_pattern"
    INVALID_ATOM = "invalid_atom"


@dataclass(frozen=True, slots=True)
class RepositoryFlagDescription:
    """One repository's description of a flag (description tier 2).

    Attributes:
        repository: The repository whose profile files carry the text.
        description: The description exactly as the repository records it.
    """

    repository: str
    description: str


@dataclass(frozen=True, slots=True)
class PackageFlagDescription:
    """One package's own description of a flag (description tier 3).

    Attributes:
        package: The ``category/package`` whose metadata describes the flag.
        repository: The repository providing the package.
        description: The package's own description text.
        restrict: The ``restrict`` attribute of the ``<flag>`` element
            (a version constraint on the flag), or ``None``.
    """

    package: str
    repository: str
    description: str
    restrict: str | None


@dataclass(frozen=True, slots=True)
class UseFlagInfo:
    """The outcome of one flag metadata report.

    ``FOUND`` carries every tier that has data plus the host state;
    ``USED_BUT_NOT_FOUND`` carries the host state (the flag is enabled but
    described nowhere and declared by no package); ``FLAG_NOT_FOUND``
    carries nothing but the reason. A ``FOUND`` result with no description
    anywhere carries ``reason`` stating that no description is recorded
    (spec: the flag exists but is described nowhere).

    Attributes:
        status: What happened.
        flag: The reported flag name.
        reason: The explanation for a non-found status, or for a found
            status with no description recorded; ``None`` otherwise.
        description: The global-tier description (tier 1): the text all
            repositories that define the flag agree on. ``None`` when no
            profile file describes the flag or the repositories disagree.
        repositories: The per-repository descriptions (tier 2), present
            only when the repositories disagree; empty otherwise.
        packages: The per-package descriptions (tier 3): every package
            whose own metadata describes the flag, without comparison to
            the other tiers. Empty when none does.
        enabled_on_host: Whether the flag appears in the host's effective
            USE setting.
        forced: Whether host configuration forces the flag.
        masked: Whether host configuration masks the flag.
        expand: The USE_EXPAND variable the flag is a documented value of,
            or ``None`` when it is not one.
    """

    status: UseFlagStatus
    flag: str
    reason: str | None
    description: str | None
    repositories: tuple[RepositoryFlagDescription, ...]
    packages: tuple[PackageFlagDescription, ...]
    enabled_on_host: bool
    forced: bool
    masked: bool
    expand: str | None


@dataclass(frozen=True, slots=True)
class VersionCoverage:
    """Which versions of a package satisfy one dimension of flag usage.

    ``all_versions`` is true only when every version of the package in the
    considered set satisfies the dimension *and* no version was unreadable —
    an unreadable version blocks the claim (design decision 2). Otherwise
    ``versions`` lists exactly the satisfying versions, ordered by Gentoo
    version semantics. A dimension the flag does not satisfy anywhere reads
    as ``all_versions=False`` with empty ``versions``.

    Attributes:
        all_versions: Whether every considered version satisfies it.
        versions: The satisfying versions, empty when ``all_versions``.
    """

    all_versions: bool
    versions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FlagPackageEntry:
    """One package in a flag scan, with per-dimension coverage.

    Attributes:
        package: The ``category/package`` the entry reports.
        repository: The repository providing the package — the one whose
            version wins for its newest version (design decision 8), or
            ``None`` when the repository could not be resolved.
        declared: Coverage of the flag appearing in the package's declared
            flags (IUSE).
        referenced: Coverage of the flag appearing in the package's
            dependency strings — a ``flag?`` conditional or a ``pkg[flag]``
            USE-dependency, modifiers included (design decision 6).
    """

    package: str
    repository: str | None
    declared: VersionCoverage
    referenced: VersionCoverage


@dataclass(frozen=True, slots=True)
class UnreadablePackage:
    """A package version whose metadata Portage could not read.

    Attributes:
        cpv: The unreadable ``category/package-version``.
        reason: Why the metadata could not be read.
    """

    cpv: str
    reason: str


@dataclass(frozen=True, slots=True)
class FlagPackagesResult:
    """The outcome of one flag package scan.

    ``FOUND`` carries the full package list (the handler paginates it) and
    the unreadable entries; a flag that exists but no package uses is a
    success with an empty list and a reason (spec: empty is never an error).
    ``FLAG_NOT_FOUND`` means the tree and the profile files mention the flag
    nowhere — the host USE setting is not consulted by this tool.

    Attributes:
        status: What happened.
        flag: The scanned flag name.
        reason: The explanation for ``flag_not_found``, or for a found scan
            with no matching packages; ``None`` otherwise.
        packages: Every package that declares or references the flag,
            sorted by package.
        unreadable: The versions whose metadata could not be read, sorted
            by CPV — surfaced, never silently dropped.
    """

    status: UseFlagStatus
    flag: str
    reason: str | None
    packages: tuple[FlagPackageEntry, ...]
    unreadable: tuple[UnreadablePackage, ...]


@dataclass(frozen=True, slots=True)
class FlagNamesResult:
    """The outcome of one flag-name listing.

    ``flags`` is the union of the documented flags (every repository's
    profile description files) and the tree flags (every version's declared
    flags), sorted alphabetically — the handler filters and paginates it.

    Attributes:
        status: What happened.
        flags: The full union of flag names.
        reason: Always ``None`` — the listing itself cannot fail.
    """

    status: UseFlagStatus
    flags: tuple[str, ...]
    reason: str | None


@dataclass(frozen=True, slots=True)
class UseExpandValue:
    """One documented value of a USE_EXPAND variable.

    Attributes:
        value: The value as recorded (``python3_13``).
        flag: The full flag form (``python_targets_python3_13``).
        description: The documented description; the first repository in
            configuration order wins when several document it.
        enabled_on_host: Whether the host's effective USE enables the flag.
    """

    value: str
    flag: str
    description: str
    enabled_on_host: bool


@dataclass(frozen=True, slots=True)
class UseExpandEntry:
    """One USE_EXPAND variable and its documented values.

    A variable whose values are not documented in any repository carries an
    empty value list — it is reported, never omitted (spec: expand tool).

    Attributes:
        variable: The USE_EXPAND variable name (``PYTHON_TARGETS``).
        values: Its documented values, sorted by value.
    """

    variable: str
    values: tuple[UseExpandValue, ...]


@dataclass(frozen=True, slots=True)
class UseExpandResult:
    """The outcome of one USE_EXPAND listing.

    Attributes:
        status: What happened.
        expands: Every USE_EXPAND variable the host configuration knows,
            sorted by variable name.
        reason: Always ``None`` — the listing itself cannot fail.
    """

    status: UseFlagStatus
    expands: tuple[UseExpandEntry, ...]
    reason: str | None


# --- The USE-flag core: public entry points -------------------------------------


def get_flag_info(
    flag: str,
    *,
    progress: Callable[[int, int], None] | None = None,
    should_abort: Callable[[], bool] | None = None,
) -> UseFlagInfo:
    """Report one flag's metadata: descriptions in all three tiers and host state.

    The IUSE existence scan runs under the Portage lock; the profile-file
    reads and the package-metadata walk are plain file I/O and run outside
    it (design decision 5), so the lock is held only for the scan itself.
    The call is read only: no package state changes and no database lock is
    held when it returns.

    Args:
        flag: A USE-flag name (already validated against the grammar by the
            caller).
        progress: Called periodically as ``(done, total)`` while the tree
            scan and the package-metadata walk run; each phase reports its
            own counts.
        should_abort: Polled periodically; when it returns true the scans
            stop early and the partial result is returned (design
            decision 13).

    Returns:
        The :class:`UseFlagInfo`.

    Raises:
        Exception: A failure inside Portage itself propagates unchanged.
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        portdb = _build_portdb(settings)
        host = _host_state(settings)
        porttrees = tuple(portdb.porttrees)
        repo_names = {path: portdb.getRepositoryName(path) for path in porttrees}
        records, _unreadable = _scan_tree(
            list(portdb.cpv_all()),
            keys=("IUSE",),
            aux_get=_build_aux_get(portdb),
            progress=progress,
            should_abort=should_abort,
        )
    declared = any(flag in _strip_use_defaults(rec.iuse.split()) for rec in records)
    described = _scan_profile_descriptions(porttrees, repo_names)
    packages = _scan_package_descriptions(
        porttrees,
        repo_names,
        flag,
        _build_metadata_reader(),
        progress=progress,
        should_abort=should_abort,
    )
    return _assemble_flag_info(
        flag=flag,
        declared=declared,
        described=described,
        packages=packages,
        host=host,
    )


def _assemble_flag_info(
    *,
    flag: str,
    declared: bool,
    described: _ProfileDescriptions,
    packages: tuple[PackageFlagDescription, ...],
    host: _HostState,
) -> UseFlagInfo:
    """Assemble the flag metadata report from injected plain values.

    The status ladder is the spec's, in order: a flag described in any
    profile file, described by any package metadata, or declared by any
    package is ``FOUND``; a flag that is none of those but appears in the
    host's USE setting is ``USED_BUT_NOT_FOUND``; a flag mentioned nowhere
    is ``FLAG_NOT_FOUND``. A ``FOUND`` result with no description in any
    tier carries the "no description is recorded" reason (spec: the flag
    exists but is described nowhere).
    """
    profiles_hit = bool(described.by_flag.get(flag))
    in_use = flag in host.use
    if profiles_hit or packages or declared:
        status = UseFlagStatus.FOUND
    elif in_use:
        status = UseFlagStatus.USED_BUT_NOT_FOUND
    else:
        status = UseFlagStatus.FLAG_NOT_FOUND
    description, repositories = _flag_tiers(flag, described)
    reason = None
    if status is UseFlagStatus.FOUND and description is None and not repositories and not packages:
        reason = (
            f"the flag {flag!r} is used by the tree or the host, but no profile file "
            "and no package metadata describes it"
        )
    elif status is UseFlagStatus.USED_BUT_NOT_FOUND:
        reason = (
            f"the flag {flag!r} appears in the host's USE setting, but no profile "
            "file describes it and no package declares it"
        )
    elif status is UseFlagStatus.FLAG_NOT_FOUND:
        reason = (
            f"the flag {flag!r} is described in no profile file, declared by no "
            "package in the tree, and absent from the host's USE setting"
        )
    return UseFlagInfo(
        status=status,
        flag=flag,
        reason=reason,
        description=description,
        repositories=repositories,
        packages=packages,
        enabled_on_host=in_use,
        forced=flag in host.forced,
        masked=flag in host.masked,
        expand=_expand_of(flag, described, host.use_expand),
    )


def find_flag_packages(
    flag: str,
    *,
    atom_filter: str | None = None,
    progress: Callable[[int, int], None] | None = None,
    should_abort: Callable[[], bool] | None = None,
) -> FlagPackagesResult:
    """Scan the tree for packages that declare or reference one flag.

    Without a filter the whole tree is scanned (design decision 1); with
    one, Portage's own matcher narrows the considered versions first, so
    the scan covers only what the filter selects. The call is read only.

    Args:
        flag: A USE-flag name (already validated by the caller).
        atom_filter: A package atom in the PMS subset Portage validates
            (query-conventions); when named, only matching versions are
            considered and granularity is computed within them.
        progress: Called periodically as ``(done, total)`` while the scan
            runs.
        should_abort: Polled periodically; when true the scan stops early
            and the partial result is returned.

    Returns:
        The :class:`FlagPackagesResult`.

    Raises:
        Exception: A failure inside Portage itself propagates unchanged.
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        portdb = _build_portdb(settings)
        if atom_filter is not None:
            considered: list[str] = list(portdb.xmatch("match-all", atom_filter))
        else:
            considered = list(portdb.cpv_all())
        records, unreadable = _scan_tree(
            considered,
            keys=_SCAN_KEYS,
            aux_get=_build_aux_get(portdb),
            progress=progress,
            should_abort=should_abort,
        )
        repo_of = _build_repo_of(portdb)
        split_cpv = _build_cpv_split()
        cpv_sort_key = _build_cp_sort_key()
        porttrees = tuple(portdb.porttrees)
        repo_names = {path: portdb.getRepositoryName(path) for path in porttrees}
    entries = _group_flag_usage(
        records,
        unreadable,
        flag=flag,
        repo_of=repo_of,
        split_cpv=split_cpv,
        cpv_sort_key=cpv_sort_key,
    )
    described = _scan_profile_descriptions(porttrees, repo_names)
    return _assemble_flag_packages(
        flag=flag,
        entries=entries,
        described=described,
        unreadable=unreadable,
    )


def _assemble_flag_packages(
    *,
    flag: str,
    entries: tuple[FlagPackageEntry, ...],
    described: _ProfileDescriptions,
    unreadable: tuple[UnreadablePackage, ...],
) -> FlagPackagesResult:
    """Assemble the package-scan report from injected plain values.

    The flag "exists" when a package declares or references it, or a
    profile file describes it; otherwise the scan reports
    ``FLAG_NOT_FOUND`` — this tool does not consult the host USE setting,
    so a flag only the host configuration mentions reads as not found here
    (the metadata tool is the one that reports ``USED_BUT_NOT_FOUND``).
    An existing flag with no matching packages is a success with an empty
    list and a reason — empty is never an error (spec).
    """
    if not entries and not described.by_flag.get(flag):
        return FlagPackagesResult(
            status=UseFlagStatus.FLAG_NOT_FOUND,
            flag=flag,
            reason=(
                f"no package in the tree declares {flag!r}, no dependency string "
                f"references it, and no profile file describes it"
            ),
            packages=(),
            unreadable=unreadable,
        )
    reason = None
    if not entries:
        reason = (
            f"the flag {flag!r} exists, but no package declares it and no "
            "dependency string references it"
        )
    return FlagPackagesResult(
        status=UseFlagStatus.FOUND,
        flag=flag,
        reason=reason,
        packages=entries,
        unreadable=unreadable,
    )


def list_flag_names(
    *,
    progress: Callable[[int, int], None] | None = None,
    should_abort: Callable[[], bool] | None = None,
) -> FlagNamesResult:
    """List every flag name known from the profile files or declared in the tree.

    The result is the union of the documented flags (every repository's
    ``profiles/use.desc`` and ``profiles/desc/*.desc``) and the tree flags
    (every version's declared flags across all repositories) — the union
    the spec requires, because 4,908 tree flags are documented nowhere and
    68 documented flags are absent from the tree (verified on the target
    host). The IUSE scan runs under the lock; the profile reads are plain
    I/O outside it.

    Args:
        progress: Called periodically as ``(done, total)`` while the scan runs.
        should_abort: Polled periodically; when true the scan stops early.

    Returns:
        The :class:`FlagNamesResult` with the full sorted union.

    Raises:
        Exception: A failure inside Portage itself propagates unchanged.
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        portdb = _build_portdb(settings)
        records, _unreadable = _scan_tree(
            list(portdb.cpv_all()),
            keys=("IUSE",),
            aux_get=_build_aux_get(portdb),
            progress=progress,
            should_abort=should_abort,
        )
        porttrees = tuple(portdb.porttrees)
        repo_names = {path: portdb.getRepositoryName(path) for path in porttrees}
    described = _scan_profile_descriptions(porttrees, repo_names)
    return _assemble_flag_names(records=records, described=described)


def _assemble_flag_names(
    *,
    records: tuple[_ScannedCpv, ...],
    described: _ProfileDescriptions,
) -> FlagNamesResult:
    """Assemble the flag-name listing: documented flags union tree flags."""
    tree_flags = {token for rec in records for token in _strip_use_defaults(rec.iuse.split())}
    return FlagNamesResult(
        status=UseFlagStatus.FOUND,
        flags=tuple(sorted(described.by_flag.keys() | tree_flags)),
        reason=None,
    )


def list_use_expands() -> UseExpandResult:
    """List every USE_EXPAND variable with its documented values.

    The values and their descriptions come from the repositories'
    ``profiles/desc/<variable>.desc`` files; a variable no repository
    documents is reported with an empty value list. The host-enabled state
    of each value is read from the effective USE setting. The listing is
    bounded (the variables the configuration knows) and needs no tree scan.

    Returns:
        The :class:`UseExpandResult`.

    Raises:
        Exception: A failure inside Portage itself propagates unchanged.
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        portdb = _build_portdb(settings)
        variables = tuple(str(settings["USE_EXPAND"]).split())
        use_set = frozenset(str(settings["USE"]).split())
        porttrees = tuple(portdb.porttrees)
        repo_names = {path: portdb.getRepositoryName(path) for path in porttrees}
    described = _scan_profile_descriptions(porttrees, repo_names)
    return _assemble_expands(variables=variables, use_set=use_set, described=described)


def _assemble_expands(
    *,
    variables: tuple[str, ...],
    use_set: frozenset[str],
    described: _ProfileDescriptions,
) -> UseExpandResult:
    """Assemble the USE_EXPAND listing from injected plain values.

    Values come from the description files only; when several repositories
    document the same value, the first in configuration order wins (the
    listing is a directory, not a disagreement report — tiering belongs to
    the metadata tool). A variable nothing documents is reported with an
    empty value list, never omitted (spec).
    """
    entries: list[UseExpandEntry] = []
    for variable in sorted(variables):
        stem = variable.lower()
        values_map = described.expand_values.get(stem, {})
        values = tuple(
            UseExpandValue(
                value=value,
                flag=f"{stem}_{value}",
                description=pairs[0][1],
                enabled_on_host=f"{stem}_{value}" in use_set,
            )
            for value, pairs in sorted(values_map.items())
        )
        entries.append(UseExpandEntry(variable=variable, values=values))
    return UseExpandResult(
        status=UseFlagStatus.FOUND,
        expands=tuple(entries),
        reason=None,
    )


def is_valid_atom(atom: str) -> bool:
    """Whether *atom* is an atom Portage accepts (query-conventions grammar).

    The accepted subset is exactly what ``portage.dep.Atom`` validates:
    ``category/package``, ``=category/package-version`` with a version glob
    after a digit, operator forms, slot suffixes, and USE-dependency
    suffixes. Name globs (``category/*``) and bare category names are
    rejected — ``Atom`` refuses both, while ``xmatch`` would silently match
    nothing, so validation goes through ``Atom`` (verified on the target
    host).

    Args:
        atom: The string to validate.

    Returns:
        ``True`` when Portage accepts the atom as valid.
    """
    with _PORTAGE_LOCK:
        return _build_atom_validator()(atom)


def _invalid_atom_reason(atom: str) -> str:
    """The refusal reason for an atom Portage rejects (query-conventions).

    The reason names the accepted forms — the wording the manual prompts
    and the build-diagnostics tool already use, so every refusal speaks
    alike.
    """
    return (
        f"{atom!r} is not a valid package atom — the accepted forms are "
        "category/package, =category/package-version, operator forms, slot "
        "suffixes, and USE-dependency suffixes (query conventions)"
    )


def get_distdir() -> str:
    """The host's DISTDIR — where Portage keeps downloaded distfiles.

    One ``portage.config`` under the lock, the same snapshot the
    inspection tools build: the value comes from the host's effective
    Portage configuration, never from a hardcoded path — the development
    host itself runs a non-default DISTDIR (``/storage/ceph/gentoo/distfiles``
    in make.conf), which is the evidence that hardcoding would be wrong
    (add-source-extraction task 1.1).

    Returns:
        The DISTDIR as an absolute path string.

    Raises:
        RuntimeError: If the configuration carries no usable DISTDIR —
            Portage always defines one, so this is a broken environment,
            and the failure propagates unchanged like every other
            inside-Portage failure the facade documents.
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        value = settings.get("DISTDIR")
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError(f"the Portage configuration carries no usable DISTDIR (got {value!r})")
    return value


def get_tmpdir() -> str:
    """The host's PORTAGE_TMPDIR — where Portage keeps the build directories.

    The same snapshot-and-read pattern as :func:`get_distdir`, and for the
    same reason: the host runs a non-default temporary directory
    (``/storage/hdd/tmp`` in make.conf), so the work-directory map of the
    installation diagnostics must resolve it from the effective
    configuration, never from a hardcoded ``/var/tmp`` (design decision of
    ``add-package-installation``; trap 53 verified the layout beneath it).

    Returns:
        The PORTAGE_TMPDIR as an absolute path string.

    Raises:
        RuntimeError: If the configuration carries no usable PORTAGE_TMPDIR —
            Portage always defines one, so this is a broken environment.
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        value = settings.get("PORTAGE_TMPDIR")
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError(
            f"the Portage configuration carries no usable PORTAGE_TMPDIR (got {value!r})"
        )
    return value


def get_emerge_log_dir() -> str:
    """The directory emerge writes its log to — never a hardcoded guess.

    The same snapshot-and-read pattern as :func:`get_distdir`, with one
    difference: ``EMERGE_LOG_DIR`` is a legitimately optional setting, so
    an absent value falls back to Portage's own default — ``<BROOT>/var/log``
    — resolved exactly the way ``_emerge.actions`` resolves it before it
    enables the log. The package-history tools read the log through this
    resolution (design decision 5 of ``add-package-history``); genlop
    resolves the same setting through ``portageq``, here it stays in-process.

    Returns:
        The emerge-log directory as an absolute path string.
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        value = settings.get("EMERGE_LOG_DIR")
        broot = settings.get("BROOT") or ""
    if isinstance(value, str) and value.strip():
        return value
    return os.path.join(os.sep, str(broot).lstrip(os.sep), "var", "log")


def get_emerge_default_opts() -> str | None:
    """The host's ``EMERGE_DEFAULT_OPTS``, verbatim, or ``None`` when unset.

    The pre-launch jobs gate of ``add-package-installation`` reads the
    option through here: the value the daemon's own ``emerge`` spawns will
    inherit, so the gate must judge exactly this string. Read with
    ``settings.get`` — the ``settings["EMERGE_DEFAULT_OPTS"]`` form raises
    ``NameError`` when the host does not carry the key (the traps page's
    ``EMERGE_DEFAULT_OPTS`` note), and a missing key is the common case,
    not an error.

    Returns:
        The option's value as the configuration carries it, or ``None``
        when no configuration sets it.
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        value = settings.get("EMERGE_DEFAULT_OPTS")
    if not isinstance(value, str) or not value.strip():
        return None
    return value


@dataclass(frozen=True, slots=True)
class UpstreamRemoteId:
    """One ``<upstream><remote-id>`` entry of a metadata.xml (GLEP 56).

    Attributes:
        type: The entry's ``type`` attribute (``github``, ``gitlab``,
            ``sourceforge``, ``cpe``, …), verbatim — an unknown type is
            reported, never dropped.
        value: The entry's text: a ``user/repo``-style id, a project
            name, or a URL, exactly as recorded.
    """

    type: str
    value: str


@dataclass(frozen=True, slots=True)
class PackageMetadata:
    """The documentation-relevant facts of one package's metadata.xml.

    Attributes:
        path: The file the facts were read from.
        remote_ids: Every ``<upstream><remote-id>`` entry, in document
            order.
        has_longdescription: Whether the file carries a
            ``<longdescription>`` — the map reports the pointer to the
            file; the reader serves its content, so the fact is a
            boolean, never the text (design decision 2 of
            add-package-documentation).
        maintainers: The maintainer e-mail addresses, sorted and
            de-duplicated.
    """

    path: str
    remote_ids: tuple[UpstreamRemoteId, ...]
    has_longdescription: bool
    maintainers: tuple[str, ...]


def read_package_metadata(path: str) -> PackageMetadata | None:
    """Read the metadata-relevant facts of one package's metadata.xml.

    A pure stdlib ElementTree read — no Portage import, no lock: the
    caller resolves the path (the repository's ``<cat>/<pkg>/metadata.xml``)
    and decides what a ``None`` means. ``None`` says the file is absent,
    which is normal — a package without metadata.xml is the majority, not
    an error. Unparseable XML yields empty facts rather than a crash:
    the map still points at the file, and the reader serves its raw text.

    Args:
        path: The metadata.xml path to read.

    Returns:
        The :class:`PackageMetadata`, or ``None`` when the file does not
        exist.
    """
    import xml.etree.ElementTree as etree

    try:
        tree = etree.parse(path)
    except FileNotFoundError:
        return None
    except (OSError, SyntaxError, ValueError):
        return PackageMetadata(path=path, remote_ids=(), has_longdescription=False, maintainers=())
    root = tree.getroot()
    remote_ids = tuple(
        UpstreamRemoteId(type=str(el.get("type") or ""), value=(el.text or "").strip())
        for el in root.iter("remote-id")
        if (el.text or "").strip()
    )
    maintainers = tuple(
        sorted({(el.text or "").strip() for el in root.iter("email") if (el.text or "").strip()})
    )
    has_longdescription = any(True for _ in root.iter("longdescription"))
    return PackageMetadata(
        path=path,
        remote_ids=remote_ids,
        has_longdescription=has_longdescription,
        maintainers=maintainers,
    )


@dataclass(frozen=True, slots=True)
class EbuildLocation:
    """Where one tree version's ebuild lives.

    Attributes:
        cpv: The version the facts belong to.
        ebuild: The repository ebuild's path, or ``None`` when no
            configured repository carries the version.
        repo_location: The carrying repository's location, or ``None``
            with the ebuild — the map derives the package's ``files/``
            directory and the repository ChangeLog from it.
    """

    cpv: str
    ebuild: str | None
    repo_location: str | None


def split_cpv(cpv: str) -> tuple[str, str, str, str]:
    """Split a full CPV into ``(category, package, version, revision)``.

    ``catpkgsplit`` is the only correct splitter — package names carry
    hyphens and revisions carry one — and the map needs the pieces to
    name the package's doc-directory family and its vdb ebuild. One
    brief locked phase; the result is a plain tuple, no Portage object
    crosses the boundary (ADR 0003).

    Args:
        cpv: A full ``category/package-version[-rN]`` identifier.

    Returns:
        The four parts; ``revision`` is ``"r0"`` for the implicit one.
    """
    with _PORTAGE_LOCK:
        from portage.versions import catpkgsplit

        cat, pkg, ver, rev = catpkgsplit(cpv)
        return cat, pkg, ver, rev


def locate_ebuilds(cpvs: Sequence[str]) -> tuple[EbuildLocation, ...]:
    """Locate each version's ebuild and its repository, in one locked phase.

    ``portdb.findname2`` is Portage's own resolver: the ebuild it returns
    is the highest-priority copy's — the same resolution the inspection
    metadata describes — so the map never re-derives it from repository
    lists. A version no repository carries gets ``None`` facts, reported
    as such, never dropped (spec: the result accounts for every version).

    Args:
        cpvs: Full CPVs, in the order the caller wants them reported.

    Returns:
        One :class:`EbuildLocation` per input CPV, in input order.
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        portdb = _build_portdb(settings)
        locations: list[EbuildLocation] = []
        for cpv in cpvs:
            try:
                ebuild, repo_path = portdb.findname2(cpv)
            except Exception as exc:  # an unresolvable CPV must not fail the whole map
                warn_if_drift(exc, "portage_read.locate_ebuilds/findname2")
                ebuild, repo_path = None, None
            locations.append(
                EbuildLocation(
                    cpv=cpv,
                    ebuild=str(ebuild) if ebuild else None,
                    repo_location=str(repo_path) if repo_path else None,
                )
            )
    return tuple(locations)


def repository_paths() -> tuple[str, ...]:
    """The configured repository paths — the startup warm-up's input.

    Brief Portage access under the lock, called once when the daemon
    starts (design decision 12 of ``add-use-flags``); the warm-up then
    plain-reads the metadata files itself, so the lock is held only for
    the path resolution and never for the reading.
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        portdb = _build_portdb(settings)
        return tuple(portdb.porttrees)


# --- The USE-flag core: Portage wiring -------------------------------------------


_SCAN_KEYS: tuple[str, ...] = ("IUSE", "BDEPEND", "DEPEND", "RDEPEND", "PDEPEND", "IDEPEND")
"""The aux keys one scan reads per version: the declared dimension plus all
five dependency types (design decision 6 — one metadata-file read per
version covers both dimensions)."""

_PROGRESS_EVERY = 500
"""How often the scan calls ``progress`` and polls ``should_abort``."""

_REPO_NON_CATEGORY_DIRS = frozenset({"metadata", "profiles"})
"""Repository-root directories that never hold packages."""

_UNREADABLE_REASON = (
    "portage could not read this version's metadata — the ebuild is broken "
    "(its metadata phase fails) or missing from the repository"
)

#: A USE-dependency segment: the bracketed flag list of a ``pkg[flag]`` dep.
_USEDEN_SEGMENT = re.compile(r"\[([^\]]*)\]")


@functools.cache
def _conditional_pattern(flag: str) -> re.Pattern[str]:
    """The token pattern for one flag's ``flag?`` conditional.

    The lookbehind excludes word characters, ``+``, ``@``, and ``-`` so a
    flag is matched only as a whole token: ``ssl?`` matches, ``myssl?`` and
    ``abi-ssl?`` do not (a longer flag name ending in the queried one is a
    different token). In dependency grammar ``?`` occurs only in conditionals,
    so the pattern has no realistic false positives (design decision 6).
    """
    return re.compile(r"(?<![\w+@-])" + re.escape(flag) + r"\s*\?")


def _build_aux_get(portdb: Any) -> Callable[[str, tuple[str, ...]], list[str] | None]:
    """Wrap ``portdb.aux_get`` so unreadable metadata becomes ``None``.

    Trap 8: ``aux_get`` raises ``PortageKeyError`` when the ebuild is
    missing or its metadata phase fails (broken ebuild — the fallback
    sources the ebuild and an eclass may die), and ``CorruptionKeyError``
    on a corrupt cache entry. The scan turns both into ``unreadable``
    entries instead of failing the call (design decision 2).
    """
    from portage.exception import CorruptionKeyError, PortageKeyError

    def aux_get(cpv: str, keys: tuple[str, ...]) -> list[str] | None:
        try:
            return list(portdb.aux_get(cpv, keys))
        except (PortageKeyError, CorruptionKeyError):
            return None

    return aux_get


def _build_repo_of(portdb: Any) -> Callable[[str], str | None]:
    """Bind the CPV → repository-name lookup for this call's tree.

    ``findname2`` resolves a CPV to its ebuild path and repository path —
    the winning repository for duplicated CPVs (design decision 8) — and
    ``getRepositoryName`` names it. An unresolvable CPV yields ``None``
    rather than failing the scan.
    """

    def repo_of(cpv: str) -> str | None:
        try:
            _ebuild, repo_path = portdb.findname2(cpv)
        except Exception as exc:  # an unresolvable CPV must not fail the whole scan
            warn_if_drift(exc, "portage_read._build_repo_of/findname2")
            return None
        if not repo_path:
            return None
        try:
            return str(portdb.getRepositoryName(repo_path))
        except Exception as exc:
            warn_if_drift(exc, "portage_read._build_repo_of/getRepositoryName")
            return None

    return repo_of


def _build_cpv_split() -> Callable[[str], tuple[str, str]]:
    """Bind the mechanical CPV → (category/package, version) split.

    ``catpkgsplit`` is the only correct splitter: package names may contain
    hyphens and revisions carry one (``mg-1.0-r1`` splits at the *first*
    post-name hyphen pair, not the last). The version is reassembled with
    its revision unless the revision is the implicit ``r0``.
    """
    from portage.versions import catpkgsplit

    def split(cpv: str) -> tuple[str, str]:
        cat, pkg, ver, rev = catpkgsplit(cpv)
        return f"{cat}/{pkg}", ver if rev == "r0" else f"{ver}-{rev}"

    return split


def _build_metadata_reader() -> Callable[[str], dict[str, dict[str | None, str]]]:
    """Bind the package-metadata.xml reader.

    ``portage.xml.metadata.parse_metadata_use`` is Portage's public parser
    for the GLEP 56 ``<use>`` section: it returns ``{flag: {restrict:
    description}}`` with descriptions ordered by language preference. A
    missing or unparseable file yields an empty dict — a package without
    metadata.xml is normal, not an error. Portage's own parser uses the
    stdlib ``xml.etree.ElementTree``, so this reader does too (lxml is only
    a transitive portage dependency and carries no stubs).
    """
    import xml.etree.ElementTree as etree

    from portage.xml.metadata import parse_metadata_use

    def read(path: str) -> dict[str, dict[str | None, str]]:
        try:
            tree = etree.parse(path)
        except (OSError, SyntaxError, ValueError):
            # ParseError is a SyntaxError subclass; a missing file or a
            # malformed XML both mean "no descriptions from this package".
            return {}
        result: dict[str, dict[str | None, str]] = parse_metadata_use(tree)
        return result

    return read


def _build_atom_validator() -> Callable[[str], bool]:
    """Bind the atom validator to ``portage.dep.Atom``.

    ``Atom`` refuses exactly the forms query-conventions rejects (name
    globs, bare category names); the exception type varies across Portage
    versions, so any failure counts as invalid.
    """
    from portage.dep import Atom

    def validate(atom: str) -> bool:
        try:
            Atom(atom)
        except Exception as exc:
            # Any failure counts as invalid — but a drift exception leaves
            # a trace in the journal instead of vanishing into "invalid".
            warn_if_drift(exc, "portage_read._build_atom_validator/Atom")
            return False
        return True

    return validate


def build_atom_matcher(atom: str) -> Callable[[str], bool] | None:
    """A CPV matcher for one validated atom — the history tools' filter.

    Parses *atom* once and tests each candidate CPV through Portage's own
    matching (``Atom.match``): operator forms, revisions, and bare CPVs
    match as Portage says, and slot and USE suffixes are ignored — the
    semantics the package-history spec states, since log CPVs carry no
    slot (verified against the target host: ``:0/3`` and ``[ssl]`` suffixes
    match bare CPVs through ``Atom.match``). The matcher is pure — no tree
    and no database is touched — so history entries for packages no tree
    carries still filter correctly, which ``portdb.xmatch`` cannot do.

    Unlike :func:`installed_matches`, this is deliberately not slot-aware:
    the history grammar accepts slot suffixes and ignores them when
    matching, and there is no slot to be aware of on a log line.

    Args:
        atom: The atom to match candidate CPVs against — validated by the
            caller through :func:`is_valid_atom`.

    Returns:
        A callable testing one CPV string, or ``None`` when Portage cannot
        parse *atom* — after validation that means API drift, and
        ``warn_if_drift`` has recorded it.
    """
    from portage.dep import Atom

    try:
        parsed = Atom(atom)
    except Exception as exc:
        warn_if_drift(exc, "portage_read.build_atom_matcher/Atom")
        return None

    def matches(cpv: str) -> bool:
        try:
            return bool(parsed.match(cpv))
        except Exception:
            # A malformed CPV from a log line matches nothing — honest,
            # and one bad line never fails the whole call.
            return False

    return matches


# --- The USE-flag core: the testable core, no Portage import --------------------


@dataclass(frozen=True, slots=True)
class _ScannedCpv:
    """One version's contribution to a scan.

    Attributes:
        cpv: The version as the tree lists it.
        iuse: The raw ``IUSE`` string (empty for scans that did not read it).
        deps: The ``(key, raw)`` pairs for the dependency dimensions read,
            empty for IUSE-only scans.
    """

    cpv: str
    iuse: str
    deps: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class _HostState:
    """The host's USE-related configuration as plain values.

    Attributes:
        use: The effective USE setting, split.
        forced: The flags host configuration forces.
        masked: The flags host configuration masks.
        use_expand: The USE_EXPAND variable names.
    """

    use: frozenset[str]
    forced: frozenset[str]
    masked: frozenset[str]
    use_expand: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _ProfileDescriptions:
    """What the repositories' profile description files record.

    Attributes:
        by_flag: flag → ((repository, text), ...) for every flag described
            in any ``use.desc`` or ``desc/*.desc`` file, in repository
            order.
        expand_values: description-file stem (``python_targets``) →
            value → ((repository, text), ...) for documented USE_EXPAND
            values.
    """

    by_flag: dict[str, tuple[tuple[str, str], ...]]
    expand_values: dict[str, dict[str, tuple[tuple[str, str], ...]]]


def _host_state(settings: Any) -> _HostState:
    """Extract the host's USE-related configuration as plain values."""
    return _HostState(
        use=frozenset(str(settings["USE"]).split()),
        forced=frozenset(str(item) for item in settings.useforce),
        masked=frozenset(str(item) for item in settings.usemask),
        use_expand=tuple(str(settings["USE_EXPAND"]).split()),
    )


def _scan_tree(
    cpvs: Sequence[str],
    *,
    keys: tuple[str, ...],
    aux_get: Callable[[str, tuple[str, ...]], list[str] | None],
    progress: Callable[[int, int], None] | None = None,
    should_abort: Callable[[], bool] | None = None,
) -> tuple[tuple[_ScannedCpv, ...], tuple[UnreadablePackage, ...]]:
    """Read every considered version's keys, fault-tolerantly.

    Duplicate CPVs (the same version in several repositories — 211 exist on
    the target host) are deduplicated before reading; ``aux_get`` resolves
    a duplicated CPV to its winning repository anyway (design decision 8).
    A version whose metadata cannot be read becomes an ``unreadable`` entry
    instead of failing the scan. ``progress`` and ``should_abort`` are
    polled every :data:`_PROGRESS_EVERY` versions; an abort stops the scan
    and returns the partial result (design decision 13).
    """
    unique = list(dict.fromkeys(cpvs))
    total = len(unique)
    records: list[_ScannedCpv] = []
    unreadable: list[UnreadablePackage] = []
    dep_keys = keys[1:] if keys and keys[0] == "IUSE" else ()
    for index, cpv in enumerate(unique, 1):
        if should_abort is not None and should_abort():
            break
        values = aux_get(cpv, keys)
        if values is None:
            unreadable.append(UnreadablePackage(cpv=cpv, reason=_UNREADABLE_REASON))
        else:
            iuse = values[0] if keys and keys[0] == "IUSE" else ""
            deps = tuple(zip(dep_keys, values[1:])) if dep_keys else ()
            records.append(_ScannedCpv(cpv=cpv, iuse=iuse, deps=deps))
        if progress is not None and index % _PROGRESS_EVERY == 0:
            progress(index, total)
    if progress is not None:
        progress(total, total)
    return tuple(records), tuple(sorted(unreadable, key=lambda entry: entry.cpv))


def _references_flag(raw: str, flag: str) -> bool:
    """Whether one raw dependency string references *flag*.

    Two forms count (design decision 6): a ``flag?`` conditional — matched
    as a whole token by :func:`_conditional_pattern` — and a ``flag`` token
    inside a ``pkg[flag]`` USE-dependency, with the ``+``, ``-``, ``?``, and
    ``=`` modifiers stripped before comparison. In dependency grammar
    ``?`` and ``[`` occur only in conditionals and USE-dependencies, so the
    scan has no realistic false positives; the manner of the reference is
    deliberately not reported (spec: the manner is not part of the contract).
    """
    if _conditional_pattern(flag).search(raw):
        return True
    for segment in _USEDEN_SEGMENT.findall(raw):
        for token in re.split(r"[\s,]+", segment):
            if token.lstrip("+-").rstrip("?=") == flag:
                return True
    return False


def _group_flag_usage(
    records: Sequence[_ScannedCpv],
    unreadable: Sequence[UnreadablePackage],
    *,
    flag: str,
    repo_of: Callable[[str], str | None],
    split_cpv: Callable[[str], tuple[str, str]],
    cpv_sort_key: Any,
) -> tuple[FlagPackageEntry, ...]:
    """Group scanned versions by package and compute per-dimension coverage.

    A package appears when the flag is declared or referenced in at least
    one considered version. Coverage follows the granularity rule (design
    decision 9): every considered version satisfies a dimension and none
    was unreadable → ``all_versions``; otherwise the satisfying versions
    are listed explicitly. An unreadable version of the package blocks the
    ``all_versions`` claim for both dimensions. The entry's repository is
    the winning repository of the package's newest version.
    """
    by_cp: dict[str, list[_ScannedCpv]] = {}
    for rec in records:
        cp, _version = split_cpv(rec.cpv)
        by_cp.setdefault(cp, []).append(rec)
    unreadable_cps = {split_cpv(entry.cpv)[0] for entry in unreadable}
    entries: list[FlagPackageEntry] = []
    for cp in sorted(by_cp):
        recs = by_cp[cp]
        declared = [rec.cpv for rec in recs if flag in _strip_use_defaults(rec.iuse.split())]
        referenced = [
            rec.cpv for rec in recs if any(_references_flag(raw, flag) for _key, raw in rec.deps)
        ]
        if not declared and not referenced:
            continue
        blocked = cp in unreadable_cps
        newest = max(recs, key=cpv_sort_key)
        entries.append(
            FlagPackageEntry(
                package=cp,
                repository=repo_of(newest.cpv),
                declared=_coverage(declared, len(recs), blocked, split_cpv, cpv_sort_key),
                referenced=_coverage(referenced, len(recs), blocked, split_cpv, cpv_sort_key),
            )
        )
    return tuple(entries)


def _coverage(
    hits: Sequence[str],
    total: int,
    blocked: bool,
    split_cpv: Callable[[str], tuple[str, str]],
    cpv_sort_key: Any,
) -> VersionCoverage:
    """Build one dimension's coverage from its satisfying versions."""
    if not blocked and len(hits) == total and total > 0:
        return VersionCoverage(all_versions=True, versions=())
    versions = tuple(split_cpv(cpv)[1] for cpv in sorted(hits, key=cpv_sort_key))
    return VersionCoverage(all_versions=False, versions=versions)


def _read_desc_lines(path: str) -> list[tuple[str, str]]:
    """Parse ``flag - description`` lines from one description file.

    Comment lines and lines without the `` - `` separator are skipped; a
    missing file yields no lines (most overlays carry no description files
    at all). Text is stripped so whitespace-only differences between
    repositories do not count as disagreement.
    """
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return []
    pairs: list[tuple[str, str]] = []
    for line in lines:
        if line.startswith("#"):
            continue
        fields = line.split(" - ", 1)
        if len(fields) != 2:
            continue
        pairs.append((fields[0].strip(), fields[1].strip()))
    return pairs


def _scan_profile_descriptions(
    porttrees: Sequence[str],
    repo_names: Mapping[str, str],
) -> _ProfileDescriptions:
    """Read every repository's ``use.desc`` and ``desc/*.desc`` files.

    The result keeps every (repository, text) pair per flag, so the caller
    can tier them (design decision 4): agreement across repositories is the
    global description, disagreement produces per-repository entries.
    ``desc/<stem>.desc`` files additionally feed the USE_EXPAND value
    mapping: a line ``value - text`` in ``python_targets.desc`` documents
    the flag ``python_targets_value``.
    """
    by_flag: dict[str, list[tuple[str, str]]] = {}
    expand_values: dict[str, dict[str, list[tuple[str, str]]]] = {}
    for repo in porttrees:
        repo_name = repo_names.get(repo, os.path.basename(repo))
        profiles = os.path.join(repo, "profiles")
        for name, text in _read_desc_lines(os.path.join(profiles, "use.desc")):
            by_flag.setdefault(name, []).append((repo_name, text))
        desc_dir = os.path.join(profiles, "desc")
        try:
            names = sorted(os.listdir(desc_dir))
        except OSError:
            names = []
        for name in names:
            if not name.endswith(".desc"):
                continue
            stem = name[: -len(".desc")]
            values = expand_values.setdefault(stem, {})
            for value, text in _read_desc_lines(os.path.join(desc_dir, name)):
                by_flag.setdefault(f"{stem}_{value}", []).append((repo_name, text))
                values.setdefault(value, []).append((repo_name, text))
    return _ProfileDescriptions(
        by_flag={flag: tuple(pairs) for flag, pairs in by_flag.items()},
        expand_values={
            stem: {value: tuple(pairs) for value, pairs in values.items()}
            for stem, values in expand_values.items()
        },
    )


def _scan_package_descriptions(
    porttrees: Sequence[str],
    repo_names: Mapping[str, str],
    flag: str,
    reader: Callable[[str], dict[str, dict[str | None, str]]],
    *,
    progress: Callable[[int, int], None] | None = None,
    should_abort: Callable[[], bool] | None = None,
) -> tuple[PackageFlagDescription, ...]:
    """Walk every package's ``metadata.xml`` for its own description of *flag*.

    Plain file I/O — no Portage state, no lock. Every package whose
    ``<use>`` section describes the flag is reported with its repository,
    text, and ``restrict`` (design decision 4: all of them, without
    comparison to the other tiers). A package without a metadata.xml is
    normal and simply carries no description. When several repositories
    provide the same package, each contributes its own entry — nothing is
    hidden.
    """
    candidates: list[tuple[str, str]] = []
    for repo in porttrees:
        repo_name = repo_names.get(repo, os.path.basename(repo))
        try:
            with os.scandir(repo) as entries:
                categories = sorted(
                    entry.path
                    for entry in entries
                    if entry.is_dir() and entry.name not in _REPO_NON_CATEGORY_DIRS
                )
        except OSError:
            continue
        for category in categories:
            try:
                with os.scandir(category) as entries:
                    packages = sorted(entry.path for entry in entries if entry.is_dir())
            except OSError:
                continue
            candidates.extend((repo_name, pkg) for pkg in packages)
    total = len(candidates)
    found: list[PackageFlagDescription] = []
    for done, (repo_name, pkg_dir) in enumerate(candidates, 1):
        if should_abort is not None and should_abort():
            break
        if progress is not None and done % _PROGRESS_EVERY == 0:
            progress(done, total)
        uselist = reader(os.path.join(pkg_dir, "metadata.xml"))
        hits = uselist.get(flag)
        if hits:
            restrict, text = next(iter(hits.items()))
            category = os.path.basename(os.path.dirname(pkg_dir))
            found.append(
                PackageFlagDescription(
                    package=f"{category}/{os.path.basename(pkg_dir)}",
                    repository=repo_name,
                    description=text,
                    restrict=restrict,
                )
            )
    if progress is not None:
        progress(total, total)
    return tuple(found)


def _flag_tiers(
    flag: str,
    described: _ProfileDescriptions,
) -> tuple[str | None, tuple[RepositoryFlagDescription, ...]]:
    """Tier the profile descriptions of one flag (design decision 4).

    All repositories agreeing (or a single definer) yields the global
    description; disagreement yields per-repository entries and no global
    text — which repository "wins" is not the tool's call to make.
    """
    pairs = described.by_flag.get(flag, ())
    if not pairs:
        return None, ()
    if len({text for _repo, text in pairs}) == 1:
        return pairs[0][1], ()
    return None, tuple(
        RepositoryFlagDescription(repository=repo, description=text) for repo, text in pairs
    )


def _expand_of(
    flag: str,
    described: _ProfileDescriptions,
    use_expand: Sequence[str],
) -> str | None:
    """The USE_EXPAND variable *flag* is a documented value of, or ``None``.

    Membership is precise — the flag must be a documented value of the
    variable — so a package-local flag that merely starts with some
    variable's lowercase name is not misattributed.
    """
    for variable in use_expand:
        stem = variable.lower()
        if any(flag == f"{stem}_{value}" for value in described.expand_values.get(stem, {})):
            return variable
    return None


# --- Package search: types ---------------------------------------------------------


class SearchStatus(StrEnum):
    """The outcome of one package search.

    The facade only ever answers ``found`` — a pattern that matches nothing
    is a successful empty result (spec: empty is never an error), and a
    pattern that cannot compile never reaches the scan: the handler layer
    shapes ``invalid_pattern`` from the query-conventions grammar, the
    ``UseFlagStatus`` precedent. ``invalid_scope`` follows the same
    precedent: the scope grammar is a request-convention concern the
    handler owns, so the facade never produces it.
    """

    FOUND = "found"
    INVALID_PATTERN = "invalid_pattern"
    INVALID_SCOPE = "invalid_scope"


@dataclass(frozen=True, slots=True)
class SearchMatch:
    """One (repository, package) pair matching a search pattern.

    The pair — not the package — is the result unit (design decision 1):
    a package present in several repositories yields one entry per
    repository whose copy matches.

    Attributes:
        repository: The configured repository providing the matching copy,
            by its repository name.
        package: The ``category/package`` atom of the matching copy,
            without a version.
    """

    repository: str
    package: str


@dataclass(frozen=True, slots=True)
class SearchUnreadable:
    """One version whose metadata Portage could not read during a search.

    The repository is carried because the scan is per-repository: a broken
    ebuild in one repository says nothing about the same package's copy in
    another.

    Attributes:
        repository: The repository whose copy of the package carries the
            unreadable version.
        cpv: The unreadable ``category/package-version``.
        reason: Why the metadata could not be read.
    """

    repository: str
    cpv: str
    reason: str


@dataclass(frozen=True, slots=True)
class SearchResult:
    """The outcome of one package search.

    ``FOUND`` carries every matching (repository, package) pair, ordered by
    (package, repository), plus the unreadable versions encountered; a
    pattern that matches nothing is a ``FOUND`` result with an empty match
    list and a reason (spec: empty is never an error).

    Attributes:
        status: What happened.
        matches: Every matching pair, sorted by (package, repository).
        unreadable: The versions whose metadata could not be read, sorted
            by (cpv, repository) — surfaced, never silently dropped.
        reason: The explanation for a ``FOUND`` result with no matches;
            ``None`` when at least one pair matched.
        tree_cps: Every ``category/package`` the scan enumerated across the
            configured repositories, members of any filter included — the
            set the set scope intersects with its members to find the
            members the tree does not carry (design decision 3 of
            ``extend-package-search-to-sets``). Empty only for results that
            did not come from a tree scan.
    """

    status: SearchStatus
    matches: tuple[SearchMatch, ...]
    unreadable: tuple[SearchUnreadable, ...]
    reason: str | None
    tree_cps: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class InstalledSearchMatch:
    """One installed package matching a search — the ``installed`` and
    ``orphans`` result unit (design decision 5 of ``extend-package-search-to-installed``).

    The vdb attributes no repository to an installed package, so the package
    is the honest unit; ``versions`` carries what the installed database
    knows about it.

    Attributes:
        package: The ``category/package`` atom of the installed package.
        versions: The reported versions as full CPVs, ordered by Gentoo
            version semantics, oldest first — every installed version for
            the ``installed`` scope, exactly the orphan versions for the
            ``orphans`` scope.
    """

    package: str
    versions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class InstalledSearchResult:
    """The outcome of one installed-database search (``installed`` or
    ``orphans`` scope).

    ``FOUND`` carries every matching installed package, ordered by package
    atom, plus the unreadable versions encountered; an empty result is a
    ``FOUND`` result with a reason (spec: empty is never an error). The
    unreadable entries reuse :class:`UnreadablePackage` — the installed
    scope has no repository to carry.

    Attributes:
        status: What happened.
        matches: Every matching package, sorted by package atom.
        unreadable: The versions whose metadata could not be read, sorted
            by CPV — surfaced, never silently dropped.
        reason: The explanation for a ``FOUND`` result with no matches;
            ``None`` when at least one package matched.
    """

    status: SearchStatus
    matches: tuple[InstalledSearchMatch, ...]
    unreadable: tuple[UnreadablePackage, ...]
    reason: str | None


# --- Package search: the scan core ------------------------------------------------


def _search_tree(
    pattern: re.Pattern[str] | None,
    *,
    porttrees: Sequence[str],
    repo_names: Mapping[str, str],
    cp_all: Callable[[str], Sequence[str]],
    cp_list: Callable[[str, str], Sequence[str]],
    read_description: Callable[[str, str], list[str] | None],
    member_filter: frozenset[str] | None = None,
    progress: Callable[[int, int], None] | None = None,
    should_abort: Callable[[], bool] | None = None,
) -> SearchResult:
    """Match one compiled pattern against every repository's copies, or —
    with ``pattern=None`` — list every repository's copies.

    Each configured repository is walked on its own (design decision 2):
    its CPs through ``cp_all``, its versions through ``cp_list``, and each
    version's ``DESCRIPTION`` through the fault-tolerant reader. CPVs are
    never deduplicated across repositories — the ``(repository, package)``
    pair is the result unit (design decision 1), so trap 10's resolution
    is deliberately not applied here.

    A pair matches when the pattern matches its atom ``category/package``
    or the ``DESCRIPTION`` of any of that repository's versions. Copies
    are evaluated independently: a description matching in one repository
    does not report another repository's copy of the same package. A
    version whose metadata cannot be read becomes an ``unreadable`` entry
    carrying its repository, never a silently dropped one, and a name
    match never depends on readable metadata. ``progress`` and
    ``should_abort`` are polled every ``_PROGRESS_EVERY`` versions; an
    abort stops the scan and returns the partial result — the pair being
    processed when the abort arrives is not reported, exactly like the
    pairs after it.

    ``member_filter`` restricts the scan to a set of ``category/package``
    atoms (the set scope, design decision 2 of
    ``extend-package-search-to-sets``): a pair whose package is not in the
    filter is skipped at enumeration, so ``cp_list`` and the description
    reads never run for it. The scan reports every CP it enumerated —
    filtered or not — through ``SearchResult.tree_cps``, so the caller can
    find the members the tree does not carry.

    With ``pattern=None`` no description is read (design decision 4 of
    ``extend-package-search-to-installed``): every pair with at least one
    version is reported and ``unreadable`` stays empty.
    """
    # Phase 1: enumerate the work list, so the progress total is known
    # before the first metadata read.
    work: dict[tuple[str, str], list[str]] = {}
    tree_cps: set[str] = set()
    total = 0
    for repo_path in porttrees:
        for cp in cp_all(repo_path):
            tree_cps.add(cp)
            if member_filter is not None and cp not in member_filter:
                continue
            cpvs = list(cp_list(repo_path, cp))
            if cpvs:
                work[(repo_path, cp)] = cpvs
                total += len(cpvs)

    matches: list[SearchMatch] = []
    unreadable: list[SearchUnreadable] = []

    if pattern is None:
        # List-all: report every pair with at least one version, no
        # description reads, so ``unreadable`` stays empty.
        for repo_path, cp in work:
            if should_abort is not None and should_abort():
                break
            repo_name = repo_names.get(repo_path, os.path.basename(repo_path))
            matches.append(SearchMatch(repository=repo_name, package=cp))
        if progress is not None:
            progress(len(work), len(work))
    else:
        # Phase 2: read every version's description and evaluate each pair.
        done = 0
        aborted = False
        for (repo_path, cp), cpvs in work.items():
            if aborted:
                break
            repo_name = repo_names.get(repo_path, os.path.basename(repo_path))
            matched = pattern.search(cp) is not None
            for cpv in cpvs:
                if should_abort is not None and should_abort():
                    aborted = True
                    break
                values = read_description(repo_path, cpv)
                done += 1
                if values is None:
                    unreadable.append(
                        SearchUnreadable(repository=repo_name, cpv=cpv, reason=_UNREADABLE_REASON)
                    )
                elif not matched and pattern.search(values[0]):
                    matched = True
                if progress is not None and done % _PROGRESS_EVERY == 0:
                    progress(done, total)
            if matched and not aborted:
                matches.append(SearchMatch(repository=repo_name, package=cp))
        if progress is not None:
            progress(total, total)

    reason = None
    if not matches:
        if pattern is None:
            reason = "the configured repositories carry no packages"
        else:
            reason = (
                "no package atom and no version description in the configured "
                f"repositories matches {pattern.pattern!r}"
            )
    return SearchResult(
        status=SearchStatus.FOUND,
        matches=tuple(sorted(matches, key=lambda match: (match.package, match.repository))),
        unreadable=tuple(sorted(unreadable, key=lambda entry: (entry.cpv, entry.repository))),
        reason=reason,
        tree_cps=frozenset(tree_cps),
    )


# --- Installed/orphans search: the scan core -------------------------------------------


def _scan_vdb_packages(
    pattern: re.Pattern[str] | None,
    *,
    candidate_cpvs: Sequence[str],
    read_description: Callable[[str], list[str] | None],
    split_cpv: Callable[[str], tuple[str, str]],
    cpv_sort_key: Any,
    no_match_reason: str,
    progress: Callable[[int, int], None] | None = None,
    should_abort: Callable[[], bool] | None = None,
) -> InstalledSearchResult:
    """Group candidate installed CPVs by package and match them.

    Shared by the ``installed`` and ``orphans`` scopes (design decisions 3
    and 5 of ``extend-package-search-to-installed``): the candidate CPVs
    differ — every installed version vs. only the orphan versions — but the
    grouping and the matching are identical. A package matches when the
    pattern hits its atom ``category/package`` or the ``DESCRIPTION`` of any
    of its candidate versions; a version whose metadata cannot be read
    becomes an ``unreadable`` entry, never a silently dropped one, and a name
    match never depends on readable metadata.

    With ``pattern=None`` (list-all) no description is read: every candidate
    package is reported and ``unreadable`` stays empty. ``progress`` and
    ``should_abort`` are polled every ``_PROGRESS_EVERY`` version reads; an
    abort stops the scan and returns the partial result — the package being
    processed when the abort arrives is not reported.
    """
    by_package: dict[str, list[str]] = {}
    for cpv in candidate_cpvs:
        package, _version = split_cpv(cpv)
        by_package.setdefault(package, []).append(cpv)
    total = len(candidate_cpvs)

    matches: list[InstalledSearchMatch] = []
    unreadable: list[UnreadablePackage] = []

    if pattern is None:
        # List-all: report every package, no description reads.
        for package in sorted(by_package):
            if should_abort is not None and should_abort():
                break
            versions = tuple(sorted(by_package[package], key=cpv_sort_key))
            matches.append(InstalledSearchMatch(package=package, versions=versions))
        if progress is not None:
            progress(total, total)
    else:
        done = 0
        aborted = False
        for package in sorted(by_package):
            if aborted:
                break
            versions = tuple(sorted(by_package[package], key=cpv_sort_key))
            matched = pattern.search(package) is not None
            for cpv in versions:
                if should_abort is not None and should_abort():
                    aborted = True
                    break
                values = read_description(cpv)
                done += 1
                if values is None:
                    unreadable.append(UnreadablePackage(cpv=cpv, reason=_UNREADABLE_REASON))
                elif not matched and pattern.search(values[0]):
                    matched = True
                if progress is not None and done % _PROGRESS_EVERY == 0:
                    progress(done, total)
            if matched and not aborted:
                matches.append(InstalledSearchMatch(package=package, versions=versions))
        if progress is not None:
            progress(total, total)

    reason = None
    if not matches:
        reason = no_match_reason
    return InstalledSearchResult(
        status=SearchStatus.FOUND,
        matches=tuple(matches),
        unreadable=tuple(sorted(unreadable, key=lambda entry: entry.cpv)),
        reason=reason,
    )


def _search_vdb(
    pattern: re.Pattern[str] | None,
    *,
    cpv_all: Callable[[], Sequence[str]],
    read_description: Callable[[str], list[str] | None],
    split_cpv: Callable[[str], tuple[str, str]],
    cpv_sort_key: Any,
    progress: Callable[[int, int], None] | None = None,
    should_abort: Callable[[], bool] | None = None,
) -> InstalledSearchResult:
    """The ``installed`` scope: match or list every installed package.

    The candidates are every CPV the installed database carries; a package's
    reported versions are all of its installed versions. The vdb is the
    authoritative record of what the system carries, so orphan packages
    (present in no tree) are reported here just like any other.
    """
    candidate = [str(cpv) for cpv in cpv_all()]
    if pattern is None:
        no_match_reason = "the installed database carries no packages"
    else:
        no_match_reason = (
            "no installed package atom and no installed version description "
            f"matches {pattern.pattern!r}"
        )
    return _scan_vdb_packages(
        pattern,
        candidate_cpvs=candidate,
        read_description=read_description,
        split_cpv=split_cpv,
        cpv_sort_key=cpv_sort_key,
        no_match_reason=no_match_reason,
        progress=progress,
        should_abort=should_abort,
    )


def _search_orphans(
    pattern: re.Pattern[str] | None,
    *,
    cpv_all: Callable[[], Sequence[str]],
    tree_cpvs: Container[str],
    read_description: Callable[[str], list[str] | None],
    split_cpv: Callable[[str], tuple[str, str]],
    cpv_sort_key: Any,
    progress: Callable[[int, int], None] | None = None,
    should_abort: Callable[[], bool] | None = None,
) -> InstalledSearchResult:
    """The ``orphans`` scope: match or list installed versions absent from
    every configured tree.

    The candidates are the installed CPVs minus the union of every
    repository's CPVs; a package is reported only when it has at least one
    orphan version, and its reported versions are exactly those orphan
    versions (design decision 3). Version-level granularity is the point: a
    package that is in a tree but carries an orphan version is an orphan,
    while a package whose every installed version is in a tree is not.
    """
    candidate = [str(cpv) for cpv in cpv_all() if str(cpv) not in tree_cpvs]
    if pattern is None:
        no_match_reason = "no installed package has a version absent from any configured tree"
    else:
        no_match_reason = (
            f"no orphan package atom and no orphan version description matches {pattern.pattern!r}"
        )
    return _scan_vdb_packages(
        pattern,
        candidate_cpvs=candidate,
        read_description=read_description,
        split_cpv=split_cpv,
        cpv_sort_key=cpv_sort_key,
        no_match_reason=no_match_reason,
        progress=progress,
        should_abort=should_abort,
    )


# --- Package search: the public entry point ------------------------------------------


def search_packages(
    pattern: re.Pattern[str] | None,
    *,
    member_filter: frozenset[str] | None = None,
    progress: Callable[[int, int], None] | None = None,
    should_abort: Callable[[], bool] | None = None,
) -> SearchResult:
    """Match one compiled pattern against the tree's package atoms and descriptions.

    With ``pattern=None`` the tree is listed instead: every (repository,
    package) pair is reported and no description is read (design decision 4
    of ``extend-package-search-to-installed``).

    Each configured repository is walked on its own and every
    (repository, package) pair is evaluated independently (design decision
    1): the pair matches when the pattern matches its ``category/package``
    atom or the ``DESCRIPTION`` of any of that repository's versions. A
    package present in several repositories is reported once per repository
    whose copy matches — trap 10's deduplication is deliberately not applied
    here. The call is read only: no package state changes and no database
    lock is held when it returns.

    ``member_filter`` restricts the scan to a set of ``category/package``
    atoms — the set scope (design decision 2 of
    ``extend-package-search-to-sets``): pairs outside the filter are skipped
    at enumeration, and the result's ``tree_cps`` carries every CP the scan
    saw so the caller can account for members the tree does not carry.

    Args:
        pattern: A compiled search pattern, or ``None`` to list every pair;
            the caller validated it — the handler layer shapes
            ``invalid_pattern`` from the query-conventions grammar, so a
            pattern that cannot compile never reaches the scan.
        member_filter: The ``category/package`` atoms to restrict the scan
            to, or ``None`` for the whole tree.
        progress: Called periodically as ``(done, total)`` while the tree
            scan runs; ``total`` counts the (repository, version) pairs to
            read.
        should_abort: Polled periodically; when it returns true the scan
            stops early and the partial result is returned (design
            decision 13).

    Returns:
        The :class:`SearchResult`.

    Raises:
        Exception: A failure inside Portage itself propagates unchanged.

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK`:
        Portage's lazy global state is not thread-safe (trap 7).
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        portdb = _build_portdb(settings)
        porttrees = tuple(portdb.porttrees)
        result = _search_tree(
            pattern,
            porttrees=porttrees,
            repo_names={path: str(portdb.getRepositoryName(path)) for path in porttrees},
            cp_all=_build_cp_all(portdb),
            cp_list=_build_cp_list(portdb),
            read_description=_build_description_reader(portdb),
            member_filter=member_filter,
            progress=progress,
            should_abort=should_abort,
        )
    logger.debug(
        "searched the tree: %s matches, %s unreadable",
        len(result.matches),
        len(result.unreadable),
    )
    return result


def search_installed_packages(
    pattern: re.Pattern[str] | None,
    *,
    progress: Callable[[int, int], None] | None = None,
    should_abort: Callable[[], bool] | None = None,
) -> InstalledSearchResult:
    """Match or list every installed package (the ``installed`` scope).

    The installed database (``vardb``) is the authoritative record of what
    the system carries, so this reads it directly rather than filtering the
    tree: orphan packages — installed but present in no configured tree —
    are reported just like any other (design decision 3 of
    ``extend-package-search-to-installed``). Each entry carries the package
    atom and its installed versions; no repository, because the vdb
    attributes none. With ``pattern=None`` every installed package is listed
    and no description is read. The call is read only: no package state
    changes and no database lock is held when it returns.

    Args:
        pattern: A compiled search pattern, or ``None`` to list every
            installed package; the caller validated it.
        progress: Called periodically as ``(done, total)`` while the scan
            runs; ``total`` counts the installed versions to read.
        should_abort: Polled periodically; when it returns true the scan
            stops early and the partial result is returned.

    Returns:
        The :class:`InstalledSearchResult`.

    Raises:
        Exception: A failure inside Portage itself propagates unchanged.

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK`:
        Portage's lazy global state is not thread-safe (trap 7).
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        vardb = _build_vardb(settings)
        result = _search_vdb(
            pattern,
            cpv_all=_build_installed_cpv_all(vardb),
            read_description=_build_vdb_description_reader(vardb),
            split_cpv=_build_cpv_split(),
            cpv_sort_key=_build_cp_sort_key(),
            progress=progress,
            should_abort=should_abort,
        )
    logger.debug(
        "searched installed: %s matches, %s unreadable",
        len(result.matches),
        len(result.unreadable),
    )
    return result


def search_orphan_packages(
    pattern: re.Pattern[str] | None,
    *,
    progress: Callable[[int, int], None] | None = None,
    should_abort: Callable[[], bool] | None = None,
) -> InstalledSearchResult:
    """Match or list installed versions absent from every tree (the ``orphans`` scope).

    This cross-references the installed database against the union of every
    configured repository's CPVs and reports an installed package only when
    it has at least one version absent from all of them; the reported
    versions are exactly those orphan versions (design decision 3 of
    ``extend-package-search-to-installed``). With ``pattern=None`` every
    orphan package is listed and no description is read. The call is read
    only: no package state changes and no database lock is held when it
    returns.

    Args:
        pattern: A compiled search pattern, or ``None`` to list every orphan
            package; the caller validated it.
        progress: Called periodically as ``(done, total)`` while the scan
            runs; ``total`` counts the orphan versions to read.
        should_abort: Polled periodically; when it returns true the scan
            stops early and the partial result is returned.

    Returns:
        The :class:`InstalledSearchResult`.

    Raises:
        Exception: A failure inside Portage itself propagates unchanged.

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK`:
        Portage's lazy global state is not thread-safe (trap 7). The
        tree-CPV reference set is enumerated under the same lock.
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        vardb = _build_vardb(settings)
        portdb = _build_portdb(settings)
        tree_cpvs = _tree_cpvs(portdb)
        result = _search_orphans(
            pattern,
            cpv_all=_build_installed_cpv_all(vardb),
            tree_cpvs=tree_cpvs,
            read_description=_build_vdb_description_reader(vardb),
            split_cpv=_build_cpv_split(),
            cpv_sort_key=_build_cp_sort_key(),
            progress=progress,
            should_abort=should_abort,
        )
    logger.debug(
        "searched orphans: %s matches, %s unreadable",
        len(result.matches),
        len(result.unreadable),
    )
    return result


# --- Removal support: installed resolution, slots, and reverse references ----------------


@dataclass(frozen=True, slots=True)
class ReverseReference:
    """One installed package's dependency that names a removal target.

    Attributes:
        source_cpv: The installed package whose dependency declares the
            target — never the target itself (a self-reference names no
            reverse dependency).
        dep_type: The dependency variable the token came from — ``RDEPEND``
            and ``PDEPEND`` are the runtime references that mark a slot
            active for the removal report; ``DEPEND``, ``BDEPEND``, and
            ``IDEPEND`` are build-time context.
        token: The dependency atom exactly as the host declares it, USE
            brackets and slot operators included.
    """

    source_cpv: str
    dep_type: str
    token: str


@dataclass(frozen=True, slots=True)
class InstalledTargetFacts:
    """The per-target facts the removal check's report carries.

    Attributes:
        cpv: The installed version.
        slot: Its ``SLOT`` value exactly as the vdb records it.
        references: Every reverse reference naming the target, sorted by
            ``(source_cpv, dep_type, token)``; empty when nothing installed
            depends on it.
    """

    cpv: str
    slot: str
    references: tuple[ReverseReference, ...] = ()


def installed_matches(atom: str) -> tuple[str, ...]:
    """Every installed CPV *atom* matches, in Gentoo version order.

    The resolution the removal check stands on: slot- and operator-aware
    (``cat/pkg:25`` matches only slot 25, a bare atom every installed slot
    — verified against Portage 3.0.83, ADR 0025) and vdb-based, so an
    installed orphan version resolves like any other. It is the matcher
    ``emerge --unmerge`` acts through, which is what makes the check's
    target list the list the unmerge acts on. ``Atom.match`` is **not**
    slot-aware (``:25`` "matches" a 27 cpv) and is never used for this.
    The caller has validated *atom*.

    Read only: no package state changes and no database lock is held when
    the call returns.

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK` (trap 7).
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        vardb = _build_vardb(settings)
        cpv_sort_key = _build_cp_sort_key()
        return tuple(sorted((str(cpv) for cpv in vardb.match(atom)), key=cpv_sort_key))


_REMOVAL_DEP_KEYS: tuple[str, ...] = tuple(dep.value for dep in DepType)
"""The five dependency variables the reverse-reference scan reads."""


def removal_target_facts(cpvs: Sequence[str]) -> tuple[InstalledTargetFacts, ...]:
    """Slots and reverse references for installed CPVs — one vdb scan.

    A reverse reference is an installed package's dependency token that
    matches the target through the vdb's slot-aware matcher (a bare token
    matches every slot, ``:25`` only slot 25 — the semantics ``emerge``
    itself uses, ADR 0025). USE conditionals are expanded against the
    host's USE first — the ``_extract_dependencies`` evaluator — so a
    reference whose condition is false on this host is not a reference,
    and package-side USE brackets are stripped before matching.
    Self-references (a target naming itself) are dropped; a dependency
    source the vdb cannot read names no reference and is skipped. The scan
    reads every installed CPV's dependency strings — the cost class of the
    orphan scope's tree cross-reference.

    Read only: no package state changes and no database lock is held when
    the call returns.

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK` (trap 7).
    """
    targets = tuple(cpvs)
    with _PORTAGE_LOCK:
        settings = _build_settings()
        vardb = _build_vardb(settings)
        split = _build_cpv_split()
        target_cps = frozenset(split(cpv)[0] for cpv in targets)
        facts = _scan_target_facts(
            targets,
            cpv_all=_build_installed_cpv_all(vardb),
            read_deps=_build_removal_dep_reader(vardb),
            use_reduce=_build_use_reduce(),
            uselist=tuple(settings["USE"].split()),
            reference_matches=_build_removal_matcher(vardb, target_cps),
            read_slot=_build_removal_slot_reader(vardb),
        )
    logger.debug(
        "removal target facts: %s targets, %s references",
        len(facts),
        sum(len(entry.references) for entry in facts),
    )
    return facts


def _scan_target_facts(
    targets: Sequence[str],
    *,
    cpv_all: Callable[[], Sequence[str]],
    read_deps: Callable[[str], tuple[Mapping[str, str], str | None] | None],
    use_reduce: Callable[..., Sequence[Any]],
    uselist: Sequence[str],
    reference_matches: Callable[[str], Sequence[str]],
    read_slot: Callable[[str], str],
) -> tuple[InstalledTargetFacts, ...]:
    """The pure scan core, every Portage seam injected (the module's
    testability pattern — the unit suite feeds it fakes, no Gentoo needed).

    Walks every installed CPV's five dependency variables, reduces each
    string through ``use_reduce``, and matches every declared-atom token
    through ``reference_matches`` — the injected slot-aware matcher. A
    token that matches a target from another installed package is a
    reference; the target's own declaration (``hit == source``) is not.
    """
    target_set = frozenset(targets)
    references: dict[str, list[ReverseReference]] = {cpv: [] for cpv in targets}
    for source in (str(cpv) for cpv in cpv_all()):
        deps = read_deps(source)
        if deps is None:
            continue
        raws, eapi = deps
        for dep_type, raw in raws.items():
            if not raw or not raw.strip():
                continue
            reduced = use_reduce(raw, uselist=uselist, eapi=eapi, flat=False)
            for token in _reference_tokens(reduced):
                for hit in target_set.intersection(reference_matches(token)):
                    if hit == source:
                        continue
                    references[hit].append(
                        ReverseReference(source_cpv=source, dep_type=dep_type, token=token)
                    )
    return tuple(
        InstalledTargetFacts(
            cpv=cpv,
            slot=read_slot(cpv),
            references=tuple(
                sorted(
                    references[cpv],
                    key=lambda ref: (ref.source_cpv, ref.dep_type, ref.token),
                )
            ),
        )
        for cpv in sorted(targets)
    )


def _reference_tokens(reduced: Sequence[Any]) -> list[str]:
    """The declared-atom tokens of one reduced dependency string.

    ``use_reduce(flat=False)`` output carries ``||`` markers with the
    alternatives as the following nested list; the grammar walk mirrors
    :func:`_dependency_entries` — every OR alternative is a candidate, so
    any one of them naming the target makes the target a reference. A
    blocker (``!``) is not a reference and never matches.
    """
    tokens: list[str] = []

    def walk(items: Sequence[Any]) -> None:
        index = 0
        while index < len(items):
            token = items[index]
            if token == _OR_MARKER:
                group = items[index + 1]
                walk(group if isinstance(group, (list, tuple)) else [group])
                index += 2
            elif isinstance(token, str) and not token.startswith("!"):
                tokens.append(token)
            index += 1

    walk(list(reduced))
    return tokens


def _build_removal_dep_reader(
    vardb: Any,
) -> Callable[[str], tuple[Mapping[str, str], str | None] | None]:
    """Bind the dependency reader: the five dep strings plus the EAPI of one
    installed CPV, as ``use_reduce`` demands. The vdb carries the same aux
    cache as the tree — verified on the host: every installed CPV answers
    the six keys. A CPV that cannot answer is skipped: an unreadable
    dependency source names no reference, and this scan is about references,
    not about auditing the vdb (the search core's unreadable convention).
    """

    def read(cpv: str) -> tuple[Mapping[str, str], str | None] | None:
        try:
            values = vardb.aux_get(cpv, (*_REMOVAL_DEP_KEYS, "EAPI"))
        except KeyError:
            return None
        raws = {key: str(value) for key, value in zip(_REMOVAL_DEP_KEYS, values[:-1], strict=True)}
        return raws, str(values[-1]).strip() or None

    return read


def _build_removal_matcher(
    vardb: Any, target_cps: frozenset[str]
) -> Callable[[str], Sequence[str]]:
    """Bind the token matcher: parse the token, keep only the ones whose
    package is a removal target (the cheap half — ``Atom.cp``, the
    ``_build_dep_cp`` precedent), strip the package-side USE brackets
    (``Atom.without_use``, a property returning the Atom without them),
    and match through the vdb's slot-aware matcher — the verified
    ``emerge`` semantics. A token ``Atom`` cannot parse names no reference.
    """
    from portage.dep import Atom

    def matches(token: str) -> Sequence[str]:
        try:
            atom = Atom(token)
            if atom.cp not in target_cps:
                return ()
            cleaned = str(atom.without_use)
        except Exception as exc:
            warn_if_drift(exc, "portage_read._build_removal_matcher/Atom")
            return ()
        return [str(cpv) for cpv in vardb.match(cleaned)]

    return matches


def _build_removal_slot_reader(vardb: Any) -> Callable[[str], str]:
    """Bind the slot reader: the ``SLOT`` the vdb records for one CPV."""

    def read(cpv: str) -> str:
        return str(vardb.aux_get(cpv, ("SLOT",))[0])

    return read


# --- Package search: Portage wiring ---------------------------------------------------


def _build_cp_all(portdb: Any) -> Callable[[str], Sequence[str]]:
    """Bind the per-repository CP enumeration (design decision 2).

    ``cp_all(trees=[repo])`` lists one repository's category/package
    directories with Portage's own atom validation; a category the
    repository does not carry is survived silently by
    ``portage.util.listdir`` (verified on the target host).
    """

    def cp_all(repo_path: str) -> Sequence[str]:
        # Coerce: portdb is untyped (no stubs by design), and the declared
        # return type must hold against a real list.
        return list(portdb.cp_all(trees=[repo_path]))

    return cp_all


def _build_cp_list(portdb: Any) -> Callable[[str, str], Sequence[str]]:
    """Bind the per-repository version enumeration.

    ``cp_list(cp, mytree=repo)`` lists that repository's versions from its
    ebuild filenames through ``pkgsplit`` and ``ver_regexp`` — the same
    validation Portage itself applies. The results are ``_pkg_str`` objects
    (a ``str`` subclass), which the scan core treats as plain strings.
    """

    def cp_list(repo_path: str, cp: str) -> Sequence[str]:
        return list(portdb.cp_list(cp, mytree=repo_path))

    return cp_list


def _build_description_reader(portdb: Any) -> Callable[[str, str], list[str] | None]:
    """Bind the per-repository DESCRIPTION reader, fault-tolerantly.

    ``aux_get(cpv, keys, mytree=repo)`` reads the repository's own copy of
    the version — its md5-cache entry, with the metadata phase as the
    fallback — so a duplicated CPV is read once per repository it lives in
    (design decision 1: trap 10's deduplication is deliberately not
    applied). Trap 8's failure modes become ``None``: ``PortageKeyError``
    on a broken or missing ebuild, ``CorruptionKeyError`` on a corrupt
    cache entry. With several trees ``mytree`` is honoured; on a single-tree
    host it is ignored safely — the winner is the only repository there.
    """
    from portage.exception import CorruptionKeyError, PortageKeyError

    def read_description(repo_path: str, cpv: str) -> list[str] | None:
        try:
            return list(portdb.aux_get(cpv, ("DESCRIPTION",), mytree=repo_path))
        except (PortageKeyError, CorruptionKeyError):
            return None

    return read_description


def _build_installed_cpv_all(vardb: Any) -> Callable[[], Sequence[str]]:
    """Bind the installed-CPV enumeration to this call's vardb.

    ``vardb.cpv_all()`` lists every ``category/package-version`` the installed
    database carries — the authoritative record of what the system holds. The
    entries are coerced to plain ``str`` (the vdb may hand back ``_pkg_str``).
    """

    def cpv_all() -> Sequence[str]:
        return [str(cpv) for cpv in vardb.cpv_all()]

    return cpv_all


def _build_vdb_description_reader(vardb: Any) -> Callable[[str], list[str] | None]:
    """Bind the per-CPV DESCRIPTION reader for the vdb, fault-tolerantly.

    ``vardb.aux_get`` raises a bare ``KeyError`` for a CPV the installed
    database does not carry (verified on the target host); ``PortageKeyError``
    and ``CorruptionKeyError`` are both ``KeyError`` subclasses, so one
    ``except KeyError`` covers every failure mode and the version becomes an
    ``unreadable`` entry instead of failing the scan (design decision 2 of
    ``extend-package-search-to-installed``). The scan enumerates from
    ``cpv_all()``, so this path is defensive.
    """

    def read_description(cpv: str) -> list[str] | None:
        try:
            return list(vardb.aux_get(cpv, ("DESCRIPTION",)))
        except KeyError:
            return None

    return read_description


def _tree_cpvs(portdb: Any) -> frozenset[str]:
    """The union of every configured repository's CPVs.

    This is the orphans scope's reference set: an installed CPV absent from
    it is an orphan version. The enumeration mirrors the tree search —
    ``cp_all(trees=[repo])`` per repository, ``cp_list(cp, mytree=repo)`` for
    its versions — so "absent from every tree" means exactly what the tree
    search would report. Entries are coerced to plain ``str``.
    """
    tree: set[str] = set()
    for repo in portdb.porttrees:
        for cp in portdb.cp_all(trees=[repo]):
            for cpv in portdb.cp_list(cp, mytree=repo):
                tree.add(str(cpv))
    return frozenset(tree)


# --- Portage environment: types ---------------------------------------------------------


class EnvironmentSource(StrEnum):
    """The configuration origins an environment variable is attributed to.

    The four file labels name the ``settings.configdict`` layer that
    mentions the variable (design decision 2): ``defaults`` and
    ``features`` both label as :attr:`PROFILE`. :attr:`PORTAGE_COMPUTED`
    is not a file at all — it marks the variables Portage injects into
    its settings without any file mentioning them (``PORTAGE_CONFIGROOT``,
    ``ROOT``, ``EPREFIX``).
    """

    MAKE_CONF = "make.conf"
    MAKE_GLOBALS = "make.globals"
    PROFILE = "profile"
    ENV_D = "/etc/env.d"
    PORTAGE_COMPUTED = "computed by portage"


@dataclass(frozen=True, slots=True)
class EnvironmentVariable:
    """One variable of the host's effective Portage configuration.

    Attributes:
        name: The variable name (``MAKEOPTS``).
        value: The effective value exactly as Portage computes it — raw,
            never interpreted, split, or truncated; the empty string is a
            value, not an absence (spec: empty values are shown).
        sources: Every file layer that mentions the variable, deduplicated
            and in merge precedence (least significant first), or the
            single :attr:`EnvironmentSource.PORTAGE_COMPUTED` when no
            file mentions it (design decision 2).
    """

    name: str
    value: str
    sources: tuple[EnvironmentSource, ...]


_EXCLUDED_VARIABLES = frozenset({"PORTAGE_REPOSITORIES"})
"""Variables never reported, whatever their provenance.

``PORTAGE_REPOSITORIES`` is Portage's raw repos.conf blob (227 lines on
the target host); structured repositories are deferred to their own tool
(recorded in TODO.md), so the blob stays out of the variable listing
(design decision 1).
"""

_FILE_LAYERS: tuple[tuple[str, EnvironmentSource], ...] = (
    ("env.d", EnvironmentSource.ENV_D),
    ("features", EnvironmentSource.PROFILE),
    ("globals", EnvironmentSource.MAKE_GLOBALS),
    ("defaults", EnvironmentSource.PROFILE),
    ("conf", EnvironmentSource.MAKE_CONF),
)
"""The reportable file layers of ``settings.configdict``, in merge
precedence — least significant first (the merge order verified on
Portage 3.0.83).

The package-context layers (``repo``, ``pkg``, ``pkginternal``) are
deliberately absent: Portage populates them only through ``setcpv()``,
which the environment read never calls (verified: all three are empty
without it), and including them would risk reporting per-package state
as host configuration (design decision 1).
"""


# --- Portage environment: the testable core ----------------------------------------------


def _assemble_environment(
    *,
    merged: Mapping[str, str],
    file_layers: Mapping[str, Container[str]],
    env_layer: Iterable[str],
    process_env: Iterable[str],
) -> tuple[EnvironmentVariable, ...]:
    """Assemble the environment report from injected plain values.

    Nothing here imports Portage, which is what lets the unit suite
    exercise the whole scope rule with fakes.

    The scope rule (design decision 1): a merged variable is reported
    when a file layer mentions it, or when Portage injected it — the
    ``env`` layer minus the process environment. The remainder is the
    copied-environment noise the rule cuts (``KITTY_PID`` and friends),
    and :data:`_EXCLUDED_VARIABLES` applies on top of everything.

    The source rule (design decision 2): every file layer that mentions
    the variable, deduplicated, in merge order; the injected ``env``
    layer is never an additional source — Portage's env-layer copies of
    file-backed variables are echoes of the merged value — so
    :attr:`EnvironmentSource.PORTAGE_COMPUTED` is attributed only when
    no file mentions the variable.
    """
    injected = set(env_layer) - set(process_env)
    entries: list[EnvironmentVariable] = []
    for name in sorted(merged):
        if name in _EXCLUDED_VARIABLES:
            continue
        sources = tuple(
            dict.fromkeys(
                source for layer, source in _FILE_LAYERS if name in file_layers.get(layer, ())
            )
        )
        if not sources:
            if name not in injected:
                continue  # copied environment noise — not configuration
            sources = (EnvironmentSource.PORTAGE_COMPUTED,)
        entries.append(EnvironmentVariable(name=name, value=merged[name], sources=sources))
    return tuple(entries)


# --- Portage environment: the public entry point ------------------------------------------


def get_environment() -> tuple[EnvironmentVariable, ...]:
    """Report the host's effective Portage configuration.

    One ``portage.config`` is constructed per call through
    :func:`_build_settings` — the shape every other read uses — so the
    report is what Portage itself computes on this host, fresh on every
    call (spec: no caching; an edit to make.conf shows up on the next
    call). The call is read only: no configuration file and no database
    changes.

    Settings are read through ``keys()`` membership and ``.get()`` only:
    indexing settings for a possibly-absent key raises ``NameError``
    inside Portage's own warning path (trap 17), and the deprecated
    ``mygcfg`` crashes the same way (trap 18).

    Returns:
        Every reported variable, sorted by name.

    Raises:
        Exception: A failure inside Portage itself propagates unchanged
            (spec: failures surface as call errors, never partial reports).

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK`:
        Portage's lazy global state is not thread-safe (trap 7). The
        assembly itself is pure and runs outside the lock.
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        configdict = settings.configdict
        merged = {str(key): str(settings.get(key)) for key in settings.keys()}
        file_layers = {
            layer: {str(name) for name in configdict.get(layer, {})} for layer, _ in _FILE_LAYERS
        }
        env_layer = {str(name) for name in configdict.get("env", {})}
    return _assemble_environment(
        merged=merged,
        file_layers=file_layers,
        env_layer=env_layer,
        process_env=os.environ,
    )


def get_selected_profile() -> str:
    """The host's selected Portage profile — the resolved leaf of the
    profile hierarchy.

    Verified on Portage 3.0.83: the settings snapshot exposes ``profiles``
    as a plain attribute tuple of the resolved hierarchy, and its leaf
    equals ``os.path.realpath`` of the ``make.profile`` path (design
    decision 8 of ``add-host-information``). An empty hierarchy falls back
    to the realpath of ``profile_path``.

    Attribute reads only — never index the settings for a key: a possibly-
    absent key raises ``NameError`` inside Portage's own warning path
    (trap 17 in ``docs/portage-api-traps.md``).

    Returns:
        The selected profile's resolved path.

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK`, like
        every other Portage read (trap 7).
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        profiles = settings.profiles
        if profiles:
            return str(profiles[-1])
        return os.path.realpath(str(settings.profile_path))


# --- Portage profiles: architecture, hierarchy resolution, make.defaults ---------------


class ProfileResolutionError(ValueError):
    """A profile hierarchy could not be resolved.

    ``LocationsManager.load_profiles`` swallows the ``ParseError`` a broken
    parent chain raises (a dangling ``parent`` reference, an empty parent
    file) into an **empty** hierarchy plus ``writemsg`` noise — trap 40 in
    ``docs/portage-api-traps.md``. The facade turns that swallowed failure
    into this error so callers report a section failure with a reason instead
    of a hierarchy that silently looks absent.
    """


class MakeDefaultsParseError(ValueError):
    """Portage's own parser rejected one ``make.defaults`` file.

    Portage's ``ParseError`` and ``PermissionDenied`` are ``PortageException``
    subclasses no registry module may import (the boundary audit), so the
    facade translates them and the caller reports the per-file failure.
    """


@dataclass(frozen=True, slots=True)
class ProfileNode:
    """One member of a resolved profile hierarchy — a plain copy of the facts
    Portage's ``_profile_node`` carries.

    Attributes:
        location: The profile directory's resolved path.
        eapi: The EAPI the profile's ``eapi`` file declares, or ``None`` when
            the profile declares none.
        portage1_directories: Whether Portage reads this profile's
            ``make.defaults`` in portage-1 directory mode — callers pass it
            as ``getconfig``'s ``recursive`` flag, exactly as
            ``package/ebuild/config.py`` does (design decision 4 of
            ``add-profile-management``).
    """

    location: str
    eapi: str | None
    portage1_directories: bool


def _copy_profile_node(node: Any) -> ProfileNode:
    """Copy one Portage ``_profile_node`` into a :class:`ProfileNode` — pure
    over duck-typed attributes, so the unit suite feeds it fakes."""
    eapi = getattr(node, "eapi", None)
    return ProfileNode(
        location=str(getattr(node, "location", "")),
        eapi=str(eapi) if eapi is not None else None,
        portage1_directories=bool(getattr(node, "portage1_directories", False)),
    )


def _nodes_of(manager: Any, profile_path: str) -> tuple[ProfileNode, ...]:
    """The resolved nodes of a loaded ``LocationsManager``, telling the two
    empty results apart.

    An empty hierarchy with *profile_path* set is a **broken chain** —
    ``load_profiles`` clears the nodes on a swallowed ``ParseError`` (trap 40)
    — and means "no profile selected" only when the path was never set.
    """
    nodes = tuple(
        _copy_profile_node(node) for node in getattr(manager, "profiles_complex", ()) or ()
    )
    if not nodes and profile_path:
        raise ProfileResolutionError(
            f"the profile hierarchy at {profile_path!r} could not be resolved — "
            "Portage rejected its parent chain (a broken 'parent' reference); "
            "the server log carries Portage's own report"
        )
    return nodes


def get_architecture() -> str:
    """The host's Portage architecture — ``ARCH``, for example ``amd64``.

    The value ``eselect profile`` filters ``profiles.desc`` entries by: its
    ``arch`` helper is ``portageq envvar ARCH``, and portageq reads the same
    settings snapshot. Settings are read through ``keys()`` membership and
    ``.get()`` only — indexing for a possibly-absent key raises ``NameError``
    inside Portage's own warning path (trap 17).

    Returns:
        The host's architecture, never empty.

    Raises:
        ValueError: The configuration defines no usable ``ARCH`` — the caller
            reports the failure with a reason rather than guessing the
            machine's architecture from elsewhere.
        Exception: A failure inside Portage itself propagates unchanged.

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK` (trap 7).
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        if "ARCH" not in {str(key) for key in settings.keys()}:
            raise ValueError("the host's Portage configuration defines no ARCH")
        value = settings.get("ARCH")
        arch = str(value) if value is not None else ""
        if not arch:
            raise ValueError("the host's Portage configuration defines an empty ARCH")
        return arch


def get_selected_profile_hierarchy() -> tuple[ProfileNode, ...]:
    """The selected profile's hierarchy, exactly as Portage resolved it.

    The nodes come off the settings snapshot's own ``_locations_manager`` —
    no second resolution (design decision 3 of ``add-profile-management``,
    ADR 0020) — and include the user custom profile directory when
    ``etc/portage/profile`` exists. An empty result means no profile is
    selected (the ``make.profile`` link is unset); a broken parent chain
    raises :class:`ProfileResolutionError` (trap 40).

    Raises:
        ProfileResolutionError: The selected chain is broken, or the settings
            expose no resolved hierarchy at all.

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK` (trap 7).
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        manager = getattr(settings, "_locations_manager", None)
        if manager is None:
            raise ProfileResolutionError(
                "the Portage settings expose no resolved profile hierarchy — "
                "the Portage surface this read was verified against changed"
            )
        return _nodes_of(manager, str(getattr(settings, "profile_path", "") or ""))


def resolve_profile_hierarchy(profile_dir: str) -> tuple[ProfileNode, ...]:
    """Resolve the hierarchy of an arbitrary — not necessarily selected — profile directory.

    The resolver Portage itself runs for the active configuration,
    ``LocationsManager``, with *profile_dir* as its ``config_profile_path`` —
    the entry point repoman uses for arbitrary profiles (ADR 0020). Parent
    references resolve exactly as Portage resolves them: relative, absolute,
    and ``repo:profile`` colon form gated by the repository's ``layout.conf``
    ``profile-formats``, realpath for outside-repo pointers, cycle-checked
    (trap 42).

    Args:
        profile_dir: The profile directory to resolve. It must exist — the
            facade resolves, it does not validate; callers check existence
            first (an absent directory would resolve to a bogus one-node
            hierarchy).

    Raises:
        ProfileResolutionError: The chain is broken (an empty result with a
            set path, trap 40) or the settings expose no repository
            configuration to resolve against.

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK` (trap 7).
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        repositories = getattr(settings, "repositories", None)
        if repositories is None:
            raise ProfileResolutionError(
                "the Portage settings expose no repository configuration — "
                "the hierarchy cannot be resolved against any repository"
            )
        from portage.package.ebuild._config.LocationsManager import LocationsManager

        config_root = os.environ.get(CONFIG_ROOT_ENV_VAR, DEFAULT_CONFIG_ROOT)
        manager = LocationsManager(config_root=config_root, config_profile_path=profile_dir)
        known = {str(repo.location) for repo in repositories if getattr(repo, "location", None)}
        manager.load_profiles(repositories, known)
        return _nodes_of(manager, profile_dir)


def parse_make_defaults(path: str, *, recursive: bool) -> dict[str, str]:
    """Parse one ``make.defaults`` file with Portage's own ``getconfig``.

    ``expand=False`` is the fidelity decision (design decision 4 of
    ``add-profile-management``, ADR 0020): ``varexpand`` silently drops
    ``${VAR}`` references missing from its map (trap 41), so values come back
    exactly as written — quotes removed by shlex, ``${...}`` references
    intact. *recursive* mirrors what ``package/ebuild/config.py`` passes for
    the same files: the profile node's ``portage1_directories`` flag.

    Args:
        path: The ``make.defaults`` file — or, under *recursive*, the
            portage-1 directory listing to read.
        recursive: Whether to read the target as a portage-1 directory tree.

    Returns:
        The file's assignments in file order; empty when the file carries
        none. ``getconfig`` answers a missing file with ``None`` — callers
        check existence before parsing.

    Raises:
        MakeDefaultsParseError: Portage's parser rejected the file
            (``ParseError``) or could not read it (``PermissionDenied``) —
            both ``PortageException`` subclasses the registry module may not
            import.

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK` (trap 7).
    """
    with _PORTAGE_LOCK:
        from portage.exception import ParseError, PermissionDenied
        from portage.util import getconfig

        try:
            parsed = getconfig(
                path,
                tolerant=False,
                allow_sourcing=False,
                expand=False,
                recursive=recursive,
            )
        except (ParseError, PermissionDenied) as exc:
            raise MakeDefaultsParseError(f"Portage cannot parse {path!r}: {exc}") from exc
        return {str(key): str(value) for key, value in (parsed or {}).items()}
