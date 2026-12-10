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

import sys
import threading
import time
import types
from typing import Any

import pytest

from mcp_gentoo import portage_read
from mcp_gentoo.portage_read import (
    DependencyResult,
    DependencyStatus,
    DepType,
    InspectionResult,
    InspectionStatus,
    InvalidCpvError,
    PackageInfo,
    VersionInfo,
    _collect,
    _phrase_reasons,
    _require_cpv,
    _resolve_dependencies,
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
