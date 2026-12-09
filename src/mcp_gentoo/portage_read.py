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
target host. The four traps that cost the original spike its time are
recorded in ``docs/portage-api-traps.md`` and marked at their call sites.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

logger = logging.getLogger(__name__)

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
    """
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
    """
    from portage.dbapi.vartree import vardbapi

    return vardbapi(settings)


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
