"""The toolchain management tools (capability: ``toolchains``).

Two tools over the host's compiler, interpreter, runtime, and build-tool
toolchains: ``list_toolchains`` reports every supported toolchain with its
installed versions, its active version, and its availability; and
``set_toolchain_version`` activates one installed version.

The read side is direct file and filesystem I/O — it imports no ``portage``
and shells out to nothing, so listing depends on no management tool being
installed and parses no human-oriented output (design decision 2). The write
side runs the toolchain's *own* management tool (``gcc-config``,
``binutils-config``, ``eselect <module> set``) as a subprocess under a fixed
command form with a validated target — the orchestration boundary recorded in
ADR 0016, the project's first write boundary that is neither a direct file
edit nor ``emerge``.

The supported toolchains live in a curated :data:`REGISTRY`: each entry
declares how to read its state, how to activate it, and which packages provide
the management module and the toolchain. The registry declares *support*,
never installation — presence is probed at runtime, because a management
module is an ordinary package that may be absent (the
``host-information`` install-suggestion convention: an unavailable toolchain
names the package to install and never fails the whole listing).

State is read per family (design decision 2): ``env.d-config`` (gcc,
binutils), ``env.d-provider`` (rust), the ``/usr/bin`` symlink family (lua,
luajit, ruby, scala, zig, gradle, maven, rails), node's slot directories
(nodejs), ``java-config-2`` (java), and the python-exec preference file
(python). php is SAPI-based — a different model this capability does not yet
represent — and is reported ``unsupported`` rather than guessed at.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mcp_gentoo import session_journal

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

# --- Filesystem roots: module-level so the unit suite points them at fixtures ---

ENV_D = Path("/etc/env.d")
"""Where ``gcc-config``/``binutils-config`` keep their profiles and the rust
provider files (``/etc/env.d/gcc``, ``/etc/env.d/binutils``, ``/etc/env.d/rust``)."""

USR = Path("/usr")
"""The filesystem root the symlink family and node's slot directories live
under; module-level so the unit suite points it (and :data:`USR_BIN`) at
fixtures."""

USR_BIN = USR / "bin"
"""The symlink family's home: ``/usr/bin/<tool>`` is the active link,
``/usr/bin/<tool>-<version>`` (or ``<tool><version>``) are the installed ones."""

JVM_DIR = Path("/usr/lib/jvm")
"""The installed Java VMs, one directory per VM (java-config)."""

JAVA_SYSTEM_VM = Path("/etc/java-config-2/current-system-vm")
"""The symlink naming the active Java VM (its basename is a :data:`JVM_DIR` entry)."""

PYTHON_EXEC_CONF = Path("/etc/python-exec/python-exec.conf")
"""The python-exec preference list: one EPYTHON name per line, most preferred
first, a leading ``-`` disabling an entry."""

ESELECT_MODULES = Path("/usr/share/eselect/modules")
"""Where each ``eselect`` module lives; presence of ``<module>.eselect`` is the
availability probe for an eselect-managed toolchain."""

_PYTHON_BIN = re.compile(r"python3\.\d+$")
"""An installed CPython interpreter name (``python3.13``), excluding its
``-config``/``-m`` siblings."""

ACTIVATION_TIMEOUT_SECONDS: int | None = None
"""The activation timeout. ``gcc-config`` regenerates symlinks and env files and
can be slower than a read-only query; the budget is generous but bounded.

Unset until the entry point bridges ``[timeouts].toolchain_activation`` at
startup (ADR 0033); :func:`resolve_activation_timeout` fails loudly when
unconfigured.
"""


def configure_activation_timeout(seconds: int) -> None:
    """Bridge the configured activation timeout; called once at startup.

    The loader has already validated the value (positive — the same domain
    call-time enforcement uses), so this only installs it.
    """
    global ACTIVATION_TIMEOUT_SECONDS
    ACTIVATION_TIMEOUT_SECONDS = seconds


def resolve_activation_timeout() -> int:
    """The configured activation timeout.

    Raises:
        RuntimeError: When unconfigured — a programming error surfacing as
            a server fault, never as a caller refusal.
    """
    if ACTIVATION_TIMEOUT_SECONDS is None:
        raise RuntimeError(
            "the toolchain activation timeout is not configured — the entry "
            "point must bridge [timeouts].toolchain_activation before serving"
        )
    return ACTIVATION_TIMEOUT_SECONDS


class ToolchainStatus(StrEnum):
    """The availability status one toolchain's listing entry reports."""

    AVAILABLE = "available"
    """The management tool is present: versions and the active marker are
    reported and ``set_toolchain_version`` can act."""

    UNAVAILABLE = "unavailable"
    """The management module is not installed: any readable versions are still
    reported, activation is refused, and ``suggested_package`` names what to
    install (the ``host-information`` convention)."""

    UNSUPPORTED = "unsupported"
    """The toolchain is recognized but this capability does not represent its
    state model yet (php's per-SAPI selection); nothing is guessed."""


