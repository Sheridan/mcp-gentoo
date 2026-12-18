"""Unit tests for the package-history tools (:mod:`mcp_gentoo.package_history`).

The facade reads (the emerge-log directory, the atom validation and
matching) are replaced at their module seams, and the logs are real
temporary files shaped like the verified marker taxonomy — so no test
needs Portage, a build, or a Gentoo host (the real-Portage matching
semantics belong to the integration suite).
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from mcp_gentoo import package_history as hist
from mcp_gentoo import portage_read

# --- seams ---------------------------------------------------------------------------------------


@pytest.fixture
def log_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> str:
    """Point the facade's emerge-log directory at a fresh tmp directory."""
    root = tmp_path / "logs"
    root.mkdir()
    monkeypatch.setattr(portage_read, "get_emerge_log_dir", lambda: str(root))
    return str(root)


def write_log(root: str, content: str) -> str:
    """Write the fixture log and return its path."""
    path = Path(root) / "emerge.log"
    path.write_text(content, encoding="utf-8")
    return str(path)


@pytest.fixture
def fake_atom(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the facade's atom validation and matching with stdlib stand-ins.

    The stand-in grammar accepts ``category/package`` (operator prefixes,
    slot/USE suffixes, and trailing version segments stripped) and
    matches entry CPVs by their category/package pair — enough to
    exercise the tools' filtering wiring; the real Portage semantics
    (version operators, revisions) are the integration suite's job.
    """

    def split(atom: str) -> tuple[str, str] | None:
        text = re.sub(r"^[<>=~!]+", "", atom).split("[", 1)[0].split(":", 1)[0]
        if "/" not in text or " " in text:
            return None
        cat, _, rest = text.partition("/")
        if not cat or not rest:
            return None
        head, _, tail = rest.rpartition("-")
        if head and tail[:1].isdigit():
            rest = head
        return cat, rest

    def valid(atom: str) -> bool:
        return split(atom) is not None

    def build(atom: str) -> Callable[[str], bool] | None:
        pair = split(atom)
        if pair is None:
            return None
        cat, pkg = pair

        def matches(cpv: str) -> bool:
            entry_cat, _, entry_rest = cpv.partition("/")
            head, _, tail = entry_rest.rpartition("-")
            entry_pkg = head if head and tail[:1].isdigit() else entry_rest
            return entry_cat == cat and entry_pkg == pkg

        return matches

    monkeypatch.setattr(portage_read, "is_valid_atom", valid)
    monkeypatch.setattr(portage_read, "build_atom_matcher", build)


@pytest.fixture
def frozen_tz(request: pytest.FixtureRequest) -> Iterator[str]:
    """Pin the process timezone so host-local rendering is deterministic.

    The default is Asia/Tokyo (+09:00 year-round, no DST); pass a zone with
    ``@pytest.mark.parametrize(..., indirect=True)`` to pin another. Restored
    on teardown — the session-journal pattern for TZ-sensitive tests.
    """
    zone = getattr(request, "param", "Asia/Tokyo")
    original = os.environ.get("TZ")
    os.environ["TZ"] = zone
    time.tzset()
    try:
        yield zone
    finally:
        if original is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = original
        time.tzset()


# --- the parser: the install timeline --------------------------------------------------------------


def test_completed_merge_is_a_success_entry(log_dir: str) -> None:
    path = write_log(
        log_dir,
        "1700000001:  >>> emerge (1 of 1) app-admin/tool-1.0 to /\n"
        "1700000002:  === (1 of 1) Compiling/Merging (app-admin/tool-1.0::/var/db/repos/gentoo/x.ebuild)\n"
        "1700000005:  ::: completed emerge (1 of 1) app-admin/tool-1.0 to /\n",
    )
    installs, unmerges = hist._scan(path)
    assert unmerges == []
    assert installs == [hist._Entry(1700000005, "app-admin/tool-1.0", False)]


def test_start_without_completion_is_failed(log_dir: str) -> None:
    path = write_log(
        log_dir,
        "1700000100:  >>> emerge (1 of 1) dev-python/fail-1.0 to /\n"
        "1700000101:  === (1 of 1) Compiling/Merging (dev-python/fail-1.0::/x)\n"
        "1700000102:  *** exiting unsuccessfully with status '1'.\n",
    )
    installs, _ = hist._scan(path)
    assert installs == [hist._Entry(1700000100, "dev-python/fail-1.0", True)]


def test_retry_shape_pairs_by_stack(log_dir: str) -> None:
    # The reference host's shape: a killed start, then a retry that completes.
    path = write_log(
        log_dir,
        "1700000100:  >>> emerge (1 of 1) dev-python/fail-1.0 to /\n"
        "1700000102:  *** exiting unsuccessfully with status '1'.\n"
        "1700000200: Started emerge on: Nov 14, 2023 10:03:20\n"
        "1700000202:  >>> emerge (1 of 1) dev-python/fail-1.0 to /\n"
        "1700000205:  ::: completed emerge (1 of 1) dev-python/fail-1.0 to /\n",
    )
    installs, _ = hist._scan(path)
    assert sorted(installs, key=lambda e: e.epoch) == [
        hist._Entry(1700000100, "dev-python/fail-1.0", True),
        hist._Entry(1700000205, "dev-python/fail-1.0", False),
    ]


def test_concurrent_runs_pair_correctly(log_dir: str) -> None:
    # The 2022 host shape: two runs interleaving their lines — run-boundary
    # pairing misattributes these; the per-CPV stack does not.
    path = write_log(
        log_dir,
        "1700000300:  >>> emerge (1 of 2) cat-a/pkg-a-1.0 to /\n"
        "1700000301:  >>> emerge (1 of 1) cat-b/pkg-b-1.0 to /\n"
        "1700000302:  ::: completed emerge (1 of 1) cat-b/pkg-b-1.0 to /\n"
        "1700000303:  ::: completed emerge (1 of 2) cat-a/pkg-a-1.0 to /\n",
    )
    installs, _ = hist._scan(path)
    by_cpv = {entry.cpv: entry for entry in installs}
    assert by_cpv["cat-a/pkg-a-1.0"].failed is False
    assert by_cpv["cat-b/pkg-b-1.0"].failed is False
    assert len(installs) == 2


def test_old_format_start_recognized(log_dir: str) -> None:
    # Portage 2.x wrote ">>> Emerging"; the completion marker is stable.
    path = write_log(
        log_dir,
        "1600000000:  >>> Emerging (1 of 1) cat-old/pkg-old-1.0 to /\n"
        "1600000005:  ::: completed emerge (1 of 1) cat-old/pkg-old-1.0 to /\n",
    )
    installs, _ = hist._scan(path)
    assert installs == [hist._Entry(1600000005, "cat-old/pkg-old-1.0", False)]


def test_orphan_completion_counts_and_is_not_fatal(log_dir: str) -> None:
    # A completion whose start is gone (a rotated log head) still counts.
    path = write_log(
        log_dir,
        "1600000000:  ::: completed emerge (1 of 1) cat-orphan/pkg-1.0 to /\n",
    )
    installs, _ = hist._scan(path)
    assert installs == [hist._Entry(1600000000, "cat-orphan/pkg-1.0", False)]


def test_unknown_lines_are_skipped(log_dir: str) -> None:
    path = write_log(
        log_dir,
        "1700000000: Started emerge on: Nov 14, 2023 22:13:20\n"
        "1700000000:  *** emerge --color=n app-admin/tool\n"
        "1700000001:  >>> emerge (1 of 1) app-admin/tool-1.0 to /\n"
        "1700000002:  === (1 of 1) Compiling/Merging (app-admin/tool-1.0::/x)\n"
        "1700000003:  >>> AUTOCLEAN: app-admin/tool:0\n"
        "1700000004:  === (1 of 1) Post-Build Cleaning (app-admin/tool-1.0::/x)\n"
        "1700000005:  ::: completed emerge (1 of 1) app-admin/tool-1.0 to /\n"
        "1700000006:  *** exiting successfully.\n"
        "1700000007:  *** terminating.\n",
    )
    installs, unmerges = hist._scan(path)
    assert unmerges == []
    assert installs == [hist._Entry(1700000005, "app-admin/tool-1.0", False)]


def test_time_rendering(frozen_tz: str) -> None:
    # _iso delegates to the shared helper: host-local with offset, never Z.
    # Frozen to Asia/Tokyo (+09:00, no DST) so the assertion is hermetic.
    assert hist._iso(0) == "1970-01-01T09:00:00+09:00"
    assert hist._iso(1_000_000_000) == "2001-09-09T10:46:40+09:00"


# --- the parser: the uninstall timeline -------------------------------------------------------------


def test_unmerge_markers_are_the_events(log_dir: str) -> None:
    # The start line carries no event of its own; the markers are the facts.
    path = write_log(
        log_dir,
        "1700000400:  === Unmerging... (cat-x/pkg-x-0.9)\n"
        "1700000401:  >>> unmerge success: cat-x/pkg-x-0.9\n"
        "1700000402:  === Unmerging... (cat-y/pkg-y-1.0)\n"
        "1700000403:  !!! unmerge FAILURE: cat-y/pkg-y-1.0\n",
    )
    _, unmerges = hist._scan(path)
    assert unmerges == [
        hist._Entry(1700000401, "cat-x/pkg-x-0.9", False),
        hist._Entry(1700000403, "cat-y/pkg-y-1.0", True),
    ]


def test_unmerge_start_with_no_marker_is_not_reported(log_dir: str) -> None:
    # The host's libxkbcommon shape: an interrupted unmerge — no fact.
    path = write_log(log_dir, "1700000400:  === Unmerging... (cat-z/pkg-z-1.0)\n")
    installs, unmerges = hist._scan(path)
    assert installs == []
    assert unmerges == []


# --- the handlers ----------------------------------------------------------------------------------


def test_install_history_full_timeline(log_dir: str, fake_atom: None) -> None:
    path = write_log(
        log_dir,
        "1700000001:  >>> emerge (1 of 2) app-admin/tool-1.0 to /\n"
        "1700000002:  >>> emerge (2 of 2) dev-python/fail-1.0 to /\n"
        "1700000003:  ::: completed emerge (1 of 2) app-admin/tool-1.0 to /\n"
        "1700000004:  *** exiting unsuccessfully with status '1'.\n",
    )
    result = hist.handle_package_install_history()
    assert result["status"] == "ok"
    assert result["source"] == path
    assert result["package"] is None
    assert result["total"] == 2
    # Newest first: the completed merge (epoch 3) precedes the failed start (epoch 2).
    assert result["entries"] == [
        {"time": hist._iso(1700000003), "cpv": "app-admin/tool-1.0"},
        {"time": hist._iso(1700000002), "cpv": "dev-python/fail-1.0", "failed": True},
    ]
    # No time parameters: the full history, unbounded on both sides.
    assert result["window"] == {"since": None, "until": None}


def test_install_history_atom_filter(log_dir: str, fake_atom: None) -> None:
    write_log(
        log_dir,
        "1700000001:  >>> emerge (1 of 2) app-admin/tool-1.0 to /\n"
        "1700000002:  >>> emerge (2 of 2) dev-libs/lib-2.0 to /\n"
        "1700000003:  ::: completed emerge (1 of 2) app-admin/tool-1.0 to /\n"
        "1700000004:  ::: completed emerge (2 of 2) dev-libs/lib-2.0 to /\n",
    )
    result = hist.handle_package_install_history(package="app-admin/tool")
    assert result["status"] == "ok"
    assert result["package"] == "app-admin/tool"
    assert result["total"] == 1
    assert result["entries"][0]["cpv"] == "app-admin/tool-1.0"


def test_install_history_invalid_atom(log_dir: str, fake_atom: None) -> None:
    write_log(log_dir, "")
    result = hist.handle_package_install_history(package="bad atom!")
    assert result["status"] == "invalid_atom"
    assert result["package"] == "bad atom!"
    assert "not a valid package atom" in result["reason"]


def test_matcher_drift_is_an_honest_refusal(
    log_dir: str, fake_atom: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The validator accepts the atom but the matcher cannot parse it — drift.
    monkeypatch.setattr(portage_read, "build_atom_matcher", lambda atom: None)
    write_log(log_dir, "")
    result = hist.handle_package_install_history(package="app-admin/tool")
    assert result["status"] == "invalid_atom"
    assert "cannot match log entries" in result["reason"]


def test_missing_log_is_log_unavailable(log_dir: str, fake_atom: None) -> None:
    # The directory exists but carries no log — not an empty success.
    result = hist.handle_package_install_history()
    assert result["status"] == "log_unavailable"
    assert result["source"] == str(Path(log_dir) / "emerge.log")
    assert "cannot be read" in result["reason"]


def test_empty_log_is_ok_with_zero_entries(log_dir: str, fake_atom: None) -> None:
    write_log(log_dir, "")
    result = hist.handle_package_install_history()
    assert result["status"] == "ok"
    assert result["total"] == 0
    assert result["entries"] == []


def test_install_history_pagination(log_dir: str, fake_atom: None) -> None:
    write_log(
        log_dir,
        "100:  >>> emerge (1 of 3) cat-a/p-1.0 to /\n"
        "101:  >>> emerge (2 of 3) cat-b/p-1.0 to /\n"
        "102:  >>> emerge (3 of 3) cat-c/p-1.0 to /\n"
        "103:  ::: completed emerge (1 of 3) cat-a/p-1.0 to /\n"
        "104:  ::: completed emerge (2 of 3) cat-b/p-1.0 to /\n"
        "105:  ::: completed emerge (3 of 3) cat-c/p-1.0 to /\n",
    )
    first = hist.handle_package_install_history(limit=2)
    assert first["total"] == 3
    assert [entry["cpv"] for entry in first["entries"]] == ["cat-c/p-1.0", "cat-b/p-1.0"]
    second = hist.handle_package_install_history(offset=2, limit=2)
    assert second["total"] == 3
    assert [entry["cpv"] for entry in second["entries"]] == ["cat-a/p-1.0"]
    past = hist.handle_package_install_history(offset=5)
    assert past["total"] == 3
    assert past["entries"] == []


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"offset": -1}, "offset must be at least 0, got -1"),
        ({"limit": 0}, "limit must be at least 1, got 0"),
    ],
)
def test_bad_pagination_refuses_with_invalid_page(
    log_dir: str, fake_atom: None, kwargs: dict[str, Any], expected: str
) -> None:
    write_log(log_dir, "")
    payload = hist.handle_package_install_history(**kwargs)
    assert payload["status"] == "invalid_page"
    assert payload["reason"] == expected


def test_uninstall_history_full_timeline(log_dir: str, fake_atom: None) -> None:
    path = write_log(
        log_dir,
        "1700000400:  === Unmerging... (app-admin/tool-0.9)\n"
        "1700000401:  >>> unmerge success: app-admin/tool-0.9\n"
        "1700000402:  === Unmerging... (dev-libs/lib-1.0)\n"
        "1700000403:  !!! unmerge FAILURE: dev-libs/lib-1.0\n",
    )
    result = hist.handle_package_uninstall_history()
    assert result["status"] == "ok"
    assert result["source"] == path
    assert result["total"] == 2
    assert result["entries"] == [
        {"time": hist._iso(1700000403), "cpv": "dev-libs/lib-1.0", "failed": True},
        {"time": hist._iso(1700000401), "cpv": "app-admin/tool-0.9"},
    ]
    # No time parameters: the full history, unbounded on both sides.
    assert result["window"] == {"since": None, "until": None}


def test_uninstall_history_atom_filter(log_dir: str, fake_atom: None) -> None:
    write_log(
        log_dir,
        "1700000401:  >>> unmerge success: app-admin/tool-0.9\n"
        "1700000403:  >>> unmerge success: dev-libs/lib-1.0\n",
    )
    result = hist.handle_package_uninstall_history(package="=app-admin/tool-0.9")
    assert result["status"] == "ok"
    assert result["total"] == 1
    assert result["entries"][0]["cpv"] == "app-admin/tool-0.9"


def test_uninstall_history_missing_log(log_dir: str, fake_atom: None) -> None:
    result = hist.handle_package_uninstall_history(package="app-admin/tool")
    assert result["status"] == "log_unavailable"
    assert result["source"] == str(Path(log_dir) / "emerge.log")


def test_same_epoch_sorts_deterministically(log_dir: str, fake_atom: None) -> None:
    write_log(
        log_dir,
        "100:  ::: completed emerge (1 of 2) cat-b/p-1.0 to /\n"
        "100:  ::: completed emerge (2 of 2) cat-a/p-1.0 to /\n",
    )
    first = hist.handle_package_install_history()
    second = hist.handle_package_install_history()
    assert first["entries"] == second["entries"]
    assert [entry["cpv"] for entry in first["entries"]] == ["cat-a/p-1.0", "cat-b/p-1.0"]


# --- the time window: refusals (add-history-time-filter task 1.1) --------------------------------

#: Every time-window argument the tools must refuse with ``invalid_time``:
#: an unparseable bound, each malformed ``last`` form, an inverted window,
#: the ``since`` + ``last`` conflict, and a resolved bound outside the
#: expressible range. Each asserts the refusal carries a non-empty reason
#: (the spec: a human- and LLM-readable reason).
_INVALID_WINDOW_KWARGS: list[dict[str, Any]] = [
    # An unparseable since / until.
    {"since": "not-a-date"},
    {"until": "not-a-date"},
    {"since": "2024-13-45"},  # impossible month and day
    {"until": "yesterday-ish"},
    # A malformed last — no unit.
    {"last": "5"},
    {"last": "7"},
    # A malformed last — an unknown unit.
    {"last": "5w"},
    {"last": "5x"},
    # A malformed last — zero.
    {"last": "0s"},
    {"last": "0d"},
    # A malformed last — a negative value.
    {"last": "-5s"},
    {"last": "-7d"},
    # A malformed last — the strict grammar: no whitespace, no fraction, no upper case.
    {"last": "5 s"},
    {"last": "1.5h"},
    {"last": "5S"},
    # An inverted window — since later than until.
    {"since": "2024-06-02", "until": "2024-06-01"},
    # A resolved-inverted window — last puts the lower bound after until.
    {"last": "1000s", "until": "1970-01-01T00:01:40Z"},
    # The since + last conflict.
    {"since": "2024-01-01", "last": "7d"},
    # A resolved bound outside the expressible range — refused, never crashed on.
    {"last": "1000000d"},  # resolves before year 1 UTC
    {"since": "0001-01-01T00:00:00+01:00"},  # offset pushes the bound below year 1
    {"until": "9999-12-31T23:59:59-01:00"},  # offset pushes the bound past year 9999
]


@pytest.mark.parametrize("kwargs", _INVALID_WINDOW_KWARGS)
def test_install_history_refuses_invalid_time_windows(
    log_dir: str, fake_atom: None, kwargs: dict[str, Any]
) -> None:
    result = hist.handle_package_install_history(**kwargs)
    assert result["status"] == "invalid_time"
    assert result["reason"]


@pytest.mark.parametrize("kwargs", _INVALID_WINDOW_KWARGS)
def test_uninstall_history_refuses_invalid_time_windows(
    log_dir: str, fake_atom: None, kwargs: dict[str, Any]
) -> None:
    result = hist.handle_package_uninstall_history(**kwargs)
    assert result["status"] == "invalid_time"
    assert result["reason"]


# --- the time window: application and echo (add-history-time-filter task 1.2) -------------------

WINDOW_LOG = (
    "1000:  ::: completed emerge (1 of 4) cat-a/p-1.0 to /\n"
    "2000:  ::: completed emerge (2 of 4) cat-b/p-2.0 to /\n"
    "3000:  ::: completed emerge (3 of 4) cat-c/p-3.0 to /\n"
    "4000:  ::: completed emerge (4 of 4) cat-d/p-4.0 to /\n"
)
"""Four completions a thousand seconds apart — the fixture for the window tests."""


def test_window_bounds_are_inclusive(log_dir: str, fake_atom: None) -> None:
    # An entry exactly at a bound is reported: since at cat-b's epoch keeps
    # cat-b, cat-c, and cat-d and drops cat-a; until at the same epoch keeps
    # cat-a and cat-b and drops cat-c and cat-d.
    write_log(log_dir, WINDOW_LOG)
    since = hist.handle_package_install_history(since=hist._iso(2000))
    assert since["status"] == "ok"
    assert since["total"] == 3
    assert [entry["cpv"] for entry in since["entries"]] == [
        "cat-d/p-4.0",
        "cat-c/p-3.0",
        "cat-b/p-2.0",
    ]
    assert since["window"] == {"since": hist._iso(2000), "until": None}
    until = hist.handle_package_install_history(until=hist._iso(2000))
    assert until["total"] == 2
    assert [entry["cpv"] for entry in until["entries"]] == [
        "cat-b/p-2.0",
        "cat-a/p-1.0",
    ]
    assert until["window"] == {"since": None, "until": hist._iso(2000)}


def test_last_window_resolves_against_the_frozen_now(
    log_dir: str, fake_atom: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The cut is the frozen now minus the duration: "now" becomes visible fact.
    monkeypatch.setattr(hist, "_now_epoch", lambda: 5000)
    write_log(log_dir, WINDOW_LOG)
    result = hist.handle_package_install_history(last="3000s")
    assert result["status"] == "ok"
    assert result["window"] == {"since": hist._iso(2000), "until": None}
    assert result["total"] == 3
    assert [entry["cpv"] for entry in result["entries"]] == [
        "cat-d/p-4.0",
        "cat-c/p-3.0",
        "cat-b/p-2.0",
    ]


def test_last_with_until_binds_both_ends(
    log_dir: str, fake_atom: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # last resolves the lower bound, until the upper: a window ending before
    # a known past bound is coherent (design decision 5).
    monkeypatch.setattr(hist, "_now_epoch", lambda: 5000)
    write_log(log_dir, WINDOW_LOG)
    result = hist.handle_package_install_history(last="3000s", until=hist._iso(3500))
    assert result["status"] == "ok"
    assert result["window"] == {"since": hist._iso(2000), "until": hist._iso(3500)}
    assert result["total"] == 2
    assert [entry["cpv"] for entry in result["entries"]] == ["cat-c/p-3.0", "cat-b/p-2.0"]


def test_date_only_bound_is_host_local_midnight(
    log_dir: str, fake_atom: None, frozen_tz: str
) -> None:
    # A date-only since means that day's midnight in the host's local time zone
    # (frozen to Asia/Tokyo, +09:00): the entry one second before is out, the
    # one exactly at midnight is in (inclusive).
    midnight = int(datetime(2023, 11, 15, tzinfo=ZoneInfo("Asia/Tokyo")).timestamp())
    write_log(
        log_dir,
        f"{midnight - 1}:  ::: completed emerge (1 of 2) cat-before/p-1.0 to /\n"
        f"{midnight}:  ::: completed emerge (2 of 2) cat-at/p-2.0 to /\n",
    )
    result = hist.handle_package_install_history(since="2023-11-15")
    assert result["status"] == "ok"
    assert result["window"]["since"] == "2023-11-15T00:00:00+09:00"
    assert result["total"] == 1
    assert result["entries"][0]["cpv"] == "cat-at/p-2.0"


def test_naive_datetime_bound_is_read_as_host_local(
    log_dir: str, fake_atom: None, frozen_tz: str
) -> None:
    # A datetime without an offset is read as host-local time (frozen to
    # Asia/Tokyo): the wall clock is preserved with +09:00 — read as UTC it
    # would shift to a different instant. The entry at the bound is reported.
    write_log(
        log_dir,
        "1700000000:  ::: completed emerge (1 of 1) cat-a/p-1.0 to /\n",
    )
    result = hist.handle_package_install_history(since="2023-11-14T22:13:20")
    assert result["status"] == "ok"
    assert result["window"]["since"] == "2023-11-14T22:13:20+09:00"
    assert result["total"] == 1


def test_explicit_offset_is_honored(log_dir: str, fake_atom: None, frozen_tz: str) -> None:
    # An explicit offset is honored as the instant it states: 01:13:20+03:00
    # on the 15th is 22:13:20Z on the 14th; rendered in the frozen host zone
    # (Asia/Tokyo) that instant is 07:13:20+09:00.
    write_log(
        log_dir,
        "1700000000:  ::: completed emerge (1 of 1) cat-a/p-1.0 to /\n",
    )
    result = hist.handle_package_install_history(since="2023-11-15T01:13:20+03:00")
    assert result["status"] == "ok"
    assert result["window"]["since"] == "2023-11-15T07:13:20+09:00"
    assert result["total"] == 1


def test_omitted_parameters_leave_the_full_history_unbounded(log_dir: str, fake_atom: None) -> None:
    write_log(log_dir, WINDOW_LOG)
    result = hist.handle_package_install_history()
    assert result["status"] == "ok"
    assert result["total"] == 4
    assert result["window"] == {"since": None, "until": None}


def test_window_composes_with_the_atom_filter(log_dir: str, fake_atom: None) -> None:
    # cat-a has events at epoch 1000 and 3000; the window keeps only the
    # latter, so total counts the intersection — the atom's in-window events.
    write_log(
        log_dir,
        "1000:  ::: completed emerge (1 of 4) cat-a/p-1.0 to /\n"
        "2000:  ::: completed emerge (2 of 4) cat-b/p-2.0 to /\n"
        "3000:  ::: completed emerge (3 of 4) cat-a/p-3.0 to /\n"
        "4000:  ::: completed emerge (4 of 4) cat-b/p-4.0 to /\n",
    )
    result = hist.handle_package_install_history(package="cat-a/p", since=hist._iso(1500))
    assert result["status"] == "ok"
    assert result["total"] == 1
    assert result["entries"] == [{"time": hist._iso(3000), "cpv": "cat-a/p-3.0"}]


def test_paging_within_a_window(log_dir: str, fake_atom: None) -> None:
    # total counts the in-window entries; the pages slice that one list.
    write_log(log_dir, WINDOW_LOG)
    first = hist.handle_package_install_history(since=hist._iso(1500), limit=2)
    assert first["total"] == 3
    assert [entry["cpv"] for entry in first["entries"]] == ["cat-d/p-4.0", "cat-c/p-3.0"]
    second = hist.handle_package_install_history(since=hist._iso(1500), offset=2, limit=2)
    assert second["total"] == 3
    assert [entry["cpv"] for entry in second["entries"]] == ["cat-b/p-2.0"]


def test_failed_entry_started_before_the_window_is_not_reported(
    log_dir: str, fake_atom: None
) -> None:
    # Membership follows the entry's own recorded time: a failed merge's
    # start precedes the window, so the window does not report it.
    write_log(
        log_dir,
        "1700000000:  >>> emerge (1 of 2) dev-python/fail-1.0 to /\n"
        "1700000001:  >>> emerge (2 of 2) app-admin/tool-1.0 to /\n"
        "1700000002:  ::: completed emerge (2 of 2) app-admin/tool-1.0 to /\n",
    )
    result = hist.handle_package_install_history(since=hist._iso(1700000001))
    assert result["status"] == "ok"
    assert result["total"] == 1
    assert result["entries"] == [{"time": hist._iso(1700000002), "cpv": "app-admin/tool-1.0"}]


def test_uninstall_history_honors_the_window(log_dir: str, fake_atom: None) -> None:
    write_log(
        log_dir,
        "1700000400:  === Unmerging... (app-admin/tool-0.9)\n"
        "1700000401:  >>> unmerge success: app-admin/tool-0.9\n"
        "1700000402:  === Unmerging... (dev-libs/lib-1.0)\n"
        "1700000403:  !!! unmerge FAILURE: dev-libs/lib-1.0\n",
    )
    result = hist.handle_package_uninstall_history(since=hist._iso(1700000401))
    assert result["status"] == "ok"
    assert result["total"] == 2
    assert [entry["cpv"] for entry in result["entries"]] == [
        "dev-libs/lib-1.0",
        "app-admin/tool-0.9",
    ]
    assert result["window"] == {"since": hist._iso(1700000401), "until": None}
