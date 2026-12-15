"""Startup compatibility gate for the host's Portage Python API surface.

The server runs on Portage's internal Python API, which moves between
releases: a routine ``emerge -u sys-apps/portage`` can rename, move, or
reshape any of the symbols the adapters call. This module records the
surface the shipped code uses as a **call-contract manifest** and checks
it against the installed Portage before the server builds, warms up, or
binds a socket (design decision 1-4 of ``add-portage-compat-gate``).

The criterion is the call contract, never the version number: an entry
stores only the parameters and kinds the call sites actually pass
(``keywords`` and ``positional`` on :class:`ContractEntry`). A Portage
release that adds an optional parameter passes; a removed, renamed, or
kind-changed required parameter fails. The version is reported as context
(:data:`VERIFIED_PORTAGE_VERSION` vs the host's ``portage.VERSION``), and
the report names the host version, the verified version, and a remediation
hint — a version check would fail in both directions, because Gentoo
Portage versions do not track Python-API stability.

Manifest tiers (:class:`EntryKind`):

- ``IMPORT`` / ``CALLABLE`` / ``CLASS_MEMBER`` / ``SETTINGS_MEMBER`` are
  **enforced**: the gate checks them and a discrepancy refuses the start.
- ``INSTANCE_MEMBER`` is **documented only**: surface the code touches
  through instance-level or defensive access (``getattr`` with defaults,
  chains behind ``load_default_config``) that cannot be checked without
  constructing a database — the gate never builds one (design decision 2).
  These entries keep the manifest complete for the audit and for whoever
  adapts the code to a Portage update.

The check collects **all** discrepancies in a single pass — a check that
cannot be performed is recorded as a "could not verify" discrepancy
instead of aborting — and the gate never crashes: a hostile Portage
produces a report, not a traceback. :func:`check` and :func:`run_gate`
are the single entry points shared by the server startup
(``mcp_gentoo.__main__``) and ``make doctor``
(``tools/check_env.py``).

Unit tests inject a fake ``portage`` module tree via ``sys.modules`` —
no real Portage is required, per the project's unit/integration split.
Real-Portage coverage lives in the integration suite (QEMU).
"""

from __future__ import annotations

import importlib
import inspect
import logging
import os
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from types import ModuleType
from typing import Any

from mcp_gentoo.config_files import CONFIG_ROOT_ENV_VAR, DEFAULT_CONFIG_ROOT

logger = logging.getLogger(__name__)

VERIFIED_PORTAGE_VERSION = "3.0.83"
"""The Portage version the manifest's contracts were verified against.

Reported, never enforced: the host may run a newer or older release whose
surface still satisfies every contract. Verified on the target host
(Gentoo 2.18, Python 3.14.10) by execution, alongside the 43 traps in
``docs/portage-api-traps.md``.
"""

REMEDIATION_HINT = (
    "Bring the host to the verified surface with `emerge --sync && "
    "emerge -u sys-apps/portage`, or adapt MANIFEST in "
    "src/mcp_gentoo/portage_compat.py to the installed Portage "
    "(docs/portage-api-traps.md records the surface and its traps). "
    "The service refuses to start until the manifest and the installed "
    "Portage agree."
)
"""The report's closing hint — both directions of adaptation are named."""

DRIFT_EXCEPTIONS: tuple[type[BaseException], ...] = (
    NameError,
    AttributeError,
    TypeError,
    ImportError,
)
"""Exceptions that signal API drift rather than bad host data.

A facade call site that catches these — after a Portage update moved or
reshaped the API — must leave a trace in the journal (layer 2 of the
design): the gate catches shape drift at startup, but semantic drift or a
process that outlives an ``emerge -u portage`` lands here. Expected data
errors (``PortageKeyError``, ``CorruptionKeyError``, parse errors on
missing files) stay quiet, as they are host conditions, not API movement.
"""


def warn_if_drift(exc: BaseException, context: str) -> bool:
    """Log *exc* as suspected API drift at *context* when it is a drift class.

    Args:
        exc: The exception a facade call site just caught.
        context: Where the call happened — module-qualified binding or
            call-site name, so the journal entry is attributable.

    Returns:
        ``True`` when *exc* was logged as drift, ``False`` when it is a
        data error the site handles quietly (the caller's degraded return
        value is unchanged either way).
    """
    if isinstance(exc, DRIFT_EXCEPTIONS):
        logger.warning(
            "portage API drift suspected at %s: %s: %s",
            context,
            type(exc).__name__,
            exc,
        )
        return True
    return False


class EntryKind(StrEnum):
    """What a manifest entry checks — the check mechanism, by tier.

    The symbol each entry names is one of the surface's shapes — module,
    class, function, method, attribute, exception, or constant — which the
    entry's ``purpose`` and ``used_in`` text carry; the kind says how the
    gate verifies it.
    """

    IMPORT = "import"
    """The symbol must be importable at its dotted path (module, class,
    function, constant, or exception)."""

    CALLABLE = "callable"
    """The symbol must be importable and callable, and its signature must
    satisfy the entry's call contract (``keywords``/``positional``)."""

    CLASS_MEMBER = "class_member"
    """A member of the class named by ``symbol`` must exist (``member``);
    when the entry carries a contract and the member is inspectable, the
    contract is checked against the unbound member."""

    SETTINGS_MEMBER = "settings_member"
    """An attribute of the settings snapshot must exist. Checked against
    one probe settings instance (design decision 2); ``member`` may be a
    dotted chain (``_keywords_manager.getPKeywords``)."""

    INSTANCE_MEMBER = "instance_member"
    """Documented only — instance-level or defensive surface the gate
    cannot check without constructing a database. Never enforced."""


