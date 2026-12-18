"""The eight ``[timeouts]`` bridges (explicit-config-defaults task 8.1).

Each timeout module's bridge global starts unset (ADR 0033): the entry
point installs the configured value at startup, and the resolver serves it.
The parametrized test proves every module reads its configured value — and
that the unconfigured path is a server fault (a ``RuntimeError``), never a
caller refusal (query-conventions: a fault is not a refusal).
"""

from __future__ import annotations

from types import ModuleType

import pytest

from mcp_gentoo import (
    host_info,
    host_info_network,
    package_documentation,
    portage_files,
    profiles,
    repo_catalog,
    repo_vcs,
    toolchains,
)

_CASES: list[tuple[ModuleType, str, str, str]] = [
    (host_info, "COMMAND_TIMEOUT_SECONDS", "configure_command_timeout", "resolve_command_timeout"),
    (
        host_info_network,
        "_NETLINK_TIMEOUT_SECONDS",
        "configure_netlink_timeout",
        "resolve_netlink_timeout",
    ),
    (
        package_documentation,
        "CONVERT_TIMEOUT_SECONDS",
        "configure_convert_timeout",
        "resolve_convert_timeout",
    ),
    (
        portage_files,
        "SYSTEMCTL_TIMEOUT_SECONDS",
        "configure_systemctl_timeout",
        "resolve_systemctl_timeout",
    ),
    (profiles, "SWITCH_TIMEOUT_SECONDS", "configure_switch_timeout", "resolve_switch_timeout"),
    (
        repo_catalog,
        "CATALOG_TIMEOUT_SECONDS",
        "configure_catalog_timeout",
        "resolve_catalog_timeout",
    ),
    (repo_vcs, "PROBE_TIMEOUT_SECONDS", "configure_probe_timeout", "resolve_probe_timeout"),
    (
        toolchains,
        "ACTIVATION_TIMEOUT_SECONDS",
        "configure_activation_timeout",
        "resolve_activation_timeout",
    ),
]


@pytest.mark.parametrize(
    ("module", "global_name", "configure_name", "resolve_name"),
    _CASES,
    ids=[case[0].__name__ for case in _CASES],
)
def test_timeout_module_reads_its_configured_value(
    module: ModuleType,
    global_name: str,
    configure_name: str,
    resolve_name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The bridge test: the startup bridge installs the value, the resolver
    serves it, and the unconfigured path faults loudly."""
    monkeypatch.setattr(module, global_name, None)
    with pytest.raises(RuntimeError, match="not configured"):
        getattr(module, resolve_name)()
    getattr(module, configure_name)(42)
    assert getattr(module, resolve_name)() == 42
