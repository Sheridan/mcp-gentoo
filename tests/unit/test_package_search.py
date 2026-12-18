"""Unit tests for ``mcp_gentoo.package_search`` (add-package-search task 2.2).

The handler delegates to the typed adapter and shapes the documented
response; with the adapter faked, the whole handler path — pattern
validation, page validation, pagination, response shape — is exercised
here without Portage or Gentoo (openspec rule). The real-adapter behavior
lives in ``tests/integration``.

The handler machinery is anyio-native (worker thread, progress reporter),
so async tests run under ``anyio.run`` — the same runtime the SDK hosts
them in.
"""

from __future__ import annotations

from typing import Any

import anyio
import pytest

from mcp_gentoo import package_search, portage_env, portage_read, portage_sets
from mcp_gentoo.portage_env import EnvRecordEntry
from mcp_gentoo.portage_read import (
    InstalledSearchMatch,
    InstalledSearchResult,
    SearchMatch,
    SearchResult,
    SearchStatus,
    SearchUnreadable,
    UnreadablePackage,
)
from mcp_gentoo.portage_sets import SetMember, SetSearchResult, SetSearchStatus


class FakeContext:
    """Stands in for the SDK ``Context``; records the progress reports."""

    def __init__(self) -> None:
        self.progress_calls: list[tuple[float, float | None, str | None]] = []

    async def report_progress(
        self, progress: float, total: float | None = None, message: str | None = None
    ) -> None:
        self.progress_calls.append((progress, total, message))


