"""Unit tests for ``mcp_gentoo.portage_read`` (add-package-info tasks 1.1–1.6,
add-package-dependencies tasks 1.1–1.4).

The adapter's core — ``_collect`` — takes every Portage handle by
injection, so the whole read path is exercised here with fakes: the unit
suite stays independent of Gentoo and Portage (openspec rule), while the
real entry points are verified in ``tests/integration``.

The fakes mirror the verified Portage 3.0.83 surface: ``cp_list`` yields
CPVs, ``aux_get`` takes a full CPV and returns the metadata tuple,
``vardb.cpv_exists`` answers installed state, and the masking lookup
yields reasons (empty means unmasked). The dependency core (bottom of
this file) adds fakes for the dep-key ``aux_get`` and for
``portage.dep.use_reduce``.
"""

from __future__ import annotations

import os
import re
import sys
import threading
import time
import types
from collections.abc import Callable, Container, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

import pytest

from mcp_gentoo import portage_read
from mcp_gentoo.portage_read import (
    DependencyResult,
    DependencyStatus,
    DepType,
    EnvironmentSource,
    EnvironmentVariable,
    FlagPackageEntry,
    InspectionResult,
    InspectionStatus,
    InstalledSearchMatch,
    InstalledSearchResult,
    InstalledTargetFacts,
    InvalidCpvError,
    PackageFlagDescription,
    PackageInfo,
    ReverseReference,
    SearchMatch,
    SearchResult,
    SearchStatus,
    UnreadablePackage,
    UseExpandValue,
    UseFlagInfo,
    UseFlagStatus,
    VersionCoverage,
    VersionInfo,
    _assemble_expands,
    _assemble_flag_info,
    _assemble_flag_names,
    _assemble_flag_packages,
    _collect,
    _conditional_pattern,
    _expand_of,
    _flag_tiers,
    _group_flag_usage,
    _host_state,
    _HostState,
    _iso_utc,
    _phrase_reasons,
    _ProfileDescriptions,
    _reference_tokens,
    _references_flag,
    _repo_revisions,
    _require_cpv,
    _resolve_dependencies,
    _scan_package_descriptions,
    _scan_profile_descriptions,
    _scan_target_facts,
    _scan_tree,
    _ScannedCpv,
    _search_orphans,
    _search_tree,
    _search_vdb,
    _split_use_flags,
    _strip_use_defaults,
    _tree_cpvs,
    inspect_package,
)

CP = "app-editors/mg"
CPV_EMPTY = "app-editors/mg-20230101"  # no description, no USE flags
CPV_OLD = "app-editors/mg-20240709"
CPV_NEW = "app-editors/mg-20260719"
ALL_CPVS = [CPV_EMPTY, CPV_OLD, CPV_NEW]

#: One row per CPV, in ``_METADATA_KEYS`` order: DESCRIPTION, KEYWORDS,
#: IUSE, LICENSE, HOMEPAGE, SLOT, PROPERTIES, RESTRICT, REQUIRED_USE,
#: SRC_URI, repository. CPV_EMPTY records nothing beyond a keyword;
#: CPV_OLD is the live-ebuild row; CPV_NEW carries constraints and a
#: multi-URI source.
METADATA: dict[str, tuple[str, ...]] = {
    CPV_EMPTY: ("", "amd64", "", "", "", "", "", "", "", "", "main"),
    CPV_OLD: (
        "MicroGnuEmacs, a port from the BSDs",
        "~alpha amd64 -hppa",
        "livecd",
        "BSD-2",
        "https://git.sr.ht/~origin/mg",
        "0",
        "live",
        "mirror strip",
        "",
        "https://dist.sr.ht/~origin/mg/snapshot/mg-20240709.tar.gz",
        "main",
    ),
    CPV_NEW: (
        "",  # task 1.3: a version may record no description
        "amd64 arm64",
        "+livecd doc",
        "GPL-2+",
        "https://codeberg.org/mg",
        "0/4",
        "",
        "",
        "livecd? ( doc )",
        "mirror://gentoo/distfiles/mg-20260719.tar.gz\nhttps://backup.example.org/mg.tar.gz",
        "main",
    ),
}


class FakeSettings:
    """Stands in for ``portage.config``; carries the effective USE only."""

    def __init__(self, use: str) -> None:
        self._use = use

    def __getitem__(self, key: str) -> str:
        if key == "USE":
            return self._use
        raise KeyError(key)


class FakePortDb:
    """Stands in for ``portdbapi``; records what it was asked for.

    ``tree`` is the merged view (``cp_list`` without ``mytree``); ``repos``
    is the per-repository view the presence walk reads — repository path
    to that repository's ``{cp: cpvs}``, insertion order becoming
    ``porttrees``. ``getRepositoryName`` is the path's basename.
    """

    def __init__(
        self,
        tree: dict[str, list[str]],
        repos: dict[str, dict[str, list[str]]] | None = None,
    ) -> None:
        self._tree = tree
        self._repos = {"/repo/main": tree} if repos is None else repos
        self.aux_get_calls: list[tuple[str, tuple[str, ...]]] = []
        self.cp_list_calls: list[tuple[str, str | None]] = []

    @property
    def porttrees(self) -> tuple[str, ...]:
        return tuple(self._repos)

    def getRepositoryName(self, path: str) -> str:
        return os.path.basename(path)

    def cp_list(self, cp: str, mytree: str | None = None) -> list[str]:
        self.cp_list_calls.append((cp, mytree))
        if mytree is None:
            return list(self._tree.get(cp, []))
        return list(self._repos.get(mytree, {}).get(cp, []))

    def aux_get(self, cpv: str, keys: tuple[str, ...]) -> list[str]:
        self.aux_get_calls.append((cpv, tuple(keys)))
        return list(METADATA[cpv])


class FakeVarDb:
    """Stands in for ``vardbapi``; ``records`` are per-CPV installation
    records, and a CPV without one reads as an all-empty record."""

    def __init__(
        self, installed: set[str], records: dict[str, dict[str, str]] | None = None
    ) -> None:
        self._installed = installed
        self._records = records or {}
        self.aux_get_calls: list[tuple[str, tuple[str, ...]]] = []

    def cpv_exists(self, cpv: str) -> bool:
        return cpv in self._installed

    def aux_get(self, cpv: str, keys: tuple[str, ...]) -> list[str]:
        self.aux_get_calls.append((cpv, tuple(keys)))
        record = self._records.get(cpv, {})
        return [record.get(key, "") for key in keys]


