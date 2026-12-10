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

from mcp_gentoo import package_search, portage_read
from mcp_gentoo.portage_read import (
    InstalledSearchMatch,
    InstalledSearchResult,
    SearchMatch,
    SearchResult,
    SearchStatus,
    SearchUnreadable,
    UnreadablePackage,
)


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

    assert package_search.DEFAULT_LIMIT == 512
    assert result["limit"] == 512
    assert len(result["packages"]) == 512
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
    with pytest.raises(ValueError):
        anyio.run(lambda: package_search.handle_search_packages("mg", offset=-1, ctx=FakeContext()))
    with pytest.raises(ValueError):
        anyio.run(lambda: package_search.handle_search_packages("mg", limit=0, ctx=FakeContext()))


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
    assert result["valid_scopes"] == ["tree", "installed", "orphans"]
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
