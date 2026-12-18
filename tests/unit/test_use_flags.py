"""Unit tests for ``mcp_gentoo.use_flags`` (add-use-flags tasks 2.1, 2.3, 2.5).

The handlers delegate to the typed adapter and shape the documented
response; with the adapter faked, the whole handler path — validation,
pagination, response shape, progress reporting, and cooperative
cancellation — is exercised here without Portage or Gentoo (openspec
rule). The real-adapter behavior lives in ``tests/integration``.

The handler machinery is anyio-native (task group, worker thread, cancel
scope), so async tests run under ``anyio.run`` — the same runtime the SDK
hosts them in.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import anyio
import pytest

from mcp_gentoo import portage_read, use_flags
from mcp_gentoo.portage_read import (
    FlagNamesResult,
    FlagPackageEntry,
    FlagPackagesResult,
    PackageFlagDescription,
    RepositoryFlagDescription,
    UnreadablePackage,
    UseExpandEntry,
    UseExpandResult,
    UseExpandValue,
    UseFlagInfo,
    UseFlagStatus,
    VersionCoverage,
)


class FakeContext:
    """Stands in for the SDK ``Context``; records the progress reports."""

    def __init__(self) -> None:
        self.progress_calls: list[tuple[float, float | None, str | None]] = []

    async def report_progress(
        self, progress: float, total: float | None = None, message: str | None = None
    ) -> None:
        self.progress_calls.append((progress, total, message))


# --- result factories ---------------------------------------------------------


def flag_info(**overrides: Any) -> UseFlagInfo:
    fields: dict[str, Any] = {
        "status": UseFlagStatus.FOUND,
        "flag": "ssl",
        "reason": None,
        "description": "SSL support",
        "repositories": (
            RepositoryFlagDescription(repository="guru", description="TLS everywhere"),
        ),
        "packages": (
            PackageFlagDescription(
                package="dev-libs/aml",
                repository="main",
                description="Enable SSL",
                restrict=None,
            ),
        ),
        "enabled_on_host": True,
        "forced": False,
        "masked": False,
        "expand": None,
    }
    fields.update(overrides)
    return UseFlagInfo(**fields)


def package_entry(
    package: str = "app-editors/mg",
    repository: str | None = "main",
    declared_all: bool = True,
    referenced_versions: tuple[str, ...] = (),
) -> FlagPackageEntry:
    return FlagPackageEntry(
        package=package,
        repository=repository,
        declared=VersionCoverage(
            all_versions=declared_all, versions=() if declared_all else ("20260719",)
        ),
        referenced=VersionCoverage(all_versions=False, versions=referenced_versions),
    )


def packages_result(
    entries: tuple[FlagPackageEntry, ...] = (),
    unreadable: tuple[UnreadablePackage, ...] = (),
    **overrides: Any,
) -> FlagPackagesResult:
    fields: dict[str, Any] = {
        "status": UseFlagStatus.FOUND,
        "flag": "ssl",
        "reason": None,
        "packages": entries,
        "unreadable": unreadable,
    }
    fields.update(overrides)
    return FlagPackagesResult(**fields)


def names_result(flags: tuple[str, ...] = ()) -> FlagNamesResult:
    return FlagNamesResult(status=UseFlagStatus.FOUND, flags=flags, reason=None)


def expand_result(entries: tuple[UseExpandEntry, ...] = ()) -> UseExpandResult:
    return UseExpandResult(status=UseFlagStatus.FOUND, expands=entries, reason=None)


def never_scan(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("the scan must not run for invalid input")


# --- task 2.1: get_use_flag_info ----------------------------------------------


def test_get_use_flag_info_shapes_the_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result_info = flag_info()
    seen: list[str] = []

    def fake_get(flag: str, **kwargs: Any) -> UseFlagInfo:
        seen.append(flag)
        kwargs["progress"](2, 2)
        return result_info

    monkeypatch.setattr(portage_read, "get_flag_info", fake_get)
    ctx = FakeContext()

    result = anyio.run(lambda: use_flags.handle_get_use_flag_info("ssl", ctx=ctx))

    assert seen == ["ssl"]
    assert result == {
        "status": "found",
        "flag": "ssl",
        "reason": None,
        "description": "SSL support",
        "repository_descriptions": [{"repository": "guru", "description": "TLS everywhere"}],
        "package_descriptions": [
            {
                "package": "dev-libs/aml",
                "repository": "main",
                "description": "Enable SSL",
                "restrict": None,
            }
        ],
        "enabled_on_host": True,
        "forced": False,
        "masked": False,
        "expand": None,
    }


def test_get_use_flag_info_invalid_flag_never_scans(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(portage_read, "get_flag_info", never_scan)
    ctx = FakeContext()

    result = anyio.run(lambda: use_flags.handle_get_use_flag_info("bad flag!", ctx=ctx))

    assert result["status"] == "invalid_flag"
    assert "grammar" in result["reason"]
    assert result["description"] is None
    assert result["package_descriptions"] == []
    assert result["enabled_on_host"] is False


# --- task 2.1: find_packages_using_use_flag ------------------------------------


def test_find_packages_shapes_and_delegates(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_find(flag: str, **kwargs: Any) -> FlagPackagesResult:
        captured["flag"] = flag
        captured["atom_filter"] = kwargs.get("atom_filter")
        kwargs["progress"](2, 2)
        return packages_result(
            entries=(package_entry("aaa/one"), package_entry("bbb/two")),
            unreadable=(UnreadablePackage(cpv="cat/pkg-1", reason="broken"),),
        )

    monkeypatch.setattr(portage_read, "find_flag_packages", fake_find)
    monkeypatch.setattr(portage_read, "is_valid_atom", lambda atom: True)
    ctx = FakeContext()

    result = anyio.run(
        lambda: use_flags.handle_find_packages_using_use_flag(
            "ssl", package="dev-libs/libbsd", offset=1, limit=1, ctx=ctx
        )
    )

    assert captured == {"flag": "ssl", "atom_filter": "dev-libs/libbsd"}
    assert result["status"] == "found"
    assert result["total"] == 2
    # offset=1, limit=1 → the second entry only, shaped per the spec.
    assert result["packages"] == [
        {
            "package": "bbb/two",
            "repository": "main",
            "declared": {"all_versions": True, "versions": []},
            "referenced": {"all_versions": False, "versions": []},
        }
    ]
    assert result["unreadable"] == [{"cpv": "cat/pkg-1", "reason": "broken"}]
    assert result["offset"] == 1
    assert result["limit"] == 1


def test_find_packages_default_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = tuple(package_entry(f"cat/pkg-{i:04d}") for i in range(600))
    monkeypatch.setattr(
        portage_read,
        "find_flag_packages",
        lambda flag, **kwargs: packages_result(entries=entries),
    )
    monkeypatch.setattr(portage_read, "is_valid_atom", lambda atom: True)

    result = anyio.run(
        lambda: use_flags.handle_find_packages_using_use_flag("ssl", ctx=FakeContext())
    )

    # The omitted ``limit`` carries the server-configured default (the unit
    # fixture bridges 64 — the shipped configuration's value).
    assert result["limit"] == 64
    assert len(result["packages"]) == 64
    assert result["total"] == 600


def test_find_packages_offset_beyond_end(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        portage_read,
        "find_flag_packages",
        lambda flag, **kwargs: packages_result(entries=(package_entry(),)),
    )
    monkeypatch.setattr(portage_read, "is_valid_atom", lambda atom: True)

    result = anyio.run(
        lambda: use_flags.handle_find_packages_using_use_flag(
            "ssl", offset=999, limit=10, ctx=FakeContext()
        )
    )

    assert result["packages"] == []
    assert result["total"] == 1


def test_find_packages_invalid_atom(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(portage_read, "find_flag_packages", never_scan)
    monkeypatch.setattr(portage_read, "is_valid_atom", lambda atom: False)

    result = anyio.run(
        lambda: use_flags.handle_find_packages_using_use_flag(
            "ssl", package="dev-libs/*", ctx=FakeContext()
        )
    )

    assert result["status"] == "invalid_atom"
    assert result["packages"] == []
    assert result["unreadable"] == []
    assert result["total"] == 0


def test_find_packages_invalid_flag_never_scans(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(portage_read, "find_flag_packages", never_scan)
    monkeypatch.setattr(portage_read, "is_valid_atom", never_scan)

    result = anyio.run(
        lambda: use_flags.handle_find_packages_using_use_flag("ssl!", ctx=FakeContext())
    )

    assert result["status"] == "invalid_flag"
    assert result["packages"] == []


def test_find_packages_known_flag_without_packages_is_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty is never an error (spec: a known flag with no packages)."""
    monkeypatch.setattr(
        portage_read,
        "find_flag_packages",
        lambda flag, **kwargs: packages_result(
            entries=(), reason="the flag 'ssl' exists, but no package declares it"
        ),
    )
    monkeypatch.setattr(portage_read, "is_valid_atom", lambda atom: True)

    result = anyio.run(
        lambda: use_flags.handle_find_packages_using_use_flag("ssl", ctx=FakeContext())
    )

    assert result["status"] == "found"
    assert result["packages"] == []
    assert result["total"] == 0
    assert result["reason"]