def collect(
    atom: str = CP,
    version: str | None = None,
    *,
    tree: dict[str, list[str]] | None = None,
    installed: set[str] | None = None,
    use: str = "doc livecd",
    masking_replies: dict[str, list[str]] | None = None,
    keyword_facts_replies: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] | None = None,
    env_facts_replies: dict[str, tuple[str, ...]] | None = None,
    sort_key: Any = str,
    repos: dict[str, dict[str, list[str]]] | None = None,
    vdb_records: dict[str, dict[str, str]] | None = None,
):
    """Run the adapter core with fakes wired to the standard shape."""
    settings = FakeSettings(use)
    merged = {CP: list(ALL_CPVS)} if tree is None else tree
    portdb = FakePortDb(merged, repos)
    vardb = FakeVarDb(set() if installed is None else installed, vdb_records)
    replies = {} if masking_replies is None else masking_replies
    facts = {} if keyword_facts_replies is None else keyword_facts_replies
    env_facts_map = {} if env_facts_replies is None else env_facts_replies

    def masking_lookup(cpv: str) -> list[str]:
        return replies.get(cpv, [])

    def keyword_facts(
        cpv: str, slot: str, keywords: str, repository: str | None
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        return facts.get(cpv, ((), ()))

    def env_facts(cpv: str, slot: str, repository: str | None) -> tuple[str, ...]:
        return env_facts_map.get(cpv, ())

    return _collect(
        atom,
        version,
        settings=settings,
        portdb=portdb,
        vardb=vardb,
        masking_lookup=masking_lookup,
        keyword_facts=keyword_facts,
        env_facts=env_facts,
        cpv_sort_key=sort_key,
    )


# --- task 1.2: version listing -----------------------------------------------


def test_package_with_several_versions_reports_every_version() -> None:
    result = collect()
    assert result.status is InspectionStatus.FOUND
    assert result.package is not None
    assert result.package.package == CP
    assert [v.cpv for v in result.package.versions] == ALL_CPVS


def test_versions_are_ordered_by_the_injected_key() -> None:
    """The adapter sorts through the injected key, never by accident."""

    def newest_first(cpv: str) -> int:
        return -int(cpv.rsplit("-", 1)[1])

    result = collect(sort_key=newest_first)
    assert result.package is not None
    # The key inverts the order the default tree listing would give.
    assert [v.cpv for v in result.package.versions] == list(reversed(ALL_CPVS))


def test_package_with_one_version_reports_that_version() -> None:
    result = collect(tree={CP: [CPV_OLD]})
    assert result.status is InspectionStatus.FOUND
    assert result.package is not None
    assert [v.cpv for v in result.package.versions] == [CPV_OLD]


def test_unknown_package_is_reported_not_found_with_no_package() -> None:
    """An empty tree answer is "unknown", never "a package with no versions"."""
    result = collect(tree={})
    assert result.status is InspectionStatus.PACKAGE_NOT_FOUND
    assert result.package is None
    assert result.reason is not None and "no package matching" in result.reason


def test_named_version_reports_only_that_version() -> None:
    result = collect(version="20260719")
    assert result.status is InspectionStatus.FOUND
    assert result.package is not None
    assert [v.cpv for v in result.package.versions] == [CPV_NEW]


def test_named_version_absent_from_the_tree_is_reported_not_found() -> None:
    """No silent substitution: the spec's "named version is not available"."""
    result = collect(version="19990101")
    assert result.status is InspectionStatus.VERSION_NOT_FOUND
    assert result.package is None
    assert result.reason is not None and "no version" in result.reason


# --- task 1.3: metadata retrieval --------------------------------------------


def test_aux_get_is_always_called_with_a_full_cpv() -> None:
    """The CPV trap guard: every recorded aux_get call carries a full CPV
    — each one passes the adapter's own guard — and asks for exactly the
    three metadata fields."""
    settings = FakeSettings("doc livecd")
    portdb = FakePortDb({CP: list(ALL_CPVS)})
    vardb = FakeVarDb(set())
    _collect(
        CP,
        None,
        settings=settings,
        portdb=portdb,
        vardb=vardb,
        masking_lookup=lambda cpv: [],
        keyword_facts=lambda cpv, slot, keywords, repository: ((), ()),
        env_facts=lambda cpv, slot, repository: (),
        cpv_sort_key=str,
    )
    assert portdb.aux_get_calls, "the fake should have been asked"
    for cpv, keys in portdb.aux_get_calls:
        _require_cpv(cpv)  # raises on category/package — the opaque trap
        assert keys == portage_read._METADATA_KEYS


@pytest.mark.parametrize(
    "bad",
    [
        "net-misc/ipcalc-ng",  # category/package — the trap's exact shape
        "mg",  # no category
        "/mg-1.0",  # empty category
        "app-editors/-1.0",  # empty package
        "a/b/c-1.0",  # two slashes
        "app-editors/mg-",  # hyphen but no digit after it
    ],
)
def test_category_package_raises_a_clear_error_not_the_opaque_one(bad: str) -> None:
    """Task 1.3: the failure names the expected shape instead of
    ``InvalidPackageName``."""
    with pytest.raises(InvalidCpvError, match="category/package-version"):
        _require_cpv(bad)


@pytest.mark.parametrize(
    "good",
    [
        "app-editors/mg-20260719",
        "net-misc/ipcalc-ng-1.0.3",
        "cat/pkg-9999",
        "cat/pkg-1.0-r1",
        "cat/pkg-0",
    ],
)
def test_full_cpvs_pass_the_guard(good: str) -> None:
    _require_cpv(good)  # no raise


def test_missing_description_yields_an_empty_string_not_a_failure() -> None:
    """CPV_EMPTY and CPV_NEW record no DESCRIPTION in the fake metadata."""
    result = collect()
    assert result.package is not None
    by_cpv = {v.cpv: v for v in result.package.versions}
    assert by_cpv[CPV_EMPTY].description == ""
    assert by_cpv[CPV_NEW].description == ""
    assert by_cpv[CPV_OLD].description == "MicroGnuEmacs, a port from the BSDs"


# --- task 1.4: installed state ------------------------------------------------


def test_installed_version_is_reported_installed() -> None:
    result = collect(installed={CPV_OLD})
    assert result.package is not None
    by_cpv = {v.cpv: v for v in result.package.versions}
    assert by_cpv[CPV_OLD].installed is True
    assert by_cpv[CPV_NEW].installed is False
    assert by_cpv[CPV_EMPTY].installed is False


def test_nothing_installed_reports_every_version_not_installed() -> None:
    result = collect(installed=set())
    assert result.package is not None
    assert all(v.installed is False for v in result.package.versions)


# --- task 1.5: masking lookup -------------------------------------------------


def test_non_empty_reason_list_reports_masked() -> None:
    result = collect(masking_replies={CPV_OLD: ["~amd64 keyword"]})
    assert result.package is not None
    by_cpv = {v.cpv: v for v in result.package.versions}
    assert by_cpv[CPV_OLD].masked is True
    assert by_cpv[CPV_NEW].masked is False
    assert by_cpv[CPV_EMPTY].masked is False


def test_empty_reason_list_reports_not_masked() -> None:
    result = collect(masking_replies={})
    assert result.package is not None
    assert all(v.masked is False for v in result.package.versions)
    assert all(v.masking_reasons == () for v in result.package.versions)


def test_masking_reasons_are_phrased_and_agree_with_the_flag() -> None:
    """The reasons field is the same lookup's phrasing — empty exactly
    when the flag is false, the dependencies tool's vocabulary preserved
    (add-package-masking task 4.1)."""
    result = collect(
        masking_replies={
            CPV_OLD: ["package.mask", "~amd64 keyword", "-x86 keyword", "license(s)"],
            CPV_NEW: ["missing keyword"],
        }
    )
    assert result.package is not None
    by_cpv = {v.cpv: v for v in result.package.versions}
    assert by_cpv[CPV_OLD].masked is True
    assert by_cpv[CPV_OLD].masking_reasons == (
        "package.mask",
        "unaccepted testing keyword amd64",
        "keyword explicitly masked (-x86)",
        "license(s)",
    )
    assert by_cpv[CPV_NEW].masked is True
    assert by_cpv[CPV_NEW].masking_reasons == ("no keyword for this host's architecture",)
    assert by_cpv[CPV_EMPTY].masked is False
    assert by_cpv[CPV_EMPTY].masking_reasons == ()


def test_masking_lookup_failure_propagates_rather_than_guessing_a_flag() -> None:
    """A raised masking lookup fails the call: every reported version
    states a definitive masked value, and a guessed ``False`` would not."""
    settings = FakeSettings("doc livecd")
    portdb = FakePortDb({CP: list(ALL_CPVS)})
    vardb = FakeVarDb(set())

    def exploding_masking(cpv: str) -> list[str]:
        raise RuntimeError("masking lookup exploded")

    with pytest.raises(RuntimeError, match="masking lookup exploded"):
        _collect(
            CP,
            None,
            settings=settings,
            portdb=portdb,
            vardb=vardb,
            masking_lookup=exploding_masking,
            keyword_facts=lambda cpv, slot, keywords, repository: ((), ()),
            env_facts=lambda cpv, slot, repository: (),
            cpv_sort_key=str,
        )


# --- USE flags and architectures ----------------------------------------------


def test_use_flags_split_against_the_effective_setting() -> None:
    """CPV_NEW carries ``+livecd doc``; with USE="doc livecd" both are on."""
    result = collect(use="doc livecd")
    assert result.package is not None
    by_cpv = {v.cpv: v for v in result.package.versions}
    new = by_cpv[CPV_NEW]
    assert new.available_use_flags == ("livecd", "doc")  # the + marker is gone
    assert new.enabled_use_flags == ("livecd", "doc")
    assert new.disabled_use_flags == ()


def test_flags_missing_from_use_are_disabled_and_order_is_kept() -> None:
    result = collect(use="doc")
    assert result.package is not None
    by_cpv = {v.cpv: v for v in result.package.versions}
    new = by_cpv[CPV_NEW]
    assert new.available_use_flags == ("livecd", "doc")
    assert new.enabled_use_flags == ("doc",)
    assert new.disabled_use_flags == ("livecd",)


def test_negated_use_token_does_not_enable_its_flag() -> None:
    """``-livecd`` in USE means off; the bare name must not match it."""
    result = collect(use="-livecd doc")
    assert result.package is not None
    by_cpv = {v.cpv: v for v in result.package.versions}
    assert by_cpv[CPV_NEW].enabled_use_flags == ("doc",)
    assert by_cpv[CPV_NEW].disabled_use_flags == ("livecd",)


def test_version_supporting_no_use_flags_reports_empty_lists() -> None:
    """Spec: "version supports no USE flags" — both lists empty, entry kept."""
    result = collect()
    assert result.package is not None
    by_cpv = {v.cpv: v for v in result.package.versions}
    empty = by_cpv[CPV_EMPTY]
    assert empty.available_use_flags == ()
    assert empty.enabled_use_flags == ()
    assert empty.disabled_use_flags == ()


def test_architectures_are_reported_as_the_tree_records_them() -> None:
    """Masked (``-hppa``) and unstable (``~alpha``) keywords are kept."""
    result = collect()
    assert result.package is not None
    by_cpv = {v.cpv: v for v in result.package.versions}
    assert by_cpv[CPV_OLD].architectures == ("~alpha", "amd64", "-hppa")
    assert by_cpv[CPV_NEW].architectures == ("amd64", "arm64")


def test_split_use_flags_helpers() -> None:
    assert _strip_use_defaults(["+curl", "geoip", "-x"]) == ("curl", "geoip", "-x")
    assert _split_use_flags(("a", "b", "c"), "a c") == (("a", "c"), ("b",))


# --- extend-package-inspection task 1.1: tree metadata fields ------------------


def test_license_homepage_and_slot_are_reported_verbatim() -> None:
    """Spec: the three identity fields ride the same aux_get read, exactly
    as the tree records them."""
    result = collect()
    assert result.package is not None
    by_cpv = {v.cpv: v for v in result.package.versions}
    assert by_cpv[CPV_OLD].license == "BSD-2"
    assert by_cpv[CPV_OLD].homepage == "https://git.sr.ht/~origin/mg"
    assert by_cpv[CPV_OLD].slot == "0"
    assert by_cpv[CPV_NEW].license == "GPL-2+"
    assert by_cpv[CPV_NEW].homepage == "https://codeberg.org/mg"
    assert by_cpv[CPV_NEW].slot == "0/4"


def test_unrecorded_tree_metadata_reports_empty_and_keeps_the_entry() -> None:
    """Spec: a field the tree records nothing for reports empty; the entry
    is still returned."""
    result = collect()
    assert result.package is not None
    by_cpv = {v.cpv: v for v in result.package.versions}
    empty = by_cpv[CPV_EMPTY]
    assert empty.license == ""
    assert empty.homepage == ""
    assert empty.slot == ""
    assert empty.required_use == ""
    assert empty.src_uri == ""
    assert empty.restricted == ()
    assert empty.live is False


def test_live_comes_from_the_properties_record() -> None:
    """Spec: the live flag is the tree's PROPERTIES record, not a guess
    from the version string."""
    result = collect()
    assert result.package is not None
    by_cpv = {v.cpv: v for v in result.package.versions}
    assert by_cpv[CPV_OLD].live is True  # PROPERTIES records "live"
    assert by_cpv[CPV_NEW].live is False
    assert by_cpv[CPV_EMPTY].live is False


def test_restricted_is_reported_as_tokens() -> None:
    result = collect()
    assert result.package is not None
    by_cpv = {v.cpv: v for v in result.package.versions}
    assert by_cpv[CPV_OLD].restricted == ("mirror", "strip")
    assert by_cpv[CPV_NEW].restricted == ()


def test_required_use_and_src_uri_are_verbatim_unparsed() -> None:
    """Spec: the free-form strings are reported exactly as recorded —
    constraint syntax and multi-line URIs included."""
    result = collect()
    assert result.package is not None
    by_cpv = {v.cpv: v for v in result.package.versions}
    assert by_cpv[CPV_NEW].required_use == "livecd? ( doc )"
    assert by_cpv[CPV_NEW].src_uri == (
        "mirror://gentoo/distfiles/mg-20260719.tar.gz\nhttps://backup.example.org/mg.tar.gz"
    )


# --- extend-package-inspection task 1.2: per-repository presence ---------------

GENTOO = "/repo/gentoo"
OVERLAY = "/repo/overlay"


def test_version_in_one_repository_lists_that_repository() -> None:
    result = collect(repos={GENTOO: {CP: list(ALL_CPVS)}})
    assert result.package is not None
    assert all(v.repositories == ("gentoo",) for v in result.package.versions)


def test_a_duplicated_version_lists_every_carrier_sorted() -> None:
    """Spec: a version carried by an overlay and by the main tree is
    reported for both."""
    repos = {GENTOO: {CP: [CPV_OLD, CPV_NEW]}, OVERLAY: {CP: [CPV_NEW]}}
    result = collect(repos=repos)
    assert result.package is not None
    by_cpv = {v.cpv: v for v in result.package.versions}
    assert by_cpv[CPV_NEW].repositories == ("gentoo", "overlay")
    assert by_cpv[CPV_OLD].repositories == ("gentoo",)


def test_the_list_is_sorted_by_name_not_by_configuration_order() -> None:
    """The order carries no priority semantics: the overlay is configured
    first, the names still come out alphabetical."""
    repos = {OVERLAY: {CP: [CPV_NEW]}, GENTOO: {CP: [CPV_NEW]}}
    result = collect(repos=repos)
    assert result.package is not None
    by_cpv = {v.cpv: v for v in result.package.versions}
    assert by_cpv[CPV_NEW].repositories == ("gentoo", "overlay")


def test_a_repository_not_carrying_the_package_contributes_nothing() -> None:
    repos = {GENTOO: {CP: list(ALL_CPVS)}, OVERLAY: {}}
    result = collect(repos=repos)
    assert result.package is not None
    assert all(v.repositories == ("gentoo",) for v in result.package.versions)


def test_the_walk_asks_each_repository_with_mytree() -> None:
    """The per-repository enumeration is the search pattern: every
    configured repository is asked for the atom's own versions."""
    portdb = FakePortDb({CP: list(ALL_CPVS)}, {GENTOO: {CP: list(ALL_CPVS)}, OVERLAY: {}})
    _collect(
        CP,
        None,
        settings=FakeSettings("doc livecd"),
        portdb=portdb,
        vardb=FakeVarDb(set()),
        masking_lookup=lambda cpv: [],
        keyword_facts=lambda cpv, slot, keywords, repository: ((), ()),
        env_facts=lambda cpv, slot, repository: (),
        cpv_sort_key=str,
    )
    walks = [(cp, tree) for cp, tree in portdb.cp_list_calls if tree is not None]
    assert walks == [(CP, GENTOO), (CP, OVERLAY)]


# --- extend-package-inspection task 2.1: installation facts from the vdb -------

VDB_RECORD: dict[str, str] = {
    "repository": "gentoo",
    "USE": "doc livecd abi_x86_64 elibc_glibc",
    "BUILD_TIME": "1718299905",
    "REPO_REVISIONS": '{"gentoo": "8f2b6a8083e321b14df7374cc4a7e02d1ede1fd4"}',
    "INHERITED": "toolchain-funcs flag-o-matic",
}


def _one_version(installed: set[str], records: dict[str, dict[str, str]] | None = None) -> Any:
    """The reported entry for ``CPV_OLD`` under the given installation."""
    result = collect(installed=installed, vdb_records=records)
    assert result.package is not None
    return {v.cpv: v for v in result.package.versions}[CPV_OLD]


def test_installed_version_reports_its_installation_record() -> None:
    """Spec: every installed fact comes from the installed database's
    record of that installation, in its designed presentation."""
    old = _one_version({CPV_OLD}, {CPV_OLD: dict(VDB_RECORD)})
    assert old.installed_from == "gentoo"
    assert old.installed_use == ("doc", "livecd", "abi_x86_64", "elibc_glibc")
    assert datetime.fromisoformat(old.installed_at) == datetime(2024, 6, 13, 17, 31, 45, tzinfo=UTC)
    assert old.repo_revision == {"gentoo": "8f2b6a8083e321b14df7374cc4a7e02d1ede1fd4"}
    assert old.inherited == ("toolchain-funcs", "flag-o-matic")


def test_a_version_that_is_not_installed_reports_no_facts() -> None:
    """Spec: the five installation facts are null for a version absent
    from the installed database."""
    new = collect(installed={CPV_OLD}, vdb_records={CPV_OLD: dict(VDB_RECORD)})
    assert new.package is not None
    entry = {v.cpv: v for v in new.package.versions}[CPV_NEW]
    assert entry.installed_from is None
    assert entry.installed_use is None
    assert entry.installed_at is None
    assert entry.repo_revision is None
    assert entry.inherited is None


def test_an_empty_record_reports_empty_and_keeps_the_entry() -> None:
    """Spec: an installed record that names no repository and carries no
    values still returns the entry — empty is definitive, absence of the
    entry would not be."""
    empty = {key: "" for key in VDB_RECORD}
    old = _one_version({CPV_OLD}, {CPV_OLD: empty})
    assert old.installed is True
    assert old.installed_from is None
    assert old.installed_use == ()
    assert old.installed_at is None
    assert old.repo_revision is None
    assert old.inherited == ()


def test_a_record_without_revisions_keeps_the_other_facts() -> None:
    """289 of the host's 2172 installed packages carry no REPO_REVISIONS;
    their other facts are still reported."""
    partial = {key: value for key, value in VDB_RECORD.items() if key != "REPO_REVISIONS"}
    old = _one_version({CPV_OLD}, {CPV_OLD: partial})
    assert old.repo_revision is None
    assert old.installed_from == "gentoo"
    assert datetime.fromisoformat(old.installed_at) == datetime(2024, 6, 13, 17, 31, 45, tzinfo=UTC)


def test_the_vdb_is_asked_only_for_installed_versions() -> None:
    """One ``aux_get`` per installed CPV — never for a version the vdb
    does not carry (its ``aux_get`` would raise for an absent CPV)."""
    vardb = FakeVarDb({CPV_OLD}, {CPV_OLD: dict(VDB_RECORD)})
    _collect(
        CP,
        None,
        settings=FakeSettings("doc livecd"),
        portdb=FakePortDb({CP: list(ALL_CPVS)}),
        vardb=vardb,
        masking_lookup=lambda cpv: [],
        keyword_facts=lambda cpv, slot, keywords, repository: ((), ()),
        env_facts=lambda cpv, slot, repository: (),
        cpv_sort_key=str,
    )
    assert vardb.aux_get_calls == [(CPV_OLD, portage_read._VDB_KEYS)]


def test_iso_utc_renders_the_epoch_and_propagates_corruption() -> None:
    rendered = _iso_utc("1718299905")
    assert rendered is not None
    assert not rendered.endswith("Z")
    assert datetime.fromisoformat(rendered) == datetime(2024, 6, 13, 17, 31, 45, tzinfo=UTC)
    assert _iso_utc("") is None
    assert _iso_utc("   ") is None
    with pytest.raises(ValueError):
        _iso_utc("yesterday")


def test_repo_revisions_parses_the_record_and_propagates_corruption() -> None:
    assert _repo_revisions('{"gentoo": "abc123"}') == {"gentoo": "abc123"}
    assert _repo_revisions("") is None
    with pytest.raises(ValueError):  # JSONDecodeError is a ValueError
        _repo_revisions("not json")


# --- add-package-keywords task 4.1: the keyword-facts wiring --------------------


def test_keyword_facts_receive_the_version_and_the_tree_repository() -> None:
    """The facts closure is fed exactly what Portage's own matching needs:
    the full CPV, the slot, the tree ``KEYWORDS``, and the tree-resolved
    repository — the ``::repo`` match input (trap 33). The vdb's
    ``installed_from`` answers a different question and is not passed."""
    calls: list[tuple[str, str, str, str | None]] = []

    def keyword_facts(
        cpv: str, slot: str, keywords: str, repository: str | None
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        calls.append((cpv, slot, keywords, repository))
        return (), ()

    _collect(
        CP,
        None,
        settings=FakeSettings("doc livecd"),
        portdb=FakePortDb({CP: list(ALL_CPVS)}),
        vardb=FakeVarDb(set()),
        masking_lookup=lambda cpv: [],
        keyword_facts=keyword_facts,
        env_facts=lambda cpv, slot, repository: (),
        cpv_sort_key=str,
    )
    by_cpv = {call[0]: call for call in calls}
    assert set(by_cpv) == set(ALL_CPVS)
    for cpv, (_, slot, keywords, repository) in by_cpv.items():
        row = METADATA[cpv]
        assert slot == row[5]  # SLOT
        assert keywords == row[1]  # KEYWORDS
        assert repository == row[10]  # repository


def test_keyword_facts_land_in_the_version_fields() -> None:
    """The configured/effective tokens of one version come back exactly as
    the facts closure answered — the resolution itself is Portage's
    (traps 31–34), the wiring only carries it."""
    result = collect(
        keyword_facts_replies={
            CPV_OLD: (("amd64",), ("amd64",)),
            CPV_NEW: (("~arm64",), ()),
        }
    )
    assert result.package is not None
    by_cpv = {version.cpv: version for version in result.package.versions}
    assert by_cpv[CPV_OLD].configured_keywords == ("amd64",)
    assert by_cpv[CPV_OLD].effective_keywords == ("amd64",)
    assert by_cpv[CPV_NEW].configured_keywords == ("~arm64",)
    assert by_cpv[CPV_NEW].effective_keywords == ()
    assert by_cpv[CPV_EMPTY].configured_keywords == ()
    assert by_cpv[CPV_EMPTY].effective_keywords == ()


# --- add-package-env-inspection task 1.1: the env-facts wiring --------------------


def test_env_facts_receive_the_version_slot_and_tree_repository() -> None:
    """The env-facts closure is fed the full CPV, the slot, and the
    tree-resolved repository — the ``::repo`` match input (traps 33 and 62).
    The vdb's ``installed_from`` answers a different question and is not
    passed."""
    calls: list[tuple[str, str, str | None]] = []

    def env_facts(cpv: str, slot: str, repository: str | None) -> tuple[str, ...]:
        calls.append((cpv, slot, repository))
        return ()

    _collect(
        CP,
        None,
        settings=FakeSettings("doc livecd"),
        portdb=FakePortDb({CP: list(ALL_CPVS)}),
        vardb=FakeVarDb(set()),
        masking_lookup=lambda cpv: [],
        keyword_facts=lambda cpv, slot, keywords, repository: ((), ()),
        env_facts=env_facts,
        cpv_sort_key=str,
    )
    by_cpv = {call[0]: call for call in calls}
    assert set(by_cpv) == set(ALL_CPVS)
    for cpv, (_, slot, repository) in by_cpv.items():
        row = METADATA[cpv]
        assert slot == row[5]  # SLOT
        assert repository == row[10]  # repository


def test_env_facts_land_in_the_version_fields() -> None:
    """The env names of one version come back exactly as the facts closure
    answered — the matching itself is Portage's (trap 62), the wiring only
    carries it. A version the closure did not answer reports the empty
    default and is still returned."""
    result = collect(env_facts_replies={CPV_OLD: ("lto.conf",), CPV_NEW: ("no-march.conf",)})
    assert result.package is not None
    by_cpv = {version.cpv: version for version in result.package.versions}
    assert by_cpv[CPV_OLD].envs == ("lto.conf",)
    assert by_cpv[CPV_NEW].envs == ("no-march.conf",)
    assert by_cpv[CPV_EMPTY].envs == ()


# --- task 1.6: one settings snapshot per call ---------------------------------


def test_settings_is_built_once_and_passed_through_to_every_handle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The design decision 7 contract: one ``portage.config`` per call,
    and the same object reaches the tree, the vdb, the masking binding,
    and the keyword-facts binding.
    """
    sentinel_settings = FakeSettings("doc")
    built: list[Any] = []
    received: dict[str, Any] = {}
    portdb_instance = FakePortDb({CP: [CPV_NEW]})
    vardb_instance = FakeVarDb(set())

    def fake_build_settings() -> Any:
        built.append(sentinel_settings)
        return sentinel_settings

    def fake_build_portdb(settings: Any) -> Any:
        received["portdb"] = settings
        return portdb_instance

    def fake_build_vardb(settings: Any) -> Any:
        received["vardb"] = settings
        return vardb_instance

    def fake_build_masking(settings: Any, portdb: Any) -> Any:
        received["masking"] = (settings, portdb)
        return lambda cpv: []

    def fake_build_keyword_facts(settings: Any) -> Any:
        received["keyword_facts"] = (settings,)
        return lambda cpv, slot, keywords, repository: ((), ())

    def fake_build_sort_key() -> Any:
        received["sort_key"] = True
        return str

    monkeypatch.setattr(portage_read, "_build_settings", fake_build_settings)
    monkeypatch.setattr(portage_read, "_build_portdb", fake_build_portdb)
    monkeypatch.setattr(portage_read, "_build_vardb", fake_build_vardb)
    monkeypatch.setattr(portage_read, "_build_masking_lookup", fake_build_masking)
    monkeypatch.setattr(portage_read, "_build_keyword_facts", fake_build_keyword_facts)
    monkeypatch.setattr(portage_read, "_build_cp_sort_key", fake_build_sort_key)

    result = inspect_package(CP)

    assert len(built) == 1, "exactly one settings snapshot per call"
    assert received["portdb"] is sentinel_settings
    assert received["vardb"] is sentinel_settings
    assert received["masking"] == (sentinel_settings, portdb_instance)
    assert received["keyword_facts"] == (sentinel_settings,)
    assert received["sort_key"] is True
    assert result.status is InspectionStatus.FOUND


def test_vardbapi_receives_the_settings_as_a_keyword(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Trap 7: ``vardbapi``'s first positional parameter is an unused
    legacy ``categories`` — a positional call silently discards the
    per-call settings snapshot and falls back to the global legacy
    settings proxy, which races on cold concurrent starts. The binding
    must be a keyword.

    Fake modules are injected into ``sys.modules`` so the adapter's
    lazy ``from portage.dbapi.vartree import vardbapi`` resolves to the
    fake without the unit suite importing Portage.
    """
    captured: dict[str, Any] = {}

    class FakeVardbApi:
        def __init__(
            self, categories: Any = None, settings: Any = None, vartree: Any = None
        ) -> None:
            captured["categories"] = categories
            captured["settings"] = settings

    fake_portage = types.ModuleType("portage")
    fake_dbapi = types.ModuleType("portage.dbapi")
    fake_vartree = types.ModuleType("portage.dbapi.vartree")
    fake_vartree.vardbapi = FakeVardbApi  # type: ignore[attr-defined]
    fake_dbapi.vartree = fake_vartree  # type: ignore[attr-defined]
    fake_portage.dbapi = fake_dbapi  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "portage", fake_portage)
    monkeypatch.setitem(sys.modules, "portage.dbapi", fake_dbapi)
    monkeypatch.setitem(sys.modules, "portage.dbapi.vartree", fake_vartree)

    sentinel = object()
    portage_read._build_vardb(sentinel)

    assert captured == {"categories": None, "settings": sentinel}


def test_concurrent_calls_never_hold_the_adapter_at_the_same_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Trap 7 follow-through: Portage's lazy global state is not
    thread-safe, so the adapter serializes its reads on a module lock.
    Two concurrent ``inspect_package`` calls must never be inside the
    Portage path at once — the counter lives inside the core, and the
    sleep widens the window so that an unserialized run overlaps
    visibly.
    """
    observed = {"active": 0, "max_active": 0}
    observe_lock = threading.Lock()

    def fake_build_settings() -> Any:
        return FakeSettings("doc")

    def fake_build_portdb(settings: Any) -> Any:
        return FakePortDb({CP: list(ALL_CPVS)})

    def fake_build_vardb(settings: Any) -> Any:
        return FakeVarDb(set())

    def fake_build_masking(settings: Any, portdb: Any) -> Any:
        return lambda cpv: []

    def fake_build_sort_key() -> Any:
        return str

    def counting_collect(*args: Any, **kwargs: Any) -> InspectionResult:
        with observe_lock:
            observed["active"] += 1
            observed["max_active"] = max(observed["max_active"], observed["active"])
        time.sleep(0.02)
        with observe_lock:
            observed["active"] -= 1
        return InspectionResult(status=InspectionStatus.FOUND, package=None)

    monkeypatch.setattr(portage_read, "_build_settings", fake_build_settings)
    monkeypatch.setattr(portage_read, "_build_portdb", fake_build_portdb)
    monkeypatch.setattr(portage_read, "_build_vardb", fake_build_vardb)
    monkeypatch.setattr(portage_read, "_build_masking_lookup", fake_build_masking)
    monkeypatch.setattr(portage_read, "_build_cp_sort_key", fake_build_sort_key)
    monkeypatch.setattr(portage_read, "_collect", counting_collect)

    threads = [threading.Thread(target=portage_read.inspect_package, args=(CP,)) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert observed["max_active"] == 1, "the adapter must serialize its Portage reads"


# --- task 1.1: the dataclasses carry no Portage types -------------------------


def test_result_types_are_plain_value_objects() -> None:
    """The boundary contract: what leaves the adapter is project types —
    frozen, slotted dataclasses, not handles."""
    result = collect()
    assert result.package is not None
    version = result.package.versions[0]
    assert isinstance(version, VersionInfo)
    assert isinstance(result.package, PackageInfo)
    with pytest.raises(AttributeError):
        version.cpv = "tampered"  # type: ignore[misc]
    assert not hasattr(result, "__dict__")


# --- add-package-dependencies: the dependency core ---------------------------
#
# The same injection contract as ``_collect``: ``_resolve_dependencies``
# takes the tree, the masking lookup, the version key, and the USE
# evaluator by injection, so the whole dependency path runs here without
# Portage. The ``use_reduce`` fake replies with what the real evaluator
# produces for the given USE — the fake pins the wiring (aux keys,
# uselist, eapi, ``flat=False``), the real evaluation is exercised in
# ``tests/integration``.

DEFAULT_DEP_RAW = "app-crypt/rhash:0="
DEFAULT_EAPI = "8"


class DepPortDb:
    """Stands in for ``portdbapi`` for the dependency core.

    ``aux_get`` answers the dep key and EAPI as a two-element list and
    records every call, so the tests can pin the exact keys asked for.
    """

    def __init__(self, tree: dict[str, list[str]], deps: dict[str, tuple[str, str]]) -> None:
        self._tree = tree
        self._deps = deps
        self.aux_get_calls: list[tuple[str, tuple[str, ...]]] = []

    def cp_list(self, cp: str) -> list[str]:
        return list(self._tree.get(cp, []))

    def aux_get(self, cpv: str, keys: tuple[str, ...]) -> list[str]:
        self.aux_get_calls.append((cpv, tuple(keys)))
        raw, eapi = self._deps[cpv]
        return [raw, eapi]


class FakeUseReduce:
    """Stands in for ``portage.dep.use_reduce``; records every call."""

    def __init__(self, replies: dict[str, list[Any]]) -> None:
        self._replies = replies
        self.calls: list[dict[str, Any]] = []

    def __call__(self, raw: str, *, uselist: Any, eapi: Any, flat: Any) -> list[Any]:
        self.calls.append({"raw": raw, "uselist": uselist, "eapi": eapi, "flat": flat})
        return self._replies[raw]


def resolve_deps(
    atom: str = CP,
    version: str | None = None,
    dep_type: DepType = DepType.RDEPEND,
    *,
    tree: dict[str, list[str]] | None = None,
    use: str = "doc livecd",
    masking_replies: dict[str, list[str]] | None = None,
    deps: dict[str, tuple[str, str]] | None = None,
    reduce_replies: dict[str, list[Any]] | None = None,
    sort_key: Any = str,
) -> tuple[DependencyResult, DepPortDb, FakeUseReduce]:
    """Run the dependency core with fakes wired to the standard shape."""
    settings = FakeSettings(use)
    default_deps = {cpv: (DEFAULT_DEP_RAW, DEFAULT_EAPI) for cpv in ALL_CPVS}
    if deps is not None:
        default_deps.update(deps)
    portdb = DepPortDb({CP: list(ALL_CPVS)} if tree is None else tree, default_deps)
    default_replies: dict[str, list[Any]] = {DEFAULT_DEP_RAW: ["app-crypt/rhash:0="]}
    if reduce_replies is not None:
        default_replies.update(reduce_replies)
    use_reduce = FakeUseReduce(default_replies)
    replies = {} if masking_replies is None else masking_replies

    result = _resolve_dependencies(
        atom,
        version,
        dep_type,
        settings=settings,
        portdb=portdb,
        masking_lookup=lambda cpv: replies.get(cpv, []),
        cpv_sort_key=sort_key,
        use_reduce=use_reduce,
    )
    return result, portdb, use_reduce


# --- task 1.2: version resolution ---------------------------------------------


def test_named_version_is_resolved_even_when_masked() -> None:
    """A named version is reported as named — masking does not filter it
    (spec: the named version is reported)."""
    result, _, _ = resolve_deps(
        version="20260719",
        masking_replies={CPV_NEW: ["~amd64 keyword"]},
    )
    assert result.status is DependencyStatus.FOUND
    assert result.version == CPV_NEW
    assert result.dependencies  # the named version's deps are read


def test_omitted_version_resolves_to_the_newest_unmasked() -> None:
    result, _, _ = resolve_deps()
    assert result.status is DependencyStatus.FOUND
    assert result.version == CPV_NEW  # newest of ALL_CPVS, all unmasked


def test_masked_newest_versions_are_skipped_downward() -> None:
    """Design decision 3: descend from the highest toward stable."""
    result, _, _ = resolve_deps(
        masking_replies={CPV_NEW: ["~amd64 keyword"], CPV_OLD: ["package.mask"]},
    )
    assert result.status is DependencyStatus.FOUND
    assert result.version == CPV_EMPTY


def test_all_versions_masked_reports_the_status_and_a_phrased_reason() -> None:
    """Spec: versions exist for the host architecture but every one is
    masked — the reason phrases the newest architecture-carrying
    version's masking (design decision 5)."""
    result, _, _ = resolve_deps(
        masking_replies={
            CPV_NEW: ["~amd64 keyword"],
            CPV_OLD: ["package.mask"],
            CPV_EMPTY: ["missing keyword"],
        },
    )
    assert result.status is DependencyStatus.ALL_VERSIONS_MASKED
    assert result.version is None
    assert result.dependencies == ()
    assert result.reason is not None
    assert "unaccepted testing keyword amd64" in result.reason  # CPV_NEW's reason


def test_no_version_for_the_host_architecture_is_its_own_status() -> None:
    """Every version reports ``missing keyword``: the package carries no
    version for the host architecture at all."""
    result, _, _ = resolve_deps(
        masking_replies={cpv: ["missing keyword"] for cpv in ALL_CPVS},
    )
    assert result.status is DependencyStatus.NO_VERSION_FOR_ARCHITECTURE
    assert result.version is None
    assert result.dependencies == ()
    assert result.reason is not None and "architecture" in result.reason


def test_unknown_package_reports_package_not_found_with_a_reason() -> None:
    result, _, _ = resolve_deps(tree={})
    assert result.status is DependencyStatus.PACKAGE_NOT_FOUND
    assert result.version is None
    assert result.dependencies == ()
    assert result.reason


def test_named_version_absent_from_the_tree_is_not_substituted() -> None:
    """Spec: no silent substitution — the named version is reported absent."""
    result, _, _ = resolve_deps(version="19990101")
    assert result.status is DependencyStatus.VERSION_NOT_FOUND
    assert result.version is None
    assert result.dependencies == ()
    assert result.reason is not None and "19990101" in result.reason


# --- task 1.3: dependency extraction ------------------------------------------


def test_a_plain_atom_is_reported_as_declared() -> None:
    """Operators and slots survive exactly as the tree records them
    (spec: declared atoms, not resolved versions)."""
    raw = ">=dev-libs/libbsd-0.7.0 sys-libs/ncurses:0="
    result, _, _ = resolve_deps(
        version="20260719",
        deps={CPV_NEW: (raw, "8")},
        reduce_replies={raw: [">=dev-libs/libbsd-0.7.0", "sys-libs/ncurses:0="]},
    )
    assert result.dependencies == (
        {"atom": ">=dev-libs/libbsd-0.7.0"},
        {"atom": "sys-libs/ncurses:0="},
    )


def test_an_or_group_is_reported_as_alternatives() -> None:
    """Design decision 4: the ``||`` marker collapses into an ``or``
    entry wrapping its alternatives — never a flat required list."""
    raw = "dev-build/make || ( app-alternatives/gpg app-crypt/gnupg )"
    result, _, _ = resolve_deps(
        version="20260719",
        deps={CPV_NEW: (raw, "8")},
        reduce_replies={raw: ["dev-build/make", "||", ["app-alternatives/gpg", "app-crypt/gnupg"]]},
    )
    assert result.dependencies == (
        {"atom": "dev-build/make"},
        {"or": [{"atom": "app-alternatives/gpg"}, {"atom": "app-crypt/gnupg"}]},
    )


def test_a_blocker_is_marked_as_a_blocker() -> None:
    """Spec: a blocker is marked as a blocker, keeping its ``!`` marker."""
    raw = "!net-misc/ipcalc"
    result, _, _ = resolve_deps(
        version="20260719",
        deps={CPV_NEW: (raw, "8")},
        reduce_replies={raw: ["!net-misc/ipcalc"]},
    )
    assert result.dependencies == ({"blocker": "!net-misc/ipcalc"},)


def test_a_use_conditional_gated_by_a_disabled_flag_is_excluded() -> None:
    """The reply encodes the real evaluator's answer for USE without
    ``curl``: the gated dependency is out, the ungated one stays."""
    raw = "virtual/libiconv curl? ( net-misc/curl )"
    result, _, _ = resolve_deps(
        version="20260719",
        use="doc",
        deps={CPV_NEW: (raw, "8")},
        reduce_replies={raw: ["virtual/libiconv"]},
    )
    assert result.dependencies == ({"atom": "virtual/libiconv"},)


def test_a_use_conditional_gated_by_an_enabled_flag_is_included() -> None:
    """The mirror case: ``doc`` is on the host, so the gated dependency
    is in — and the evaluator was handed the host's effective USE."""
    raw = "doc? ( app-text/asciidoc ) curl? ( net-misc/curl )"
    result, _, use_reduce = resolve_deps(
        version="20260719",
        use="doc livecd",
        deps={CPV_NEW: (raw, "8")},
        reduce_replies={raw: ["app-text/asciidoc"]},
    )
    assert result.dependencies == ({"atom": "app-text/asciidoc"},)
    assert use_reduce.calls[0]["uselist"] == ["doc", "livecd"]


def test_the_evaluator_is_called_with_the_eapi_and_flat_false() -> None:
    """Task 1.3 wiring: the dep key and EAPI are read in one ``aux_get``;
    the evaluator gets the ebuild's EAPI and — trap 5 — ``flat=False``."""
    result, portdb, use_reduce = resolve_deps(version="20260719")
    assert portdb.aux_get_calls == [(CPV_NEW, ("RDEPEND", "EAPI"))]
    call = use_reduce.calls[0]
    assert call["raw"] == DEFAULT_DEP_RAW
    assert call["uselist"] == ["doc", "livecd"]
    assert call["eapi"] == DEFAULT_EAPI
    assert call["flat"] is False


@pytest.mark.parametrize("dep_type", list(DepType))
def test_each_dep_type_reads_its_own_aux_key(dep_type: DepType) -> None:
    """Spec: a tool reports only its own type — the aux key is the type."""
    _, portdb, _ = resolve_deps(version="20260719", dep_type=dep_type)
    assert portdb.aux_get_calls == [(CPV_NEW, (dep_type.value, "EAPI"))]


def test_phrase_reasons_keeps_content_not_form() -> None:
    """Design decision 5: the raw reasons are internal strings; the
    phrasing keeps their content. Anything outside the vocabulary passes
    through unchanged."""
    assert _phrase_reasons(["~amd64 keyword"]) == "unaccepted testing keyword amd64"
    assert _phrase_reasons(["-arm keyword"]) == "keyword explicitly masked (-arm)"
    assert (
        _phrase_reasons(["package.mask", "missing keyword"])
        == "package.mask, no keyword for this host's architecture"
    )
    assert _phrase_reasons(["LICENSE: blah"]) == "LICENSE: blah"


# --- task 1.4: the wired result -------------------------------------------------


def test_found_carries_the_resolved_version_and_a_non_empty_dependency_list() -> None:
    result, _, _ = resolve_deps(version="20260719")
    assert result.status is DependencyStatus.FOUND
    assert result.version == CPV_NEW
    assert result.dependencies
    assert result.reason is None


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"tree": {}}, DependencyStatus.PACKAGE_NOT_FOUND),
        ({"version": "19990101"}, DependencyStatus.VERSION_NOT_FOUND),
        (
            {"masking_replies": {cpv: ["missing keyword"] for cpv in ALL_CPVS}},
            DependencyStatus.NO_VERSION_FOR_ARCHITECTURE,
        ),
        (
            {"masking_replies": {cpv: ["package.mask"] for cpv in ALL_CPVS}},
            DependencyStatus.ALL_VERSIONS_MASKED,
        ),
    ],
)
def test_every_failure_status_carries_a_non_empty_reason(
    kwargs: dict[str, Any], expected: DependencyStatus
) -> None:
    result, _, _ = resolve_deps(**kwargs)
    assert result.status is expected
    assert result.reason, f"{expected} must carry a reason"
    assert result.version is None
    assert result.dependencies == ()


