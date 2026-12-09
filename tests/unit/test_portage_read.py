"""Unit tests for ``mcp_gentoo.portage_read`` (add-package-info tasks 1.1–1.6).

The adapter's core — ``_collect`` — takes every Portage handle by
injection, so the whole read path is exercised here with fakes: the unit
suite stays independent of Gentoo and Portage (openspec rule), while the
real entry points are verified in ``tests/integration``.

The fakes mirror the verified Portage 3.0.83 surface: ``cp_list`` yields
CPVs, ``aux_get`` takes a full CPV and returns the metadata tuple,
``vardb.cpv_exists`` answers installed state, and the masking lookup
yields reasons (empty means unmasked).
"""

from __future__ import annotations

from typing import Any

import pytest

from mcp_gentoo import portage_read
from mcp_gentoo.portage_read import (
    InspectionStatus,
    InvalidCpvError,
    PackageInfo,
    VersionInfo,
    _collect,
    _require_cpv,
    _split_use_flags,
    _strip_use_defaults,
    inspect_package,
)

CP = "app-editors/mg"
CPV_EMPTY = "app-editors/mg-20230101"  # no description, no USE flags
CPV_OLD = "app-editors/mg-20240709"
CPV_NEW = "app-editors/mg-20260719"
ALL_CPVS = [CPV_EMPTY, CPV_OLD, CPV_NEW]

METADATA: dict[str, tuple[str, str, str]] = {
    CPV_EMPTY: ("", "amd64", ""),
    CPV_OLD: (
        "MicroGnuEmacs, a port from the BSDs",
        "~alpha amd64 -hppa",
        "livecd",
    ),
    CPV_NEW: (
        "",  # task 1.3: a version may record no description
        "amd64 arm64",
        "+livecd doc",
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
    """Stands in for ``portdbapi``; records what it was asked for."""

    def __init__(self, tree: dict[str, list[str]]) -> None:
        self._tree = tree
        self.aux_get_calls: list[tuple[str, tuple[str, ...]]] = []

    def cp_list(self, cp: str) -> list[str]:
        return list(self._tree.get(cp, []))

    def aux_get(self, cpv: str, keys: tuple[str, ...]) -> list[str]:
        self.aux_get_calls.append((cpv, tuple(keys)))
        return list(METADATA[cpv])


class FakeVarDb:
    """Stands in for ``vardbapi``."""

    def __init__(self, installed: set[str]) -> None:
        self._installed = installed

    def cpv_exists(self, cpv: str) -> bool:
        return cpv in self._installed


def collect(
    atom: str = CP,
    version: str | None = None,
    *,
    tree: dict[str, list[str]] | None = None,
    installed: set[str] | None = None,
    use: str = "doc livecd",
    masking_replies: dict[str, list[str]] | None = None,
    sort_key: Any = str,
):
    """Run the adapter core with fakes wired to the standard shape."""
    settings = FakeSettings(use)
    portdb = FakePortDb({CP: list(ALL_CPVS)} if tree is None else tree)
    vardb = FakeVarDb(set() if installed is None else installed)
    replies = {} if masking_replies is None else masking_replies

    def masking_lookup(cpv: str) -> list[str]:
        return replies.get(cpv, [])

    return _collect(
        atom,
        version,
        settings=settings,
        portdb=portdb,
        vardb=vardb,
        masking_lookup=masking_lookup,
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


# --- task 1.6: one settings snapshot per call ---------------------------------


def test_settings_is_built_once_and_passed_through_to_every_handle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The design decision 7 contract: one ``portage.config`` per call,
    and the same object reaches the tree, the vdb, and the masking binding.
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

    def fake_build_sort_key() -> Any:
        received["sort_key"] = True
        return str

    monkeypatch.setattr(portage_read, "_build_settings", fake_build_settings)
    monkeypatch.setattr(portage_read, "_build_portdb", fake_build_portdb)
    monkeypatch.setattr(portage_read, "_build_vardb", fake_build_vardb)
    monkeypatch.setattr(portage_read, "_build_masking_lookup", fake_build_masking)
    monkeypatch.setattr(portage_read, "_build_cp_sort_key", fake_build_sort_key)

    result = inspect_package(CP)

    assert len(built) == 1, "exactly one settings snapshot per call"
    assert received["portdb"] is sentinel_settings
    assert received["vardb"] is sentinel_settings
    assert received["masking"] == (sentinel_settings, portdb_instance)
    assert received["sort_key"] is True
    assert result.status is InspectionStatus.FOUND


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
