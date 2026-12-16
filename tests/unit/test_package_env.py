"""Unit tests for the env-configuration handler (:mod:`mcp_gentoo.package_env`).

The handler is thin by construction: it shapes adapter results into the JSON
contract and registers the tools. The adapter logic — the scan, the dangling /
orphan cross-reference, the validator's grammar — is covered in
``test_portage_env.py`` against a real config root; here the adapter is stubbed
so these tests pin the handler's registration and payload shaping alone, with no
Portage import and no config root (the boundary audit keeps the unit suite
Portage-independent). The full server's tool list is pinned in
``test_server.py``.
"""

from __future__ import annotations

from typing import Any

import pytest
from conftest import read_journal_entries

from mcp_gentoo import package_env, portage_env, session_journal
from mcp_gentoo.portage_env import (
    AppliedEnvPackage,
    EnvAtomReference,
    EnvFileEntry,
    EnvInspectResult,
    EnvListResult,
    EnvRecordEntry,
    EnvWriteResult,
    InspectStatus,
    ListStatus,
    WriteStatus,
)


class TestRegistration:
    def test_the_tool_names_follow_the_handle_convention(self) -> None:
        assert package_env.TOOL_NAMES == (
            "list_configured_envs",
            "inspect_env",
            "add_package_env",
            "remove_package_env",
        )
        assert all(
            name == handler.__name__.removeprefix("handle_")
            for name, handler in package_env._TOOL_HANDLERS
        )

    def test_register_adds_every_tool_with_a_docstring(self) -> None:
        registered: list[tuple[Any, str]] = []

        class FakeServer:
            def add_tool(self, handler: Any, name: str) -> None:
                registered.append((handler, name))

        package_env.register(FakeServer())  # type: ignore[arg-type]
        assert [name for _, name in registered] == list(package_env.TOOL_NAMES)
        for handler, _ in registered:
            assert handler.__doc__, "every handler must document itself for MCP clients"


class TestListShaping:
    def test_the_payload_carries_both_sides_in_full(self, monkeypatch) -> None:
        def fake(atom: str | None = None) -> EnvListResult:
            return EnvListResult(
                status=ListStatus.OK,
                env_files=(
                    EnvFileEntry(
                        name="lto.conf",
                        path="/etc/portage/env/lto.conf",
                        referenced_by=("dev-python/numpy",),
                        orphan=False,
                    ),
                ),
                records=(
                    EnvRecordEntry(
                        atom="dev-python/numpy",
                        envs=("lto.conf",),
                        file="/etc/portage/package.env/numpy",
                        line_number=1,
                        dangling=False,
                    ),
                ),
            )

        monkeypatch.setattr(portage_env, "list_configured_envs", fake)
        assert package_env.handle_list_configured_envs() == {
            "status": "ok",
            "reason": None,
            "env_files": [
                {
                    "name": "lto.conf",
                    "path": "/etc/portage/env/lto.conf",
                    "referenced_by": ["dev-python/numpy"],
                    "orphan": False,
                }
            ],
            "records": [
                {
                    "atom": "dev-python/numpy",
                    "envs": ["lto.conf"],
                    "file": "/etc/portage/package.env/numpy",
                    "line_number": 1,
                    "dangling": False,
                }
            ],
        }

    def test_an_invalid_filter_passes_the_status_and_reason_through(self, monkeypatch) -> None:
        def fake(atom: str | None = None) -> EnvListResult:
            return EnvListResult(status=ListStatus.INVALID_ATOM, reason="bad atom")

        monkeypatch.setattr(portage_env, "list_configured_envs", fake)
        payload = package_env.handle_list_configured_envs("nope")
        assert payload["status"] == "invalid_atom"
        assert payload["reason"] == "bad atom"
        assert payload["env_files"] == []
        assert payload["records"] == []