@dataclass(frozen=True, slots=True)
class ContractEntry:
    """One recorded piece of the Portage surface the service uses.

    Attributes:
        symbol: Dotted path of the symbol (the class for ``CLASS_MEMBER``
            entries; the settings attribute for ``SETTINGS_MEMBER``).
        kind: The check mechanism (see :class:`EntryKind`).
        purpose: One line naming the capability that needs the symbol —
            doubles as the report's "affects" wording.
        used_in: Module-qualified call sites, so a failed report tells the
            adapting developer where to look.
        trap: The ``docs/portage-api-traps.md`` reference where one exists.
        member: Member name for ``CLASS_MEMBER``/``SETTINGS_MEMBER``
            entries (a dotted chain for settings).
        keywords: Keyword parameter names the call sites pass; each must
            exist on the signature (a ``**kwargs`` parameter satisfies
            any keyword, honestly — the signature swallows it).
        positional: Minimum count of positional-accepting parameters the
            call sites' positional arguments need.
    """

    symbol: str
    kind: EntryKind
    purpose: str
    used_in: str
    trap: str | None = None
    member: str | None = None
    keywords: tuple[str, ...] = ()
    positional: int = 0


@dataclass(frozen=True, slots=True)
class Discrepancy:
    """One recorded mismatch between the manifest and the host's Portage.

    Attributes:
        symbol: The manifest entry's symbol path.
        expected: The contract the entry records, in report wording.
        observed: What the host's Portage actually shows — a signature, a
            missing-name error, or a "could not verify" reason.
        purpose: The affected capability (the entry's purpose line).
        used_in: The call sites that need the symbol.
        trap: The traps-doc reference, when the entry carries one.
    """

    symbol: str
    expected: str
    observed: str
    purpose: str
    used_in: str
    trap: str | None = None


# --- The manifest -------------------------------------------------------------
#
# Full used surface: every lazy ``import portage``/``from portage`` target
# across the eight Portage-importing adapters, every portdb/vardb member
# the code calls, every settings attribute it reads, plus the constants and
# exception classes. Contracts mirror the call sites verbatim (the
# keyword/positional arguments they pass), verified against 3.0.83 by
# execution. Entries are grouped by module area; ``INSTANCE_MEMBER``
# entries close the audit's documented tier.

