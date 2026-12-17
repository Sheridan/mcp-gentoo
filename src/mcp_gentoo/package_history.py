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

from mcp_gentoo import portage_read, timestamps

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
INVALID_TIME = "invalid_time"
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

_LAST_RE = re.compile(r"([0-9]+)([smhd])")
"""A ``last`` duration: a positive integer plus a lowercase unit suffix —
matched in full, so no whitespace, no fractions, no other units (design
decision 4)."""

_LAST_UNIT_SECONDS: dict[str, int] = {"s": 1, "m": 60, "h": 3600, "d": 86400}
"""The ``last`` unit suffixes and their seconds — months and weeks are
deliberately absent (design decision 4)."""


@dataclass(frozen=True, slots=True)
class _Entry:
    """One timeline event: the epoch it happened at, the CPV, and failure."""

    epoch: int
    cpv: str
    failed: bool


@dataclass(frozen=True, slots=True)
class _Window:
    """Resolved inclusive time bounds as epoch seconds; ``None`` = unbounded.

    Both bounds inclusive (design decision 6): an entry belongs to the window
    when ``since <= entry epoch <= until``. What the filter applies and the
    response echoes (design decision 8).
    """

    since: int | None
    until: int | None

    def covers(self, epoch: int) -> bool:
        """Whether *epoch* lies inside the window — both bounds inclusive."""
        if self.since is not None and epoch < self.since:
            return False
        if self.until is not None and epoch > self.until:
            return False
        return True


def _iso(epoch: int) -> str:
    """Render an epoch as host-local ISO-8601 with its UTC offset, the
    project's timestamp convention (``local-time-convention``)."""
    return timestamps.format_local(epoch)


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


def _now_epoch() -> int:
    """The moment of the call, as epoch seconds — what ``last`` resolves against.

    A module-level seam the unit suite freezes (the ``_now_us`` precedent of
    ``session_journal``); production reads the clock.
    """
    return int(datetime.now(UTC).timestamp())


def _parse_iso_bound(raw: str) -> int | None:
    """Parse an ISO-8601 bound to epoch seconds, or ``None`` when unparseable.

    Lenient on input, strict on output (design decision 3): an explicit offset
    is honored, a naive value is read as host-local time, a date-only value is
    that day's midnight in the host's local time zone.
    """
    try:
        moment = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return int(moment.timestamp())


def _parse_last(raw: str) -> int | None:
    """Parse a ``last`` duration to seconds, or ``None`` when malformed.

    Strict grammar (design decision 4): a positive integer plus a lowercase
    ``s``/``m``/``h``/``d`` suffix — no whitespace, no fractions, no sign,
    no other units. Zero is not a duration.
    """
    match = _LAST_RE.fullmatch(raw)
    if match is None:
        return None
    amount = int(match.group(1))
    if amount == 0:
        return None
    return amount * _LAST_UNIT_SECONDS[match.group(2)]


def _invalid_time(reason: str) -> dict[str, Any]:
    """The ``invalid_time`` refusal — one status for every window refusal,
    the reason carrying the detail (design decision 7)."""
    return {"status": INVALID_TIME, "reason": reason}


def _invalid_bound(name: str, raw: str) -> dict[str, Any]:
    """The ``invalid_time`` refusal for an unparseable ``since``/``until``."""
    return _invalid_time(
        f"{name} {raw!r} is not a valid ISO-8601 timestamp — the accepted grammar "
        "is a date or date-time (e.g. '2026-01-15', '2026-01-15T08:30:00Z'); an "
        "offset is honored, a naive value is read as host-local time, and a "
        "date-only value is that day's midnight in the host's local time zone"
    )


def _unrenderable_bound(name: str, raw: str, epoch: int) -> dict[str, Any] | None:
    """The ``invalid_time`` refusal for a resolved bound :func:`_iso` cannot
    render — ``None`` when *epoch* is inside the expressible range.

    The grammar sets no ceiling: ``last``'s integer is unbounded, and the
    offsets ``since``/``until`` carry can resolve a bound past datetime's
    ends (year 1 / year 9999 UTC). Such an argument is one the tools cannot
    honor — echoing it would crash — so it is refused with a reason like
    every other refusal (design decision 7).
    """
    try:
        datetime.fromtimestamp(epoch, tz=UTC)
    except (ValueError, OverflowError):
        return _invalid_time(
            f"{name} {raw!r} resolves to a moment outside the range the tools "
            "can express as an ISO-8601 timestamp (years 1..9999) — choose a "
            "value whose resolved bound falls inside the range"
        )
    return None