class TestInspectShaping:
    def test_the_payload_carries_the_file_and_referencing_atoms(self, monkeypatch) -> None:
        def fake(name: str) -> EnvInspectResult:
            return EnvInspectResult(
                status=InspectStatus.OK,
                env_name=name,
                file_path="/etc/portage/env/lto.conf",
                file_exists=True,
                referencing=(
                    EnvAtomReference(
                        atom="dev-python/numpy",
                        envs=("lto.conf",),
                        file="/etc/portage/package.env/numpy",
                        line_number=1,
                    ),
                ),
            )

        monkeypatch.setattr(portage_env, "inspect_env", fake)
        assert package_env.handle_inspect_env("lto.conf") == {
            "status": "ok",
            "reason": None,
            "env_name": "lto.conf",
            "file_path": "/etc/portage/env/lto.conf",
            "file_exists": True,
            "referencing": [
                {
                    "atom": "dev-python/numpy",
                    "envs": ["lto.conf"],
                    "file": "/etc/portage/package.env/numpy",
                    "line_number": 1,
                }
            ],
        }

    def test_not_found_is_a_successful_empty_shape(self, monkeypatch) -> None:
        def fake(name: str) -> EnvInspectResult:
            return EnvInspectResult(
                status=InspectStatus.NOT_FOUND,
                reason="no env file and no record references it",
                env_name=name,
                file_path="/etc/portage/env/x.conf",
                file_exists=False,
            )

        monkeypatch.setattr(portage_env, "inspect_env", fake)
        payload = package_env.handle_inspect_env("x.conf")
        assert payload["status"] == "not_found"
        assert payload["file_exists"] is False
        assert payload["referencing"] == []


@pytest.mark.usefixtures("journal_session")
class TestWriteShaping:
    def test_add_shapes_the_payload(self, monkeypatch) -> None:
        monkeypatch.setattr(
            portage_env,
            "add_package_env",
            lambda pkgs, envs: EnvWriteResult(
                status=WriteStatus.OK,
                applied=(AppliedEnvPackage(atom="dev-python/numpy", added=True),),
                created_env_files=("lto.conf",),
            ),
        )
        payload = package_env.handle_add_package_env(["dev-python/numpy"], ["lto.conf"])
        assert payload["status"] == "ok"
        assert payload["reason"] is None
        assert payload["applied"] == [
            {
                "atom": "dev-python/numpy",
                "added": True,
                "already_present": False,
                "consolidated_from": [],
            }
        ]
        assert payload["created_env_files"] == ["lto.conf"]
        assert payload["deleted_env_files"] == []
        assert payload["rejected"] == []

    def test_remove_shapes_the_payload(self, monkeypatch) -> None:
        monkeypatch.setattr(
            portage_env,
            "remove_package_env",
            lambda pkgs, envs=None: EnvWriteResult(
                status=WriteStatus.OK,
                applied=(
                    AppliedEnvPackage(
                        atom="dev-python/numpy",
                        removed_envs=("lto.conf",),
                        record_removed=True,
                    ),
                ),
                deleted_env_files=("/etc/portage/env/lto.conf",),
            ),
        )
        payload = package_env.handle_remove_package_env(["dev-python/numpy"])
        assert payload["status"] == "ok"
        assert payload["applied"] == [
            {
                "atom": "dev-python/numpy",
                "removed_envs": ["lto.conf"],
                "record_removed": True,
                "consolidated_from": [],
            }
        ]
        assert payload["deleted_env_files"] == ["/etc/portage/env/lto.conf"]
        assert payload["created_env_files"] == []

    def test_a_refusal_passes_the_status_and_reason_through(self, monkeypatch) -> None:
        monkeypatch.setattr(
            portage_env,
            "add_package_env",
            lambda pkgs, envs: EnvWriteResult(
                status=WriteStatus.INVALID_ENV_NAME, reason="unsafe name"
            ),
        )
        payload = package_env.handle_add_package_env(["dev-python/numpy"], ["my env"])
        assert payload["status"] == "invalid_env_name"
        assert payload["reason"] == "unsafe name"
        assert payload["applied"] == []

    def test_a_successful_add_is_journaled(self, monkeypatch) -> None:
        monkeypatch.setattr(
            portage_env,
            "add_package_env",
            lambda pkgs, envs: EnvWriteResult(
                status=WriteStatus.OK,
                applied=(AppliedEnvPackage(atom="dev-python/numpy", added=True),),
            ),
        )
        package_env.handle_add_package_env(["dev-python/numpy"], ["lto.conf"])
        entries = read_journal_entries()
        (entry,) = entries.values()
        assert entry["tool"] == "add_package_env"
        assert entry["parameters"] == {"packages": ["dev-python/numpy"], "envs": ["lto.conf"]}
        assert entry["finished"] is True


class TestWriteNoSession:
    def test_a_write_without_a_session_is_refused(self, monkeypatch) -> None:
        monkeypatch.setattr(session_journal, "current_session", lambda: None)
        payload = package_env.handle_add_package_env(["dev-python/numpy"], ["lto.conf"])
        assert payload["status"] == "no_active_session"
        # the adapter is never reached without a session
        payload2 = package_env.handle_remove_package_env(["dev-python/numpy"])
        assert payload2["status"] == "no_active_session"