def test_find_packages_rejects_bad_page_arguments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(portage_read, "is_valid_atom", lambda atom: True)
    negative = anyio.run(
        lambda: use_flags.handle_find_packages_using_use_flag("ssl", offset=-1, ctx=FakeContext())
    )
    assert negative["status"] == "invalid_page"
    assert "offset must be at least 0, got -1" in negative["reason"]
    zero = anyio.run(
        lambda: use_flags.handle_find_packages_using_use_flag("ssl", limit=0, ctx=FakeContext())
    )
    assert zero["status"] == "invalid_page"
    assert "limit must be at least 1, got 0" in zero["reason"]


# --- task 2.1: list_use_flags ---------------------------------------------------


def test_list_use_flags_filters_and_paginates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        portage_read,
        "list_flag_names",
        lambda **kwargs: names_result(flags=("alpha", "beta", "python_targets_python3_13")),
    )

    result = anyio.run(lambda: use_flags.handle_list_use_flags(pattern="python", ctx=FakeContext()))
    assert result["status"] == "found"
    assert result["flags"] == ["python_targets_python3_13"]
    assert result["total"] == 1

    # Case-sensitive (query-conventions): "PYTHON" matches nothing here.
    upper = anyio.run(lambda: use_flags.handle_list_use_flags(pattern="PYTHON", ctx=FakeContext()))
    assert upper["flags"] == []
    assert upper["total"] == 0

    # No pattern → the full set, paginated.
    full = anyio.run(lambda: use_flags.handle_list_use_flags(ctx=FakeContext()))
    assert full["flags"] == ["alpha", "beta", "python_targets_python3_13"]
    assert full["total"] == 3
    assert full["limit"] == 64