MANIFEST: tuple[ContractEntry, ...] = (
    # --- the package itself (ADR 0001: system site-packages, never PyPI) ---
    ContractEntry(
        symbol="portage",
        kind=EntryKind.IMPORT,
        purpose="the Portage package must be importable from system site-packages",
        used_in="every adapter (lazy imports)",
    ),
    # --- portage core: settings snapshots, trees, masking ---
    ContractEntry(
        symbol="portage.config",
        kind=EntryKind.CALLABLE,
        purpose="every read is built on a per-call settings snapshot",
        used_in="portage_read._build_settings, portage_files._build_settings, "
        "portage_repositories (settings build), portage_keywords._host_accept_keywords",
        trap="trap 19",
        keywords=("config_root", "env"),
    ),
    ContractEntry(
        symbol="portage.create_trees",
        kind=EntryKind.CALLABLE,
        purpose="the set registry needs the root-level trees dict",
        used_in="portage_sets._build_set_registry",
        trap="trap 13",
        keywords=("config_root", "env"),
    ),
    ContractEntry(
        symbol="portage.getmaskingstatus",
        kind=EntryKind.CALLABLE,
        purpose="masking reasons and effective keyword acceptance",
        used_in="portage_read._build_masking_lookup",
        trap="trap 3",
        positional=1,
        keywords=("settings", "portdb"),
    ),
    # --- package tree database ---
    ContractEntry(
        symbol="portage.dbapi.porttree.portdbapi",
        kind=EntryKind.CALLABLE,
        purpose="the tree database every package read opens",
        used_in="portage_read._build_portdb",
        trap="trap 1",
        positional=1,
    ),
    ContractEntry(
        symbol="portage.dbapi.porttree.portdbapi",
        kind=EntryKind.CLASS_MEMBER,
        member="aux_get",
        purpose="metadata and dependency reads (DEPEND/RDEPEND/... and EAPI)",
        used_in="portage_read metadata and dependency scans",
        positional=2,
    ),
    ContractEntry(
        symbol="portage.dbapi.porttree.portdbapi",
        kind=EntryKind.CLASS_MEMBER,
        member="cp_list",
        purpose="atom-to-version resolution across the tree",
        used_in="portage_read._resolve_atom_versions and scans",
        keywords=("mytree",),
        positional=1,
    ),
    ContractEntry(
        symbol="portage.dbapi.porttree.portdbapi",
        kind=EntryKind.CLASS_MEMBER,
        member="cp_all",
        purpose="tree-wide package enumeration for searches and USE scans",
        used_in="portage_read tree enumeration",
        keywords=("trees",),
    ),
    ContractEntry(
        symbol="portage.dbapi.porttree.portdbapi",
        kind=EntryKind.CLASS_MEMBER,
        member="cpv_all",
        purpose="full CPV enumeration for the USE-flag and keyword scans",
        used_in="portage_read USE/keyword scans",
    ),
    ContractEntry(
        symbol="portage.dbapi.porttree.portdbapi",
        kind=EntryKind.CLASS_MEMBER,
        member="findname2",
        purpose="CPV-to-path resolution names the winning repository (duplicate CPVs)",
        used_in="portage_read._build_repo_of",
        positional=1,
    ),
    ContractEntry(
        symbol="portage.dbapi.porttree.portdbapi",
        kind=EntryKind.CLASS_MEMBER,
        member="getRepositories",
        purpose="the configured repositories, for news directory resolution",
        used_in="portage_news repository selection",
    ),
    ContractEntry(
        symbol="portage.dbapi.porttree.portdbapi",
        kind=EntryKind.CLASS_MEMBER,
        member="getRepositoryName",
        purpose="repository naming for per-CPV and per-path attribution",
        used_in="portage_read._repositories_by_cpv and scans",
        positional=1,
    ),
    ContractEntry(
        symbol="portage.dbapi.porttree.portdbapi",
        kind=EntryKind.CLASS_MEMBER,
        member="getRepositoryPath",
        purpose="repository path resolution for the news profile computation",
        used_in="portage_news._profile_of",
        positional=1,
    ),
    ContractEntry(
        symbol="portage.dbapi.porttree.portdbapi",
        kind=EntryKind.CLASS_MEMBER,
        member="xmatch",
        purpose="atom matching for the masking and keyword coverage scans",
        used_in="portage_read coverage scans",
        positional=2,
    ),
    ContractEntry(
        symbol="portage.dbapi.porttree.portdbapi",
        kind=EntryKind.CLASS_MEMBER,
        member="porttrees",
        purpose="the tree paths the scans iterate",
        used_in="portage_read repository iteration",
    ),
    # --- installed database ---
    ContractEntry(
        symbol="portage.dbapi.vartree.vardbapi",
        kind=EntryKind.CALLABLE,
        purpose="the installed database every package read opens",
        used_in="portage_read._build_vardb, portage_files._build_vardb",
        trap="trap 1, trap 7",
        keywords=("settings",),
    ),
    ContractEntry(
        symbol="portage.dbapi.vartree.vardbapi",
        kind=EntryKind.CLASS_MEMBER,
        member="aux_get",
        purpose="installed records: vdb fields, CONTENTS, deps",
        used_in="portage_read installed-record reads, portage_files.installed_records",
        positional=2,
    ),
    ContractEntry(
        symbol="portage.dbapi.vartree.vardbapi",
        kind=EntryKind.CLASS_MEMBER,
        member="match",
        purpose="atom-to-installed-version resolution",
        used_in="portage_files.installed_records, package inspection",
        positional=1,
    ),
    ContractEntry(
        symbol="portage.dbapi.vartree.vardbapi",
        kind=EntryKind.CLASS_MEMBER,
        member="cpv_all",
        purpose="installed enumeration",
        used_in="package inspection installed scans",
    ),
    ContractEntry(
        symbol="portage.dbapi.vartree.vardbapi",
        kind=EntryKind.CLASS_MEMBER,
        member="cpv_exists",
        purpose="the installed check inside package inspection",
        used_in="portage_read installation records",
        positional=1,
    ),
    ContractEntry(
        symbol="portage.dbapi.vartree.vardbapi",
        kind=EntryKind.CLASS_MEMBER,
        member="getpath",
        purpose="vdb file paths (the installed ebuild copy)",
        used_in="portage_files._vdb_ebuild_path",
        positional=2,
    ),
    # --- versions ---
    ContractEntry(
        symbol="portage.versions.cpv_sort_key",
        kind=EntryKind.CALLABLE,
        purpose="Gentoo-semantics CPV ordering for every sorted version list",
        used_in="portage_read._build_cp_sort_key",
    ),
    ContractEntry(
        symbol="portage.versions.catpkgsplit",
        kind=EntryKind.CALLABLE,
        purpose="the only correct CPV splitter (names carry hyphens)",
        used_in="portage_read._build_cpv_split, portage_files._vdb_ebuild_path",
        trap="trap 12",
        positional=1,
    ),
    ContractEntry(
        symbol="portage.versions._pkg_str",
        kind=EntryKind.CALLABLE,
        purpose="the package handle keyword facts are resolved against (private symbol)",
        used_in="portage_keywords.keyword_facts_for_version",
        positional=1,
        keywords=("slot", "repo"),
    ),
    # --- dependency layer ---
    ContractEntry(
        symbol="portage.dep.use_reduce",
        kind=EntryKind.CALLABLE,
        purpose="the USE-conditional dependency evaluator",
        used_in="portage_read._extract_dependencies",
        trap="trap 5",
        positional=1,
        keywords=("uselist", "eapi", "flat"),
    ),
    ContractEntry(
        symbol="portage.dep.Atom",
        kind=EntryKind.CALLABLE,
        purpose="atom validation and token parsing across every adapter",
        used_in="portage_read, portage_files, portage_keywords, portage_masks, "
        "portage_use_flags validators and parsers",
        trap="trap 6",
        positional=1,
        keywords=("allow_wildcard", "allow_repo", "allow_build_id"),
    ),
    ContractEntry(
        symbol="portage.dep.Atom",
        kind=EntryKind.CLASS_MEMBER,
        member="cp",
        purpose="dependency-token normalisation to bare category/package",
        used_in="portage_files._build_dep_cp, portage_read._build_removal_matcher",
    ),
    ContractEntry(
        symbol="portage.dep.Atom",
        kind=EntryKind.CLASS_MEMBER,
        member="package_name",
        purpose="the atom's package name the runtime conventions key on",
        used_in="portage_files._build_package_name",
    ),
    ContractEntry(
        symbol="portage.dep.Atom",
        kind=EntryKind.CLASS_MEMBER,
        member="without_use",
        purpose="the dep atom stripped of package-side USE brackets, for the vdb matcher",
        used_in="portage_read._build_removal_matcher",
    ),
    # --- exceptions the adapters catch ---
    ContractEntry(
        symbol="portage.exception.CorruptionKeyError",
        kind=EntryKind.IMPORT,
        purpose="broken-ebuild tolerance in the metadata scan",
        used_in="portage_read cache reads",
        trap="trap 8",
    ),
    ContractEntry(
        symbol="portage.exception.PortageKeyError",
        kind=EntryKind.IMPORT,
        purpose="broken-ebuild tolerance in the metadata scan",
        used_in="portage_read cache reads",
        trap="trap 8",
    ),
    ContractEntry(
        symbol="portage.exception.ParseError",
        kind=EntryKind.IMPORT,
        purpose="make.defaults parse failures become typed tool errors",
        used_in="portage_read.parse_make_defaults",
    ),
    ContractEntry(
        symbol="portage.exception.PermissionDenied",
        kind=EntryKind.IMPORT,
        purpose="unreadable make.defaults become typed tool errors",
        used_in="portage_read.parse_make_defaults",
    ),
    # --- metadata, profile, and config-file parsing ---
    ContractEntry(
        symbol="portage.xml.metadata.parse_metadata_use",
        kind=EntryKind.CALLABLE,
        purpose="the GLEP 56 <use> section parser",
        used_in="portage_read._build_metadata_reader",
        positional=1,
    ),
    ContractEntry(
        symbol="portage.package.ebuild._config.LocationsManager",
        kind=EntryKind.CALLABLE,
        purpose="profile-hierarchy resolution the way Portage itself runs it",
        used_in="portage_read (profile hierarchy read)",
        trap="trap 40",
        keywords=("config_root", "config_profile_path"),
    ),
    ContractEntry(
        symbol="portage.package.ebuild._config.LocationsManager",
        kind=EntryKind.CLASS_MEMBER,
        member="load_profiles",
        purpose="the hierarchy load the profile read drives",
        used_in="portage_read (profile hierarchy read)",
        trap="trap 40",
        positional=2,
    ),
    ContractEntry(
        symbol="portage.package.ebuild._config.helper.ordered_by_atom_specificity",
        kind=EntryKind.CALLABLE,
        purpose="keyword-group ordering by atom specificity",
        used_in="portage_keywords.keyword_facts_for_version",
        trap="trap 33",
        positional=2,
    ),
    # --- util: config files, paths, GLEP 42 state writes ---
    ContractEntry(
        symbol="portage.util.getconfig",
        kind=EntryKind.CALLABLE,
        purpose="make.defaults parsing with expand=False fidelity",
        used_in="portage_read.parse_make_defaults",
        trap="trap 41",
        positional=1,
        keywords=("tolerant", "allow_sourcing", "expand", "recursive"),
    ),
    ContractEntry(
        symbol="portage.util.normalize_path",
        kind=EntryKind.CALLABLE,
        purpose="the profile string emerge uses for news relevance",
        used_in="portage_news._profile_of",
        positional=1,
    ),
    ContractEntry(
        symbol="portage.util.apply_secpass_permissions",
        kind=EntryKind.CALLABLE,
        purpose="GLEP 42 permissions on the news state lists",
        used_in="portage_news state writes",
        positional=1,
        keywords=("uid", "gid", "mode", "mask"),
    ),
    ContractEntry(
        symbol="portage.util.ensure_dirs",
        kind=EntryKind.CALLABLE,
        purpose="the news state directory with GLEP 42 ownership",
        used_in="portage_news state writes",
        positional=1,
        # The real signature is (dir_path, **kwargs): the keyword contract
        # passes through the **kwargs parameter, honestly — existence of the
        # positional parameter is what the check can pin.
        keywords=("uid", "gid", "mode", "mask"),
    ),
    ContractEntry(
        symbol="portage.util.write_atomic",
        kind=EntryKind.CALLABLE,
        purpose="crash-safe writes of the news state lists",
        used_in="portage_news state writes",
        positional=2,
    ),
    # --- sets registry ---
    ContractEntry(
        symbol="portage._sets.load_default_config",
        kind=EntryKind.CALLABLE,
        purpose="the host's set registry load",
        used_in="portage_sets._build_set_registry",
        trap="trap 13",
        positional=2,
    ),
    ContractEntry(
        symbol="portage._sets.files.StaticFileSet",
        kind=EntryKind.IMPORT,
        purpose="the static/user set class test (portage._sets does not re-export it)",
        used_in="portage_sets._membership_rows",
        trap="trap 20",
    ),
    # --- news ---
    ContractEntry(
        symbol="portage.news.NewsItem",
        kind=EntryKind.CALLABLE,
        purpose="the GLEP 42 item parser the news tools use",
        used_in="portage_news._build_news_item",
        trap="trap 25",
        positional=2,
    ),
    ContractEntry(
        symbol="portage.news.NewsItem",
        kind=EntryKind.CLASS_MEMBER,
        member="isValid",
        purpose="the single GLEP 42 validity judgment",
        used_in="portage_news validity gates",
        trap="trap 25",
    ),
    ContractEntry(
        symbol="portage.news.NewsItem",
        kind=EntryKind.CLASS_MEMBER,
        member="isRelevant",
        purpose="Display-If-* relevance judged against the host snapshot",
        used_in="portage_news._item_is_relevant",
        trap="trap 27",
        keywords=("vardb", "config", "profile"),
    ),
    ContractEntry(
        symbol="portage.news.DisplayProfileRestriction",
        kind=EntryKind.IMPORT,
        purpose="the profile-restriction isinstance test",
        used_in="portage_news._has_profile_restriction",
    ),
    # --- constants and data ---
    ContractEntry(
        symbol="portage.const.USER_CONFIG_PATH",
        kind=EntryKind.IMPORT,
        purpose="the usersets directory under the config root",
        used_in="portage_sets usersets path",
    ),
    ContractEntry(
        symbol="portage.const.NEWS_LIB_PATH",
        kind=EntryKind.IMPORT,
        purpose="the news state directory under EROOT",
        used_in="portage_news._state_dir",
    ),
    ContractEntry(
        symbol="portage.data.portage_gid",
        kind=EntryKind.IMPORT,
        purpose="the GLEP 42 group the news state files carry",
        used_in="portage_news state writes",
    ),
    # --- locking (news state sidecars) ---
    ContractEntry(
        symbol="portage.locks.lockfile",
        kind=EntryKind.CALLABLE,
        purpose="the sidecar lock serialising against emerge's news scan",
        used_in="portage_news state writes",
        trap="trap 26",
        positional=1,
        keywords=("wantnewlockfile",),
    ),
    ContractEntry(
        symbol="portage.locks.unlockfile",
        kind=EntryKind.CALLABLE,
        purpose="releasing the sidecar lock",
        used_in="portage_news state writes",
        trap="trap 26",
        positional=1,
    ),
    # --- settings instance attributes (one probe, design decision 2) ---
    ContractEntry(
        symbol="portage.config",
        kind=EntryKind.SETTINGS_MEMBER,
        member="__getitem__",
        purpose='settings["USE"] and friends — the effective configuration',
        used_in="portage_read USE reads, portage_news._state_dir, portage_sets usersets path",
        trap="trap 4",
    ),
    ContractEntry(
        symbol="portage.config",
        kind=EntryKind.SETTINGS_MEMBER,
        member="get",
        purpose="configuration reads with defaults (ACCEPT_KEYWORDS and friends)",
        used_in="portage_keywords, portage_news",
    ),
    ContractEntry(
        symbol="portage.config",
        kind=EntryKind.SETTINGS_MEMBER,
        member="keys",
        purpose="configuration key enumeration",
        used_in="portage_read USE_EXPAND reads",
    ),
    ContractEntry(
        symbol="portage.config",
        kind=EntryKind.SETTINGS_MEMBER,
        member="configdict",
        purpose="the per-scope configuration layers the reads consult",
        used_in="portage_read configuration reads",
    ),
    ContractEntry(
        symbol="portage.config",
        kind=EntryKind.SETTINGS_MEMBER,
        member="usemask",
        purpose="the masked USE flags",
        used_in="USE-flag reads",
    ),
    ContractEntry(
        symbol="portage.config",
        kind=EntryKind.SETTINGS_MEMBER,
        member="useforce",
        purpose="the forced USE flags",
        used_in="USE-flag reads",
    ),
    ContractEntry(
        symbol="portage.config",
        kind=EntryKind.SETTINGS_MEMBER,
        member="profiles",
        purpose="the resolved profile stack",
        used_in="portage_read profile reads",
    ),
    ContractEntry(
        symbol="portage.config",
        kind=EntryKind.SETTINGS_MEMBER,
        member="profile_path",
        purpose="the active profile's path (news relevance, profile reads)",
        used_in="portage_news._profile_of, portage_read profile reads",
    ),
    ContractEntry(
        symbol="portage.config",
        kind=EntryKind.SETTINGS_MEMBER,
        member="repositories",
        purpose="the repository configuration the tools iterate and resolve against",
        used_in="portage_repositories, portage_read profile hierarchy",
    ),
    ContractEntry(
        symbol="portage.config",
        kind=EntryKind.SETTINGS_MEMBER,
        member="pkeywordsdict",
        purpose="the merged, materialised user keyword configuration",
        used_in="portage_keywords.keyword_facts_for_version",
        trap="trap 32, trap 33",
    ),
    ContractEntry(
        symbol="portage.config",
        kind=EntryKind.SETTINGS_MEMBER,
        member="_getKeywords",
        purpose="tree KEYWORDS with -* stripped and profile groups folded in",
        used_in="portage_keywords.keyword_facts_for_version",
        trap="trap 34",
    ),
    ContractEntry(
        symbol="portage.config",
        kind=EntryKind.SETTINGS_MEMBER,
        member="_keywords_manager",
        purpose="the keyword configuration manager behind getPKeywords",
        used_in="portage_keywords.keyword_facts_for_version",
        trap="trap 31",
    ),
    ContractEntry(
        symbol="portage.config",
        kind=EntryKind.SETTINGS_MEMBER,
        member="_keywords_manager.getPKeywords",
        purpose="the configuration-only keyword tokens",
        used_in="portage_keywords.keyword_facts_for_version",
        trap="trap 31",
    ),
    ContractEntry(
        symbol="portage.config",
        kind=EntryKind.SETTINGS_MEMBER,
        member="_locations_manager",
        purpose="the resolved profile hierarchy the profile read walks",
        used_in="portage_read (selected profile hierarchy)",
        trap="trap 40",
    ),
    ContractEntry(
        symbol="portage.config",
        kind=EntryKind.SETTINGS_MEMBER,
        member="_license_manager",
        purpose="the license configuration manager behind the accept algebra and the group expansion",
        used_in="portage_licenses (status evaluation, group validation, listing, show)",
        trap="trap 45, trap 46",
    ),
    ContractEntry(
        symbol="portage.config",
        kind=EntryKind.SETTINGS_MEMBER,
        member="_license_manager._accept_license",
        purpose="the folded, group-expanded accept tuple the status algebra reads",
        used_in="portage_licenses.list_licenses",
        trap="trap 45",
    ),
    ContractEntry(
        symbol="portage.config",
        kind=EntryKind.SETTINGS_MEMBER,
        member="_license_manager._license_groups",
        purpose="the merged license-group view (repositories plus user config)",
        used_in="portage_licenses (group validation, list_license_groups, show_license_group)",
        trap="trap 46",
    ),
    ContractEntry(
        symbol="portage.config",
        kind=EntryKind.SETTINGS_MEMBER,
        member="_license_manager.expandLicenseTokens",
        purpose="the group expansion the show_license_group result carries",
        used_in="portage_licenses.show_license_group",
        trap="trap 46",
    ),
    # --- documented tier: instance-level or defensive surface, not enforced ---
    ContractEntry(
        symbol="portage.dbapi.porttree.portdbapi.repositories",
        kind=EntryKind.INSTANCE_MEMBER,
        purpose="instance attribute (assigned in __init__); the news profile read "
        "calls its mainRepoLocation() — defensive: None yields no profile",
        used_in="portage_news._profile_of",
    ),
    ContractEntry(
        symbol="settings.repositories values (RepoConfig fields)",
        kind=EntryKind.INSTANCE_MEMBER,
        purpose="name, location, masters, aliases, sync_type, sync_uri, auto_sync, "
        "priority, volatile — read through defensive getattr with defaults, so "
        "drift degrades to defaults instead of failing",
        used_in="portage_repositories._entry, portage_read profile hierarchy",
    ),
    ContractEntry(
        symbol="SetConfig members (load_default_config result)",
        kind=EntryKind.INSTANCE_MEMBER,
        purpose="getSets() and errors — the registry shape behind _build_set_registry",
        used_in="portage_sets._build_set_registry",
        trap="trap 13, trap 14",
    ),
    ContractEntry(
        symbol='trees["/"]["porttree"].dbapi.settings chain',
        kind=EntryKind.INSTANCE_MEMBER,
        purpose="the root-level trees dict shape load_default_config demands",
        used_in="portage_sets._build_set_registry",
        trap="trap 13",
    ),
    ContractEntry(
        symbol="set objects' creator attribute",
        kind=EntryKind.INSTANCE_MEMBER,
        purpose="the sets.conf section name — read through defensive getattr",
        used_in="portage_sets listing and membership",
        trap="trap 14",
    ),
    ContractEntry(
        symbol="NewsItem.restrictions",
        kind=EntryKind.INSTANCE_MEMBER,
        purpose="the parsed GLEP 42 restrictions — read through defensive getattr",
        used_in="portage_news._has_profile_restriction",
    ),
)
"""The full recorded surface — enforced tiers plus the documented tier."""