def _resolve_window(
    since: str | None,
    until: str | None,
    last: str | None,
) -> tuple[_Window, dict[str, Any] | None]:
    """The resolved window bounds, or the ``invalid_time`` refusal response.

    The refusal-pair shape of :func:`_matcher_for`: success returns the
    resolved window with a ``None`` refusal; a refusal returns a placeholder
    window the caller never reaches, because it returns the refusal first.
    Every refusal cause carries its own reason naming the accepted grammar.

    ``last`` is shorthand for ``since = now − last`` resolved at call time,
    so it combines with ``until`` but never with ``since`` (design decision
    5). An inversion — the lower bound later than the upper, whether passed
    explicitly or resolved from ``last`` — is refused rather than silently
    answered with an empty window. A resolved bound outside the range
    :func:`_iso` can render — ``last`` too large for it, or an offset
    pushing ``since`` or ``until`` past the ends — is refused too: an
    argument the tools cannot honor gets a reason, never a crash.
    """
    if since is not None and last is not None:
        return _Window(None, None), _invalid_time(
            "'since' and 'last' cannot be combined — 'last' is shorthand for "
            "'since' set to now minus the duration; pass one or the other"
        )
    lower: int | None = None
    if last is not None:
        seconds = _parse_last(last)
        if seconds is None:
            return _Window(None, None), _invalid_time(
                f"last {last!r} is not a valid duration — the accepted grammar is "
                "a positive integer with a lowercase unit suffix: s (seconds), "
                "m (minutes), h (hours), or d (days), e.g. '30m', '24h', or '7d'"
            )
        lower = _now_epoch() - seconds
        refusal = _unrenderable_bound("last", last, lower)
        if refusal is not None:
            return _Window(None, None), refusal
    if since is not None:
        parsed = _parse_iso_bound(since)
        if parsed is None:
            return _Window(None, None), _invalid_bound("since", since)
        lower = parsed
        refusal = _unrenderable_bound("since", since, parsed)
        if refusal is not None:
            return _Window(None, None), refusal
    upper: int | None = None
    if until is not None:
        parsed = _parse_iso_bound(until)
        if parsed is None:
            return _Window(None, None), _invalid_bound("until", until)
        upper = parsed
        refusal = _unrenderable_bound("until", until, parsed)
        if refusal is not None:
            return _Window(None, None), refusal
    if lower is not None and upper is not None and lower > upper:
        return _Window(None, None), _invalid_time(
            "the window ends before it starts — the lower bound is later than the upper one"
        )
    return _Window(lower, upper), None


