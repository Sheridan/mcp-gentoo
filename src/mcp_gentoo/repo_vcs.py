"""VCS tool presence and remote-repository probing for the add tools.

Two checks guard :func:`mcp_gentoo.repositories.add_repository` and
:func:`~mcp_gentoo.repositories.add_repository_from_url` (design decisions 3
and 11 of ``add-repositories``):

- **tool presence** — a repository can only be synchronized if the host has the
  VCS tool its sync type names (``git``, ``rsync``, ``svn``, ``hg``, ``cvs``).
  When the tool is absent the add is refused with a *no-tool* status rather than
  writing a configuration that could never sync.
- **remote probe** — before a by-URL add writes configuration, the URI is
  checked to confirm a repository actually lives there, so a typo is reported
  instead of becoming a broken repository. ``git`` is probed with
  ``git ls-remote --exit-code`` and ``rsync`` with a bounded ``rsync`` listing;
  other sync types have no lightweight probe and report *unsupported*, leaving
  the tool check as the only gate.

The probe runs the VCS tool as a subprocess through :func:`_run`, which the unit
suite replaces — so no test needs git, rsync, or a network. Nothing here
imports Portage.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
from dataclasses import dataclass
from enum import StrEnum

logger = logging.getLogger(__name__)

PROBE_TIMEOUT_SECONDS: int | None = None
"""Seconds a remote probe may take before it is reported as failed.

Unset until the entry point bridges ``[timeouts].vcs_probe`` at startup
(ADR 0033); :func:`resolve_probe_timeout` fails loudly when unconfigured.
The name carries no ``DEFAULT_`` prefix because nothing is defaulted in
code any more: the probe's ``timeout`` parameter is a sentinel resolved
from the configuration.
"""


def configure_probe_timeout(seconds: int) -> None:
    """Bridge the configured probe timeout; called once at startup.

    The loader has already validated the value (positive — the same domain
    call-time enforcement uses), so this only installs it.
    """
    global PROBE_TIMEOUT_SECONDS
    PROBE_TIMEOUT_SECONDS = seconds


def resolve_probe_timeout() -> int:
    """The configured remote-probe timeout.

    Raises:
        RuntimeError: When unconfigured — a programming error surfacing as
            a server fault, never as a caller refusal.
    """
    if PROBE_TIMEOUT_SECONDS is None:
        raise RuntimeError(
            "the vcs probe timeout is not configured — the entry point must "
            "bridge [timeouts].vcs_probe before serving"
        )
    return PROBE_TIMEOUT_SECONDS


#: Maps a Portage sync type to the host tool that drives it. ``mercurial`` is
#: Portage's name for the ``hg`` syncer; an unmapped type has no known tool.
SYNC_TYPE_TOOL: dict[str, str] = {
    "git": "git",
    "rsync": "rsync",
    "svn": "svn",
    "mercurial": "hg",
    "hg": "hg",
    "cvs": "cvs",
}


def tool_for(sync_type: str | None) -> str | None:
    """The host tool a sync type needs, or ``None`` when it maps to none."""
    if sync_type is None:
        return None
    return SYNC_TYPE_TOOL.get(sync_type.lower())


def tool_present(sync_type: str | None) -> bool:
    """Whether the host has the tool a sync type needs.

    An unmapped or missing sync type has no tool to find, so it reports
    ``False``: the add is then refused rather than writing a configuration the
    host could never synchronize.
    """
    tool = tool_for(sync_type)
    return tool is not None and shutil.which(tool) is not None


class ProbeStatus(StrEnum):
    """The outcome of one remote probe.

    ``ok`` confirms a repository at the URI. ``failed`` means the probe ran and
    the URI did not answer as a repository (or timed out). ``unsupported`` means
    this sync type has no lightweight probe, so nothing was confirmed either way.
    """

    OK = "ok"
    FAILED = "failed"
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """The outcome of one :func:`probe`.

    Attributes:
        status: What happened.
        reason: The explanation for a failure, or for an unsupported type;
            ``None`` when the probe confirmed the repository.
    """

    status: ProbeStatus
    reason: str | None


def _run(command: list[str], timeout: float) -> subprocess.CompletedProcess[bytes]:
    """Run *command* under *timeout*; the unit suite replaces this.

    A thin wrapper over :func:`subprocess.run` capturing both streams, so the
    probe logic is testable without the real tools or network.
    """
    return subprocess.run(
        command,
        timeout=timeout,
        capture_output=True,
        check=False,
    )


def _tail(data: bytes | None, limit: int = 200) -> str:
    """The last *limit* characters of captured output, decoded loosely."""
    if not data:
        return ""
    text = data.decode("utf-8", errors="replace").strip()
    return text[-limit:]


def _probe_command(command: list[str], kind: str, timeout: float) -> ProbeResult:
    """Run a probe *command* and turn its exit code into a :class:`ProbeResult`."""
    try:
        completed = _run(command, timeout)
    except subprocess.TimeoutExpired:
        return ProbeResult(ProbeStatus.FAILED, f"the {kind} probe timed out after {timeout:g}s")
    except OSError as exc:
        return ProbeResult(ProbeStatus.FAILED, f"the {kind} probe could not run: {exc}")
    if completed.returncode == 0:
        return ProbeResult(ProbeStatus.OK, None)
    detail = _tail(completed.stderr)
    suffix = f": {detail}" if detail else ""
    return ProbeResult(
        ProbeStatus.FAILED,
        f"the {kind} probe did not confirm a repository (exit {completed.returncode}){suffix}",
    )


def probe(sync_type: str | None, uri: str, timeout: float | None = None) -> ProbeResult:
    """Confirm a repository lives at *uri* for *sync_type*, best-effort.

    ``git`` is probed with ``git ls-remote --exit-code`` (which also works for
    https and git URLs); ``rsync`` with a bounded listing of the module. Any
    other sync type reports :attr:`ProbeStatus.UNSUPPORTED` — there is no
    lightweight probe for it, so the caller falls back to the tool check alone.
    The probe never raises: a timeout or a spawn error becomes a failed result.

    Args:
        sync_type: The repository's sync type.
        uri: The sync URI to probe.
        timeout: Seconds the probe may take; the configured
            ``[timeouts].vcs_probe`` budget when omitted.

    Returns:
        The :class:`ProbeResult`.
    """
    if timeout is None:
        timeout = resolve_probe_timeout()
    normalized = (sync_type or "").lower()
    if normalized == "git":
        return _probe_command(["git", "ls-remote", "--exit-code", uri], "git", timeout)
    if normalized == "rsync":
        contimeout = max(1, int(timeout))
        return _probe_command(
            ["rsync", f"--contimeout={contimeout}", f"{uri.rstrip('/')}/"], "rsync", timeout
        )
    return ProbeResult(
        ProbeStatus.UNSUPPORTED,
        f"there is no lightweight probe for {sync_type!r} repositories; "
        "the add proceeds on the tool check alone",
    )
