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
        {"time": "2023-11-14T22:13:23Z", "cpv": "app-admin/tool-1.0"},
        {"time": "2023-11-14T22:13:22Z", "cpv": "dev-python/fail-1.0", "failed": True},
    ]

    uninstall = call_payload(server, "package_uninstall_history", {})
    assert uninstall["status"] == "ok"
    assert uninstall["source"] == str(log_dir / "emerge.log")
    assert uninstall["total"] == 2
    assert uninstall["entries"] == [
        {"time": "2023-11-14T22:13:28Z", "cpv": "dev-libs/lib-1.0", "failed": True},
        {"time": "2023-11-14T22:13:26Z", "cpv": "app-admin/tool-0.9"},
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