# --- The check ------------------------------------------------------------------


class _ResolveError(Exception):
    """A symbol could not be resolved to an object."""


def _resolve(dotted: str) -> Any:
    """Resolve a dotted symbol path the way the adapters import it.

    Mirrors ``from <parent> import <last>``: the longest importable parent
    module, then the attribute — falling back to the full path as a module
    for the submodule-with-class pattern (``portage.package.ebuild.
    _config.LocationsManager`` names both a module and the class inside
    it). Raises :class:`_ResolveError` with the failing name when a module
    is missing or the attribute does not exist.
    """
    parts = dotted.split(".")
    if len(parts) == 1:
        try:
            return importlib.import_module(dotted)
        except ImportError as exc:
            raise _ResolveError(f"module {dotted!r} is not importable: {exc}") from exc
    parent_path = ".".join(parts[:-1])
    try:
        parent = importlib.import_module(parent_path)
    except ImportError as exc:
        raise _ResolveError(f"module {parent_path!r} is not importable: {exc}") from exc
    obj: Any = None
    try:
        obj = getattr(parent, parts[-1])
    except AttributeError:
        obj = None
    if obj is not None and not isinstance(obj, ModuleType):
        return obj
    # The last part resolved to a module (or not at all): the submodule-
    # with-class pattern — ``portage.package.ebuild._config.LocationsManager``
    # names both a module and the class inside it, and the adapters import
    # ``from <module> import <class>``. Prefer the inner attribute.
    try:
        submodule = importlib.import_module(dotted)
    except ImportError:
        if obj is not None:
            return obj  # a genuine module entry (e.g. ``portage.const``)
        raise _ResolveError(
            f"neither {parent_path!r} exposes {parts[-1]!r} nor is {dotted!r} importable"
        ) from None
    inner = getattr(submodule, parts[-1], None)
    if inner is not None:
        return inner
    return submodule


