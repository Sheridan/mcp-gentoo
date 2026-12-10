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
from mcp_gentoo.portage_read import SearchMatch, SearchResult, SearchStatus, SearchUnreadable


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
    # Every key of the tool's shape is present, pagination echoed back.
    assert set(result) == {
        "status",
        "pattern",
        "reason",
        "packages",
        "unreadable",
        "total",
        "offset",
        "limit",
    }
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
