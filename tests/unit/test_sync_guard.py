"""Unit tests for the cross-cutting sync guard (:mod:`mcp_gentoo.sync_guard`).

Two layers are covered: the decorator itself (sync and async, refuse and
pass-through, docstring preservation) and the real tools — that the tree-reading
handlers refuse with ``sync_in_progress`` while a sync runs and the config-only
``list_sets`` still proceeds. Setting the tracker to RUNNING needs no Portage,
because a refused handler never reaches its adapter call.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import anyio
import pytest

from mcp_gentoo import (
    package_dependencies,
    package_info,
    package_search,
    package_sets,
    portage_sets,
    sync_state,
    use_flags,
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