def never_scan(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("the scan must not run for invalid input")


def match(repository: str = "gentoo", package: str = "app-editors/mg") -> SearchMatch:
    return SearchMatch(repository=repository, package=package)


def search_result(
    matches: tuple[SearchMatch, ...] = (),
    unreadable: tuple[SearchUnreadable, ...] = (),
    **overrides: Any,
) -> SearchResult:
    fields: dict[str, Any] = {
        "status": SearchStatus.FOUND,
        "matches": matches,
        "unreadable": unreadable,
        "reason": None,
    }
    fields.update(overrides)
    return SearchResult(**fields)


def installed_match(
    package: str = "app-editors/mg", versions: tuple[str, ...] = ("app-editors/mg-1",)
) -> InstalledSearchMatch:
    return InstalledSearchMatch(package=package, versions=versions)


def installed_search_result(
    matches: tuple[InstalledSearchMatch, ...] = (),
    unreadable: tuple[UnreadablePackage, ...] = (),
    **overrides: Any,
) -> InstalledSearchResult:
    fields: dict[str, Any] = {
        "status": SearchStatus.FOUND,
        "matches": matches,
        "unreadable": unreadable,
        "reason": None,
    }
    fields.update(overrides)
    return InstalledSearchResult(**fields)


def set_search_result(
    matches: tuple[SearchMatch, ...] = (),
    absent: tuple[SetMember, ...] = (),
    unreadable: tuple[SearchUnreadable, ...] = (),
    **overrides: Any,
) -> SetSearchResult:
    fields: dict[str, Any] = {
        "status": SetSearchStatus.FOUND,
        "matches": matches,
        "unreadable": unreadable,
        "absent": absent,
        "reason": None,
    }
    fields.update(overrides)
    return SetSearchResult(**fields)


# --- task 2.2: shape and delegation ------------------------------------------------


def test_search_shapes_and_delegates(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_search(pattern: Any, **kwargs: Any) -> SearchResult:
        captured["pattern"] = pattern.pattern
        kwargs["progress"](2, 2)
        return search_result(
            matches=(match("gentoo", "aaa/one"), match("gentoo", "bbb/two")),
            unreadable=(SearchUnreadable(repository="overlay", cpv="cat/pkg-1", reason="broken"),),
        )

    monkeypatch.setattr(portage_read, "search_packages", fake_search)
    ctx = FakeContext()

    result = anyio.run(
        lambda: package_search.handle_search_packages("mg", offset=1, limit=1, ctx=ctx)
    )

    # The handler compiles the pattern; the facade receives the compiled one.
    assert captured == {"pattern": "mg"}
    assert result["status"] == "found"
    assert result["pattern"] == "mg"
    assert result["reason"] is None
    assert result["total"] == 2
    # offset=1, limit=1 → the second entry only, shaped per the spec.
    assert result["packages"] == [{"repository": "gentoo", "package": "bbb/two"}]
    assert result["unreadable"] == [
        {"repository": "overlay", "cpv": "cat/pkg-1", "reason": "broken"}
    ]
    assert result["offset"] == 1
    assert result["limit"] == 1


def test_search_default_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = tuple(match(package=f"cat/pkg-{i:04d}") for i in range(600))
    monkeypatch.setattr(
        portage_read,
        "search_packages",
        lambda pattern, **kwargs: search_result(matches=entries),
    )

    result = anyio.run(lambda: package_search.handle_search_packages("mg", ctx=FakeContext()))

    # The omitted ``limit`` carries the server-configured default (the unit
    # fixture bridges 64 — the shipped configuration's value).
    assert result["limit"] == 64
    assert len(result["packages"]) == 64
    assert result["total"] == 600


def test_search_offset_beyond_end(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        portage_read,
        "search_packages",
        lambda pattern, **kwargs: search_result(matches=(match(),)),
    )

    result = anyio.run(
        lambda: package_search.handle_search_packages("mg", offset=999, limit=10, ctx=FakeContext())
    )

    assert result["packages"] == []
    assert result["total"] == 1


def test_search_invalid_pattern_never_scans(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(portage_read, "search_packages", never_scan)

    result = anyio.run(
        lambda: package_search.handle_search_packages("[", offset=3, limit=7, ctx=FakeContext())
    )

    assert result["status"] == "invalid_pattern"
    assert "regular expression" in result["reason"]
    # Every key of the tool's shape is present, pagination echoed back, and
    # the (valid) scope echoed alongside the pattern.
    assert set(result) == {
        "status",
        "pattern",
        "scope",
        "reason",
        "packages",
        "unreadable",
        "total",
        "offset",
        "limit",
    }
    assert result["scope"] == "tree"
    assert result["packages"] == []
    assert result["unreadable"] == []
    assert result["total"] == 0
    assert result["offset"] == 3
    assert result["limit"] == 7


def test_search_rejects_bad_page_arguments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(portage_read, "search_packages", never_scan)
    negative = anyio.run(
        lambda: package_search.handle_search_packages("mg", offset=-1, ctx=FakeContext())
    )
    assert negative["status"] == "invalid_page"
    assert "offset must be at least 0, got -1" in negative["reason"]
    zero = anyio.run(
        lambda: package_search.handle_search_packages("mg", limit=0, ctx=FakeContext())
    )
    assert zero["status"] == "invalid_page"
    assert "limit must be at least 1, got 0" in zero["reason"]


def test_search_pattern_matching_nothing_is_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty is never an error (spec: a pattern that matches nothing is a
    successful empty result with a reason)."""
    monkeypatch.setattr(
        portage_read,
        "search_packages",
        lambda pattern, **kwargs: search_result(
            matches=(),
            reason=f"no package atom and no version description matches {pattern.pattern!r}",
        ),
    )

    result = anyio.run(lambda: package_search.handle_search_packages("zzz", ctx=FakeContext()))

    assert result["status"] == "found"
    assert result["packages"] == []
    assert result["total"] == 0
    assert result["reason"]


# --- extend-package-search-to-installed task 3.1: scope validation -------------------


def test_search_invalid_scope_reports_the_valid_scopes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unrecognized scope yields ``invalid_scope`` with a reason and the
    ``valid_scopes`` list — and no facade call runs (spec)."""
    monkeypatch.setattr(portage_read, "search_packages", never_scan)
    monkeypatch.setattr(portage_read, "search_installed_packages", never_scan)
    monkeypatch.setattr(portage_read, "search_orphan_packages", never_scan)

    result = anyio.run(
        lambda: package_search.handle_search_packages("mg", scope="bogus", ctx=FakeContext())
    )

    assert result["status"] == "invalid_scope"
    assert "scope" in result["reason"]
    assert result["valid_scopes"] == ["tree", "installed", "orphans", "env"]
    assert result["scope"] == "bogus"
    assert result["packages"] == []
    assert result["unreadable"] == []
    assert result["total"] == 0


def test_search_invalid_scope_carries_every_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ``invalid_scope`` response carries every key of the tool's shape
    plus ``valid_scopes``, with pagination and the requested pattern echoed."""
    monkeypatch.setattr(portage_read, "search_packages", never_scan)

    result = anyio.run(
        lambda: package_search.handle_search_packages(
            "mg", scope="nope", offset=2, limit=9, ctx=FakeContext()
        )
    )

    assert set(result) == {
        "status",
        "pattern",
        "scope",
        "reason",
        "valid_scopes",
        "packages",
        "unreadable",
        "total",
        "offset",
        "limit",
    }
    assert result["pattern"] == "mg"
    assert result["offset"] == 2
    assert result["limit"] == 9


# --- extend-package-search-to-installed task 3.2: the optional pattern ---------------


def test_search_omitted_pattern_lists_every_package(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """pattern omitted → the facade receives ``None`` and lists every package
    (design decision 4); the response echoes ``pattern`` null."""
    captured: dict[str, Any] = {}

    def fake_search(pattern: Any, **kwargs: Any) -> SearchResult:
        captured["pattern"] = pattern
        return search_result(matches=(match("gentoo", "aaa/one"),))

    monkeypatch.setattr(portage_read, "search_packages", fake_search)

    result = anyio.run(lambda: package_search.handle_search_packages(ctx=FakeContext()))

    assert captured["pattern"] is None
    assert result["pattern"] is None
    assert result["scope"] == "tree"
    assert result["status"] == "found"
    assert result["packages"] == [{"repository": "gentoo", "package": "aaa/one"}]


# --- extend-package-search-to-installed task 3.3: dispatch and shaping ---------------


def test_search_installed_scope_dispatches_and_shapes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """scope=installed dispatches to ``search_installed_packages`` and shapes
    ``{package, versions}`` entries, ``{cpv, reason}`` unreadable, and a
    ``scope`` echo (spec)."""
    captured: dict[str, Any] = {}

    def fake_installed(pattern: Any, **kwargs: Any) -> InstalledSearchResult:
        captured["pattern"] = pattern.pattern if pattern is not None else None
        kwargs["progress"](1, 1)
        return installed_search_result(
            matches=(installed_match("app-editors/mg", ("app-editors/mg-1", "app-editors/mg-2")),),
            unreadable=(UnreadablePackage(cpv="cat/pkg-9", reason="broken"),),
        )

    monkeypatch.setattr(portage_read, "search_installed_packages", fake_installed)

    result = anyio.run(
        lambda: package_search.handle_search_packages("mg", scope="installed", ctx=FakeContext())
    )

    assert captured["pattern"] == "mg"
    assert result["status"] == "found"
    assert result["scope"] == "installed"
    assert result["pattern"] == "mg"
    assert result["packages"] == [
        {"package": "app-editors/mg", "versions": ["app-editors/mg-1", "app-editors/mg-2"]}
    ]
    assert result["unreadable"] == [{"cpv": "cat/pkg-9", "reason": "broken"}]
    assert result["total"] == 1


def test_search_orphans_scope_dispatches_and_shapes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """scope=orphans dispatches to ``search_orphan_packages`` and shapes the
    same ``{package, versions}`` entry (spec)."""

    def fake_orphans(pattern: Any, **kwargs: Any) -> InstalledSearchResult:
        return installed_search_result(
            matches=(installed_match("dev-libs/libev", ("dev-libs/libev-4.33",)),)
        )

    monkeypatch.setattr(portage_read, "search_orphan_packages", fake_orphans)

    result = anyio.run(
        lambda: package_search.handle_search_packages("libev", scope="orphans", ctx=FakeContext())
    )

    assert result["scope"] == "orphans"
    assert result["packages"] == [
        {"package": "dev-libs/libev", "versions": ["dev-libs/libev-4.33"]}
    ]


def test_search_installed_scope_paginates(monkeypatch: pytest.MonkeyPatch) -> None:
    """The installed scope paginates: offset/limit slice the entries and
    total counts every match (query-conventions)."""
    entries = tuple(installed_match(package=f"cat/pkg-{i:04d}") for i in range(5))
    monkeypatch.setattr(
        portage_read,
        "search_installed_packages",
        lambda pattern, **kwargs: installed_search_result(matches=entries),
    )

    result = anyio.run(
        lambda: package_search.handle_search_packages(
            scope="installed", offset=1, limit=2, ctx=FakeContext()
        )
    )

    assert result["total"] == 5
    assert [entry["package"] for entry in result["packages"]] == ["cat/pkg-0001", "cat/pkg-0002"]


def test_search_tree_response_echoes_the_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tree response carries the added ``scope`` key echoing ``tree`` —
    the only shape change to the existing tree response."""
    monkeypatch.setattr(
        portage_read,
        "search_packages",
        lambda pattern, **kwargs: search_result(matches=(match(),)),
    )

    result = anyio.run(lambda: package_search.handle_search_packages("mg", ctx=FakeContext()))

    assert result["scope"] == "tree"
    assert result["packages"] == [{"repository": "gentoo", "package": "app-editors/mg"}]


# --- extend-package-search-to-sets task 3.1: the set scope --------------------------


SET_RESPONSE_KEYS = {
    "status",
    "pattern",
    "scope",
    "reason",
    "packages",
    "unreadable",
    "not_in_tree",
    "total",
    "offset",
    "limit",
}


def test_search_set_scope_dispatches_and_shapes(monkeypatch: pytest.MonkeyPatch) -> None:
    """scope=@myset dispatches to the set facade with the compiled pattern
    and the bare set name, and shapes the set-scope response: tree-style
    entries, ``not_in_tree`` accounting, and the ``scope`` echo (spec)."""
    captured: dict[str, Any] = {}

    def fake_set_exists(name: str) -> bool:
        return name == "myset"

    def fake_in_set(pattern: Any, name: str, **kwargs: Any) -> SetSearchResult:
        captured["pattern"] = pattern.pattern if pattern is not None else None
        captured["name"] = name
        kwargs["progress"](2, 2)
        return set_search_result(
            matches=(match("gentoo", "aaa/one"), match("gentoo", "bbb/two")),
            unreadable=(SearchUnreadable(repository="gentoo", cpv="cat/pkg-9", reason="broken"),),
            absent=(SetMember(atom=">=ccc/ghost-1.0", cp="ccc/ghost"),),
        )

    monkeypatch.setattr(portage_sets, "set_exists", fake_set_exists)
    monkeypatch.setattr(portage_sets, "search_packages_in_set", fake_in_set)

    result = anyio.run(
        lambda: package_search.handle_search_packages(
            "one", scope="@myset", offset=1, limit=1, ctx=FakeContext()
        )
    )

    assert captured == {"pattern": "one", "name": "myset"}
    assert result["status"] == "found"
    assert result["scope"] == "@myset"
    assert result["pattern"] == "one"
    # offset=1, limit=1 → the second entry only; the page shape is the
    # tree's, and total counts every match.
    assert result["packages"] == [{"repository": "gentoo", "package": "bbb/two"}]
    assert result["total"] == 2
    assert result["unreadable"] == [
        {"repository": "gentoo", "cpv": "cat/pkg-9", "reason": "broken"}
    ]
    assert len(result["not_in_tree"]) == 1
    (absent_entry,) = result["not_in_tree"]
    assert set(absent_entry) == {"atom", "reason"}
    assert absent_entry["atom"] == ">=ccc/ghost-1.0"
    assert absent_entry["reason"]
    assert set(result) == SET_RESPONSE_KEYS


def test_search_set_not_found_is_reported_without_scanning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An @-scope the registry does not carry yields ``set_not_found`` with a
    reason naming the set and pointing at ``list_sets`` — and no scan runs
    (spec: the tool performs no search)."""
    monkeypatch.setattr(portage_sets, "set_exists", lambda name: False)
    monkeypatch.setattr(portage_sets, "search_packages_in_set", never_scan)

    result = anyio.run(
        lambda: package_search.handle_search_packages(
            "mg", scope="@nosuchset", offset=2, limit=9, ctx=FakeContext()
        )
    )

    assert result["status"] == "set_not_found"
    assert "nosuchset" in result["reason"]
    assert "list_sets" in result["reason"]
    assert result["scope"] == "@nosuchset"
    assert set(result) == SET_RESPONSE_KEYS
    assert result["packages"] == []
    assert result["unreadable"] == []
    assert result["not_in_tree"] == []
    assert result["total"] == 0
    assert result["offset"] == 2
    assert result["limit"] == 9


def test_set_not_found_precedes_invalid_pattern(monkeypatch: pytest.MonkeyPatch) -> None:
    """The scope phase runs before pattern compilation (design decision 6):
    an unknown set with a pattern that cannot compile reports
    ``set_not_found``, not ``invalid_pattern``."""
    monkeypatch.setattr(portage_sets, "set_exists", lambda name: False)
    monkeypatch.setattr(portage_sets, "search_packages_in_set", never_scan)

    result = anyio.run(
        lambda: package_search.handle_search_packages("[", scope="@ghost", ctx=FakeContext())
    )

    assert result["status"] == "set_not_found"
    assert result["pattern"] == "["


def test_set_scope_invalid_pattern_carries_not_in_tree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The set exists but the pattern cannot compile: ``invalid_pattern`` —
    the set scope's variant of the response, carrying ``not_in_tree``
    (design decision 5) — and no scan."""
    monkeypatch.setattr(portage_sets, "set_exists", lambda name: True)
    monkeypatch.setattr(portage_sets, "search_packages_in_set", never_scan)

    result = anyio.run(
        lambda: package_search.handle_search_packages("[", scope="@myset", ctx=FakeContext())
    )

    assert result["status"] == "invalid_pattern"
    assert "regular expression" in result["reason"]
    assert result["scope"] == "@myset"
    assert result["not_in_tree"] == []
    assert set(result) == SET_RESPONSE_KEYS


def test_set_scope_reports_a_set_that_vanished_mid_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The defensive path (design decision 6): the set disappears between
    the existence check and the resolution — the scan comes back
    ``set_not_found`` and the handler shapes the same response."""
    monkeypatch.setattr(portage_sets, "set_exists", lambda name: True)
    monkeypatch.setattr(
        portage_sets,
        "search_packages_in_set",
        lambda pattern, name, **kwargs: set_search_result(status=SetSearchStatus.SET_NOT_FOUND),
    )

    result = anyio.run(
        lambda: package_search.handle_search_packages("mg", scope="@myset", ctx=FakeContext())
    )

    assert result["status"] == "set_not_found"
    assert "myset" in result["reason"]
    assert "list_sets" in result["reason"]
    assert result["not_in_tree"] == []


def test_a_bare_set_name_is_invalid_scope_and_the_reason_teaches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A set name without the ``@`` prefix is not a set reference (design
    decision 8): ``invalid_scope`` — the registry is never consulted — and
    the reason teaches the convention and names ``list_sets``."""

    def no_set_calls(name: str) -> bool:
        raise AssertionError("the set registry must not be consulted for a non-@ scope")

    monkeypatch.setattr(portage_sets, "set_exists", no_set_calls)
    monkeypatch.setattr(portage_read, "search_packages", never_scan)

    result = anyio.run(
        lambda: package_search.handle_search_packages("mg", scope="world", ctx=FakeContext())
    )

    assert result["status"] == "invalid_scope"
    assert result["valid_scopes"] == ["tree", "installed", "orphans", "env"]
    assert "@" in result["reason"]
    assert "list_sets" in result["reason"]


def test_set_scope_paginates(monkeypatch: pytest.MonkeyPatch) -> None:
    """The set scope paginates: offset/limit slice the entries and total
    counts every match (query-conventions; spec: set-scope results are
    ordered and paginate)."""
    entries = tuple(match(package=f"cat/pkg-{i:04d}") for i in range(5))
    monkeypatch.setattr(portage_sets, "set_exists", lambda name: True)
    monkeypatch.setattr(
        portage_sets,
        "search_packages_in_set",
        lambda pattern, name, **kwargs: set_search_result(matches=entries),
    )

    result = anyio.run(
        lambda: package_search.handle_search_packages(
            scope="@myset", offset=1, limit=2, ctx=FakeContext()
        )
    )

    assert result["total"] == 5
    assert [entry["package"] for entry in result["packages"]] == ["cat/pkg-0001", "cat/pkg-0002"]


# --- add-package-env-search task 1.1: the env scope ------------------------------------


def env_record(atom: str, *envs: str) -> EnvRecordEntry:
    return EnvRecordEntry(
        atom=atom, envs=envs, file="/etc/portage/package.env/a", line_number=1, dangling=False
    )


def test_search_env_scope_dispatches_and_shapes(monkeypatch: pytest.MonkeyPatch) -> None:
    """scope=env reads the configured ``package.env`` records and shapes one
    ``{atom, envs}`` entry per record, echoing ``scope`` ``"env"`` (spec)."""
    captured: dict[str, Any] = {}

    def fake_search_records(pattern: Any) -> tuple[EnvRecordEntry, ...]:
        captured["pattern"] = pattern.pattern if pattern is not None else None
        return (env_record("dev-python/numpy", "lto.conf"),)

    monkeypatch.setattr(portage_env, "search_records", fake_search_records)

    result = anyio.run(
        lambda: package_search.handle_search_packages("numpy", scope="env", ctx=FakeContext())
    )

    assert captured["pattern"] == "numpy"
    assert result["status"] == "found"
    assert result["scope"] == "env"
    assert result["pattern"] == "numpy"
    assert result["reason"] is None
    assert result["packages"] == [{"atom": "dev-python/numpy", "envs": ["lto.conf"]}]
    assert result["unreadable"] == []
    assert result["total"] == 1


def test_search_env_scope_omitted_pattern_lists_every_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """pattern omitted with scope=env → ``search_records`` receives ``None``
    and lists every record; the response echoes ``pattern`` null (spec)."""
    captured: dict[str, Any] = {}

    def fake_search_records(pattern: Any) -> tuple[EnvRecordEntry, ...]:
        captured["pattern"] = pattern
        return (env_record("dev-python/numpy", "lto.conf"), env_record("sci-libs/fftw", "native"))

    monkeypatch.setattr(portage_env, "search_records", fake_search_records)

    result = anyio.run(
        lambda: package_search.handle_search_packages(scope="env", ctx=FakeContext())
    )

    assert captured["pattern"] is None
    assert result["pattern"] is None
    assert result["scope"] == "env"
    assert result["total"] == 2
    # Ordered by atom then env name.
    assert [entry["atom"] for entry in result["packages"]] == ["dev-python/numpy", "sci-libs/fftw"]


def test_search_env_scope_paginates(monkeypatch: pytest.MonkeyPatch) -> None:
    """The env scope paginates: offset/limit slice the entries and total
    counts every match (query-conventions; spec: env-scope results are
    ordered and paginate)."""
    entries = tuple(env_record(f"cat/pkg-{i:04d}", "x.conf") for i in range(5))
    monkeypatch.setattr(portage_env, "search_records", lambda pattern: entries)

    result = anyio.run(
        lambda: package_search.handle_search_packages(
            scope="env", offset=1, limit=2, ctx=FakeContext()
        )
    )

    assert result["total"] == 5
    assert [entry["atom"] for entry in result["packages"]] == ["cat/pkg-0001", "cat/pkg-0002"]


def test_search_env_scope_empty_result_carries_a_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty is never an error (spec): a pattern matching no record yields an
    empty list, a total of 0, and a reason — status stays ``found``."""
    monkeypatch.setattr(portage_env, "search_records", lambda pattern: ())

    result = anyio.run(
        lambda: package_search.handle_search_packages("zzz", scope="env", ctx=FakeContext())
    )

    assert result["status"] == "found"
    assert result["packages"] == []
    assert result["total"] == 0
    assert result["reason"]
    assert "zzz" in result["reason"]


def test_search_env_scope_invalid_pattern_never_scans(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pattern that cannot compile with scope=env is ``invalid_pattern`` —
    the plain-scope variant — and ``search_records`` never runs (spec)."""
    monkeypatch.setattr(portage_env, "search_records", never_scan)

    result = anyio.run(
        lambda: package_search.handle_search_packages("[", scope="env", ctx=FakeContext())
    )

    assert result["status"] == "invalid_pattern"
    assert "regular expression" in result["reason"]
    assert result["scope"] == "env"
    assert result["packages"] == []
    assert result["total"] == 0