class ActivationStatus(StrEnum):
    """The outcome of one ``set_toolchain_version`` call."""

    ACTIVATED = "activated"
    """The version is now active; ``active`` carries the re-read result."""

    UNKNOWN_TOOLCHAIN = "unknown_toolchain"
    """The named toolchain is not in the registry."""

    VERSION_NOT_INSTALLED = "version_not_installed"
    """The toolchain is supported but does not have the named version installed."""

    MANAGEMENT_UNAVAILABLE = "unavailable"
    """The management module is not installed; ``suggested_package`` names it."""

    ACTIVATION_FAILED = "activation_failed"
    """The management tool ran but did not succeed (non-zero exit, timeout, or
    the active version did not change)."""

    UNSUPPORTED = "unsupported"


class StateKind(StrEnum):
    """How a toolchain's installed versions and active version are read."""

    ENVD_CONFIG = "envd_config"
    """``/etc/env.d/<subdir>``: the ``config-<TARGET>`` ``CURRENT=`` pointer and
    the ``<TARGET>-<version>`` profile entries (gcc, binutils)."""

    ENVD_PROVIDER = "envd_provider"
    """``/etc/env.d/rust``: ``provider-rust-bin-<ver>`` files, with the active
    version resolved from the ``/usr/bin/rustc`` symlink (rust)."""

    SYMLINK = "symlink"
    """A ``/usr/bin/<binary>`` symlink over ``/usr/bin/<glob>`` versioned
    binaries (lua, luajit, ruby, scala, zig, gradle, maven, rails)."""

    NODE_SLOTS = "node_slots"
    """``/usr/lib*/node-<major>/`` slot directories (nodejs)."""

    JAVA_CONFIG = "java_config"
    """:data:`JVM_DIR` directories over the :data:`JAVA_SYSTEM_VM` symlink (java)."""

    PYTHON_CONF = "python_conf"
    """``/usr/bin/python3.X`` interpreters over the
    :data:`PYTHON_EXEC_CONF` preference list (python)."""

    UNSUPPORTED = "unsupported"
    """Not read; the entry reports :attr:`ToolchainStatus.UNSUPPORTED` (php)."""


class ManageKind(StrEnum):
    """The command form that activates one version."""

    GCC_CONFIG = "gcc_config"
    BINUTILS_CONFIG = "binutils_config"
    ESELECT = "eselect"
    NONE = "none"
    """No activation command (an unsupported toolchain)."""


@dataclass(frozen=True, slots=True)
class ToolchainDriver:
    """One supported toolchain: how to read it, how to activate it, and what
    provides it.

    Attributes:
        name: The identity a client passes to both tools (``"gcc"``).
        state: How its versions and active version are read (:class:`StateKind`).
        manage: The activation command form (:class:`ManageKind`).
        eselect_module: The ``eselect`` module name when ``manage`` is
            :attr:`ManageKind.ESELECT`; also the availability probe's file name.
        envd_subdir: The ``/etc/env.d`` subdirectory for an
            :attr:`StateKind.ENVD_CONFIG` toolchain (``"gcc"``, ``"binutils"``).
        binary: The ``/usr/bin`` symlink name for a :attr:`StateKind.SYMLINK`
            toolchain (``"lua"``, ``"mvn"``).
        installed_glob: The ``/usr/bin`` glob of installed versions for a
            :attr:`StateKind.SYMLINK` toolchain (``"lua[0-9]*"``).
        module_package: The Gentoo package providing the management module —
            the install suggestion when it is absent.
        toolchain_package: The Gentoo package providing the toolchain itself.
    """

    name: str
    state: StateKind
    manage: ManageKind
    module_package: str
    toolchain_package: str
    eselect_module: str | None = None
    envd_subdir: str | None = None
    binary: str | None = None
    installed_glob: str | None = None


