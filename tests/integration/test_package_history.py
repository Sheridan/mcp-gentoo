"""Integration tests for the package-history tools (add-package-history
task 2.2).

Everything here runs against the real server subprocess and the real
Portage configuration: the log location comes from the host's
``EMERGE_LOG_DIR`` resolution, and the timeline test reads the VM's own
emerge.log — a mock would only reproduce assumptions. The config-root
seam (``MCP_GENTOO_PORTAGE_CONFIG_ROOT``) points the server at a
temporary configuration in which the test controls ``EMERGE_LOG_DIR``,
so the resolution and the ``log_unavailable`` refusal are exercised
without touching the VM's own log.

The oracle for the default location is the resolution Portage itself
documents — ``EMERGE_LOG_DIR`` when the effective configuration carries
one, else ``<BROOT>/var/log`` (``_emerge.actions``) — read by the test
process through Portage directly, since the integration suite is where
real-Portage coverage lives. ``portage`` is imported lazily inside the
tests: a machine without it must still be able to collect and run the
base server suite in this directory.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import LiveServer, call_payload

#: A fixture log in the verified marker taxonomy — one completed merge,
#: one merge start the run never saw through, one successful unmerge, and
#: one explicitly failed unmerge (the epochs order the file like a real
#: append-only log).
FIXTURE_LOG = (
    "1700000000: Started emerge on: Nov 14, 2023 22:13:20\n"
    "1700000000:  *** emerge --color=n app-admin/tool dev-python/fail\n"
    "1700000001:  >>> emerge (1 of 2) app-admin/tool-1.0 to /\n"
    "1700000002:  >>> emerge (2 of 2) dev-python/fail-1.0 to /\n"
    "1700000003:  ::: completed emerge (1 of 2) app-admin/tool-1.0 to /\n"
    "1700000004:  *** exiting unsuccessfully with status '1'.\n"
    "1700000005:  === Unmerging... (app-admin/tool-0.9)\n"
    "1700000006:  >>> unmerge success: app-admin/tool-0.9\n"
    "1700000007:  === Unmerging... (dev-libs/lib-1.0)\n"
    "1700000008:  !!! unmerge FAILURE: dev-libs/lib-1.0\n"
    "1700000009:  *** terminating.\n"
)


def _configroot_with_log_dir(tmp_path: Path, log_dir: Path) -> Path:
    """A temporary Portage config root whose make.conf sets ``EMERGE_LOG_DIR``."""
    root = tmp_path / "configroot"
    (root / "etc" / "portage").mkdir(parents=True)
    (root / "etc" / "portage" / "make.conf").write_text(
        f'EMERGE_LOG_DIR="{log_dir}"\n', encoding="utf-8"
    )
    return root


def test_configured_emerge_log_dir_is_honored(
    tmp_path: Path,
    start_server: Callable[..., LiveServer],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    (log_dir / "emerge.log").write_text(FIXTURE_LOG, encoding="utf-8")
    monkeypatch.setenv(
        "MCP_GENTOO_PORTAGE_CONFIG_ROOT", str(_configroot_with_log_dir(tmp_path, log_dir))
    )
    server = start_server(session=False)

    install = call_payload(server, "package_install_history", {})
    assert install["status"] == "ok"
    assert install["source"] == str(log_dir / "emerge.log")
    assert install["total"] == 2
    assert install["entries"] == [
        {"time": "2023-11-14T22:13:23+00:00", "cpv": "app-admin/tool-1.0"},
        {"time": "2023-11-14T22:13:22+00:00", "cpv": "dev-python/fail-1.0", "failed": True},
    ]

    uninstall = call_payload(server, "package_uninstall_history", {})
    assert uninstall["status"] == "ok"
    assert uninstall["source"] == str(log_dir / "emerge.log")
    assert uninstall["total"] == 2
    assert uninstall["entries"] == [
        {"time": "2023-11-14T22:13:28+00:00", "cpv": "dev-libs/lib-1.0", "failed": True},
        {"time": "2023-11-14T22:13:26+00:00", "cpv": "app-admin/tool-0.9"},
    ]


def test_missing_log_is_log_unavailable(
    tmp_path: Path,
    start_server: Callable[..., LiveServer],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    monkeypatch.setenv(
        "MCP_GENTOO_PORTAGE_CONFIG_ROOT", str(_configroot_with_log_dir(tmp_path, empty_dir))
    )
    server = start_server(session=False)

    payload = call_payload(server, "package_install_history", {})
    assert payload["status"] == "log_unavailable"
    assert payload["source"] == str(empty_dir / "emerge.log")
    assert "cannot be read" in payload["reason"]


def _oracle_log_dir() -> str:
    """The documented Portage resolution, read by the test process itself.

    ``EMERGE_LOG_DIR`` when the effective configuration carries one, else
    ``<BROOT>/var/log`` — the resolution ``_emerge.actions`` applies before
    it enables the log.
    """
    import portage

    settings = portage.config(config_root="/", env=dict(os.environ))
    value = settings.get("EMERGE_LOG_DIR")
    if isinstance(value, str) and value.strip():
        return value
    broot = settings.get("BROOT") or ""
    return os.path.join(os.sep, str(broot).lstrip(os.sep), "var", "log")


def test_vm_real_log_returns_wellformed_entries(
    start_server: Callable[..., LiveServer],
) -> None:
    expected = os.path.join(_oracle_log_dir(), "emerge.log")
    server = start_server(session=False)

    for tool in ("package_install_history", "package_uninstall_history"):
        payload = call_payload(server, tool, {"limit": 50})
        assert payload["status"] == "ok", payload
        assert payload["source"] == expected
        entries: list[dict[str, Any]] = payload["entries"]
        assert entries, f"{tool}: the VM's real log carries no entries"
        times = [entry["time"] for entry in entries]
        assert times == sorted(times, reverse=True), f"{tool}: entries are not newest-first"
        for entry in entries:
            assert set(entry) <= {"time", "cpv", "failed"}
            assert entry["cpv"].count("/") == 1
            assert "failed" not in entry or entry["failed"] is True


# --- the time window against the VM's real log (add-history-time-filter task 2.1) ----------------


def test_wide_window_matches_the_unfiltered_total(
    start_server: Callable[..., LiveServer],
) -> None:
    # A window from the epoch to the far future bounds nothing real: its
    # total equals the unfiltered call's, and the resolved bounds are echoed.
    server = start_server(session=False)

    unfiltered = call_payload(server, "package_install_history", {"limit": 1})
    assert unfiltered["status"] == "ok", unfiltered
    wide = call_payload(
        server,
        "package_install_history",
        {"limit": 1, "since": "1970-01-01", "until": "2999-12-31"},
    )
    assert wide["status"] == "ok", wide
    assert wide["total"] == unfiltered["total"]
    assert wide["window"] == {
        "since": "1970-01-01T00:00:00+00:00",
        "until": "2999-12-31T00:00:00+00:00",
    }


def test_last_window_echoes_a_resolved_lower_bound(
    start_server: Callable[..., LiveServer],
) -> None:
    # A relative window resolves a lower bound and no upper bound; every
    # entry it returns sits at or after the echoed lower bound.
    server = start_server(session=False)

    payload = call_payload(server, "package_install_history", {"limit": 50, "last": "3650d"})
    assert payload["status"] == "ok", payload
    since = payload["window"]["since"]
    assert since is not None, payload["window"]
    assert payload["window"]["until"] is None
    for entry in payload["entries"]:
        assert entry["time"] >= since


def test_a_window_narrows_total_below_the_unfiltered_count(
    start_server: Callable[..., LiveServer],
) -> None:
    server = start_server(session=False)

    unfiltered = call_payload(server, "package_install_history", {"limit": 1})
    assert unfiltered["status"] == "ok", unfiltered
    total_all = unfiltered["total"]
    assert total_all >= 1, "the VM's real log carries no entries"

    # A window that starts in the future excludes every entry — total narrows.
    future = call_payload(server, "package_install_history", {"limit": 1, "since": "2999-01-01"})
    assert future["status"] == "ok", future
    assert future["total"] == 0
    assert future["total"] < total_all

    # When the log spans days, a window pinned to the oldest instant keeps only
    # that instant's entries — strictly fewer than the whole log (inclusive
    # bounds report the entry at the bound itself).
    newest = unfiltered["entries"][0]["time"]
    oldest_page = call_payload(
        server, "package_install_history", {"limit": 1, "offset": total_all - 1}
    )
    assert oldest_page["status"] == "ok", oldest_page
    oldest = oldest_page["entries"][0]["time"]
    if oldest[:10] != newest[:10]:
        pinned = call_payload(
            server,
            "package_install_history",
            {"limit": 1, "since": oldest, "until": oldest},
        )
        assert pinned["status"] == "ok", pinned
        assert 1 <= pinned["total"] < total_all


def test_an_invalid_window_reports_invalid_time(
    start_server: Callable[..., LiveServer],
) -> None:
    server = start_server(session=False)

    for arguments in (
        {"since": "not-a-timestamp"},
        {"last": "7 fortnights"},
    ):
        payload = call_payload(server, "package_install_history", arguments)
        assert payload["status"] == "invalid_time", payload
        assert payload["reason"]