def test_list_use_flags_invalid_pattern_never_scans(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(portage_read, "list_flag_names", never_scan)

    result = anyio.run(lambda: use_flags.handle_list_use_flags(pattern="[", ctx=FakeContext()))

    assert result["status"] == "invalid_pattern"
    assert result["flags"] == []
    assert result["total"] == 0
    assert "regular expression" in result["reason"]


# --- task 2.1: list_use_expand_flags (sync, bounded) ----------------------------


EXPANDS = (
    UseExpandEntry(
        variable="PYTHON_TARGETS",
        values=(
            UseExpandValue(
                value="python3_13",
                flag="python_targets_python3_13",
                description="Python 3.13",
                enabled_on_host=True,
            ),
            UseExpandValue(
                value="python3_12",
                flag="python_targets_python3_12",
                description="Python 3.12",
                enabled_on_host=False,
            ),
        ),
    ),
    UseExpandEntry(variable="EMPTY_VAR", values=()),
)


def test_list_use_expand_flags_shapes_the_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(portage_read, "list_use_expands", lambda: expand_result(EXPANDS))

    result = use_flags.handle_list_use_expand_flags()

    assert result["status"] == "found"
    assert result["reason"] is None
    assert result["expands"][0] == {
        "variable": "PYTHON_TARGETS",
        "values": [
            {
                "value": "python3_13",
                "flag": "python_targets_python3_13",
                "description": "Python 3.13",
                "enabled_on_host": True,
            },
            {
                "value": "python3_12",
                "flag": "python_targets_python3_12",
                "description": "Python 3.12",
                "enabled_on_host": False,
            },
        ],
    }
    # An undocumented variable is reported with an empty value list.
    assert result["expands"][1] == {"variable": "EMPTY_VAR", "values": []}


def test_list_use_expand_flags_filter_semantics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A variable matches by its own name (all values returned) or by a value
    name (only those values returned); nothing matching is excluded."""
    monkeypatch.setattr(portage_read, "list_use_expands", lambda: expand_result(EXPANDS))

    by_variable = use_flags.handle_list_use_expand_flags(pattern="PYTHON_TARGETS")
    assert [entry["variable"] for entry in by_variable["expands"]] == ["PYTHON_TARGETS"]
    assert len(by_variable["expands"][0]["values"]) == 2

    by_value = use_flags.handle_list_use_expand_flags(pattern="python3_13")
    assert [entry["variable"] for entry in by_value["expands"]] == ["PYTHON_TARGETS"]
    assert [value["value"] for value in by_value["expands"][0]["values"]] == ["python3_13"]

    invalid = use_flags.handle_list_use_expand_flags(pattern="[")
    assert invalid["status"] == "invalid_pattern"
    assert invalid["expands"] == []


# --- task 2.3 mechanism: progress reporting -------------------------------------


def test_scan_forwards_progress_to_the_context(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(use_flags, "_PROGRESS_TICK_SECONDS", 0.05)

    def slow_scan(*, progress: Any, should_abort: Any) -> str:
        for step in range(1, 4):
            time.sleep(0.06)
            progress(step, 3)
        # A tail longer than the tick, so the reporter samples the final
        # counters before the scan finishes — deterministic, not a race.
        time.sleep(0.15)
        return "done"

    ctx = FakeContext()
    result = anyio.run(
        lambda: use_flags._run_scan(slow_scan, use_flags._ScanControls(), ctx, message="m")
    )

    assert result == "done"
    assert len(ctx.progress_calls) >= 1
    assert all(call[2] == "m" for call in ctx.progress_calls)
    assert max(call[0] for call in ctx.progress_calls) == 3


# --- task 2.5 mechanism: cooperative cancellation --------------------------------


def test_cancellation_requests_abort_so_the_thread_stops() -> None:
    """A cancelled call requests the abort: the worker thread is not
    cancellable, so the scan must see the flag at its next poll and stop —
    that is what releases the Portage lock (design decision 13)."""
    controls = use_flags._ScanControls()
    thread_stopped = threading.Event()

    def slow_scan(*, progress: Any, should_abort: Any) -> str:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not should_abort():
            time.sleep(0.01)
        if should_abort():
            thread_stopped.set()
        return "done"

    async def go() -> None:
        with anyio.move_on_after(0.15):
            await use_flags._run_scan(slow_scan, controls, FakeContext(), message="m")

    anyio.run(go)

    assert controls.aborted is True
    assert thread_stopped.wait(2), "the worker thread never observed the abort"


def test_scan_controls_basics() -> None:
    controls = use_flags._ScanControls()
    controls.progress(3, 10)
    assert (controls.done, controls.total) == (3, 10)
    assert controls.should_abort() is False
    controls.request_abort()
    assert controls.should_abort() is True