REGISTRY: tuple[ToolchainDriver, ...] = (
    ToolchainDriver(
        name="gcc",
        state=StateKind.ENVD_CONFIG,
        manage=ManageKind.GCC_CONFIG,
        module_package="sys-devel/gcc-config",
        toolchain_package="sys-devel/gcc",
        envd_subdir="gcc",
    ),
    ToolchainDriver(
        name="binutils",
        state=StateKind.ENVD_CONFIG,
        manage=ManageKind.BINUTILS_CONFIG,
        module_package="sys-devel/binutils-config",
        toolchain_package="sys-devel/binutils",
        envd_subdir="binutils",
    ),
    ToolchainDriver(
        name="python",
        state=StateKind.PYTHON_CONF,
        manage=ManageKind.ESELECT,
        module_package="app-eselect/eselect-python",
        toolchain_package="dev-lang/python",
        eselect_module="python",
    ),
    ToolchainDriver(
        name="ruby",
        state=StateKind.SYMLINK,
        manage=ManageKind.ESELECT,
        module_package="app-eselect/eselect-ruby",
        toolchain_package="dev-lang/ruby",
        eselect_module="ruby",
        binary="ruby",
        installed_glob="ruby[0-9]*",
    ),
    ToolchainDriver(
        name="rust",
        state=StateKind.ENVD_PROVIDER,
        manage=ManageKind.ESELECT,
        module_package="app-eselect/eselect-rust",
        toolchain_package="dev-lang/rust",
        eselect_module="rust",
    ),
    ToolchainDriver(
        name="lua",
        state=StateKind.SYMLINK,
        manage=ManageKind.ESELECT,
        module_package="app-eselect/eselect-lua",
        toolchain_package="dev-lang/lua",
        eselect_module="lua",
        binary="lua",
        installed_glob="lua[0-9]*",
    ),
    ToolchainDriver(
        name="luajit",
        state=StateKind.SYMLINK,
        manage=ManageKind.ESELECT,
        module_package="app-eselect/eselect-luajit",
        toolchain_package="dev-lang/luajit",
        eselect_module="luajit",
        binary="luajit",
        installed_glob="luajit-[0-9]*",
    ),
    ToolchainDriver(
        name="java",
        state=StateKind.JAVA_CONFIG,
        manage=ManageKind.ESELECT,
        module_package="app-eselect/eselect-java",
        toolchain_package="dev-java/openjdk",
        eselect_module="java-vm",
    ),
    ToolchainDriver(
        name="maven",
        state=StateKind.SYMLINK,
        manage=ManageKind.ESELECT,
        module_package="app-eselect/eselect-java",
        toolchain_package="dev-java/maven-bin",
        eselect_module="maven",
        binary="mvn",
        installed_glob="mvn-[0-9]*",
    ),
    ToolchainDriver(
        name="scala",
        state=StateKind.SYMLINK,
        manage=ManageKind.ESELECT,
        module_package="app-eselect/eselect-scala",
        toolchain_package="dev-lang/scala-bin",
        eselect_module="scala",
        binary="scala",
        installed_glob="scala-[0-9]*.[0-9]*",
    ),
    ToolchainDriver(
        name="zig",
        state=StateKind.SYMLINK,
        manage=ManageKind.ESELECT,
        module_package="app-eselect/eselect-zig",
        toolchain_package="dev-lang/zig",
        eselect_module="zig",
        binary="zig",
        installed_glob="zig-*",
    ),
    ToolchainDriver(
        name="gradle",
        state=StateKind.SYMLINK,
        manage=ManageKind.ESELECT,
        module_package="app-eselect/eselect-gradle",
        toolchain_package="dev-java/gradle-bin",
        eselect_module="gradle",
        binary="gradle",
        installed_glob="gradle-*",
    ),
    ToolchainDriver(
        name="rails",
        state=StateKind.SYMLINK,
        manage=ManageKind.ESELECT,
        module_package="app-eselect/eselect-rails",
        toolchain_package="dev-ruby/rails",
        eselect_module="rails",
        binary="rails",
        installed_glob="rails-*",
    ),
    ToolchainDriver(
        name="nodejs",
        state=StateKind.NODE_SLOTS,
        manage=ManageKind.ESELECT,
        module_package="app-eselect/eselect-nodejs",
        toolchain_package="net-libs/nodejs",
        eselect_module="nodejs",
    ),
    ToolchainDriver(
        name="php",
        state=StateKind.UNSUPPORTED,
        manage=ManageKind.NONE,
        module_package="app-eselect/eselect-php",
        toolchain_package="dev-lang/php",
        eselect_module="php",
    ),
)
"""The curated supported toolchains. Adding a toolchain is one entry here plus
(for a new family) a reader; the tools and the safety layer are shared, and
:func:`list_toolchains` sorts the output by name regardless of this order."""


