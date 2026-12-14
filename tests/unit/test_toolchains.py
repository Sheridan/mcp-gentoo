"""Unit tests for the toolchain management capability (add-toolchain-management
tasks 1.2, 2.1, 3.1, 4.1).

The module is pure file/filesystem I/O plus one injectable subprocess seam, so
the whole capability is unit-tested without Gentoo or Portage: the state roots
(``ENV_D``, ``USR``, ``USR_BIN``, ``JVM_DIR``, ``JAVA_SYSTEM_VM``,
``PYTHON_EXEC_CONF``, ``ESELECT_MODULES``) are module-level constants the suite
repoints at a ``tmp_path`` tree, and activation goes through ``_spawn`` (the
ADR 0012 / ADR 0016 seam) which the suite replaces with a fake.

What is pinned here is the spec's contract: the listing reports versions and the
active marker per toolchain, an unavailable toolchain still reports its versions
and names the package to install, php is reported unsupported rather than
guessed, and activation validates the toolchain and version, runs a fixed
command form, and confirms by re-reading state — never by parsing output.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import read_journal_entries

from mcp_gentoo import toolchains
from mcp_gentoo.toolchains import (
    ActivationStatus,
    ToolchainDriver,
    ToolchainStatus,
)

# Every test in this module calls the gated mutation handlers: the shared
# journal_session fixture opens the session the gate admits, and the
# mutations land in the temporary journal (add-session-history).
pytestmark = pytest.mark.usefixtures("journal_session")

EXPECTED_TOOLCHAINS = {
    "gcc",
    "binutils",
    "python",
    "ruby",
    "rust",
    "lua",
    "luajit",
    "java",
    "maven",
    "scala",
    "zig",
    "gradle",
    "rails",
    "nodejs",
    "php",
}


def _driver(name: str) -> ToolchainDriver:
    return next(d for d in toolchains.REGISTRY if d.name == name)


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A tmp filesystem tree with every state root repointed at it."""
    usr = tmp_path / "usr"
    usr_bin = usr / "bin"
    usr_bin.mkdir(parents=True)
    (tmp_path / "etc" / "java-config-2").mkdir(parents=True)
    (tmp_path / "etc" / "python-exec").mkdir(parents=True)
    (usr / "share" / "eselect" / "modules").mkdir(parents=True)
    monkeypatch.setattr(toolchains, "ENV_D", tmp_path / "env.d")
    monkeypatch.setattr(toolchains, "USR", usr)
    monkeypatch.setattr(toolchains, "USR_BIN", usr_bin)
    monkeypatch.setattr(toolchains, "JVM_DIR", usr / "lib" / "jvm")
    monkeypatch.setattr(
        toolchains, "JAVA_SYSTEM_VM", tmp_path / "etc" / "java-config-2" / "current-system-vm"
    )
    monkeypatch.setattr(
        toolchains, "PYTHON_EXEC_CONF", tmp_path / "etc" / "python-exec" / "python-exec.conf"
    )
    monkeypatch.setattr(toolchains, "ESELECT_MODULES", usr / "share" / "eselect" / "modules")
    return tmp_path


