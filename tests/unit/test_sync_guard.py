"""Unit tests for the cross-cutting sync guard (:mod:`mcp_gentoo.sync_guard`).

Two layers are covered: the decorator itself (sync and async, refuse and
pass-through, docstring preservation) and the real tools — that the tree-reading
handlers refuse with ``sync_in_progress`` while a sync runs, that the guarded
write tools run the session gate before the sync guard, and that the
config-only tools (``list_sets``, ``list_configured_licenses``) still proceed.
Setting the tracker to RUNNING needs no Portage, because a refused handler
never reaches its adapter call.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import anyio
import pytest

from mcp_gentoo import (
    package_dependencies,
    package_info,
    package_licenses,
    package_search,
    package_sets,
    portage_licenses,
    portage_sets,
    profiles,
    session_journal,
    sync_state,
    use_flags,
)
from mcp_gentoo.portage_licenses import (
    ConfiguredListResult,
    GroupInventory,
    LicenseInventory,
    ListStatus,
    ShowGroupResult,
    ShowLicenseResult,
    ShowStatus,
)
from mcp_gentoo.portage_sets import SetEntry, SetKind
from mcp_gentoo.sync_guard import guard_during_sync

DEPENDENCY_HANDLERS = (
    package_dependencies.handle_get_build_dependencies,
    package_dependencies.handle_get_target_build_dependencies,
    package_dependencies.handle_get_runtime_dependencies,
    package_dependencies.handle_get_post_dependencies,
    package_dependencies.handle_get_install_phase_dependencies,
)


@pytest.fixture
def sync_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Redirect the PID file to tmp and reset the tracker around each test."""
    monkeypatch.setenv(sync_state.PID_FILE_ENV_VAR, str(tmp_path / "sync.pid"))
    _reset_sync()
    yield
    _reset_sync()


def _reset_sync() -> None:
    with sync_state._lock:
        sync_state._status = sync_state._IDLE


def _start_sync() -> None:
    """Put the tracker into RUNNING so :func:`is_syncing` reports true."""
    assert sync_state.try_begin(("fake-repo",)) is None
    assert sync_state.is_syncing() is True


# --- the decorator itself ------------------------------------------------------


def test_sync_handler_passes_through_when_idle(sync_env: None) -> None:
    @guard_during_sync
    def tool(value: int) -> dict[str, Any]:
        return {"status": "ok", "value": value}

    assert tool(5) == {"status": "ok", "value": 5}


def test_sync_handler_refuses_during_sync(sync_env: None) -> None:
    _start_sync()

    @guard_during_sync
    def tool(value: int) -> dict[str, Any]:  # pragma: no cover — never called
        return {"status": "ok", "value": value}

    result = tool(5)
    assert result["status"] == "sync_in_progress"
    assert result["reason"]


def test_async_handler_passes_through_when_idle(sync_env: None) -> None:
    @guard_during_sync
    async def tool(value: int) -> dict[str, Any]:
        return {"status": "ok", "value": value}

    assert anyio.run(lambda: tool(5)) == {"status": "ok", "value": 5}


def test_async_handler_refuses_during_sync(sync_env: None) -> None:
    _start_sync()

    @guard_during_sync
    async def tool(value: int) -> dict[str, Any]:  # pragma: no cover
        return {"status": "ok", "value": value}

    result = anyio.run(lambda: tool(5))
    assert result["status"] == "sync_in_progress"


def test_decorator_preserves_name_and_docstring(sync_env: None) -> None:
    @guard_during_sync
    def tool(value: int) -> dict[str, Any]:
        """The tool's client-facing description."""
        return {"status": "ok"}

    assert tool.__name__ == "tool"
    assert tool.__doc__ == "The tool's client-facing description."


# --- the real tree-reading tools refuse during a sync --------------------------


def test_inspect_package_refuses_during_sync(sync_env: None) -> None:
    _start_sync()
    assert package_info.handle_inspect_package("cat/pkg")["status"] == "sync_in_progress"


@pytest.mark.parametrize("handler", DEPENDENCY_HANDLERS, ids=lambda h: h.__name__)
def test_dependency_tools_refuse_during_sync(handler: Any, sync_env: None) -> None:
    _start_sync()
    assert handler("cat/pkg")["status"] == "sync_in_progress"


def test_get_set_refuses_during_sync(sync_env: None) -> None:
    _start_sync()
    assert package_sets.handle_get_set("world")["status"] == "sync_in_progress"


def test_use_flag_info_refuses_during_sync(sync_env: None) -> None:
    _start_sync()
    result = anyio.run(lambda: use_flags.handle_get_use_flag_info("ssl", ctx=None))
    assert result["status"] == "sync_in_progress"


def test_search_packages_refuses_during_sync(sync_env: None) -> None:
    _start_sync()
    result = anyio.run(lambda: package_search.handle_search_packages(ctx=None))
    assert result["status"] == "sync_in_progress"


LICENSE_READ_CALLS: tuple[Callable[[], dict[str, Any]], ...] = (
    package_licenses.handle_list_licenses,
    package_licenses.handle_list_license_groups,
    lambda: package_licenses.handle_show_license("GPL-2"),
    lambda: package_licenses.handle_show_license_group("FREE"),
)

LICENSE_READ_IDS = ("list_licenses", "list_license_groups", "show_license", "show_license_group")