@dataclass(frozen=True, slots=True)
class ToolchainState:
    """What the filesystem says about one toolchain right now.

    Attributes:
        versions: The installed version identifiers, sorted. These are exactly
            the strings ``set_toolchain_version`` accepts and the management
            tool uses as the activation target (a gcc profile name, a symlink
            basename, a rust ``rust-bin-<ver>`` label, …).
        active: The active version identifier, or ``None`` when no version is
            selected or the active target cannot be read.
    """

    versions: tuple[str, ...]
    active: str | None


# --- The state readers: one per family, all pure file/filesystem I/O ----------


def _read_envd_config(driver: ToolchainDriver) -> ToolchainState:
    """gcc/binutils: the ``<TARGET>-<version>`` profile entries are the versions;
    ``CURRENT=`` in ``config-<TARGET>`` names the active one (a full profile for
    gcc, a bare version for binutils, so the profile is reconstructed)."""
    base = ENV_D / (driver.envd_subdir or "")
    if not base.is_dir():
        return ToolchainState(versions=(), active=None)
    entries = sorted(
        p.name for p in base.iterdir() if p.is_file() and not p.name.startswith("config-")
    )
    target: str | None = None
    current: str | None = None
    for config in sorted(base.glob("config-*")):
        target = config.name[len("config-") :]
        try:
            for line in config.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("CURRENT="):
                    current = line[len("CURRENT=") :].strip()
                    break
        except OSError:
            continue
        break  # the first config file names the primary target
    active: str | None = None
    if current is not None:
        if current in entries:
            active = current
        elif target is not None and f"{target}-{current}" in entries:
            active = f"{target}-{current}"
    return ToolchainState(versions=tuple(entries), active=active)


def _read_envd_provider(driver: ToolchainDriver) -> ToolchainState:
    """rust: ``provider-rust-bin-<ver>`` files in ``/etc/env.d/rust`` are the
    installed versions, labelled ``rust-bin-<ver>`` as eselect names them; the
    active one is resolved from the ``/usr/bin/rustc`` symlink, whose target
    (``rustc-bin-<ver>``) carries the same version under a different prefix."""
    base = ENV_D / "rust"
    if not base.is_dir():
        return ToolchainState(versions=(), active=None)
    versions = sorted(
        f"rust-bin-{path.name[len('provider-rust-bin-') :]}"
        for path in base.glob("provider-rust-bin-*")
        if path.is_file()
    )
    active: str | None = None
    link = USR_BIN / "rustc"
    if link.is_symlink():
        target = Path(os.readlink(link)).name
        if target.startswith("rustc-bin-"):
            active = f"rust-bin-{target[len('rustc-bin-') :]}"
    return ToolchainState(versions=tuple(versions), active=active)


def _read_symlink(driver: ToolchainDriver) -> ToolchainState:
    """The ``/usr/bin`` symlink family: versioned binaries matching the glob are
    the versions; the ``<binary>`` symlink's target basename is the active one."""
    if driver.binary is None or driver.installed_glob is None:
        return ToolchainState(versions=(), active=None)
    versions = sorted(path.name for path in USR_BIN.glob(driver.installed_glob) if path.is_file())
    active: str | None = None
    link = USR_BIN / driver.binary
    if link.is_symlink():
        active = Path(os.readlink(link)).name
    return ToolchainState(versions=tuple(versions), active=active)