def test_get_dependencies_builds_one_settings_snapshot_per_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The design decision 6 contract: one settings snapshot and one tree
    handle per call, and the same objects reach the masking binding and
    the core."""
    sentinel_settings = FakeSettings("doc")
    built: list[Any] = []
    received: dict[str, Any] = {}
    portdb_instance = DepPortDb({CP: [CPV_NEW]}, {CPV_NEW: (DEFAULT_DEP_RAW, DEFAULT_EAPI)})
    use_reduce_instance = FakeUseReduce({DEFAULT_DEP_RAW: ["app-crypt/rhash:0="]})

    def fake_build_settings() -> Any:
        built.append(sentinel_settings)
        return sentinel_settings

    def fake_build_portdb(settings: Any) -> Any:
        received["portdb"] = settings
        return portdb_instance

    def fake_build_masking(settings: Any, portdb: Any) -> Any:
        received["masking"] = (settings, portdb)
        return lambda cpv: []

    def fake_build_sort_key() -> Any:
        received["sort_key"] = True
        return str

    def fake_build_use_reduce() -> Any:
        received["use_reduce"] = True
        return use_reduce_instance

    monkeypatch.setattr(portage_read, "_build_settings", fake_build_settings)
    monkeypatch.setattr(portage_read, "_build_portdb", fake_build_portdb)
    monkeypatch.setattr(portage_read, "_build_masking_lookup", fake_build_masking)
    monkeypatch.setattr(portage_read, "_build_cp_sort_key", fake_build_sort_key)
    monkeypatch.setattr(portage_read, "_build_use_reduce", fake_build_use_reduce)

    result = portage_read.get_dependencies(CP, None, DepType.RDEPEND)

    assert len(built) == 1, "exactly one settings snapshot per call"
    assert received["portdb"] is sentinel_settings
    assert received["masking"] == (sentinel_settings, portdb_instance)
    assert received["sort_key"] is True
    assert received["use_reduce"] is True
    assert result.status is DependencyStatus.FOUND


def test_dependency_result_is_a_plain_value_object() -> None:
    """The boundary contract: what leaves the adapter for the dependency
    path is a frozen, slotted dataclass, not a Portage handle."""
    result, _, _ = resolve_deps(version="20260719")
    assert isinstance(result, DependencyResult)
    with pytest.raises(AttributeError):
        result.version = "tampered"  # type: ignore[misc]
    assert not hasattr(result, "__dict__")


# ---------------------------------------------------------------------------
# USE-flag core (add-use-flags tasks 1.2–1.7)
#
# The scan, grouping, reference detection, description sources, and the
# assembly functions all take injected handles and plain values, so the whole
# path is exercised here with fakes — no Portage, no Gentoo (openspec rule).
# The builders that bind the real Portage entry points are verified in
# tests/integration.
# ---------------------------------------------------------------------------

FLAG = "ssl"

CPV_A = CPV_OLD  # app-editors/mg-20240709
CPV_B = CPV_NEW  # app-editors/mg-20260719


def make_aux_get(metadata: dict[str, dict[str, str] | None]):
    """Fake ``aux_get``: per-CPV key maps; ``None`` means unreadable."""

    def aux_get(cpv: str, keys: tuple[str, ...]) -> list[str] | None:
        entry = metadata.get(cpv)
        if entry is None:
            return None
        return [entry.get(key, "") for key in keys]

    return aux_get


def fake_split(cpv: str) -> tuple[str, str]:
    """Stand-in for the bound ``catpkgsplit`` split on test-shaped CPVs."""
    slash = cpv.rfind("/")
    hyphen = cpv.index("-", slash)
    return cpv[:hyphen], cpv[hyphen + 1 :]


def scan_record(cpv: str, iuse: str = "", deps: tuple[tuple[str, str], ...] = ()) -> _ScannedCpv:
    return _ScannedCpv(cpv=cpv, iuse=iuse, deps=deps)


def group(
    records: tuple[_ScannedCpv, ...],
    unreadable: tuple[UnreadablePackage, ...] = (),
    repos: dict[str, str] | None = None,
) -> tuple[FlagPackageEntry, ...]:
    """Run the grouping core with fakes wired to the standard shape."""
    mapping = {} if repos is None else repos
    return _group_flag_usage(
        records,
        unreadable,
        flag=FLAG,
        repo_of=lambda cpv: mapping.get(cpv, "main"),
        split_cpv=fake_split,
        cpv_sort_key=str,
    )


def make_repo(
    tmp_path, name: str, *, use_desc: str | None = None, desc_files: dict[str, str] | None = None
) -> str:
    """A fake repository with optional profile description files."""
    repo = tmp_path / name
    profiles = repo / "profiles"
    profiles.mkdir(parents=True)
    if use_desc is not None:
        (profiles / "use.desc").write_text(use_desc, encoding="utf-8")
    if desc_files:
        desc_dir = profiles / "desc"
        desc_dir.mkdir()
        for filename, content in desc_files.items():
            (desc_dir / filename).write_text(content, encoding="utf-8")
    return str(repo)


def host(
    use: str = "",
    *,
    forced: tuple[str, ...] = (),
    masked: tuple[str, ...] = (),
    expand: tuple[str, ...] = (),
) -> _HostState:
    return _HostState(
        use=frozenset(use.split()),
        forced=frozenset(forced),
        masked=frozenset(masked),
        use_expand=expand,
    )


def described(
    by_flag: dict[str, tuple[tuple[str, str], ...]] | None = None,
    expand_values: dict[str, dict[str, tuple[tuple[str, str], ...]]] | None = None,
) -> _ProfileDescriptions:
    return _ProfileDescriptions(by_flag=by_flag or {}, expand_values=expand_values or {})


# --- task 1.3: the fault-tolerant scan ---------------------------------------


def test_scan_tree_deduplicates_and_reads_every_version() -> None:
    """Duplicate CPVs (the same version in several repositories) are read
    once — ``aux_get`` resolves a duplicated CPV to the winning repository
    anyway (design decision 8)."""
    metadata = {CPV_A: {"IUSE": "doc"}, CPV_B: {"IUSE": "+ssl doc"}}
    records, unreadable = _scan_tree(
        [CPV_A, CPV_B, CPV_A],
        keys=("IUSE",),
        aux_get=make_aux_get(metadata),
    )
    assert [rec.cpv for rec in records] == [CPV_A, CPV_B]
    assert unreadable == ()


def test_scan_tree_records_unreadable_versions() -> None:
    """A version whose metadata cannot be read becomes an ``unreadable``
    entry with a reason, never a failed scan (design decision 2)."""
    metadata = {CPV_A: {"IUSE": "doc"}, CPV_B: None}
    records, unreadable = _scan_tree(
        [CPV_A, CPV_B],
        keys=("IUSE",),
        aux_get=make_aux_get(metadata),
    )
    assert [rec.cpv for rec in records] == [CPV_A]
    assert len(unreadable) == 1
    assert unreadable[0].cpv == CPV_B
    assert unreadable[0].reason


def test_scan_tree_reads_dep_keys_beside_iuse() -> None:
    metadata = {CPV_A: {"IUSE": "ssl", "RDEPEND": "ssl? ( dev-libs/openssl )"}}
    records, _ = _scan_tree(
        [CPV_A],
        keys=("IUSE", "RDEPEND"),
        aux_get=make_aux_get(metadata),
    )
    assert records[0].iuse == "ssl"
    assert records[0].deps == (("RDEPEND", "ssl? ( dev-libs/openssl )"),)


def test_scan_tree_reports_progress(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(portage_read, "_PROGRESS_EVERY", 2)
    cpvs = [f"cat/pkg-{i:04d}" for i in range(4)]
    metadata = {cpv: {"IUSE": "doc"} for cpv in cpvs}
    seen: list[tuple[int, int]] = []
    _scan_tree(
        cpvs,
        keys=("IUSE",),
        aux_get=make_aux_get(metadata),
        progress=lambda done, total: seen.append((done, total)),
    )
    assert (2, 4) in seen
    assert (4, 4) in seen


def test_scan_tree_abort_stops_early(monkeypatch: pytest.MonkeyPatch) -> None:
    """An abort stops the scan and returns the partial result — the basis
    for cancellation releasing the Portage lock (design decision 13)."""
    monkeypatch.setattr(portage_read, "_PROGRESS_EVERY", 100)
    cpvs = [f"cat/pkg-{i:04d}" for i in range(10)]
    metadata = {cpv: {"IUSE": "doc"} for cpv in cpvs}
    calls = {"n": 0}

    def should_abort() -> bool:
        calls["n"] += 1
        return calls["n"] > 3

    records, _unreadable = _scan_tree(
        cpvs,
        keys=("IUSE",),
        aux_get=make_aux_get(metadata),
        should_abort=should_abort,
    )
    assert len(records) == 3


def test_group_flag_usage_all_versions() -> None:
    """Every version declares the flag → ``all_versions``, no version list."""
    records = (scan_record(CPV_A, "doc ssl"), scan_record(CPV_B, "+ssl doc"))
    entries = group(records)
    assert len(entries) == 1
    entry = entries[0]
    assert entry.package == "app-editors/mg"
    assert entry.repository == "main"
    assert entry.declared == VersionCoverage(all_versions=True, versions=())
    assert entry.referenced == VersionCoverage(all_versions=False, versions=())


def test_group_flag_usage_some_versions() -> None:
    """Only some versions declare → the explicit version list."""
    records = (scan_record(CPV_A, "doc"), scan_record(CPV_B, "ssl doc"))
    entries = group(records)
    assert entries[0].declared == VersionCoverage(all_versions=False, versions=("20260719",))


def test_group_flag_usage_unreadable_blocks_all_versions() -> None:
    """An unreadable version of the package blocks the all-versions claim
    even when every readable version declares the flag (design decision 2)."""
    records = (scan_record(CPV_A, "ssl doc"),)
    unreadable = (UnreadablePackage(cpv=CPV_B, reason="broken"),)
    entries = group(records, unreadable)
    assert entries[0].declared == VersionCoverage(all_versions=False, versions=("20240709",))
    assert entries[0].referenced.all_versions is False


def test_group_flag_usage_reference_dimension() -> None:
    """The referenced dimension is computed from the dep strings."""
    records = (
        scan_record(CPV_A, "doc", deps=(("RDEPEND", "ssl? ( dev-libs/openssl )"),)),
        scan_record(CPV_B, "doc", deps=(("RDEPEND", "dev-libs/openssl[ssl]"),)),
    )
    entries = group(records)
    assert entries[0].referenced == VersionCoverage(all_versions=True, versions=())
    assert entries[0].declared == VersionCoverage(all_versions=False, versions=())


def test_group_flag_usage_repository_is_the_newest_versions() -> None:
    """The entry names the winning repository of the package's newest
    version (design decision 8)."""
    records = (scan_record(CPV_A, "ssl"), scan_record(CPV_B, "ssl"))
    entries = group(records, repos={CPV_A: "main", CPV_B: "overlay"})
    assert entries[0].repository == "overlay"


def test_group_flag_usage_skips_packages_without_the_flag() -> None:
    records = (scan_record(CPV_A, "doc"), scan_record("dev-libs/openssl-3.0.0", "doc"))
    assert group(records) == ()


# --- task 1.4: reference detection --------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        "ssl? ( dev-libs/openssl )",
        "(ssl? ( dev-libs/openssl ) )",
        "|| ( ssl? ( a ) b )",
        "G? ( ssl? ( a ) )",
        "x10baseT? ( a ) ssl? ( dev-libs/openssl )",
    ],
)
def test_references_flag_conditional(raw: str) -> None:
    """``flag?`` conditionals count, nested and inside OR groups included —
    detection is positional, so nesting depth is irrelevant."""
    assert _references_flag(raw, FLAG)


@pytest.mark.parametrize(
    "raw",
    [
        "dev-libs/openssl[ssl]",
        "dev-libs/openssl[+ssl]",
        "dev-libs/openssl[-ssl]",
        "dev-libs/openssl[ssl?]",
        "dev-libs/openssl[ssl=]",
        "dev-libs/openssl[ssl,http]",
        "dev-libs/openssl[ssl http]",
    ],
)
def test_references_flag_usedep_forms(raw: str) -> None:
    """``pkg[flag]`` USE-dependencies count with every modifier the spec
    names — the manner is detected but not reported."""
    assert _references_flag(raw, FLAG)


@pytest.mark.parametrize(
    "raw",
    [
        "myssl? ( dev-libs/openssl )",
        "abi_x86_ssl? ( a )",
        "dev-libs/openssl[myssl]",
        "dev-libs/openssl[sslx]",
        ">=dev-libs/openssl-3.0.0",
        "dev-libs/openssl:0=",
        "!net-misc/ipcalc",
        "doc? ( dev-libs/openssl )",
        "",
    ],
)
def test_references_flag_no_false_positives(raw: str) -> None:
    """Longer flag names ending in the queried one are different tokens;
    plain atoms, slots, blockers, and other flags never match."""
    assert not _references_flag(raw, FLAG)


def test_references_flag_hyphenated_names_are_whole_tokens() -> None:
    """A hyphen inside a flag name does not split the token: ``big-endian``
    matches itself, not its trailing ``endian``."""
    assert _references_flag("big-endian? ( a )", "big-endian")
    assert not _references_flag("big-endian? ( a )", "endian")


def test_conditional_pattern_is_cached_per_flag() -> None:
    """The token pattern compiles once per flag — the scan calls this per
    version per dep key."""
    assert _conditional_pattern("ssl") is _conditional_pattern("ssl")


# --- task 1.5: the description sources -----------------------------------------


def test_scan_profile_descriptions_merges_and_tiers(tmp_path) -> None:
    repo_a = make_repo(
        tmp_path, "main", use_desc="# comment\nssl - Enables SSL support\ndoc - Docs\n"
    )
    repo_b = make_repo(tmp_path, "overlay", use_desc="ssl - TLS everywhere\n")
    described_ = _scan_profile_descriptions([repo_a, repo_b], {repo_a: "main", repo_b: "overlay"})
    assert described_.by_flag["ssl"] == (
        ("main", "Enables SSL support"),
        ("overlay", "TLS everywhere"),
    )
    assert described_.by_flag["doc"] == (("main", "Docs"),)
    # Agreement across repositories is the global tier; disagreement is
    # reported per repository (design decision 4).
    text, repositories = _flag_tiers("doc", described_)
    assert text == "Docs"
    assert repositories == ()
    text, repositories = _flag_tiers("ssl", described_)
    assert text is None
    assert [(repo.description, repo.repository) for repo in repositories] == [
        ("Enables SSL support", "main"),
        ("TLS everywhere", "overlay"),
    ]


def test_scan_profile_descriptions_reads_expand_files(tmp_path) -> None:
    repo = make_repo(
        tmp_path,
        "main",
        desc_files={"python_targets.desc": "python3_13 - Python 3.13 support\n"},
    )
    described_ = _scan_profile_descriptions([repo], {repo: "main"})
    assert described_.by_flag["python_targets_python3_13"] == (("main", "Python 3.13 support"),)
    assert described_.expand_values["python_targets"]["python3_13"] == (
        ("main", "Python 3.13 support"),
    )


def test_scan_profile_descriptions_skips_missing_files(tmp_path) -> None:
    """Most overlays carry no description files at all — absence is normal,
    never an error (verified on the target host)."""
    bare = tmp_path / "bare"
    bare.mkdir()
    described_ = _scan_profile_descriptions([str(bare)], {str(bare): "bare"})
    assert described_.by_flag == {}
    assert described_.expand_values == {}


def make_pkg_tree(tmp_path, name: str, packages: list[str]) -> str:
    """A fake repository with ``dev-libs/<pkg>`` directories; packages whose
    name ends in ``-nomd`` get no metadata.xml (normal — they carry none)."""
    repo = tmp_path / name
    for pkg in packages:
        pkg_dir = repo / "dev-libs" / pkg
        pkg_dir.mkdir(parents=True)
        if not pkg.endswith("-nomd"):
            (pkg_dir / "metadata.xml").write_text("<pkgmetadata/>", encoding="utf-8")
    return str(repo)


def test_scan_package_descriptions_finds_hits(tmp_path) -> None:
    repo = make_pkg_tree(tmp_path, "main", ["aml", "novhit-nomd"])
    hits = {
        str(tmp_path / "main" / "dev-libs" / "aml" / "metadata.xml"): {FLAG: {None: "Enable SSL"}}
    }

    def reader(path: str) -> dict[str, dict[str | None, str]]:
        return hits.get(path, {})

    found = _scan_package_descriptions([repo], {repo: "main"}, FLAG, reader)
    assert found == (
        PackageFlagDescription(
            package="dev-libs/aml", repository="main", description="Enable SSL", restrict=None
        ),
    )


def test_scan_package_descriptions_carries_restrict(tmp_path) -> None:
    repo = make_pkg_tree(tmp_path, "main", ["aml"])
    hits = {
        str(tmp_path / "main" / "dev-libs" / "aml" / "metadata.xml"): {
            FLAG: {">=portage-2.2": "SSL support"}
        }
    }

    def reader(path: str) -> dict[str, dict[str | None, str]]:
        return hits.get(path, {})

    found = _scan_package_descriptions([repo], {repo: "main"}, FLAG, reader)
    assert found[0].restrict == ">=portage-2.2"
    assert found[0].description == "SSL support"


def test_scan_package_descriptions_abort_stops_the_walk(tmp_path) -> None:
    repo = make_pkg_tree(tmp_path, "main", ["aml", "other"])

    def reader(path: str) -> dict[str, dict[str | None, str]]:
        return {}

    found = _scan_package_descriptions(
        [repo], {repo: "main"}, FLAG, reader, should_abort=lambda: True
    )
    assert found == ()


# --- task 1.6: host state, existence, and the expand listing -------------------


class FakeFlagSettings:
    """Stands in for ``portage.config`` for the host-state extraction."""

    def __init__(
        self,
        use: str,
        use_expand: str = "",
        useforce: frozenset[str] = frozenset(),
        usemask: frozenset[str] = frozenset(),
    ) -> None:
        self._use = use
        self._expand = use_expand
        self.useforce = useforce
        self.usemask = usemask

    def __getitem__(self, key: str) -> str:
        if key == "USE":
            return self._use
        if key == "USE_EXPAND":
            return self._expand
        raise KeyError(key)


def test_host_state_extracts_plain_values() -> None:
    settings = FakeFlagSettings(
        "ssl doc",
        "PYTHON_TARGETS",
        useforce=frozenset({"doc"}),
        usemask=frozenset({"ssl"}),
    )
    state = _host_state(settings)
    assert state.use == frozenset({"ssl", "doc"})
    assert state.use_expand == ("PYTHON_TARGETS",)
    assert state.forced == frozenset({"doc"})
    assert state.masked == frozenset({"ssl"})


def test_assemble_flag_info_status_ladder() -> None:
    """The four outcomes of the metadata report, from the spec's statuses."""
    described_ = described({"ssl": (("main", "SSL support"),)})
    pkg = PackageFlagDescription(
        package="dev-libs/aml", repository="main", description="x", restrict=None
    )

    found = _assemble_flag_info(
        flag=FLAG, declared=False, described=described_, packages=(), host=host(use=FLAG)
    )
    assert found.status is UseFlagStatus.FOUND
    assert found.description == "SSL support"
    assert found.enabled_on_host is True
    assert found.reason is None

    declared_only = _assemble_flag_info(
        flag=FLAG, declared=True, described=described(), packages=(), host=host()
    )
    assert declared_only.status is UseFlagStatus.FOUND
    assert declared_only.description is None
    assert declared_only.reason and "no profile file" in declared_only.reason

    used_only = _assemble_flag_info(
        flag=FLAG, declared=False, described=described(), packages=(), host=host(use=FLAG)
    )
    assert used_only.status is UseFlagStatus.USED_BUT_NOT_FOUND
    assert used_only.enabled_on_host is True
    assert used_only.reason

    missing = _assemble_flag_info(
        flag=FLAG, declared=False, described=described(), packages=(), host=host()
    )
    assert missing.status is UseFlagStatus.FLAG_NOT_FOUND
    assert missing.reason
    assert missing.enabled_on_host is False

    # A package-tier description alone makes the flag found.
    by_package = _assemble_flag_info(
        flag=FLAG, declared=False, described=described(), packages=(pkg,), host=host()
    )
    assert by_package.status is UseFlagStatus.FOUND
    assert by_package.packages == (pkg,)