def _response(
    entries: list[_Entry],
    log_path: str,
    package: str | None,
    offset: int,
    limit: int,
    matcher: Callable[[str], bool] | None,
    window: _Window,
) -> dict[str, Any]:
    """The tool's response: the filtered, newest-first page and full totals.

    ``total`` counts every matching entry — successes and failures alike,
    inside the window — and the sort is deterministic (time descending, then
    CPV, then the failed flag) so pages are stable for an unchanged log; each
    call reflects the log as of that call (query-conventions). The window
    applies before the sort and pagination (design decision 9), and the
    response echoes the bounds actually applied — a ``last`` query reports
    the cut its entries were made at (design decision 8).
    """
    selected = [
        entry
        for entry in entries
        if (matcher is None or matcher(entry.cpv)) and window.covers(entry.epoch)
    ]
    selected.sort(key=lambda entry: (-entry.epoch, entry.cpv, entry.failed))
    return {
        "status": OK,
        "source": log_path,
        "package": package,
        "total": len(selected),
        "entries": [_shape(entry) for entry in selected[offset : offset + limit]],
        "offset": offset,
        "limit": limit,
        "window": {
            "since": _iso(window.since) if window.since is not None else None,
            "until": _iso(window.until) if window.until is not None else None,
        },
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
    package: str | None = None,
    offset: int = 0,
    limit: int = DEFAULT_LIMIT,
    since: str | None = None,
    until: str | None = None,
    last: str | None = None,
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
        since: An ISO-8601 timestamp — the inclusive lower bound of the
            time window. An explicit offset is honored; a value without one
            is read as host-local time; a date-only value is that day's
            midnight in the host's local time zone. Omitted: unbounded below.
        until: An ISO-8601 timestamp — the inclusive upper bound of the
            time window, read exactly as ``since`` is. A date-only
            ``until`` is that day's host-local midnight, so the day itself
            falls outside — pass the next day's bound for the whole day.
            Omitted: unbounded above.
        last: A duration — a positive integer with a lowercase unit suffix
            (``s``, ``m``, ``h``, or ``d``, e.g. ``7d``) — the window
            ending now: its lower bound resolves to the moment of the call
            minus the duration. Combines with ``until`` but not with
            ``since``. Omitted: no relative bound.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``invalid_atom``,
        ``invalid_time``, ``log_unavailable``), ``source`` (the log path
        read), ``package`` (the atom or ``null``), ``total`` (all matching
        entries inside the window, failures included), ``entries`` — the
        page, newest first, each with ``time`` (host-local ISO-8601 with
        offset) and ``cpv``
        and ``failed`` only on failed entries — ``offset``, ``limit``, and
        ``window`` — the bounds actually applied, ``since`` and ``until``
        each a host-local ISO-8601 string with offset, or ``null`` when
        unbounded.
    """
    _require_page(offset, limit)
    window, refusal = _resolve_window(since, until, last)
    if refusal is not None:
        return refusal
    matcher, refusal = _matcher_for(package)
    if refusal is not None:
        return refusal
    log_path = ""
    try:
        log_path = os.path.join(portage_read.get_emerge_log_dir(), LOG_NAME)
        installs, _ = _scan(log_path)
    except (OSError, RuntimeError) as exc:
        return _log_unavailable(log_path or None, exc)
    return _response(installs, log_path, package, offset, limit, matcher, window)


def handle_package_uninstall_history(
    package: str | None = None,
    offset: int = 0,
    limit: int = DEFAULT_LIMIT,
    since: str | None = None,
    until: str | None = None,
    last: str | None = None,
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
        since: An ISO-8601 timestamp — the inclusive lower bound of the
            time window. An explicit offset is honored; a value without one
            is read as host-local time; a date-only value is that day's
            midnight in the host's local time zone. Omitted: unbounded below.
        until: An ISO-8601 timestamp — the inclusive upper bound of the
            time window, read exactly as ``since`` is. A date-only
            ``until`` is that day's host-local midnight, so the day itself
            falls outside — pass the next day's bound for the whole day.
            Omitted: unbounded above.
        last: A duration — a positive integer with a lowercase unit suffix
            (``s``, ``m``, ``h``, or ``d``, e.g. ``7d``) — the window
            ending now: its lower bound resolves to the moment of the call
            minus the duration. Combines with ``until`` but not with
            ``since``. Omitted: no relative bound.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``invalid_atom``,
        ``invalid_time``, ``log_unavailable``), ``source`` (the log path
        read), ``package`` (the atom or ``null``), ``total`` (all matching
        entries inside the window, failures included), ``entries`` — the
        page, newest first, each with ``time`` (host-local ISO-8601 with
        offset) and ``cpv``
        and ``failed`` only on failed entries — ``offset``, ``limit``, and
        ``window`` — the bounds actually applied, ``since`` and ``until``
        each a host-local ISO-8601 string with offset, or ``null`` when
        unbounded.
    """
    _require_page(offset, limit)
    window, refusal = _resolve_window(since, until, last)
    if refusal is not None:
        return refusal
    matcher, refusal = _matcher_for(package)
    if refusal is not None:
        return refusal
    log_path = ""
    try:
        log_path = os.path.join(portage_read.get_emerge_log_dir(), LOG_NAME)
        _, unmerges = _scan(log_path)
    except (OSError, RuntimeError) as exc:
        return _log_unavailable(log_path or None, exc)
    return _response(unmerges, log_path, package, offset, limit, matcher, window)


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