def _read_node_slots(driver: ToolchainDriver) -> ToolchainState:
    """nodejs: each ``/usr/lib*/node-<major>/`` slot directory holding a
    ``bin/node`` is a version (``node<major>``). The active slot is named by the
    ``/usr/bin/node`` exec wrapper eselect-nodejs generates (a ``slot=<name>``
    comment, else the ``exec .../node-<major>/bin/node`` line) — not a symlink,
    which is why the symlink readers do not cover it. The eselect module is
    deprecated upstream, so this is best-effort."""
    versions: list[str] = []
    for slot in USR.glob("lib*/node-[0-9]*"):
        if (slot / "bin" / "node").exists():
            versions.append(f"node{slot.name[len('node-') :]}")
    active: str | None = None
    wrapper = USR_BIN / "node"
    if wrapper.is_file():
        try:
            text = wrapper.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        match = re.search(r"eselect-nodejs:\s*slot=(node[0-9]+)", text)
        if match is not None:
            active = match.group(1)
        else:
            fallback = re.search(r"/node-([0-9]+)/bin/node", text)
            if fallback is not None:
                active = f"node{fallback.group(1)}"
    return ToolchainState(versions=tuple(sorted(versions)), active=active)


def _read_java_config(driver: ToolchainDriver) -> ToolchainState:
    """java (java-config-2): the ``/usr/lib/jvm`` directories are the versions;
    the active one is the basename of the ``current-system-vm`` symlink."""
    versions: tuple[str, ...] = ()
    if JVM_DIR.is_dir():
        versions = tuple(sorted(p.name for p in JVM_DIR.iterdir() if p.is_dir()))
    active: str | None = None
    if JAVA_SYSTEM_VM.is_symlink():
        active = Path(os.readlink(JAVA_SYSTEM_VM)).name
    return ToolchainState(versions=versions, active=active)


def _read_python_conf(driver: ToolchainDriver) -> ToolchainState:
    """python: the ``/usr/bin/python3.X`` interpreters are the versions; the
    active one is the first enabled (non-``-``) preference in the python-exec
    config that is actually installed, else the first enabled preference."""
    versions = sorted(
        path.name
        for path in USR_BIN.glob("python3.*")
        if path.is_file() and _PYTHON_BIN.fullmatch(path.name)
    )
    installed = set(versions)
    preferred: str | None = None
    if PYTHON_EXEC_CONF.is_file():
        try:
            lines = PYTHON_EXEC_CONF.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        for raw in lines:
            line = raw.strip()
            if not line or line.startswith("#") or line.startswith("-"):
                continue
            preferred = line
            if preferred in installed:
                break
    return ToolchainState(versions=tuple(versions), active=preferred)


_READERS: dict[StateKind, Callable[[ToolchainDriver], ToolchainState]] = {
    StateKind.ENVD_CONFIG: _read_envd_config,
    StateKind.ENVD_PROVIDER: _read_envd_provider,
    StateKind.SYMLINK: _read_symlink,
    StateKind.NODE_SLOTS: _read_node_slots,
    StateKind.JAVA_CONFIG: _read_java_config,
    StateKind.PYTHON_CONF: _read_python_conf,
}


def _read_state(driver: ToolchainDriver) -> ToolchainState:
    """Read one toolchain's state through its family's reader; an unsupported
    toolchain has no state to read."""
    reader = _READERS.get(driver.state)
    if reader is None:
        return ToolchainState(versions=(), active=None)
    return reader(driver)


def _which(name: str) -> str | None:
    """Resolve a management binary on ``PATH``; the unit suite replaces this
    (the ``_spawn`` seam pattern) so the ``*-config`` availability probe does
    not depend on the test host."""
    return shutil.which(name)


def _management_present(driver: ToolchainDriver) -> bool:
    """Whether the toolchain's management tool is installed — the availability
    probe. An eselect-managed toolchain is present when its module file is; the
    ``*-config`` toolchains when their binary is on PATH."""
    if driver.manage is ManageKind.NONE:
        return False
    if driver.manage is ManageKind.ESELECT:
        if driver.eselect_module is None:
            return False
        return (ESELECT_MODULES / f"{driver.eselect_module}.eselect").is_file()
    binary = "gcc-config" if driver.manage is ManageKind.GCC_CONFIG else "binutils-config"
    return _which(binary) is not None


# --- The listing ----------------------------------------------------------------