def test_assemble_flag_info_host_state_fields() -> None:
    result = _assemble_flag_info(
        flag=FLAG,
        declared=True,
        described=described(),
        packages=(),
        host=host(forced=(FLAG,), masked=(FLAG,)),
    )
    assert result.forced is True
    assert result.masked is True


def test_assemble_flag_info_expand_membership() -> None:
    # A documented expand value lands in both maps of the real scan: the
    # flag's own descriptions and the variable's value index.
    desc = described(
        by_flag={"python_targets_python3_13": (("main", "Python 3.13"),)},
        expand_values={"python_targets": {"python3_13": (("main", "Python 3.13"),)}},
    )
    result = _assemble_flag_info(
        flag="python_targets_python3_13",
        declared=False,
        described=desc,
        packages=(),
        host=host(expand=("PYTHON_TARGETS",)),
    )
    assert result.expand == "PYTHON_TARGETS"
    assert result.status is UseFlagStatus.FOUND


def test_expand_of_is_precise() -> None:
    """Membership is by documented value, not by prefix: a package-local flag
    that merely starts with some variable's lowercase name is not an expand
    value."""
    desc = described(expand_values={"python": {"x": (("main", "d"),)}})
    assert _expand_of("python_x", desc, ("PYTHON",)) == "PYTHON"
    assert _expand_of("python_xy", desc, ("PYTHON",)) is None
    assert _expand_of("python_x", described(), ("PYTHON",)) is None