@pytest.fixture
def config_tools_present(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the ``*-config`` availability probe succeed for any binary, so the
    gcc/binutils tests do not depend on the host having them installed."""
    monkeypatch.setattr(toolchains, "_which", lambda name: f"/usr/bin/{name}")


class FakeProcess:
    """Stands in for ``subprocess.Popen``; replays a canned exit status."""

    def __init__(self, returncode: int = 0, timeout: bool = False) -> None:
        self.returncode = returncode
        self._timeout = timeout
        self.killed = False

    def communicate(self, timeout: float | None = None) -> tuple[bytes, bytes]:
        if self._timeout and timeout is not None:
            raise subprocess.TimeoutExpired(cmd=["management-tool"], timeout=timeout)
        return b"", b""

    def kill(self) -> None:
        self.killed = True


def install_spawn(
    monkeypatch: pytest.MonkeyPatch,
    process: FakeProcess | None = None,
    exc: Exception | None = None,
    on_spawn: Callable[[list[str]], None] | None = None,
) -> list[list[str]]:
    """Point ``toolchains._spawn`` at a fake; returns the command recorder.

    *on_spawn*, when given, runs before the process is returned — the happy-path
    tests use it to mutate the fixture state the way the real management tool
    would, so the confirmation re-read sees the change.
    """
    recorded: list[list[str]] = []

    def fake_spawn(command: list[str]) -> FakeProcess:
        recorded.append(command)
        if exc is not None:
            raise exc
        if on_spawn is not None:
            on_spawn(command)
        return process if process is not None else FakeProcess()

    monkeypatch.setattr(toolchains, "_spawn", fake_spawn)
    return recorded


# --- The registry -----------------------------------------------------------------


def test_registry_lists_every_supported_toolchain() -> None:
    names = [d.name for d in toolchains.REGISTRY]
    assert set(names) == EXPECTED_TOOLCHAINS
    assert len(names) == len(set(names))


def test_every_driver_names_the_packages_that_provide_it() -> None:
    for driver in toolchains.REGISTRY:
        assert driver.module_package, driver.name
        assert driver.toolchain_package, driver.name


# --- The state readers -------------------------------------------------------------


def test_envd_config_reads_profiles_and_a_full_current(root: Path) -> None:
    gcc = root / "env.d" / "gcc"
    gcc.mkdir(parents=True)
    (gcc / "config-x86_64-pc-linux-gnu").write_text("CURRENT=x86_64-pc-linux-gnu-16\n")
    for ver in ("14", "15", "16"):
        (gcc / f"x86_64-pc-linux-gnu-{ver}").write_text("")
    state = toolchains._read_envd_config(_driver("gcc"))
    assert state.versions == (
        "x86_64-pc-linux-gnu-14",
        "x86_64-pc-linux-gnu-15",
        "x86_64-pc-linux-gnu-16",
    )
    assert state.active == "x86_64-pc-linux-gnu-16"


def test_envd_config_reconstructs_the_profile_from_a_version_current(root: Path) -> None:
    """binutils stores ``CURRENT=`` as the bare version, not the full profile."""
    bu = root / "env.d" / "binutils"
    bu.mkdir(parents=True)
    (bu / "config-x86_64-pc-linux-gnu").write_text("CURRENT=2.47\n")
    (bu / "x86_64-pc-linux-gnu-2.47").write_text("")
    state = toolchains._read_envd_config(_driver("binutils"))
    assert state.versions == ("x86_64-pc-linux-gnu-2.47",)
    assert state.active == "x86_64-pc-linux-gnu-2.47"


def test_envd_config_with_no_directory_is_empty(root: Path) -> None:
    state = toolchains._read_envd_config(_driver("gcc"))
    assert state.versions == ()
    assert state.active is None


def test_symlink_reader_reads_versions_and_the_active_link(root: Path) -> None:
    bin_dir = root / "usr" / "bin"
    (bin_dir / "lua5.1").write_text("")
    (bin_dir / "lua5.4").write_text("")
    (bin_dir / "lua").symlink_to("lua5.4")
    state = toolchains._read_symlink(_driver("lua"))
    assert state.versions == ("lua5.1", "lua5.4")
    assert state.active == "lua5.4"


def test_symlink_reader_with_no_link_has_no_active(root: Path) -> None:
    (root / "usr" / "bin" / "ruby33").write_text("")
    state = toolchains._read_symlink(_driver("ruby"))
    assert state.versions == ("ruby33",)
    assert state.active is None


def test_envd_provider_reads_rust_labels_and_resolves_the_symlink(root: Path) -> None:
    rust = root / "env.d" / "rust"
    rust.mkdir(parents=True)
    (rust / "provider-rust-bin-1.98.1").write_text("")
    (rust / "provider-rust-bin-1.99.1").write_text("")
    (root / "usr" / "bin" / "rustc").symlink_to("rustc-bin-1.99.1")
    state = toolchains._read_envd_provider(_driver("rust"))
    assert state.versions == ("rust-bin-1.98.1", "rust-bin-1.99.1")
    assert state.active == "rust-bin-1.99.1"


def test_java_config_reads_vms_and_the_system_vm_link(root: Path) -> None:
    jvm = root / "usr" / "lib" / "jvm"
    jvm.mkdir(parents=True)
    (jvm / "openjdk-21").mkdir()
    (jvm / "openjdk-25").mkdir()
    (root / "etc" / "java-config-2" / "current-system-vm").symlink_to(jvm / "openjdk-25")
    state = toolchains._read_java_config(_driver("java"))
    assert state.versions == ("openjdk-21", "openjdk-25")
    assert state.active == "openjdk-25"


def test_python_conf_reads_interpreters_and_the_first_enabled_preference(root: Path) -> None:
    bin_dir = root / "usr" / "bin"
    (bin_dir / "python3.12").write_text("")
    (bin_dir / "python3.13").write_text("")
    (bin_dir / "python3.13-config").write_text("")  # not an interpreter
    (root / "etc" / "python-exec" / "python-exec.conf").write_text(
        "# a comment\n-python3.11\npython3.13\npython3.12\n"
    )
    state = toolchains._read_python_conf(_driver("python"))
    assert state.versions == ("python3.12", "python3.13")
    assert state.active == "python3.13"


def test_node_slots_read_versions_and_the_wrapper_slot(root: Path) -> None:
    node_bin = root / "usr" / "lib64" / "node-26" / "bin"
    node_bin.mkdir(parents=True)
    (node_bin / "node").write_text("")
    (root / "usr" / "bin" / "node").write_text(
        '#!/bin/sh\n# eselect-nodejs: slot=node26\nexec /usr/lib64/node-26/bin/node "$@"\n'
    )
    state = toolchains._read_node_slots(_driver("nodejs"))
    assert state.versions == ("node26",)
    assert state.active == "node26"


def test_php_has_no_state_to_read(root: Path) -> None:
    state = toolchains._read_state(_driver("php"))
    assert state.versions == ()
    assert state.active is None


# --- The availability probe --------------------------------------------------------


def test_eselect_toolchain_is_present_when_its_module_file_is(root: Path) -> None:
    (root / "usr" / "share" / "eselect" / "modules" / "lua.eselect").write_text("")
    assert toolchains._management_present(_driver("lua")) is True
    assert toolchains._management_present(_driver("ruby")) is False


def test_config_toolchain_presence_uses_the_binary_on_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        toolchains, "_which", lambda name: "/usr/bin/gcc-config" if name == "gcc-config" else None
    )
    assert toolchains._management_present(_driver("gcc")) is True
    assert toolchains._management_present(_driver("binutils")) is False


def test_an_unsupported_toolchain_has_no_management(root: Path) -> None:
    assert toolchains._management_present(_driver("php")) is False


# --- The listing -------------------------------------------------------------------


def test_an_available_toolchain_reports_versions_and_active(
    root: Path, config_tools_present: None
) -> None:
    gcc = root / "env.d" / "gcc"
    gcc.mkdir(parents=True)
    (gcc / "config-x86_64-pc-linux-gnu").write_text("CURRENT=x86_64-pc-linux-gnu-16\n")
    (gcc / "x86_64-pc-linux-gnu-16").write_text("")
    entry = next(e for e in toolchains.list_toolchains() if e["toolchain"] == "gcc")
    assert entry["status"] == ToolchainStatus.AVAILABLE.value
    assert entry["versions"] == ["x86_64-pc-linux-gnu-16"]
    assert entry["active"] == "x86_64-pc-linux-gnu-16"


def test_an_unavailable_toolchain_still_reports_versions_and_names_the_package(
    root: Path,
) -> None:
    """The spec's core degradation case: the module is absent but the versions
    are on disk, so they are listed and the install suggestion is carried."""
    (root / "usr" / "bin" / "luajit-2.1.0").write_text("")
    (root / "usr" / "bin" / "luajit").symlink_to("luajit-2.1.0")
    entry = next(e for e in toolchains.list_toolchains() if e["toolchain"] == "luajit")
    assert entry["status"] == ToolchainStatus.UNAVAILABLE.value
    assert entry["versions"] == ["luajit-2.1.0"]
    assert entry["active"] == "luajit-2.1.0"
    assert entry["suggested_package"] == "app-eselect/eselect-luajit"
    assert "not installed" in entry["reason"]


def test_php_is_reported_unsupported(root: Path) -> None:
    entry = next(e for e in toolchains.list_toolchains() if e["toolchain"] == "php")
    assert entry["status"] == ToolchainStatus.UNSUPPORTED.value
    assert entry["versions"] == []
    assert "SAPI" in entry["reason"]


def test_a_managed_toolchain_with_no_versions_is_available_and_empty(root: Path) -> None:
    (root / "usr" / "share" / "eselect" / "modules" / "maven.eselect").write_text("")
    entry = next(e for e in toolchains.list_toolchains() if e["toolchain"] == "maven")
    assert entry["status"] == ToolchainStatus.AVAILABLE.value
    assert entry["versions"] == []
    assert entry["active"] is None


def test_the_listing_is_sorted_and_complete(root: Path) -> None:
    entries = toolchains.list_toolchains()
    names = [e["toolchain"] for e in entries]
    assert names == sorted(names)
    assert set(names) == EXPECTED_TOOLCHAINS


# --- Activation: validation refusals ----------------------------------------------


def test_activating_an_unknown_toolchain_is_refused() -> None:
    result = toolchains.set_toolchain_version("cobol", "1")
    assert result["status"] == ActivationStatus.UNKNOWN_TOOLCHAIN.value
    assert "cobol" in result["reason"]


def test_activating_a_version_that_is_not_installed_is_refused(root: Path) -> None:
    gcc = root / "env.d" / "gcc"
    gcc.mkdir(parents=True)
    (gcc / "config-x86_64-pc-linux-gnu").write_text("CURRENT=x86_64-pc-linux-gnu-16\n")
    (gcc / "x86_64-pc-linux-gnu-16").write_text("")
    result = toolchains.set_toolchain_version("gcc", "x86_64-pc-linux-gnu-99")
    assert result["status"] == ActivationStatus.VERSION_NOT_INSTALLED.value
    assert "x86_64-pc-linux-gnu-99" in result["reason"]


def test_activating_when_management_is_absent_is_refused_with_a_suggestion(root: Path) -> None:
    (root / "usr" / "bin" / "luajit-2.1.0").write_text("")
    result = toolchains.set_toolchain_version("luajit", "luajit-2.1.0")
    assert result["status"] == ActivationStatus.MANAGEMENT_UNAVAILABLE.value
    assert result["suggested_package"] == "app-eselect/eselect-luajit"


def test_activating_php_is_refused_as_unsupported(root: Path) -> None:
    result = toolchains.set_toolchain_version("php", "8.3")
    assert result["status"] == ActivationStatus.UNSUPPORTED.value


# --- Activation: the subprocess boundary ------------------------------------------


def test_activating_gcc_runs_the_fixed_form_and_confirms_by_re_read(
    root: Path, config_tools_present: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gcc = root / "env.d" / "gcc"
    gcc.mkdir(parents=True)
    (gcc / "config-x86_64-pc-linux-gnu").write_text("CURRENT=x86_64-pc-linux-gnu-16\n")
    for ver in ("15", "16"):
        (gcc / f"x86_64-pc-linux-gnu-{ver}").write_text("")

    def switch(command: list[str]) -> None:
        (gcc / "config-x86_64-pc-linux-gnu").write_text(f"CURRENT={command[1]}\n")

    recorded = install_spawn(monkeypatch, on_spawn=switch)
    result = toolchains.set_toolchain_version("gcc", "x86_64-pc-linux-gnu-15")
    assert result["status"] == ActivationStatus.ACTIVATED.value
    assert result["active"] == "x86_64-pc-linux-gnu-15"
    assert recorded == [["gcc-config", "x86_64-pc-linux-gnu-15"]]


def test_an_eselect_activation_uses_the_module_set_form(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = root / "usr" / "bin"
    (bin_dir / "lua5.4").write_text("")
    (bin_dir / "lua").symlink_to("lua5.4")  # already active: idempotent
    (root / "usr" / "share" / "eselect" / "modules" / "lua.eselect").write_text("")
    recorded = install_spawn(monkeypatch)
    result = toolchains.set_toolchain_version("lua", "lua5.4")
    assert result["status"] == ActivationStatus.ACTIVATED.value
    assert recorded == [["eselect", "lua", "set", "lua5.4"]]


def test_binutils_uses_its_own_config_tool(
    root: Path, config_tools_present: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    bu = root / "env.d" / "binutils"
    bu.mkdir(parents=True)
    (bu / "config-x86_64-pc-linux-gnu").write_text("CURRENT=2.46.1\n")
    (bu / "x86_64-pc-linux-gnu-2.46.1").write_text("")
    recorded = install_spawn(monkeypatch)
    result = toolchains.set_toolchain_version("binutils", "x86_64-pc-linux-gnu-2.46.1")
    assert result["status"] == ActivationStatus.ACTIVATED.value
    assert recorded == [["binutils-config", "x86_64-pc-linux-gnu-2.46.1"]]


def test_a_nonzero_exit_is_an_activation_failure(
    root: Path, config_tools_present: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gcc = root / "env.d" / "gcc"
    gcc.mkdir(parents=True)
    (gcc / "config-x86_64-pc-linux-gnu").write_text("CURRENT=x86_64-pc-linux-gnu-16\n")
    (gcc / "x86_64-pc-linux-gnu-16").write_text("")
    install_spawn(monkeypatch, FakeProcess(returncode=1))
    result = toolchains.set_toolchain_version("gcc", "x86_64-pc-linux-gnu-16")
    assert result["status"] == ActivationStatus.ACTIVATION_FAILED.value
    assert "exited with code 1" in result["reason"]


def test_a_timeout_is_an_activation_failure(
    root: Path, config_tools_present: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    gcc = root / "env.d" / "gcc"
    gcc.mkdir(parents=True)
    (gcc / "config-x86_64-pc-linux-gnu").write_text("CURRENT=x86_64-pc-linux-gnu-16\n")
    (gcc / "x86_64-pc-linux-gnu-16").write_text("")
    install_spawn(monkeypatch, FakeProcess(timeout=True))
    result = toolchains.set_toolchain_version("gcc", "x86_64-pc-linux-gnu-16")
    assert result["status"] == ActivationStatus.ACTIVATION_FAILED.value
    assert "did not finish" in result["reason"]


def test_a_missing_management_binary_is_an_activation_failure(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gcc = root / "env.d" / "gcc"
    gcc.mkdir(parents=True)
    (gcc / "config-x86_64-pc-linux-gnu").write_text("CURRENT=x86_64-pc-linux-gnu-16\n")
    (gcc / "x86_64-pc-linux-gnu-16").write_text("")
    monkeypatch.setattr(toolchains, "_which", lambda name: "/usr/bin/gcc-config")
    install_spawn(monkeypatch, exc=FileNotFoundError(2, "No such file"))
    result = toolchains.set_toolchain_version("gcc", "x86_64-pc-linux-gnu-16")
    assert result["status"] == ActivationStatus.ACTIVATION_FAILED.value
    assert "not installed" in result["reason"]


def test_a_success_that_does_not_change_the_active_version_is_a_failure(
    root: Path, config_tools_present: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Confirmation is by re-read, not by exit status: a tool that exits 0 but
    leaves the active version untouched is reported as a failure."""
    gcc = root / "env.d" / "gcc"
    gcc.mkdir(parents=True)
    (gcc / "config-x86_64-pc-linux-gnu").write_text("CURRENT=x86_64-pc-linux-gnu-16\n")
    for ver in ("15", "16"):
        (gcc / f"x86_64-pc-linux-gnu-{ver}").write_text("")
    install_spawn(monkeypatch)  # exit 0, but CURRENT is never changed
    result = toolchains.set_toolchain_version("gcc", "x86_64-pc-linux-gnu-15")
    assert result["status"] == ActivationStatus.ACTIVATION_FAILED.value
    assert "not" in result["reason"]


# --- The handlers -----------------------------------------------------------------


def test_handle_list_toolchains_returns_the_toolchains_key(root: Path) -> None:
    result = toolchains.handle_list_toolchains()
    assert set(result) == {"toolchains"}
    assert [e["toolchain"] for e in result["toolchains"]] == sorted(EXPECTED_TOOLCHAINS)


def test_handle_set_toolchain_version_delegates_to_the_core(root: Path) -> None:
    result = toolchains.handle_set_toolchain_version("no-such-toolchain", "1")
    assert result["status"] == ActivationStatus.UNKNOWN_TOOLCHAIN.value


def test_tool_names_are_exposed() -> None:
    assert toolchains.TOOL_NAMES == ("list_toolchains", "set_toolchain_version")


def test_set_toolchain_version_records_the_activation(
    root: Path, config_tools_present: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The successful activation lands in the session journal (add-session-history)."""
    gcc = root / "env.d" / "gcc"
    gcc.mkdir(parents=True)
    (gcc / "config-x86_64-pc-linux-gnu").write_text("CURRENT=x86_64-pc-linux-gnu-16\n")
    for ver in ("15", "16"):
        (gcc / f"x86_64-pc-linux-gnu-{ver}").write_text("")

    def switch(command: list[str]) -> None:
        (gcc / "config-x86_64-pc-linux-gnu").write_text(f"CURRENT={command[1]}\n")

    install_spawn(monkeypatch, on_spawn=switch)
    result = toolchains.handle_set_toolchain_version("gcc", "x86_64-pc-linux-gnu-15")
    assert result["status"] == ActivationStatus.ACTIVATED.value
    (entry,) = read_journal_entries().values()
    assert entry["tool"] == "set_toolchain_version"
    assert entry["parameters"] == {"toolchain": "gcc", "version": "x86_64-pc-linux-gnu-15"}
    assert entry["finished"] is True