def _entry(driver: ToolchainDriver) -> dict[str, Any]:
    """One toolchain's listing entry: its versions and active marker, plus the
    availability status — and, when the management module is absent, the reason
    and the package to install (the ``host-information`` convention)."""
    if driver.state is StateKind.UNSUPPORTED:
        return {
            "toolchain": driver.name,
            "status": ToolchainStatus.UNSUPPORTED.value,
            "versions": [],
            "active": None,
            "reason": (
                "php selects its version per SAPI (cli, cgi, apache2, …) rather "
                "than as one active version; this capability does not represent "
                "that model yet, so nothing is reported or guessed"
            ),
        }
    state = _read_state(driver)
    entry: dict[str, Any] = {
        "toolchain": driver.name,
        "versions": list(state.versions),
        "active": state.active,
    }
    if _management_present(driver):
        entry["status"] = ToolchainStatus.AVAILABLE.value
    else:
        entry["status"] = ToolchainStatus.UNAVAILABLE.value
        entry["reason"] = (
            f"the {driver.eselect_module or driver.manage.value} management tool "
            f"is not installed, so {driver.name} cannot be activated; any versions "
            "already present are still listed"
        )
        entry["suggested_package"] = driver.module_package
    return entry


def list_toolchains() -> list[dict[str, Any]]:
    """Every supported toolchain's listing entry, sorted by name. Read only and
    fresh per call: nothing is modified and no result is cached."""
    return sorted((_entry(driver) for driver in REGISTRY), key=lambda entry: entry["toolchain"])


# --- Activation: the ADR 0016 subprocess boundary --------------------------------


def _spawn(command: list[str]) -> subprocess.Popen[bytes]:
    """Spawn *command*, capturing its streams; the unit suite replaces this
    (the ``host_info._spawn`` pattern, ADR 0012)."""
    return subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


@dataclass(frozen=True, slots=True)
class ActivationOutcome:
    """The transport-level result of one management-tool invocation.

    Attributes:
        ok: Whether the command ran to completion with exit status zero.
        reason: The failure description when ``ok`` is false.
    """

    ok: bool
    reason: str | None = None


def _run_activation(command: list[str]) -> ActivationOutcome:
    """Run one fixed-argv activation command under the shared timeout. The exit
    status is the verdict; the command's human-oriented output is never parsed
    (design decision: confirmation is by exit status plus a state re-read)."""
    name = command[0]
    try:
        process = _spawn(command)
    except FileNotFoundError:
        return ActivationOutcome(False, f"{name} is not installed on this host")
    except OSError as exc:
        return ActivationOutcome(False, f"could not run {name}: {exc.strerror or exc}")
    try:
        process.communicate(timeout=resolve_activation_timeout())
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        return ActivationOutcome(
            False, f"{name} did not finish within {resolve_activation_timeout():g} seconds"
        )
    if process.returncode != 0:
        return ActivationOutcome(False, f"{name} exited with code {process.returncode}")
    return ActivationOutcome(True)


def _activation_command(driver: ToolchainDriver, version: str) -> list[str]:
    """The fixed command form for activating *version* of *driver* — a template
    with the validated target slotted in, never a caller-built string."""
    if driver.manage is ManageKind.GCC_CONFIG:
        return ["gcc-config", version]
    if driver.manage is ManageKind.BINUTILS_CONFIG:
        return ["binutils-config", version]
    return ["eselect", driver.eselect_module or "", "set", version]


def set_toolchain_version(toolchain: str, version: str) -> dict[str, Any]:
    """Activate *version* of *toolchain*, or refuse with a reason.

    The toolchain must be in the registry, the version must be one of its
    installed versions, and its management tool must be present; only then is the
    fixed command form run. The outcome is confirmed by re-reading the state, not
    by parsing the tool's output.
    """
    driver = next((d for d in REGISTRY if d.name == toolchain), None)
    if driver is None:
        supported = ", ".join(d.name for d in REGISTRY)
        return {
            "status": ActivationStatus.UNKNOWN_TOOLCHAIN.value,
            "reason": f"{toolchain!r} is not a supported toolchain; supported: {supported}",
        }
    if driver.state is StateKind.UNSUPPORTED:
        return {
            "status": ActivationStatus.UNSUPPORTED.value,
            "reason": (
                f"{driver.name} is not supported for activation: its state model "
                "(per-SAPI for php) is not represented by this capability"
            ),
        }
    state = _read_state(driver)
    if version not in state.versions:
        known = ", ".join(state.versions) if state.versions else "(none installed)"
        return {
            "status": ActivationStatus.VERSION_NOT_INSTALLED.value,
            "reason": f"{driver.name} does not have {version!r} installed; installed versions: {known}",
        }
    if not _management_present(driver):
        return {
            "status": ActivationStatus.MANAGEMENT_UNAVAILABLE.value,
            "reason": (
                f"the management tool for {driver.name} is not installed, so it cannot be activated"
            ),
            "suggested_package": driver.module_package,
        }
    outcome = _run_activation(_activation_command(driver, version))
    if not outcome.ok:
        return {
            "status": ActivationStatus.ACTIVATION_FAILED.value,
            "reason": f"activation of {driver.name} {version!r} failed: {outcome.reason}",
        }
    active = _read_state(driver).active
    if active != version:
        return {
            "status": ActivationStatus.ACTIVATION_FAILED.value,
            "reason": (
                f"the management tool exited successfully but the active {driver.name} "
                f"is now {active!r}, not {version!r}"
            ),
        }
    logger.info("activated %s version %s", driver.name, version)
    return {
        "status": ActivationStatus.ACTIVATED.value,
        "toolchain": driver.name,
        "active": active,
    }