def test_assemble_expands_values_states_and_empty_variables() -> None:
    desc = described(expand_values={"python_targets": {"python3_13": (("main", "Python 3.13"),)}})
    result = _assemble_expands(
        variables=("PYTHON_TARGETS", "EMPTY_VAR"),
        use_set=frozenset({"python_targets_python3_13"}),
        described=desc,
    )
    assert result.status is UseFlagStatus.FOUND
    assert [entry.variable for entry in result.expands] == ["EMPTY_VAR", "PYTHON_TARGETS"]
    documented = result.expands[1]
    assert documented.values == (
        UseExpandValue(
            value="python3_13",
            flag="python_targets_python3_13",
            description="Python 3.13",
            enabled_on_host=True,
        ),
    )
    assert result.expands[0].values == ()


def test_assemble_flag_names_is_the_union() -> None:
    """Documented flags union tree flags — 4,908 tree flags are documented
    nowhere and 68 documented flags are absent from the tree on the target
    host, so both directions contribute."""
    records = (scan_record(CPV_A, "+ssl doc"),)
    desc = described({"doc": (("main", "Docs"),), "obsolete_flag": (("main", "gone"),)})
    result = _assemble_flag_names(records=records, described=desc)
    assert result.status is UseFlagStatus.FOUND
    assert result.flags == ("doc", "obsolete_flag", "ssl")


def test_assemble_flag_packages_statuses() -> None:
    entry = FlagPackageEntry(
        package="app-editors/mg",
        repository="main",
        declared=VersionCoverage(all_versions=True, versions=()),
        referenced=VersionCoverage(all_versions=False, versions=()),
    )
    found = _assemble_flag_packages(
        flag=FLAG, entries=(entry,), described=described(), unreadable=()
    )
    assert found.status is UseFlagStatus.FOUND
    assert found.reason is None

    described_but_unused = _assemble_flag_packages(
        flag=FLAG,
        entries=(),
        described=described({"ssl": (("main", "x"),)}),
        unreadable=(),
    )
    assert described_but_unused.status is UseFlagStatus.FOUND
    assert described_but_unused.packages == ()
    assert described_but_unused.reason and "exists" in described_but_unused.reason

    missing = _assemble_flag_packages(
        flag=FLAG,
        entries=(),
        described=described(),
        unreadable=(UnreadablePackage(cpv="cat/pkg-1", reason="broken"),),
    )
    assert missing.status is UseFlagStatus.FLAG_NOT_FOUND
    assert len(missing.unreadable) == 1  # carried even on not-found: nothing hidden


# --- task 1.7: atom validation behind the facade --------------------------------


def test_is_valid_atom_delegates_to_the_bound_validator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The entry point mirrors the bound validator's verdict for every form
    query-conventions names: plain atoms and operator/slot/USE-dep forms
    pass; name globs and bare category names fail. The real ``Atom``
    verdicts — verified on the target host — are pinned in integration."""
    accepted = {
        "dev-libs/libbsd",
        "dev-libs/libbsd[ssl]",
        "=dev-libs/libbsd-0.11*",
        ">=dev-libs/libbsd-0.7",
        "dev-libs/libbsd:0",
    }

    def fake_validator():
        return lambda atom: atom in accepted

    monkeypatch.setattr(portage_read, "_build_atom_validator", fake_validator)
    assert portage_read.is_valid_atom("dev-libs/libbsd")
    assert not portage_read.is_valid_atom("dev-libs/*")
    assert not portage_read.is_valid_atom("dev-libs")


# --- the boundary contract for the new results -----------------------------------


def test_use_flag_results_are_plain_value_objects() -> None:
    """What leaves the adapter is frozen, slotted dataclasses — no Portage
    handle crosses the boundary (ADR 0003)."""
    result = _assemble_flag_info(
        flag=FLAG, declared=False, described=described(), packages=(), host=host()
    )
    assert isinstance(result, UseFlagInfo)
    with pytest.raises(AttributeError):
        result.flag = "tampered"  # type: ignore[misc]
    assert not hasattr(result, "__dict__")


def test_public_scan_abort_releases_the_portage_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The facade half of the cancellation contract (add-use-flags task
    2.5): a scan whose ``should_abort`` flips mid-flight returns its
    partial result, and the public entry point releases the process-wide
    Portage lock so the next call proceeds. The handler half — the abort
    being requested on client cancellation — is unit-tested in
    ``tests/unit/test_use_flags.py``."""

    class FakeTree:
        porttrees = ("/fake-repo",)

        def cpv_all(self) -> list[str]:
            return [f"cat/pkg-{i:04d}" for i in range(20)]

        def getRepositoryName(self, path: str) -> str:
            return "fake"

    class FakeSettings2:
        useforce = frozenset()
        usemask = frozenset()

        def __getitem__(self, key: str) -> str:
            if key in ("USE", "USE_EXPAND"):
                return ""
            raise KeyError(key)

    monkeypatch.setattr(portage_read, "_build_settings", FakeSettings2)
    monkeypatch.setattr(portage_read, "_build_portdb", lambda settings: FakeTree())
    monkeypatch.setattr(
        portage_read,
        "_build_aux_get",
        lambda portdb: lambda cpv, keys: ["ssl"] + [""] * (len(keys) - 1),
    )
    monkeypatch.setattr(portage_read, "_build_repo_of", lambda portdb: lambda cpv: "fake")
    monkeypatch.setattr(portage_read, "_build_cpv_split", lambda: fake_split)
    monkeypatch.setattr(portage_read, "_build_cp_sort_key", lambda: str)

    polls = {"n": 0}

    def should_abort() -> bool:
        polls["n"] += 1
        return polls["n"] > 3

    result = portage_read.find_flag_packages("ssl", should_abort=should_abort)

    # The scan stopped at the fourth poll: three records were read, not 20.
    assert polls["n"] == 4
    assert result.status is UseFlagStatus.FOUND
    # The lock is free again — a cancelled (or aborted) scan cannot wedge
    # the server for every other tool.
    assert portage_read._PORTAGE_LOCK.acquire(blocking=False)
    portage_read._PORTAGE_LOCK.release()