@pytest.mark.parametrize("call", LICENSE_READ_CALLS, ids=LICENSE_READ_IDS)
def test_license_read_tools_refuse_during_sync(
    call: Callable[[], dict[str, Any]], sync_env: None
) -> None:
    """The four license readers scan tree data (``licenses/``, ``license_groups``),
    so they refuse like every other tree reader."""
    _start_sync()
    assert call() == {
        "status": "sync_in_progress",
        "reason": sync_state.SYNC_IN_PROGRESS_REASON,
    }


def test_license_read_tools_pass_through_when_idle(
    sync_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Idle, the same four handlers reach their adapters and shape normally."""
    monkeypatch.setattr(portage_licenses, "list_licenses", lambda: LicenseInventory(licenses=()))
    monkeypatch.setattr(portage_licenses, "list_license_groups", lambda: GroupInventory(groups=()))
    monkeypatch.setattr(
        portage_licenses,
        "resolve_license_text",
        lambda name: ShowLicenseResult(
            status=ShowStatus.OK, name=name, text="the text", repository="gentoo"
        ),
    )
    monkeypatch.setattr(
        portage_licenses,
        "show_license_group",
        lambda group: ShowGroupResult(
            status=ShowStatus.OK, name=group, members=("GPL-2",), licenses=("GPL-2",)
        ),
    )
    assert package_licenses.handle_list_licenses() == {"licenses": []}
    assert package_licenses.handle_list_license_groups() == {"groups": []}
    show = package_licenses.handle_show_license("GPL-2")
    assert show["status"] == "ok" and show["text"] == "the text"
    group = package_licenses.handle_show_license_group("FREE")
    assert group["status"] == "ok" and group["members"] == ["GPL-2"]


# --- the guarded write tools: session gate first, then the sync guard -------


LICENSE_WRITE_CALLS: tuple[Callable[[], dict[str, Any]], ...] = (
    lambda: package_licenses.handle_accept_license("GPL-2"),
    lambda: package_licenses.handle_decline_license("GPL-2"),
    lambda: package_licenses.handle_accept_license_group("FREE"),
    lambda: package_licenses.handle_decline_license_group("FREE"),
)

LICENSE_WRITE_IDS = (
    "accept_license",
    "decline_license",
    "accept_license_group",
    "decline_license_group",
)

_ADAPTER_NAMES = (
    "accept_license",
    "decline_license",
    "accept_license_group",
    "decline_license_group",
)


def _forbidden_adapter(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("the license adapter was reached during a refused write")


@pytest.mark.parametrize("call", LICENSE_WRITE_CALLS, ids=LICENSE_WRITE_IDS)
def test_license_write_tools_refuse_during_sync(
    call: Callable[[], dict[str, Any]],
    journal_session: str,
    sync_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The writers validate the name against the tree inventory, so they refuse
    mid-sync — before the session-passed adapter call touches any configuration."""
    for name in _ADAPTER_NAMES:
        monkeypatch.setattr(portage_licenses, name, _forbidden_adapter)
    _start_sync()
    assert call() == {
        "status": "sync_in_progress",
        "reason": sync_state.SYNC_IN_PROGRESS_REASON,
    }


def test_license_write_session_gate_precedes_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sync_env: None
) -> None:
    """The gate order is session → sync (the uninstall handlers' order), so
    outside a session the session refusal wins even mid-sync."""
    data = tmp_path / "journal-data"
    monkeypatch.setenv(session_journal.DATA_DIR_ENV_VAR, str(data))
    session_journal.configure(str(data))
    _start_sync()
    assert package_licenses.handle_accept_license("GPL-2")["status"] == "no_active_session"


def test_set_profile_refuses_during_sync(
    journal_session: str, sync_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The switch's target validation reads tree data (``profiles.desc``, the
    profile directory), so it refuses mid-sync before ``eselect`` is spawned
    and the selection stays untouched."""
    spawned: list[Any] = []
    monkeypatch.setattr(profiles, "_spawn", lambda *a, **k: spawned.append((a, k)))
    _start_sync()
    payload = profiles.handle_set_profile("default/linux/amd64/23.0")
    assert payload == {
        "status": "sync_in_progress",
        "reason": sync_state.SYNC_IN_PROGRESS_REASON,
    }
    assert spawned == []


def test_set_profile_session_gate_precedes_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sync_env: None
) -> None:
    data = tmp_path / "journal-data"
    monkeypatch.setenv(session_journal.DATA_DIR_ENV_VAR, str(data))
    session_journal.configure(str(data))
    _start_sync()
    assert profiles.handle_set_profile("default/linux/amd64/23.0")["status"] == (
        "no_active_session"
    )


# --- the config-only tools keep working during a sync --------------------------


def test_list_sets_proceeds_during_sync(sync_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    _start_sync()
    monkeypatch.setattr(
        portage_sets,
        "list_sets",
        lambda: (SetEntry(name="world", kind=SetKind.SYSTEM),),
    )
    result = package_sets.handle_list_sets()
    assert result.get("status") != "sync_in_progress"
    assert result["sets"] == [{"name": "world", "kind": "system"}]


def test_list_configured_licenses_proceeds_during_sync(
    sync_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``list_configured_licenses`` reads only ``/etc/portage/package.license``
    and the atom grammar — configuration-only, it stays callable mid-sync."""
    _start_sync()
    monkeypatch.setattr(
        portage_licenses,
        "list_configured",
        lambda atom=None: ConfiguredListResult(status=ListStatus.OK),
    )
    result = package_licenses.handle_list_configured_licenses()
    assert result["status"] == "ok"
    assert result["entries"] == []
