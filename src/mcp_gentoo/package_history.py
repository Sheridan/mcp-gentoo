"""The package-history tools (capability: ``package-history``).

The host's package-event timeline, read from the emerge log — the only
record of what happened to packages on this host over time (the vdb
carries the current state only, and Portage exposes no history API):

- :func:`handle_package_install_history` — when packages were installed
  and updated: every completed merge, plus every merge attempt the log
  never saw through, marked ``failed``. The log has no explicit
  build-failure marker, so failure is inferred and reported as the fact
  it is — no completion recorded, never a guessed cause.
- :func:`handle_package_uninstall_history` — when packages were removed:
  every successful unmerge, plus the unmerges the log explicitly marks
  as failed. Here the marker is explicit, so nothing is inferred.

Both tools are read-only and stateless: each call is a fresh
point-in-time scan of the current log file (the reference host's 13.7 MB
log parses in well under a second — no job pattern, no cache), resolved
through the Portage ``EMERGE_LOG_DIR`` setting via
:mod:`mcp_gentoo.portage_read`, never a hardcoded path. The marker
taxonomy was verified against the Portage 3.x source and the reference
host's live log; pairing by per-CPV stack survives the concurrent runs
and cross-time retries that log contains (design decisions 3 and 8 of
``add-package-history``).
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from mcp_types import ToolAnnotations

from mcp_gentoo import portage_read

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

TOOL_NAME_INSTALL_HISTORY = "package_install_history"
TOOL_NAME_UNINSTALL_HISTORY = "package_uninstall_history"
"""The MCP tool names clients see."""

TOOL_NAMES: tuple[str, ...] = (TOOL_NAME_INSTALL_HISTORY, TOOL_NAME_UNINSTALL_HISTORY)

READ_ONLY = ToolAnnotations(read_only_hint=True)
"""Both tools read only — the timeline they return changes nothing (spec)."""

OK = "ok"
INVALID_ATOM = "invalid_atom"
LOG_UNAVAILABLE = "log_unavailable"
"""The response vocabulary of the history tools (query-conventions)."""

DEFAULT_LIMIT = 512
"""The page size, per query-conventions."""

LOG_NAME = "emerge.log"
"""The log file emerge writes inside the resolved directory."""

_START_RE = re.compile(r"^(\d+):\s+>>> (?:emerge|Emerging) \(\d+ of \d+\) (\S+)")
"""A merge start — both marker generations: ``emerge`` (Portage 3.x) and
``Emerging`` (2.x), which genlop 0.30 already dropped (design decision 8)."""

_COMPLETE_RE = re.compile(r"^(\d+):\s+::: completed emerge \(\d+ of \d+\) (\S+)")
"""A completed merge — the format-stable spine of the install timeline."""

_UNMERGE_OK_RE = re.compile(r"^(\d+):\s+>>> unmerge success: (\S+)")
"""A successful unmerge — the spine of the uninstall timeline."""

_UNMERGE_FAIL_RE = re.compile(r"^(\d+):\s+!!! unmerge FAILURE: (\S+)")
"""An explicitly failed unmerge — exact, no inference (design decision 2)."""


@dataclass(frozen=True, slots=True)
class _Entry:
    """One timeline event: the epoch it happened at, the CPV, and failure."""

    epoch: int
    cpv: str
    failed: bool


def _iso(epoch: int) -> str:
    """Render an epoch as ISO-8601 UTC, the project's timestamp convention."""
    return datetime.fromtimestamp(epoch, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _require_page(offset: int, limit: int) -> None:
    """Reject pagination arguments outside the query-conventions domain.

    ``offset`` at least 0 and ``limit`` at least 1 is the accepted domain;
    anything else is caller misuse, reported as a tool error rather than
    silently corrected — the same rule ``list_package_files`` follows.
    """
    if offset < 0:
        raise ValueError(f"offset must be at least 0, got {offset}")
    if limit < 1:
        raise ValueError(f"limit must be at least 1, got {limit}")


def _scan(path: str) -> tuple[list[_Entry], list[_Entry]]:
    """One pass over the emerge log — the install and uninstall timelines.

    Install entries: every completed merge, plus every merge start the
    per-CPV stack still holds at end-of-log — a start with no recorded
    completion (design decision 3). The stack survives what run-boundary
    pairing cannot: concurrent runs interleaving their lines and retries
    across time, both of which the reference host's log contains.
    Uninstall entries: the explicit success and failure markers; an
    unmerge start carrying neither is not an event (design decision 2).
    A completion whose start is gone — a rotated log head — pairs nothing
    and still counts (spec: tolerated). Lines matching no known marker are
    skipped: the markers are the contract, the log's other prose is not.
    """
    installs: list[_Entry] = []
    unmerges: list[_Entry] = []
    open_starts: dict[str, list[int]] = {}
    with open(path, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.rstrip("\n")
            match = _START_RE.match(line)
            if match:
                open_starts.setdefault(match.group(2), []).append(int(match.group(1)))
                continue
            match = _COMPLETE_RE.match(line)
            if match:
                cpv = match.group(2)
                if open_starts.get(cpv):
                    open_starts[cpv].pop()
                installs.append(_Entry(int(match.group(1)), cpv, False))
                continue
            match = _UNMERGE_OK_RE.match(line)
            if match:
                unmerges.append(_Entry(int(match.group(1)), match.group(2), False))
                continue
            match = _UNMERGE_FAIL_RE.match(line)
            if match:
                unmerges.append(_Entry(int(match.group(1)), match.group(2), True))
    for cpv, epochs in open_starts.items():
        for epoch in epochs:
            installs.append(_Entry(epoch, cpv, True))
    return installs, unmerges


def _shape(entry: _Entry) -> dict[str, Any]:
    """One timeline entry — ``failed`` is present only when true (the
    operator's decision: an optional field, default false)."""
    shaped: dict[str, Any] = {"time": _iso(entry.epoch), "cpv": entry.cpv}
    if entry.failed:
        shaped["failed"] = True
    return shaped


def _matcher_for(
    package: str | None,
) -> tuple[Callable[[str], bool] | None, dict[str, Any] | None]:
    """The atom matcher for *package*, or the refusal response.

    ``None`` package means no filter. An atom Portage refuses reports
    ``invalid_atom`` with the shared reason wording; an atom the validator
    accepts but the matcher cannot parse is API drift — logged, and
    reported as the same honest refusal rather than a guessed filter.
    """
    if package is None:
        return None, None
    if not portage_read.is_valid_atom(package):
        return None, {
            "status": INVALID_ATOM,
            "package": package,
            "reason": (
                f"{package!r} is not a valid package atom — the accepted forms are "
                "category/package, =category/package-version, operator forms, slot "
                "suffixes, and USE-dependency suffixes (query conventions)"
            ),
        }
    matcher = portage_read.build_atom_matcher(package)
    if matcher is None:
        return None, {
            "status": INVALID_ATOM,
            "package": package,
            "reason": f"Portage cannot match log entries against {package!r}",
        }
    return matcher, None


def _response(
    entries: list[_Entry],
    log_path: str,
    package: str | None,
    offset: int,
    limit: int,
    matcher: Callable[[str], bool] | None,
) -> dict[str, Any]:
    """The tool's response: the filtered, newest-first page and full totals.

    ``total`` counts every matching entry — successes and failures alike —
    and the sort is deterministic (time descending, then CPV, then the
    failed flag) so pages are stable for an unchanged log; each call
    reflects the log as of that call (query-conventions).
    """
    selected = [entry for entry in entries if matcher is None or matcher(entry.cpv)]
    selected.sort(key=lambda entry: (-entry.epoch, entry.cpv, entry.failed))
    return {
        "status": OK,
        "source": log_path,
        "package": package,
        "total": len(selected),
        "entries": [_shape(entry) for entry in selected[offset : offset + limit]],
        "offset": offset,
        "limit": limit,
    }


def _log_unavailable(source: str | None, exc: OSError | RuntimeError) -> dict[str, Any]:
    """The refusal when the log cannot be read — never an empty success.

    An empty ``ok`` would be indistinguishable from "no history"; the
    response says the source itself could not be read, naming the path
    when the path is known (spec: the ``log_unavailable`` requirement).
    """
    response: dict[str, Any] = {
        "status": LOG_UNAVAILABLE,
        "reason": f"the emerge log cannot be read: {exc}",
    }
    if source:
        response["source"] = source
    return response


# --- the tools ----------------------------------------------------------------------------------


def handle_package_install_history(
    package: str | None = None, offset: int = 0, limit: int = DEFAULT_LIMIT
) -> dict[str, Any]:
    """Report when a package was installed or updated — the merge timeline from the emerge log.

    Every completed merge is an entry, and so is every merge attempt the
    log never saw through: those carry ``failed``. The log records no
    build-failure reason, so ``failed`` states the fact — no completion
    recorded — and not a guessed cause: a failed build and an interrupted
    run look alike in the log. Removals are the companion tool
    ``package_uninstall_history``. Only the current log file is read; the
    response names it.

    Args:
        package: A package atom in the query-conventions grammar — only
            that package's events are reported. Omitted: the full history
            for every package. Slot and USE suffixes are accepted and
            ignored when matching (log CPVs carry no slot).
        offset: How many entries to skip — the newest-first page offset.
        limit: The page size, at least 1.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``invalid_atom``,
        ``log_unavailable``), ``source`` (the log path read), ``package``
        (the atom or ``null``), ``total`` (all matching entries, failures
        included), ``entries`` — the page, newest first, each with ``time``
        (ISO-8601 UTC) and ``cpv`` and ``failed`` only on failed entries —
        ``offset``, and ``limit``.
    """
    _require_page(offset, limit)
    matcher, refusal = _matcher_for(package)
    if refusal is not None:
        return refusal
    log_path = ""
    try:
        log_path = os.path.join(portage_read.get_emerge_log_dir(), LOG_NAME)
        installs, _ = _scan(log_path)
    except (OSError, RuntimeError) as exc:
        return _log_unavailable(log_path or None, exc)
    return _response(installs, log_path, package, offset, limit, matcher)


def handle_package_uninstall_history(
    package: str | None = None, offset: int = 0, limit: int = DEFAULT_LIMIT
) -> dict[str, Any]:
    """Report when a package was removed — the unmerge timeline from the emerge log.

    Every successful unmerge is an entry, and every unmerge the log marks
    as failed carries ``failed`` — here the marker is explicit, so no
    inference is involved. An unmerge start with neither marker (an
    interrupted unmerge) is not reported. Installations are the companion
    tool ``package_install_history``. Only the current log file is read;
    the response names it.

    Args:
        package: A package atom in the query-conventions grammar — only
            that package's events are reported. Omitted: the full history
            for every package. Slot and USE suffixes are accepted and
            ignored when matching (log CPVs carry no slot).
        offset: How many entries to skip — the newest-first page offset.
        limit: The page size, at least 1.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``invalid_atom``,
        ``log_unavailable``), ``source`` (the log path read), ``package``
        (the atom or ``null``), ``total`` (all matching entries, failures
        included), ``entries`` — the page, newest first, each with ``time``
        (ISO-8601 UTC) and ``cpv`` and ``failed`` only on failed entries —
        ``offset``, and ``limit``.
    """
    _require_page(offset, limit)
    matcher, refusal = _matcher_for(package)
    if refusal is not None:
        return refusal
    log_path = ""
    try:
        log_path = os.path.join(portage_read.get_emerge_log_dir(), LOG_NAME)
        _, unmerges = _scan(log_path)
    except (OSError, RuntimeError) as exc:
        return _log_unavailable(log_path or None, exc)
    return _response(unmerges, log_path, package, offset, limit, matcher)


# --- registration ------------------------------------------------------------------------------

_TOOL_HANDLERS: tuple[tuple[str, Any], ...] = (
    (TOOL_NAME_INSTALL_HISTORY, handle_package_install_history),
    (TOOL_NAME_UNINSTALL_HISTORY, handle_package_uninstall_history),
)
"""Each history tool's client-facing name paired with its handler."""


def register(server: MCPServer[None]) -> None:
    """Register the package-history tools on *server*.

    No description string is passed: the SDK takes each handler's docstring,
    which keeps the client-facing description and the API reference in sync by
    construction.
    """
    for name, handler in _TOOL_HANDLERS:
        server.add_tool(handler, name=name, annotations=READ_ONLY)
        logger.debug("registered tool %s", name)