# --- add-package-search task 1.2: the search core ----------------------------------


SEARCH_REPO_NAMES = {"repo-main": "gentoo", "repo-overlay": "overlay"}
"""The fake repository paths' names, for the search core's entries."""

SEARCH_REPOS: dict[str, dict[str, list[tuple[str, str | None]]]] = {
    "repo-main": {
        "app-editors/mg": [
            ("app-editors/mg-20240709", "MicroGnuEmacs, a port from the BSDs"),
            ("app-editors/mg-20260719", ""),
        ],
        "net-misc/ipcalc-ng": [
            ("net-misc/ipcalc-ng-1.2.0", "IP address calculation tool"),
        ],
    },
    "repo-overlay": {
        "app-editors/mg": [
            ("app-editors/mg-20260719", "MicroGnuEmacs with overlay fixes"),
        ],
    },
}
"""Two repositories: the main tree and an overlay carrying mg as well."""


def run_search(
    pattern: str | None,
    *,
    repos: dict[str, dict[str, list[tuple[str, str | None]]]] | None = None,
    member_filter: frozenset[str] | None = None,
    progress: Callable[[int, int], None] | None = None,
    should_abort: Callable[[], bool] | None = None,
    reads: list[tuple[str, str]] | None = None,
    cp_lists: list[tuple[str, str]] | None = None,
) -> SearchResult:
    """Run the search core against a fake multi-repository tree.

    ``repos`` maps a repository path to ``{cp: [(cpv, description_or_None),
    ...]}``; a ``None`` description means the version's metadata could not
    be read. ``reads`` records every ``(repo, cpv)`` the core asked for;
    ``cp_lists`` records every ``(repo, cp)`` version enumeration the core
    ran — both stay silent for pairs the membership filter skips.
    """
    tree = SEARCH_REPOS if repos is None else repos
    cps: dict[str, dict[str, list[str]]] = {}
    descriptions: dict[tuple[str, str], str | None] = {}
    for repo_path, entries in tree.items():
        cps[repo_path] = {cp: [cpv for cpv, _ in versions] for cp, versions in entries.items()}
        for cp, versions in entries.items():
            for cpv, description in versions:
                descriptions[(repo_path, cpv)] = description

    def cp_all(repo_path: str) -> list[str]:
        return list(cps.get(repo_path, {}))

    def cp_list(repo_path: str, cp: str) -> list[str]:
        if cp_lists is not None:
            cp_lists.append((repo_path, cp))
        return list(cps.get(repo_path, {}).get(cp, []))

    def read_description(repo_path: str, cpv: str) -> list[str] | None:
        if reads is not None:
            reads.append((repo_path, cpv))
        description = descriptions[(repo_path, cpv)]
        return None if description is None else [description]

    return _search_tree(
        re.compile(pattern) if pattern is not None else None,
        porttrees=list(tree),
        repo_names=SEARCH_REPO_NAMES,
        cp_all=cp_all,
        cp_list=cp_list,
        read_description=read_description,
        member_filter=member_filter,
        progress=progress,
        should_abort=should_abort,
    )


def test_search_matches_by_atom() -> None:
    """The atom matches → the pair is reported; case-sensitivity holds
    (query-conventions): ``IPCALC`` matches neither atom nor description."""
    result = run_search("ipcalc")
    assert result.status is SearchStatus.FOUND
    assert result.matches == (SearchMatch(repository="gentoo", package="net-misc/ipcalc-ng"),)
    assert result.reason is None

    upper = run_search("IPCALC")
    assert upper.matches == ()
    assert upper.reason is not None


def test_search_matches_a_description_in_any_version() -> None:
    """``BSDs`` is recorded by the *older* version only — the pair still
    matches: any version's DESCRIPTION counts."""
    result = run_search("BSDs")
    assert result.matches == (SearchMatch(repository="gentoo", package="app-editors/mg"),)


def test_search_without_matches_is_a_successful_empty_result() -> None:
    """Empty is never an error (spec): FOUND with no matches and a reason."""
    result = run_search("zzz-no-such-thing")
    assert result.status is SearchStatus.FOUND
    assert result.matches == ()
    assert "zzz-no-such-thing" in (result.reason or "")


def test_search_reports_one_entry_per_repository() -> None:
    """The same package in two repositories matches by atom → one entry
    per repository (spec: each matching repository copy is one entry)."""
    result = run_search("mg")
    assert result.matches == (
        SearchMatch(repository="gentoo", package="app-editors/mg"),
        SearchMatch(repository="overlay", package="app-editors/mg"),
    )


def test_search_evaluates_copies_independently() -> None:
    """The overlay-only description reports the overlay copy alone —
    the main tree's copy matches nothing and is not reported (spec)."""
    result = run_search("overlay fixes")
    assert result.matches == (SearchMatch(repository="overlay", package="app-editors/mg"),)


def test_search_records_unreadable_versions_and_name_still_matches() -> None:
    """Spec: a name matches although every version is unreadable — the
    entry is still reported and the unreadable versions are listed with
    their repository, never silently dropped."""
    repos = {
        "repo-main": {"app-editors/mg": [("app-editors/mg-20260719", None)]},
        "repo-overlay": {"app-editors/mg": [("app-editors/mg-20260719", None)]},
    }
    result = run_search("mg", repos=repos)
    assert len(result.matches) == 2
    assert {(entry.repository, entry.cpv) for entry in result.unreadable} == {
        ("gentoo", "app-editors/mg-20260719"),
        ("overlay", "app-editors/mg-20260719"),
    }
    assert all(entry.reason for entry in result.unreadable)


def test_search_orders_by_package_then_repository() -> None:
    """The deterministic order is (package, repository) (spec)."""
    result = run_search(".")
    assert [(match.package, match.repository) for match in result.matches] == [
        ("app-editors/mg", "gentoo"),
        ("app-editors/mg", "overlay"),
        ("net-misc/ipcalc-ng", "gentoo"),
    ]


