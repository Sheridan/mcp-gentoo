"""Unit tests for the dependency tool handlers (add-package-dependencies
task 2.1).

The handlers are thin: each delegates to ``portage_read.get_dependencies``
with its own ``DepType`` and shapes the documented response. A fake adapter
— a stand-in injected over the module attribute the handlers call — pins
both halves: the right dep type per handler, and the response shape clients
see. The real-Portage behaviour lives in ``tests/integration``; the
boundary audit in ``test_portage_boundary.py`` keeps this module free of
``portage`` imports.
"""

from __future__ import annotations

from typing import Any

import pytest

from mcp_gentoo import package_dependencies, portage_read
from mcp_gentoo.portage_read import DependencyResult, DependencyStatus, DepType

PACKAGE = "dev-build/cmake"
RESOLVED = "dev-build/cmake-4.3.5"
ENTRIES: tuple[dict[str, Any], ...] = (
    {"atom": ">=dev-libs/expat-2.0.1"},
    {"or": [{"atom": "app-alternatives/gpg"}, {"atom": "app-crypt/gnupg"}]},
    {"blocker": "!net-misc/ipcalc"},
)

#: handler -> the dep type it must pass to the adapter (design decision 2:
#: one tool per type, each reporting only its own).
HANDLER_DEP_TYPES: tuple[tuple[Any, DepType], ...] = (
    (package_dependencies.handle_get_build_dependencies, DepType.BDEPEND),
    (package_dependencies.handle_get_target_build_dependencies, DepType.DEPEND),
    (package_dependencies.handle_get_runtime_dependencies, DepType.RDEPEND),
    (package_dependencies.handle_get_post_dependencies, DepType.PDEPEND),
    (package_dependencies.handle_get_install_phase_dependencies, DepType.IDEPEND),
)


class FakeAdapter:
    """Stands in for ``portage_read.get_dependencies``; records every call."""

    def __init__(self, result: DependencyResult) -> None:
        self._result = result
        self.calls: list[tuple[str, str | None, DepType]] = []

    def __call__(self, atom: str, version: str | None, dep_type: DepType) -> DependencyResult:
        self.calls.append((atom, version, dep_type))
        return self._result


@pytest.fixture
def adapter(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Install a found-result fake adapter; the test reaches for ``.calls``."""
    fake = FakeAdapter(
        DependencyResult(
            status=DependencyStatus.FOUND,
            version=RESOLVED,
            dependencies=ENTRIES,
            reason=None,
        )
    )
    monkeypatch.setattr(portage_read, "get_dependencies", fake)
    return fake


# --- task 2.1: each handler passes its own dep type ----------------------------


@pytest.mark.parametrize(("handler", "dep_type"), HANDLER_DEP_TYPES)
def test_each_handler_passes_its_own_dep_type(
    adapter: FakeAdapter, handler: Any, dep_type: DepType
) -> None:
    handler(PACKAGE)
    assert adapter.calls == [(PACKAGE, None, dep_type)]


@pytest.mark.parametrize(("handler", "dep_type"), HANDLER_DEP_TYPES)
def test_a_named_version_reaches_the_adapter(
    adapter: FakeAdapter, handler: Any, dep_type: DepType
) -> None:
    handler(PACKAGE, "4.3.4")
    assert adapter.calls == [(PACKAGE, "4.3.4", dep_type)]


# --- task 2.1: the documented response shape -----------------------------------


@pytest.mark.parametrize(("handler", "dep_type"), HANDLER_DEP_TYPES)
def test_the_found_response_carries_the_documented_shape(
    adapter: FakeAdapter, handler: Any, dep_type: DepType
) -> None:
    payload = handler(PACKAGE)
    assert payload == {
        "status": "found",
        "package": PACKAGE,
        "version": RESOLVED,  # the resolved version, not an echo of the request
        "dep_type": str(dep_type),
        "dependencies": list(ENTRIES),
        "reason": None,
    }


def test_the_response_shape_is_json_compatible(adapter: FakeAdapter) -> None:
    """The payload crosses the wire as JSON: every value is a JSON type."""
    import json

    payload = package_dependencies.handle_get_runtime_dependencies(PACKAGE)
    assert json.loads(json.dumps(payload)) == payload


@pytest.mark.parametrize(
    "status",
    [
        DependencyStatus.PACKAGE_NOT_FOUND,
        DependencyStatus.VERSION_NOT_FOUND,
        DependencyStatus.NO_VERSION_FOR_ARCHITECTURE,
        DependencyStatus.ALL_VERSIONS_MASKED,
        DependencyStatus.INVALID_ATOM,
    ],
)
def test_every_failure_status_passes_through_with_its_reason(
    monkeypatch: pytest.MonkeyPatch, status: DependencyStatus
) -> None:
    """Spec: a concrete status plus a reason; version and dependencies are
    empty on failure."""
    monkeypatch.setattr(
        portage_read,
        "get_dependencies",
        lambda atom, version, dep_type: DependencyResult(
            status=status, version=None, dependencies=(), reason=f"why {status} failed"
        ),
    )
    payload = package_dependencies.handle_get_runtime_dependencies(PACKAGE, "9.9.9")
    assert payload["status"] == str(status)
    assert payload["package"] == PACKAGE
    assert payload["version"] is None
    assert payload["dep_type"] == "RDEPEND"
    assert payload["dependencies"] == []
    assert payload["reason"] == f"why {status} failed"


def test_a_form_portage_rejects_is_refused_before_any_portage_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """query-conventions: the five dependency tools share one core, and the
    facade validates the atom first (design decision 7) — a bare category or
    a name glob reports ``invalid_atom`` with a reason naming the accepted
    forms, never ``package_not_found`` and never a silently widened match.
    The validator is the seam, so the refusal needs no Portage host."""
    monkeypatch.setattr(portage_read, "is_valid_atom", lambda atom: False)
    payload = package_dependencies.handle_get_build_dependencies("dev-libs")
    assert payload["status"] == "invalid_atom"
    assert "accepted forms" in payload["reason"]
    assert payload["version"] is None
    assert payload["dependencies"] == []


# --- task 2.1: registration ------------------------------------------------------


def test_the_five_tool_names_follow_the_handle_convention() -> None:
    """The names clients see drop the module's internal ``handle_``
    prefix — the convention ``package_info`` establishes."""
    assert package_dependencies.TOOL_NAMES == (
        "get_build_dependencies",
        "get_target_build_dependencies",
        "get_runtime_dependencies",
        "get_post_dependencies",
        "get_install_phase_dependencies",
    )
    assert all(
        name == handler.__name__.removeprefix("handle_")
        for name, handler in package_dependencies._TOOL_HANDLERS
    )


def test_register_adds_every_tool_with_its_docstring() -> None:
    """``register`` adds each handler under its tool name; the SDK takes
    the docstring as the client-facing description, so every handler must
    carry one."""
    registered: list[tuple[Any, str]] = []

    class FakeServer:
        def add_tool(self, handler: Any, name: str) -> None:
            registered.append((handler, name))

    package_dependencies.register(FakeServer())  # type: ignore[arg-type]
    assert [name for _, name in registered] == list(package_dependencies.TOOL_NAMES)
    for handler, _ in registered:
        assert handler.__doc__, "every handler must document itself for MCP clients"
        assert "Read only" in handler.__doc__