def _contract_problems(obj: Any, entry: ContractEntry) -> tuple[str, list[str]]:
    """Describe *obj*'s signature and collect its contract violations.

    Args:
        obj: The callable the entry names — a function, a class (its
            ``__init__``), or an unbound method.
        entry: The entry whose contract to check.

    Returns:
        ``(signature_text, problems)`` — *problems* names each missing
        keyword parameter and a positional shortfall.

    Raises:
        ValueError: The signature cannot be introspected — recorded by the
            caller as a "could not verify" discrepancy, never swallowed.
    """
    sig = inspect.signature(obj)
    params = list(sig.parameters.values())
    text = str(sig)
    problems: list[str] = []
    names = {p.name for p in params}
    has_var_keyword = any(p.kind is p.VAR_KEYWORD for p in params)
    for keyword in entry.keywords:
        if keyword not in names and not has_var_keyword:
            problems.append(f"keyword parameter {keyword!r} not found")
    if entry.positional:
        has_var_positional = any(p.kind is p.VAR_POSITIONAL for p in params)
        capacity = sum(1 for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD))
        # An unbound method carries ``self`` as its first positional; the
        # call passes positionals on the instance, so it does not count.
        if capacity and params[0].name == "self":
            capacity -= 1
        if not has_var_positional and capacity < entry.positional:
            problems.append(
                f"needs at least {entry.positional} positional parameter(s), "
                f"signature accepts {capacity}"
            )
    return text, problems