# --- The tools -------------------------------------------------------------------


def handle_list_toolchains() -> dict[str, Any]:
    """List the host's compiler, interpreter, runtime, and build-tool toolchains.

    Read only: every toolchain's installed versions and active version are read
    straight from its state on disk, nothing is modified, and each call reflects
    the host as it is now. A toolchain whose management module is not installed
    is reported ``unavailable`` with the package to install, and any versions it
    has are still listed; php is reported ``unsupported`` (its per-SAPI model is
    not represented). The list is bounded — the supported toolchains are finite —
    so it carries no pagination.

    Returns:
        A JSON-compatible dict with ``toolchains`` — one entry per supported
        toolchain sorted by name, each carrying ``toolchain``, ``status``
        (``available``/``unavailable``/``unsupported``), ``versions`` (the
        installed version identifiers, each one a valid argument to
        ``set_toolchain_version``), and ``active`` (the active identifier or
        null). An unavailable entry also carries ``reason`` and
        ``suggested_package``.
    """
    toolchains = list_toolchains()
    logger.debug("listed %s toolchain(s)", len(toolchains))
    return {"toolchains": toolchains}


def handle_set_toolchain_version(toolchain: str, version: str) -> dict[str, Any]:
    """Activate one installed version of a toolchain.

    The active version decides what every subsequent source build uses, so this
    is a write: it runs the toolchain's own management tool (``gcc-config``,
    ``binutils-config``, or ``eselect <module> set``) under a fixed command form
    with the validated target (ADR 0016). Only a supported toolchain and one of
    its *installed* versions are accepted; anything else is refused with a reason
    and changes nothing. On success the result carries the re-read active
    version.

    Args:
        toolchain: A supported toolchain name (for example ``gcc``, ``python``,
            ``rust``). Run ``list_toolchains`` to see them.
        version: The version to activate — one of that toolchain's installed
            versions exactly as ``list_toolchains`` reports it.

    Returns:
        A JSON-compatible dict. On success ``status`` is ``activated`` with the
        new ``active`` version and ``toolchain``. Otherwise ``status`` names the
        refusal — ``no_active_session``, ``unknown_toolchain``,
        ``version_not_installed``,
        ``unavailable`` (with ``suggested_package``), ``activation_failed``, or
        ``unsupported`` — and ``reason`` explains it; nothing was changed.
    """
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    payload = set_toolchain_version(toolchain, version)
    session_journal.record_mutation(
        "set_toolchain_version",
        {"toolchain": toolchain, "version": version},
        payload,
        session=session,
        success_status=str(ActivationStatus.ACTIVATED),
    )
    return payload


_TOOL_HANDLERS: tuple[tuple[str, Callable[..., Any]], ...] = (
    ("list_toolchains", handle_list_toolchains),
    ("set_toolchain_version", handle_set_toolchain_version),
)
"""Each tool's client-facing name and handler; the handler's docstring is the
client-facing description (the ``host_info`` pattern)."""

TOOL_NAMES: tuple[str, ...] = tuple(name for name, _ in _TOOL_HANDLERS)
"""The MCP tool names clients see."""


def register(server: MCPServer[None]) -> None:
    """Register the two toolchain tools on *server*.

    No description string is passed: the SDK takes each handler's docstring,
    keeping the client-facing description and the API reference in sync.
    """
    for name, handler in _TOOL_HANDLERS:
        server.add_tool(handler, name=name)
        logger.debug("registered tool %s", name)