def test_search_reports_progress(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(portage_read, "_PROGRESS_EVERY", 1)
    seen: list[tuple[int, int]] = []
    run_search("mg", progress=lambda done, total: seen.append((done, total)))
    # Four versions across the two repositories, polled every version,
    # then the closing (total, total).
    assert seen[:4] == [(1, 4), (2, 4), (3, 4), (4, 4)]
    assert seen[-1] == (4, 4)


def test_search_abort_stops_early(monkeypatch: pytest.MonkeyPatch) -> None:
    """An abort stops the scan and returns the partial result — the basis
    for cancellation releasing the Portage lock (design decision 13)."""
    monkeypatch.setattr(portage_read, "_PROGRESS_EVERY", 100)
    reads: list[tuple[str, str]] = []
    polls = {"n": 0}

    def should_abort() -> bool:
        polls["n"] += 1
        return polls["n"] > 3

    result = run_search("mg", should_abort=should_abort, reads=reads)
    assert len(reads) == 3
    # The first pair (the main tree's mg) was evaluated and matched; the
    # scan stopped before the remaining versions.
    assert result.matches == (SearchMatch(repository="gentoo", package="app-editors/mg"),)


# --- extend-package-search-to-installed: the tree list-all ----------------------------


def test_search_tree_list_all_reports_every_pair_without_reads() -> None:
    """pattern=None lists every (repository, package) pair and reads no
    DESCRIPTION (design decision 4): ``reads`` stays empty and ``unreadable``
    is empty — the list-all path skips the metadata walk entirely."""
    reads: list[tuple[str, str]] = []
    result = run_search(None, reads=reads)
    assert reads == []
    assert result.unreadable == ()
    assert result.matches == (
        SearchMatch(repository="gentoo", package="app-editors/mg"),
        SearchMatch(repository="overlay", package="app-editors/mg"),
        SearchMatch(repository="gentoo", package="net-misc/ipcalc-ng"),
    )
    assert result.reason is None


# --- extend-package-search-to-sets: the membership filter ---------------------------


def test_search_with_member_filter_never_touches_non_members() -> None:
    """The filter skips non-member pairs at enumeration (design decision 2
    of ``extend-package-search-to-sets``): neither the version enumeration
    nor the DESCRIPTION reads run for them, and only the members are
    reported."""
    reads: list[tuple[str, str]] = []
    cp_lists: list[tuple[str, str]] = []
    result = run_search(
        "mg",
        member_filter=frozenset({"app-editors/mg"}),
        reads=reads,
        cp_lists=cp_lists,
    )
    assert result.matches == (
        SearchMatch(repository="gentoo", package="app-editors/mg"),
        SearchMatch(repository="overlay", package="app-editors/mg"),
    )
    # The non-member was enumerated as a CP but never version-listed, and
    # its metadata was never read.
    assert {cp for _, cp in cp_lists} == {"app-editors/mg"}
    assert all(cpv.startswith("app-editors/mg") for _, cpv in reads)


def test_search_with_member_filter_reports_every_enumerated_tree_cp() -> None:
    """``tree_cps`` carries every CP the scan enumerated — filtered or not
    — so the caller can account for members the tree does not carry (design
    decision 3): the filter must not shrink it to the members alone."""
    reads: list[tuple[str, str]] = []
    result = run_search(None, member_filter=frozenset({"app-editors/mg"}), reads=reads)
    assert result.tree_cps == frozenset({"app-editors/mg", "net-misc/ipcalc-ng"})
    # List-all under the filter: the members' pairs, no description reads.
    assert {match.package for match in result.matches} == {"app-editors/mg"}
    assert reads == []


def test_search_without_member_filter_reports_the_whole_tree_cps() -> None:
    """Without a filter the scan is unchanged, and ``tree_cps`` still
    reports the full enumeration."""
    result = run_search("ipcalc")
    assert result.tree_cps == frozenset({"app-editors/mg", "net-misc/ipcalc-ng"})
    assert result.matches == (SearchMatch(repository="gentoo", package="net-misc/ipcalc-ng"),)


# --- extend-package-search-to-installed: the installed scan core ----------------------


VDB_INSTALLED: dict[str, list[tuple[str, str | None]]] = {
    "app-editors/mg": [
        ("app-editors/mg-20240709", "MicroGnuEmacs, a port from the BSDs"),
        ("app-editors/mg-20260719", ""),
    ],
    "dev-libs/libev": [
        ("dev-libs/libev-4.33", "A high-performance event loop"),
    ],
}
"""The fake installed database: mg with two versions and libev with one."""


def run_vdb(
    pattern: str | None,
    *,
    installed: dict[str, list[tuple[str, str | None]]] | None = None,
    progress: Callable[[int, int], None] | None = None,
    should_abort: Callable[[], bool] | None = None,
    reads: list[str] | None = None,
) -> InstalledSearchResult:
    """Run the installed-scope core against a fake vdb.

    ``installed`` maps a package atom to ``[(cpv, description_or_None),
    ...]``; a ``None`` description means the version's metadata could not be
    read. ``reads`` records every CPV the core asked a description for.
    """
    tree = VDB_INSTALLED if installed is None else installed
    cpvs: list[str] = []
    descriptions: dict[str, str | None] = {}
    for versions in tree.values():
        for cpv, description in versions:
            cpvs.append(cpv)
            descriptions[cpv] = description

    def cpv_all() -> list[str]:
        return list(cpvs)

    def read_description(cpv: str) -> list[str] | None:
        if reads is not None:
            reads.append(cpv)
        description = descriptions[cpv]
        return None if description is None else [description]

    return _search_vdb(
        re.compile(pattern) if pattern is not None else None,
        cpv_all=cpv_all,
        read_description=read_description,
        split_cpv=fake_split,
        cpv_sort_key=str,
        progress=progress,
        should_abort=should_abort,
    )


def test_vdb_matches_by_atom_and_reports_every_installed_version() -> None:
    """The installed scope matches the atom; both installed versions ride
    along, oldest first (spec: one entry per matching installed package)."""
    result = run_vdb("mg")
    assert result.status is SearchStatus.FOUND
    assert result.matches == (
        InstalledSearchMatch(
            package="app-editors/mg",
            versions=("app-editors/mg-20240709", "app-editors/mg-20260719"),
        ),
    )
    assert result.reason is None


def test_vdb_matches_a_description_in_any_version() -> None:
    """``BSDs`` is recorded by the older version only — the package still
    matches: any installed version's DESCRIPTION counts."""
    result = run_vdb("BSDs")
    assert result.matches == (
        InstalledSearchMatch(
            package="app-editors/mg",
            versions=("app-editors/mg-20240709", "app-editors/mg-20260719"),
        ),
    )


def test_vdb_list_all_reads_no_descriptions() -> None:
    """pattern=None lists every installed package and reads no DESCRIPTION
    (design decision 4): ``reads`` stays empty and ``unreadable`` is empty."""
    reads: list[str] = []
    result = run_vdb(None, reads=reads)
    assert reads == []
    assert result.unreadable == ()
    assert [m.package for m in result.matches] == ["app-editors/mg", "dev-libs/libev"]
    assert result.reason is None


def test_vdb_reports_a_package_with_no_tree_counterpart() -> None:
    """The installed scope takes no tree handle, so an installed package
    that is in no tree is reported just like any other — the orphan case the
    tree search cannot reach (spec: installed includes orphans)."""
    installed = {"dev-libs/libev": [("dev-libs/libev-4.33", "A high-performance event loop")]}
    result = run_vdb("libev", installed=installed)
    assert result.matches == (
        InstalledSearchMatch(package="dev-libs/libev", versions=("dev-libs/libev-4.33",)),
    )


def test_vdb_records_unreadable_and_name_still_matches() -> None:
    """Spec: a name matches although every version is unreadable — the entry
    is still reported and the unreadable versions are listed, never dropped."""
    installed = {"app-editors/mg": [("app-editors/mg-20260719", None)]}
    result = run_vdb("mg", installed=installed)
    assert result.matches == (
        InstalledSearchMatch(package="app-editors/mg", versions=("app-editors/mg-20260719",)),
    )
    assert [(entry.cpv, entry.reason) for entry in result.unreadable] == [
        ("app-editors/mg-20260719", portage_read._UNREADABLE_REASON)
    ]


def test_vdb_empty_result_is_successful_with_a_reason() -> None:
    """Empty is never an error (spec): FOUND, no matches, a reason naming
    the pattern."""
    result = run_vdb("zzz-no-such-thing")
    assert result.status is SearchStatus.FOUND
    assert result.matches == ()
    assert "zzz-no-such-thing" in (result.reason or "")


def test_vdb_abort_stops_early(monkeypatch: pytest.MonkeyPatch) -> None:
    """An abort stops the scan and returns the partial result — the basis
    for cancellation releasing the Portage lock."""
    monkeypatch.setattr(portage_read, "_PROGRESS_EVERY", 100)
    reads: list[str] = []
    polls = {"n": 0}

    def should_abort() -> bool:
        polls["n"] += 1
        return polls["n"] > 2

    result = run_vdb(".", should_abort=should_abort, reads=reads)
    # "." matches every atom; the abort lands on libev's only version, after
    # mg's two were read and reported.
    assert len(reads) == 2
    assert [m.package for m in result.matches] == ["app-editors/mg"]


# --- extend-package-search-to-installed: the orphans scan core ------------------------


ORPHAN_INSTALLED: dict[str, list[tuple[str, str | None]]] = {
    "app-editors/mg": [
        ("app-editors/mg-20240709", "MicroGnuEmacs, a port from the BSDs"),
        ("app-editors/mg-20260719", "MicroGnuEmacs with a fix"),
    ],
    "dev-libs/libev": [
        ("dev-libs/libev-4.33", "A high-performance event loop"),
    ],
    "net-misc/ipcalc": [
        ("net-misc/ipcalc-1.2.0", "IP address calculation tool"),
    ],
}
"""Installed packages for the orphans tests."""

ORPHAN_TREE_CPVS: frozenset[str] = frozenset(
    {
        "app-editors/mg-20240709",  # mg's older version is in the tree
        "net-misc/ipcalc-1.2.0",  # ipcalc is fully in the tree
    }
)
"""The fake tree: mg-20260719 and libev-4.33 are orphans; libev is a
whole-package orphan, mg carries a single orphan version."""


def run_orphans(
    pattern: str | None,
    *,
    installed: dict[str, list[tuple[str, str | None]]] | None = None,
    tree_cpvs: frozenset[str] | None = None,
    progress: Callable[[int, int], None] | None = None,
    should_abort: Callable[[], bool] | None = None,
    reads: list[str] | None = None,
) -> InstalledSearchResult:
    """Run the orphans-scope core against a fake vdb and tree reference."""
    tree = ORPHAN_INSTALLED if installed is None else installed
    reference = ORPHAN_TREE_CPVS if tree_cpvs is None else tree_cpvs
    cpvs: list[str] = []
    descriptions: dict[str, str | None] = {}
    for versions in tree.values():
        for cpv, description in versions:
            cpvs.append(cpv)
            descriptions[cpv] = description

    def cpv_all() -> list[str]:
        return list(cpvs)

    def read_description(cpv: str) -> list[str] | None:
        if reads is not None:
            reads.append(cpv)
        description = descriptions[cpv]
        return None if description is None else [description]

    return _search_orphans(
        re.compile(pattern) if pattern is not None else None,
        cpv_all=cpv_all,
        tree_cpvs=reference,
        read_description=read_description,
        split_cpv=fake_split,
        cpv_sort_key=str,
        progress=progress,
        should_abort=should_abort,
    )


def test_orphans_reports_only_the_orphan_versions() -> None:
    """mg has one orphan version (20260719); only that version is listed —
    the in-tree version (20240709) is not (spec)."""
    result = run_orphans("mg")
    assert result.matches == (
        InstalledSearchMatch(package="app-editors/mg", versions=("app-editors/mg-20260719",)),
    )


def test_orphans_reports_a_whole_orphan_package() -> None:
    """libev is in no tree; its only version is an orphan and is listed —
    the whole-package orphan case (spec)."""
    result = run_orphans("libev")
    assert result.matches == (
        InstalledSearchMatch(package="dev-libs/libev", versions=("dev-libs/libev-4.33",)),
    )


def test_orphans_omits_a_package_fully_in_the_trees() -> None:
    """ipcalc's every installed version is in the tree → not an orphan, not
    reported (spec)."""
    result = run_orphans("ipcalc")
    assert result.matches == ()
    assert result.reason is not None


def test_orphans_matches_an_orphan_description_and_reads_only_orphans() -> None:
    """The orphan version's DESCRIPTION matches → reported; the in-tree
    version is not a candidate and is never read."""
    reads: list[str] = []
    result = run_orphans("with a fix", reads=reads)
    assert result.matches == (
        InstalledSearchMatch(package="app-editors/mg", versions=("app-editors/mg-20260719",)),
    )
    assert "app-editors/mg-20240709" not in reads


def test_orphans_list_all_reads_no_descriptions() -> None:
    """pattern=None lists every orphan package with its orphan versions and
    reads no DESCRIPTION (design decision 4)."""
    reads: list[str] = []
    result = run_orphans(None, reads=reads)
    assert reads == []
    assert result.matches == (
        InstalledSearchMatch(package="app-editors/mg", versions=("app-editors/mg-20260719",)),
        InstalledSearchMatch(package="dev-libs/libev", versions=("dev-libs/libev-4.33",)),
    )


def test_orphans_empty_when_nothing_is_orphaned() -> None:
    """A tree that carries every installed version → no orphans, empty
    result with a reason (spec: empty is never an error)."""
    result = run_orphans(
        None,
        tree_cpvs=frozenset(
            {
                "app-editors/mg-20240709",
                "app-editors/mg-20260719",
                "dev-libs/libev-4.33",
                "net-misc/ipcalc-1.2.0",
            }
        ),
    )
    assert result.matches == ()
    assert result.reason is not None


def test_orphans_abort_stops_early(monkeypatch: pytest.MonkeyPatch) -> None:
    """An abort stops the scan and returns the partial result."""
    monkeypatch.setattr(portage_read, "_PROGRESS_EVERY", 100)
    reads: list[str] = []
    polls = {"n": 0}

    def should_abort() -> bool:
        polls["n"] += 1
        return polls["n"] > 1

    result = run_orphans(".", should_abort=should_abort, reads=reads)
    # Orphans sorted: app-editors/mg then dev-libs/libev, one version each;
    # the abort lands on libev's version, after mg's orphan was read.
    assert len(reads) == 1
    assert [m.package for m in result.matches] == ["app-editors/mg"]


# --- extend-package-search-to-installed: the vdb builders and entry points ------------


def test_vdb_description_reader_is_fault_tolerant() -> None:
    """_build_vdb_description_reader turns a KeyError — the vdb's failure
    mode for a CPV it does not carry — into None, the unreadable signal, and
    passes a readable description through (design decision 2)."""

    class FakeVarDb:
        def aux_get(self, cpv: str, keys: tuple[str, ...]) -> list[str]:
            assert keys == ("DESCRIPTION",)
            if cpv == "cat/pkg-1":
                return ["A description"]
            raise KeyError(cpv)

    reader = portage_read._build_vdb_description_reader(FakeVarDb())
    assert reader("cat/pkg-1") == ["A description"]
    assert reader("cat/pkg-2") is None


def test_installed_cpv_all_coerces_to_plain_str() -> None:
    """_build_installed_cpv_all lists the vdb's CPVs as plain ``str`` — the
    vdb may hand back a ``_pkg_str`` subclass."""

    class _PkgStr(str):
        pass

    class FakeVarDb:
        def cpv_all(self) -> list[_PkgStr]:
            return [_PkgStr("cat/pkg-1"), _PkgStr("cat/pkg-2")]

    cpv_all = portage_read._build_installed_cpv_all(FakeVarDb())
    assert cpv_all() == ["cat/pkg-1", "cat/pkg-2"]
    assert all(type(cpv) is str for cpv in cpv_all())


def test_tree_cpvs_unions_every_repository() -> None:
    """_tree_cpvs is the union of every repository's CPVs — the orphans
    scope's reference set for "absent from every tree"."""

    class FakePortDb:
        porttrees = ("repo-main", "repo-overlay")

        def cp_all(self, trees: list[str]) -> list[str]:
            return ["app-editors/mg"]

        def cp_list(self, cp: str, mytree: str) -> list[str]:
            return {
                "repo-main": ["app-editors/mg-20240709"],
                "repo-overlay": ["app-editors/mg-20260719"],
            }[mytree]

    assert _tree_cpvs(FakePortDb()) == frozenset(
        {"app-editors/mg-20240709", "app-editors/mg-20260719"}
    )


def test_search_orphan_packages_wires_the_handles_and_releases_the_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The orphans entry point wires vardb + portdb + the cores under the
    lock and releases the lock when it returns (design decision 7)."""
    monkeypatch.setattr(portage_read, "_build_settings", lambda: object())
    monkeypatch.setattr(portage_read, "_build_vardb", lambda settings: object())
    monkeypatch.setattr(portage_read, "_build_portdb", lambda settings: object())
    monkeypatch.setattr(portage_read, "_tree_cpvs", lambda portdb: frozenset({"cat/pkg-1"}))
    monkeypatch.setattr(
        portage_read,
        "_build_installed_cpv_all",
        lambda vardb: lambda: ["cat/pkg-1", "cat/pkg-2"],
    )
    monkeypatch.setattr(
        portage_read,
        "_build_vdb_description_reader",
        lambda vardb: lambda cpv: ["desc"] if cpv == "cat/pkg-2" else None,
    )
    monkeypatch.setattr(portage_read, "_build_cpv_split", lambda: fake_split)
    monkeypatch.setattr(portage_read, "_build_cp_sort_key", lambda: str)

    result = portage_read.search_orphan_packages(re.compile("pkg"))

    assert result.status is SearchStatus.FOUND
    # cat/pkg-1 is in the tree (not an orphan); cat/pkg-2 is the orphan.
    assert result.matches == (InstalledSearchMatch(package="cat/pkg", versions=("cat/pkg-2",)),)
    # The lock is free again — an aborted or completed scan cannot wedge the
    # server for every other tool.
    assert portage_read._PORTAGE_LOCK.acquire(blocking=False)
    portage_read._PORTAGE_LOCK.release()


def test_search_installed_packages_wires_the_handles_and_releases_the_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The installed entry point wires vardb + the cores under the lock and
    releases the lock when it returns (design decision 7)."""
    monkeypatch.setattr(portage_read, "_build_settings", lambda: object())
    monkeypatch.setattr(portage_read, "_build_vardb", lambda settings: object())
    monkeypatch.setattr(
        portage_read,
        "_build_installed_cpv_all",
        lambda vardb: lambda: ["cat/pkg-1", "cat/pkg-2"],
    )
    monkeypatch.setattr(
        portage_read,
        "_build_vdb_description_reader",
        lambda vardb: lambda cpv: ["desc"],
    )
    monkeypatch.setattr(portage_read, "_build_cpv_split", lambda: fake_split)
    monkeypatch.setattr(portage_read, "_build_cp_sort_key", lambda: str)

    result = portage_read.search_installed_packages(re.compile("pkg"))

    assert result.status is SearchStatus.FOUND
    assert result.matches == (
        InstalledSearchMatch(package="cat/pkg", versions=("cat/pkg-1", "cat/pkg-2")),
    )
    assert portage_read._PORTAGE_LOCK.acquire(blocking=False)
    portage_read._PORTAGE_LOCK.release()


# --- Portage environment: the scope and source rules ------------------------------------


def _env_report(
    merged: Mapping[str, str],
    *,
    file_layers: Mapping[str, Container[str]] | None = None,
    env_layer: Iterable[str] = (),
    process_env: Iterable[str] = (),
) -> tuple[EnvironmentVariable, ...]:
    """Run the environment core over a minimal fake world."""
    return portage_read._assemble_environment(
        merged=merged,
        file_layers=file_layers if file_layers is not None else {},
        env_layer=env_layer,
        process_env=process_env,
    )


def test_a_file_layer_variable_is_reported_with_its_layer() -> None:
    entries = _env_report({"MAKEOPTS": "-j16"}, file_layers={"conf": {"MAKEOPTS"}})
    assert entries == (
        EnvironmentVariable(name="MAKEOPTS", value="-j16", sources=(EnvironmentSource.MAKE_CONF,)),
    )


def test_an_injected_only_variable_is_reported_as_computed_by_portage() -> None:
    """PORTAGE_CONFIGROOT exists only because Portage injects it — no file
    mentions it, and the report must still carry it (the env-layer cut is
    per key, not per layer)."""
    entries = _env_report({"PORTAGE_CONFIGROOT": "/"}, env_layer={"PORTAGE_CONFIGROOT"})
    assert entries == (
        EnvironmentVariable(
            name="PORTAGE_CONFIGROOT",
            value="/",
            sources=(EnvironmentSource.PORTAGE_COMPUTED,),
        ),
    )


def test_a_copied_environment_variable_is_excluded() -> None:
    """The noise the rule cuts: in the process environment, in the env
    layer, in no file layer — not configuration."""
    entries = _env_report(
        {"KITTY_PID": "1234", "HOME": "/root"},
        env_layer={"KITTY_PID"},
        process_env={"KITTY_PID", "HOME"},
    )
    assert entries == ()


def test_an_exported_variable_a_file_defines_is_reported_with_the_file_source() -> None:
    """CONFIG_PROTECT is exported by the environment and defined by
    /etc/env.d: the file layer keeps it, and the copy adds no source."""
    entries = _env_report(
        {"CONFIG_PROTECT": "/etc"},
        file_layers={"env.d": {"CONFIG_PROTECT"}},
        env_layer={"CONFIG_PROTECT"},
        process_env={"CONFIG_PROTECT"},
    )
    assert entries == (
        EnvironmentVariable(
            name="CONFIG_PROTECT", value="/etc", sources=(EnvironmentSource.ENV_D,)
        ),
    )


def test_portage_repositories_is_excluded_whatever_its_provenance() -> None:
    """The denylist applies on top of the scope rule: injected or in a
    file layer, the repos.conf blob never reaches the report."""
    injected = _env_report({"PORTAGE_REPOSITORIES": "blob"}, env_layer={"PORTAGE_REPOSITORIES"})
    assert injected == ()
    filed = _env_report(
        {"PORTAGE_REPOSITORIES": "blob"}, file_layers={"conf": {"PORTAGE_REPOSITORIES"}}
    )
    assert filed == ()


def test_an_empty_value_is_reported_not_omitted() -> None:
    """EPREFIX="" is a meaningful value (a non-prefix host), never an
    absence (spec: empty values are shown)."""
    entries = _env_report({"EPREFIX": ""}, env_layer={"EPREFIX"})
    assert entries == (
        EnvironmentVariable(
            name="EPREFIX", value="", sources=(EnvironmentSource.PORTAGE_COMPUTED,)
        ),
    )


def test_the_profile_layers_deduplicate_to_one_source() -> None:
    """``defaults`` and ``features`` both label as profile; a variable in
    both carries the label once."""
    entries = _env_report(
        {"USE": "ssl"},
        file_layers={"features": {"USE"}, "defaults": {"USE"}},
    )
    assert entries[0].sources == (EnvironmentSource.PROFILE,)


def test_sources_follow_merge_order() -> None:
    """One variable in every reportable layer: sources run in merge
    precedence, least significant first, with the duplicate profile
    label collapsed."""
    entries = _env_report(
        {"CONFIG_PROTECT": "/etc"},
        file_layers={
            "env.d": {"CONFIG_PROTECT"},
            "features": {"CONFIG_PROTECT"},
            "globals": {"CONFIG_PROTECT"},
            "defaults": {"CONFIG_PROTECT"},
            "conf": {"CONFIG_PROTECT"},
        },
    )
    assert entries[0].sources == (
        EnvironmentSource.ENV_D,
        EnvironmentSource.PROFILE,
        EnvironmentSource.MAKE_GLOBALS,
        EnvironmentSource.MAKE_CONF,
    )


def test_an_echoed_injected_variable_gains_no_computed_source() -> None:
    """FEATURES is in the env layer and in file layers; the env-layer copy
    is an echo of the merged value, so the sources are the files only."""
    entries = _env_report(
        {"FEATURES": "sandbox"},
        file_layers={"globals": {"FEATURES"}, "conf": {"FEATURES"}},
        env_layer={"FEATURES"},
    )
    assert entries[0].sources == (
        EnvironmentSource.MAKE_GLOBALS,
        EnvironmentSource.MAKE_CONF,
    )


def test_the_report_is_sorted_by_name() -> None:
    entries = _env_report(
        {"USE": "ssl", "ACCEPT_KEYWORDS": "amd64", "MAKEOPTS": "-j16"},
        file_layers={"conf": {"USE", "ACCEPT_KEYWORDS", "MAKEOPTS"}},
    )
    assert [entry.name for entry in entries] == ["ACCEPT_KEYWORDS", "MAKEOPTS", "USE"]


def test_package_context_variables_never_reach_the_report() -> None:
    """A variable the package-context layers would carry (P, PV without
    setcpv) is in merged but in no reportable layer: not host
    configuration, never reported."""
    entries = _env_report({"P": "openssl-3.0.0", "PV": "3.0.0"})
    assert entries == ()


def test_file_layers_exclude_the_package_context_layers() -> None:
    """The rule excludes repo/pkg/pkginternal by construction, not by
    observation: they are populated only through setcpv(), which the
    environment read never calls."""
    layers = {layer for layer, _ in portage_read._FILE_LAYERS}
    assert layers == {"env.d", "features", "globals", "defaults", "conf"}
    assert not layers & {"repo", "pkg", "pkginternal"}


class FakeEnvSettings:
    """Stands in for ``portage.config`` for the environment read: the
    merged keys, their values, and the layer dict — nothing else."""

    def __init__(self, merged: dict[str, str], configdict: dict[str, dict[str, str]]) -> None:
        self._merged = merged
        self.configdict = configdict

    def keys(self) -> list[str]:
        return list(self._merged)

    def get(self, key: str, default: object = None) -> object:
        return self._merged.get(key, default)


def test_get_environment_wires_the_settings_and_releases_the_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The entry point extracts the plain data under the lock, assembles
    outside it, and releases the lock when it returns (trap 7). The
    denylist applies on the way: PORTAGE_REPOSITORIES is in the merged
    settings and never reported; the env-layer echo of a file-backed
    variable adds no source."""
    monkeypatch.setattr(
        portage_read,
        "_build_settings",
        lambda: FakeEnvSettings(
            {"MAKEOPTS": "-j16", "PORTAGE_REPOSITORIES": "blob"},
            {
                "conf": {"MAKEOPTS": "-j16"},
                "env": {"MAKEOPTS": "-j16", "PORTAGE_REPOSITORIES": "blob"},
            },
        ),
    )

    entries = portage_read.get_environment()

    assert entries == (
        EnvironmentVariable(name="MAKEOPTS", value="-j16", sources=(EnvironmentSource.MAKE_CONF,)),
    )
    assert portage_read._PORTAGE_LOCK.acquire(blocking=False)
    portage_read._PORTAGE_LOCK.release()


def test_get_environment_cuts_keys_the_process_environment_carries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The process environment flows into the rule: a key the process
    exports, in the env layer, in no file layer — noise, never reported."""
    monkeypatch.setattr(os, "environ", {"NOISE_KEY": "x"})
    monkeypatch.setattr(
        portage_read,
        "_build_settings",
        lambda: FakeEnvSettings(
            {"MAKEOPTS": "-j16", "NOISE_KEY": "x"},
            {"conf": {"MAKEOPTS": "-j16"}, "env": {"NOISE_KEY": "x"}},
        ),
    )

    entries = portage_read.get_environment()

    assert [entry.name for entry in entries] == ["MAKEOPTS"]


# --- add-source-extraction 1.1 / add-package-documentation 2.1 ---------------


def test_get_distdir_returns_the_settings_value(tmp_path, monkeypatch) -> None:
    """DISTDIR comes from the Portage configuration, never a hardcoded
    path — the development host itself runs a non-default DISTDIR."""
    monkeypatch.setattr(
        portage_read,
        "_build_settings",
        lambda: types.SimpleNamespace(get=lambda key: "/srv/distfiles"),
    )
    assert portage_read.get_distdir() == "/srv/distfiles"


def test_get_distdir_without_a_usable_value_raises(monkeypatch) -> None:
    monkeypatch.setattr(
        portage_read, "_build_settings", lambda: types.SimpleNamespace(get=lambda key: "")
    )
    with pytest.raises(RuntimeError, match="DISTDIR"):
        portage_read.get_distdir()


def test_read_package_metadata_absent_is_none(tmp_path) -> None:
    assert portage_read.read_package_metadata(str(tmp_path / "metadata.xml")) is None


def test_read_package_metadata_extracts_the_documentation_facts(tmp_path) -> None:
    path = tmp_path / "metadata.xml"
    path.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE pkgmetadata SYSTEM "https://www.gentoo.org/dtd/metadata.dtd">
<pkgmetadata>
  <maintainer type="person">
    <email>dev@example.org</email>
    <name>Example Dev</name>
  </maintainer>
  <maintainer type="project">
    <email>proxy-maint@gentoo.org</email>
  </maintainer>
  <longdescription>
    A package with a long description worth pointing at.
  </longdescription>
  <upstream>
    <remote-id type="github">example/repo</remote-id>
    <remote-id type="cpe">/a:example:repo</remote-id>
  </upstream>
</pkgmetadata>
""",
        encoding="utf-8",
    )
    metadata = portage_read.read_package_metadata(str(path))
    assert metadata is not None
    assert metadata.path == str(path)
    assert [(rid.type, rid.value) for rid in metadata.remote_ids] == [
        ("github", "example/repo"),
        ("cpe", "/a:example:repo"),
    ]
    assert metadata.has_longdescription is True
    assert metadata.maintainers == ("dev@example.org", "proxy-maint@gentoo.org")


def test_read_package_metadata_unparseable_yields_empty_facts(tmp_path) -> None:
    path = tmp_path / "metadata.xml"
    path.write_text("<pkgmetadata><broken>", encoding="utf-8")
    metadata = portage_read.read_package_metadata(str(path))
    assert metadata is not None
    assert metadata.remote_ids == ()
    assert metadata.has_longdescription is False
    assert metadata.maintainers == ()


# --- layer 2: API-drift visibility at the swallowing sites ----------------------
# (add-portage-compat-gate, design decision 5)


class _DriftingPortDb:
    """A ``portdb`` whose ``findname2`` raises the exception under test."""

    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    def findname2(self, cpv: str) -> Any:
        raise self._exc

    def getRepositoryName(self, path: str) -> str:
        return "main"


def _install_fake_portage_dep(monkeypatch: pytest.MonkeyPatch, atom: Any) -> None:
    """Point ``portage.dep.Atom`` at *atom* through a minimal fake tree."""
    portage_pkg = types.ModuleType("portage")
    dep = types.ModuleType("portage.dep")
    dep.Atom = atom
    portage_pkg.dep = dep
    monkeypatch.setitem(sys.modules, "portage", portage_pkg)
    monkeypatch.setitem(sys.modules, "portage.dep", dep)


@pytest.mark.parametrize(
    "exc",
    [NameError("x"), AttributeError("x"), TypeError("x"), ImportError("x")],
)
def test_repo_of_warns_on_drift_and_degrades(
    exc: BaseException, caplog: pytest.LogCaptureFixture
) -> None:
    repo_of = portage_read._build_repo_of(_DriftingPortDb(exc))

    with caplog.at_level("WARNING", logger="mcp_gentoo.portage_read"):
        assert repo_of("dev-libs/libbsd-0.11") is None

    assert "portage API drift suspected" in caplog.text
    assert type(exc).__name__ in caplog.text
    assert "portage_read._build_repo_of/findname2" in caplog.text


def test_repo_of_stays_quiet_on_data_errors(caplog: pytest.LogCaptureFixture) -> None:
    # A broken ebuild's data error degrades exactly as before — no warning.
    repo_of = portage_read._build_repo_of(_DriftingPortDb(KeyError("broken ebuild")))

    with caplog.at_level("WARNING", logger="mcp_gentoo.portage_read"):
        assert repo_of("dev-libs/libbsd-0.11") is None

    assert caplog.text == ""


@pytest.mark.parametrize("exc", [AttributeError("Atom moved"), TypeError("Atom signature changed")])
def test_atom_validator_warns_on_drift_and_still_invalid(
    exc: BaseException, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _atom(that: str) -> Any:
        raise exc

    _install_fake_portage_dep(monkeypatch, _atom)
    validate = portage_read._build_atom_validator()

    with caplog.at_level("WARNING", logger="mcp_gentoo.portage_read"):
        assert validate("dev-libs/libbsd") is False

    assert "portage API drift suspected" in caplog.text
    assert type(exc).__name__ in caplog.text
    assert "portage_read._build_atom_validator/Atom" in caplog.text


def test_atom_validator_stays_quiet_on_invalid_atoms(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # The atom grammar's own refusals are data verdicts, not drift.
    def _atom(that: str) -> Any:
        raise ValueError("invalid atom")

    _install_fake_portage_dep(monkeypatch, _atom)
    validate = portage_read._build_atom_validator()

    with caplog.at_level("WARNING", logger="mcp_gentoo.portage_read"):
        assert validate("dev-libs/*") is False

    assert caplog.text == ""


# --- Removal support: the reverse-reference scan core (add-package-removal task 3.2) ---


def _run_target_facts(
    *,
    installed: dict[str, dict[str, str]],
    targets: list[str],
    slots: dict[str, str] | None = None,
    matches: dict[str, list[str]] | None = None,
    unreadable: set[str] | None = None,
    reduce_table: dict[str, list[Any]] | None = None,
) -> tuple[InstalledTargetFacts, ...]:
    """Run the reverse-reference core against fakes: *installed* maps one
    source CPV to its raw dependency strings per type, *matches* is the
    injected slot-aware token matcher (token -> matched CPVs), and
    *reduce_table* overrides ``use_reduce`` per raw string."""
    slots = {} if slots is None else slots
    matches = {} if matches is None else matches
    unreadable = set() if unreadable is None else unreadable
    reduce_table = {} if reduce_table is None else reduce_table

    def cpv_all() -> list[str]:
        return sorted(installed)

    def read_deps(cpv: str) -> tuple[Mapping[str, str], str | None] | None:
        if cpv in unreadable:
            return None
        return installed.get(cpv, {}), "9"

    def use_reduce(raw: str, **kwargs: Any) -> list[Any]:
        assert kwargs.get("flat") is False, "trap 5: the OR extents stay unambiguous"
        assert kwargs.get("uselist") == ("test",)
        assert kwargs.get("eapi") == "9"
        return reduce_table.get(raw, raw.split())

    def reference_matches(token: str) -> list[str]:
        return matches.get(token, [])

    def read_slot(cpv: str) -> str:
        return slots.get(cpv, "0")

    return _scan_target_facts(
        targets,
        cpv_all=cpv_all,
        read_deps=read_deps,
        use_reduce=use_reduce,
        uselist=("test",),
        reference_matches=reference_matches,
        read_slot=read_slot,
    )


TARGET = "dev-java/openjdk-bin-25.0.5.1_p2"
SOURCE = "virtual/jdk-25-1"
TOKEN = "dev-java/openjdk-bin:25"


def test_target_facts_records_a_runtime_reference() -> None:
    """The verified openjdk shape: virtual/jdk's RDEPEND names the slot,
    the matcher resolves it to the installed CPV, the reference is recorded
    with its dep type and verbatim token (spec: the check report flags)."""
    facts = _run_target_facts(
        installed={SOURCE: {"RDEPEND": TOKEN}},
        targets=[TARGET],
        slots={TARGET: "25"},
        matches={TOKEN: [TARGET]},
    )
    assert facts == (
        InstalledTargetFacts(
            cpv=TARGET,
            slot="25",
            references=(ReverseReference(source_cpv=SOURCE, dep_type="RDEPEND", token=TOKEN),),
        ),
    )


def test_target_facts_drops_self_references() -> None:
    """A target naming itself is not a reverse dependency."""
    facts = _run_target_facts(
        installed={TARGET: {"RDEPEND": f"={TARGET}:25="}},
        targets=[TARGET],
        matches={f"={TARGET}:25=": [TARGET]},
    )
    assert facts[0].references == ()


def test_target_facts_counts_a_target_that_is_also_a_source() -> None:
    """Two removal targets, one depending on the other: the dependency is
    a real reverse reference even though both are targets."""
    other = "dev-java/openjdk-bin-27.0.1.1_p4"
    facts = _run_target_facts(
        installed={other: {"RDEPEND": TOKEN}},
        targets=[TARGET, other],
        matches={TOKEN: [TARGET]},
    )
    by_cpv = {entry.cpv: entry for entry in facts}
    assert by_cpv[TARGET].references == (
        ReverseReference(source_cpv=other, dep_type="RDEPEND", token=TOKEN),
    )
    assert by_cpv[other].references == ()


def test_target_facts_skips_unreadable_sources_and_empty_strings() -> None:
    """An unreadable dependency source names no reference and never breaks
    the scan; an empty string is not reduced at all."""
    facts = _run_target_facts(
        installed={"cat/broken-1": {"RDEPEND": TOKEN}, "cat/empty-1": {"RDEPEND": ""}},
        targets=[TARGET],
        matches={TOKEN: [TARGET]},
        unreadable={"cat/broken-1"},
    )
    assert facts[0].references == ()


def test_target_facts_records_every_or_alternative() -> None:
    """An OR group's every alternative is a candidate: the one that matches
    the target makes it a reference."""
    facts = _run_target_facts(
        installed={SOURCE: {"RDEPEND": "|| ( other/pkg dev-java/openjdk-bin:25 )"}},
        targets=[TARGET],
        matches={TOKEN: [TARGET]},
        reduce_table={"|| ( other/pkg dev-java/openjdk-bin:25 )": ["||", ["other/pkg", TOKEN]]},
    )
    assert facts[0].references == (
        ReverseReference(source_cpv=SOURCE, dep_type="RDEPEND", token=TOKEN),
    )


def test_target_facts_ignores_matches_outside_the_targets() -> None:
    """A token matching an installed CPV that is not a target names no
    reference for the targets."""
    facts = _run_target_facts(
        installed={SOURCE: {"RDEPEND": TOKEN}},
        targets=[TARGET],
        matches={TOKEN: ["dev-java/openjdk-bin-26.9"]},
    )
    assert facts[0].references == ()


def test_target_facts_records_build_time_references_with_their_type() -> None:
    """Build-time references are context, recorded with their variable —
    the handler derives the active mark from the runtime types only."""
    facts = _run_target_facts(
        installed={SOURCE: {"BDEPEND": TOKEN, "PDEPEND": TOKEN}},
        targets=[TARGET],
        matches={TOKEN: [TARGET]},
    )
    types = [(ref.source_cpv, ref.dep_type) for ref in facts[0].references]
    assert types == [(SOURCE, "BDEPEND"), (SOURCE, "PDEPEND")]


def test_target_facts_sorts_targets_and_references() -> None:
    """The output is deterministic: targets sorted by cpv, references by
    ``(source_cpv, dep_type, token)``."""
    first = "dev-java/openjdk-bin-25.0.5.1_p2"
    second = "dev-java/openjdk-bin-27.0.1.1_p4"
    facts = _run_target_facts(
        installed={
            "z-source-1": {"RDEPEND": second},
            "a-source-1": {"RDEPEND": second, "DEPEND": second},
        },
        targets=[second, first],
        matches={second: [second], first: [first]},
    )
    assert [entry.cpv for entry in facts] == [first, second]
    assert [ref.source_cpv for ref in facts[1].references] == [
        "a-source-1",
        "a-source-1",
        "z-source-1",
    ]
    assert [ref.dep_type for ref in facts[1].references] == ["DEPEND", "RDEPEND", "RDEPEND"]


def test_reference_tokens_walks_the_grammar() -> None:
    """The token walk mirrors ``_dependency_entries``: OR markers expand to
    their nested alternatives, blockers are not tokens."""
    reduced: list[Any] = [
        "||",
        ["alpha/pkg", "||", ["beta/pkg", "gamma/pkg"]],
        "!blocker/pkg",
        "delta/pkg",
    ]
    assert _reference_tokens(reduced) == ["alpha/pkg", "beta/pkg", "gamma/pkg", "delta/pkg"]