def _check_callable(entry: ContractEntry) -> tuple[str, str] | None:
    """Check one ``CALLABLE`` entry; return ``(expected, observed)`` or ``None``.

    Raises:
        _ResolveError: The symbol does not resolve.
        ValueError: The signature cannot be introspected.
    """
    obj = _resolve(entry.symbol)
    if not callable(obj):
        return (
            "importable and callable",
            f"resolved object is not callable ({type(obj).__name__})",
        )
    text, problems = _contract_problems(obj, entry)
    expected = _expected_contract(entry)
    if problems:
        return expected, "; ".join(problems) + f"; signature {text}"
    return None


def _expected_contract(entry: ContractEntry) -> str:
    """The report's "expected" wording for an entry's contract."""
    parts: list[str] = []
    if entry.positional:
        parts.append(f"at least {entry.positional} positional parameter(s)")
    if entry.keywords:
        parts.append("keyword parameter(s): " + ", ".join(repr(k) for k in entry.keywords))
    return "callable, " + " and ".join(parts) if parts else "callable"


def _check_class_member(entry: ContractEntry) -> tuple[str, str] | None:
    """Check one ``CLASS_MEMBER`` entry; return ``(expected, observed)`` or ``None``.

    Raises:
        _ResolveError: The class does not resolve.
        ValueError: A contracted member's signature cannot be introspected.
    """
    assert entry.member is not None
    cls = _resolve(entry.symbol)
    member = getattr(cls, entry.member, _MISSING)
    if member is _MISSING:
        return (
            f"{entry.symbol} exposes member {entry.member!r}",
            f"member {entry.member!r} not found on {entry.symbol}",
        )
    if not (entry.keywords or entry.positional):
        return None
    if not callable(member):
        # The contract only makes sense for a method; a property or plain
        # attribute cannot be called the way the call sites call it. That
        # is drift that breaks the call, so it is reported, not skipped.
        return (
            _expected_contract(entry),
            f"member {entry.member!r} is not callable ({type(member).__name__})",
        )
    text, problems = _contract_problems(member, entry)
    if problems:
        return _expected_contract(entry), "; ".join(problems) + f"; signature {text}"
    return None


_MISSING = object()


def _build_settings_probe() -> tuple[Any, BaseException | None]:
    """Build the one settings snapshot the ``SETTINGS_MEMBER`` entries check.

    Returns:
        ``(settings, None)`` on success, ``(None, exception)`` when the
        construction itself fails. The caller classifies the failure: a
        drift-class exception (the API moved under the gate's feet) is a
        discrepancy that refuses the start; a host-configuration error —
        a ``make.conf`` that will not parse, an unreadable file — is the
        condition the service has always handled per call as a tool error,
        and is not the gate's jurisdiction (ADR 0023): it logs a warning
        and the settings tier goes unchecked rather than blocking the start.
    """
    try:
        import portage

        config_root = os.environ.get(CONFIG_ROOT_ENV_VAR, DEFAULT_CONFIG_ROOT)
        return portage.config(config_root=config_root, env=dict(os.environ)), None
    except Exception as exc:  # the gate never crashes — a report, not a traceback
        return None, exc


def _check_settings_member(entry: ContractEntry, settings: Any) -> tuple[str, str] | None:
    """Check one ``SETTINGS_MEMBER`` entry against the probed snapshot.

    Existence only: a dotted ``member`` walks the chain step by step, and
    the first missing step is the discrepancy. Arity drift of a called
    member is layer 2's job (the call site's warning), not the gate's.
    """
    assert entry.member is not None
    current: Any = settings
    for step in entry.member.split("."):
        found = getattr(current, step, _MISSING)
        if found is _MISSING:
            return (
                f"the settings snapshot exposes {entry.member!r}",
                f"settings attribute {step!r} (of {entry.member!r}) not found",
            )
        current = found
    return None


def check(entries: Sequence[ContractEntry] = MANIFEST) -> list[Discrepancy]:
    """Verify the manifest against the installed Portage; collect every mismatch.

    A single pass over *entries*: enforced tiers are checked, the documented
    tier (``INSTANCE_MEMBER``) is skipped, and any failure — a missing
    symbol, a contract violation, an introspection error — becomes a
    :class:`Discrepancy` instead of an exception. One probe settings
    snapshot backs all ``SETTINGS_MEMBER`` entries; when the probe itself
    fails, the failure is classified — a drift-class exception becomes a
    single discrepancy that refuses the start, a host-configuration error
    becomes a logged warning with the settings tier skipped (the service
    has always met those per call, and configuration validity is not the
    gate's subject — ADR 0023).

    Args:
        entries: The manifest to check — the shipped :data:`MANIFEST`
            unless a caller (tests) passes a subset.

    Returns:
        Every discrepancy found, in manifest order; empty when the host's
        Portage satisfies the manifest.
    """
    discrepancies: list[Discrepancy] = []
    settings: Any = _MISSING
    probe_error: BaseException | None = None
    if any(entry.kind is EntryKind.SETTINGS_MEMBER for entry in entries):
        settings, probe_error = _build_settings_probe()
    for entry in entries:
        if entry.kind is EntryKind.INSTANCE_MEMBER:
            continue
        try:
            if entry.kind is EntryKind.IMPORT:
                _resolve(entry.symbol)  # the point is the failure modes, not the object
                continue
            if entry.kind is EntryKind.CALLABLE:
                found = _check_callable(entry)
            elif entry.kind is EntryKind.CLASS_MEMBER:
                found = _check_class_member(entry)
            elif entry.kind is EntryKind.SETTINGS_MEMBER:
                if probe_error is not None:
                    continue  # the probe's classified outcome below carries the story
                found = _check_settings_member(entry, settings)
            else:  # pragma: no cover — EntryKind has no other member
                found = None
            if found is not None:
                expected, observed = found
                discrepancies.append(
                    Discrepancy(
                        symbol=entry.symbol,
                        expected=expected,
                        observed=observed,
                        purpose=entry.purpose,
                        used_in=entry.used_in,
                        trap=entry.trap,
                    )
                )
        except _ResolveError as exc:
            # A resolved absence is a verified fact, not an uncertainty: the
            # message names the module and the attribute that are missing.
            discrepancies.append(
                Discrepancy(
                    symbol=entry.symbol,
                    expected=_expected_contract(entry)
                    if entry.kind is not EntryKind.IMPORT
                    else "importable symbol",
                    observed=str(exc),
                    purpose=entry.purpose,
                    used_in=entry.used_in,
                    trap=entry.trap,
                )
            )
        except (ValueError, TypeError) as exc:
            # Introspection failed — the spec's "could not verify" tier.
            discrepancies.append(
                Discrepancy(
                    symbol=entry.symbol,
                    expected=_expected_contract(entry)
                    if entry.kind is not EntryKind.IMPORT
                    else "importable symbol",
                    observed=f"could not verify: {type(exc).__name__}: {exc}",
                    purpose=entry.purpose,
                    used_in=entry.used_in,
                    trap=entry.trap,
                )
            )
        except Exception as exc:  # the gate never crashes — a report, not a traceback
            discrepancies.append(
                Discrepancy(
                    symbol=entry.symbol,
                    expected="verifiable against the installed Portage",
                    observed=f"could not verify: {type(exc).__name__}: {exc}",
                    purpose=entry.purpose,
                    used_in=entry.used_in,
                    trap=entry.trap,
                )
            )
    if probe_error is not None:
        reason = f"{type(probe_error).__name__}: {probe_error}"
        if isinstance(probe_error, DRIFT_EXCEPTIONS):
            # The API moved under the gate's feet: the service cannot work,
            # and the report says why.
            discrepancies.append(
                Discrepancy(
                    symbol="portage.config (settings probe)",
                    expected="a constructible settings snapshot (the service builds one per call)",
                    observed=f"could not verify instance attributes: {reason}",
                    purpose="the settings instance attributes the reads rely on",
                    used_in="portage_read._build_settings and friends",
                    trap=None,
                )
            )
        else:
            # A host-configuration condition — a make.conf that will not
            # parse, an unreadable file — not API movement. The service has
            # always met those per call as tool errors; the gate stays in
            # its lane and leaves the tier visibly unchecked.
            logger.warning(
                "portage compatibility: the settings probe failed with a "
                "host-configuration error, not API drift — the settings "
                "instance attributes could not be verified: %s",
                reason,
            )
    return discrepancies


def host_portage_version() -> str:
    """The installed Portage's version string, or ``"unknown"``.

    Reported as context only — never a criterion (design decision 1).
    """
    try:
        import portage

        return str(getattr(portage, "VERSION", "unknown"))
    except Exception:
        return "unknown"


def render_report(discrepancies: Sequence[Discrepancy], host_version: str) -> str:
    """Render *discrepancies* as the one failure report, every field required.

    The report names each discrepancy (symbol, expected contract, observed
    state, affected capability, call sites, trap reference), then the host
    Portage version, the version the contracts were verified against, and
    the remediation hint — the administrator's and the adapting
    developer's entry point in one block.

    Args:
        discrepancies: The check's findings; must not be empty.
        host_version: The host's Portage version (:func:`host_portage_version`).

    Returns:
        The multi-line report text, for stderr (server) or stdout (doctor).
    """
    count = len(discrepancies)
    headline = f"{count} discrepancy" if count == 1 else f"{count} discrepancies"
    lines = [
        f"Portage compatibility check FAILED: {headline} between the "
        f"call-contract manifest and the installed Portage.",
        "",
    ]
    for index, discrepancy in enumerate(discrepancies, start=1):
        lines.append(f"  [{index}] {discrepancy.symbol}")
        lines.append(f"      expected: {discrepancy.expected}")
        lines.append(f"      observed: {discrepancy.observed}")
        lines.append(f"      affects:  {discrepancy.purpose}")
        lines.append(f"      used in:  {discrepancy.used_in}")
        if discrepancy.trap:
            lines.append(f"      trap:     {discrepancy.trap} (docs/portage-api-traps.md)")
        lines.append("")
    lines.append(f"Host Portage: {host_version}")
    lines.append(f"Contracts verified against: {VERIFIED_PORTAGE_VERSION}")
    lines.append(f"Remediation: {REMEDIATION_HINT}")
    return "\n".join(lines)


def run_gate() -> tuple[bool, str]:
    """The gate's single entry point: check the manifest, render on failure.

    Returns:
        ``(True, "")`` when the host's Portage satisfies the manifest,
        ``(False, report)`` otherwise — the report ready for stderr
        (server startup) or stdout (``make doctor``).
    """
    discrepancies = check()
    if not discrepancies:
        return True, ""
    return False, render_report(discrepancies, host_portage_version())
