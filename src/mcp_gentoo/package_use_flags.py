"""The USE-flag write tools: ``flag_on``, ``flag_off``, ``flag_rm``.

Thin by construction (the ``package_keywords`` pattern): the handler shapes
adapter results into the JSON contract, and every decision — the flag
grammar, the USE_EXPAND policy, the covering-wildcard gate, the
consolidation, the migration, the ``make.conf`` canonical form with its
consolidation and refusals — lives in :mod:`mcp_gentoo.portage_use_flags`
and :mod:`mcp_gentoo.portage_make_conf`. The docstrings are what MCP
clients see as the tool descriptions, so they carry the contract: the
grammar and the no-leading-``-`` rule, the two write targets, the
USE_EXPAND policy, the ``not_found`` layer explanation, and the force/mask
precedence statement (design decision 9) — one source of truth for both
the client and the API reference (design decision 8). Each docstring is a
plain literal (the SDK takes ``__doc__`` as the description; concatenated
docstrings do not become one) and each tool's is self-contained. No
``portage`` import: the boundary audit
(``tests/unit/test_portage_boundary.py``) keeps this module outside the
adapter set.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from mcp_gentoo import session_journal
from mcp_gentoo.portage_use_flags import (
    AppliedUseFlags,
    ConfigRecord,
    ConsolidatedRecord,
    FlagOperation,
    GlobalFlagOutcome,
    GlobalWriteResult,
    RejectedPackage,
    WriteResult,
    WriteStatus,
    write_flags,
)

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)


def _shape_provenance(
    records: Sequence[ConfigRecord | ConsolidatedRecord],
) -> list[dict[str, Any]]:
    """Shape one provenance record (consolidated source or covering wildcard)."""
    return [
        {
            "file": record.file,
            "line_number": record.line_number,
            "atom": record.atom,
            "tokens": list(record.tokens),
        }
        for record in records
    ]


def _shape_applied(item: AppliedUseFlags) -> dict[str, Any]:
    """Shape one package's applied detail — every field present, empty where N/A."""
    return {
        "atom": item.atom,
        "added": list(item.added),
        "replaced": list(item.replaced),
        "already_present": list(item.already_present),
        "removed": list(item.removed),
        "not_found": list(item.not_found),
        "consolidated_from": _shape_provenance(item.consolidated_from),
    }


def _shape_rejected(item: RejectedPackage) -> dict[str, Any]:
    """Shape one package's rejection: the status, the instruction, the provenance."""
    return {
        "atom": item.atom,
        "reason": str(item.reason),
        "detail": item.detail,
        "covering": _shape_provenance(item.covering),
    }


def _shape_outcome(item: GlobalFlagOutcome) -> dict[str, Any]:
    """Shape one flag's global outcome — every field present, detail empty where N/A."""
    return {
        "flag": item.flag,
        "outcome": str(item.outcome),
        "detail": item.detail,
    }


def _write(
    tool: str,
    operation: FlagOperation,
    flags: list[str],
    packages: list[str] | None,
    *,
    session: str | None = None,
) -> dict[str, Any]:
    """Run one write through the adapter and shape its result into the payload.

    The two mode shapes are distinct and stable: the per-package payload
    carries ``applied``/``rejected`` (present and empty on a call-level
    refusal, so clients parse one shape for every outcome); the global
    payload carries ``file``, the per-flag ``outcomes``, and the resulting
    ``use_lines`` for the operator's audit.

    When *session* carries the id the mutation gate admitted the call under
    (add-session-history), a payload reporting ``WriteStatus.OK`` is
    recorded in the session journal; every other outcome is not.
    """
    result = write_flags(operation, flags, packages)
    if isinstance(result, GlobalWriteResult):
        payload: dict[str, Any] = {
            "status": str(result.status),
            "reason": result.reason,
            "file": result.file,
            "outcomes": [_shape_outcome(outcome) for outcome in result.outcomes],
            "use_lines": list(result.use_lines),
        }
        logger.debug(
            "%s global: %s, %s outcomes, %s",
            tool,
            payload["status"],
            len(payload["outcomes"]),
            len(payload["use_lines"]),
        )
    else:
        assert isinstance(result, WriteResult)
        payload = {
            "status": str(result.status),
            "reason": result.reason,
            "applied": [_shape_applied(item) for item in result.applied],
            "rejected": [_shape_rejected(item) for item in result.rejected],
        }
        logger.debug(
            "%s %s+%s: %s, %s applied, %s rejected",
            tool,
            ",".join(packages or []),
            ",".join(flags),
            payload["status"],
            len(payload["applied"]),
            len(payload["rejected"]),
        )
    if session is not None:
        session_journal.record_mutation(
            tool,
            {"flags": flags, "packages": packages},
            payload,
            session=session,
            success_status=str(WriteStatus.OK),
        )
    return payload


def handle_flag_on(flags: list[str], packages: list[str] | None = None) -> dict[str, Any]:
    """Enable USE flags for packages — or for the whole host — so Portage builds them with the flag on.

    The tool guarantees the positive ``flag`` token for every requested flag:
    it is added when absent, and a record or ``USE`` line carrying the negated
    ``-flag`` has it **replaced** (reported as ``replaced``) — the final state
    is unambiguous, never two contradicting tokens for one flag.

    A flag token is a bare USE-flag name — letters, digits, and the characters
    + _ @ - (an internal dash is legal: ``test-rust``,
    ``lua_single_target_lua5-4``). A leading "-" is refused: the direction is
    the tool's choice — ``flag_on`` enables, ``flag_off`` disables, ``flag_rm``
    removes — so the request carries bare names only (``invalid_flag``).

    USE_EXPAND value flags (``python_targets_python3_12``,
    ``lua_single_target_lua5-4``) are accepted per package — Portage's
    ``package.use`` parser yields the identical token to the colon-prefix
    form — and refused in global mode (``use_expand_unsupported``): USE_EXPAND
    in ``make.conf`` lives in separate variables this capability does not
    edit. USE_EXPAND variable names (``PYTHON_TARGETS``) are refused in both
    modes.

    With ``packages`` (per-package mode): the guarantee applies to the
    package's record in ``/etc/portage/package.use/<category>`` — created or
    consolidated there, one record per package; records of the same package
    scattered across other files merge into the canonical one and are
    reported under ``consolidated_from`` with file and line provenance. The
    call applies partially: each package is judged on its own, and every
    package the call does not apply comes back with a reason — ``invalid_atom``
    for atoms the ``package.use`` loader refuses (exact versions only; version
    globs and USE-dependency suffixes are not accepted),
    ``category_wildcard_unsupported`` for ``cat/*``/``*/*`` input, and
    ``covered_by_wildcard`` when a covering wildcard record already mentions
    the flag — resolve the wildcard first and consult the operator. A
    single-file ``package.use`` migrates to the directory form before the
    write; wildcard lines in it block the migration untouched
    (``migration_blocked_by_wildcards``).

    Without ``packages`` (global mode): the guarantee applies to the ``USE``
    assignment of ``/etc/portage/make.conf`` under the canonical
    single-assignment form. New tokens are edited into the assignment in
    place; a ``make.conf`` carrying several assignments (the manual-era
    ``${USE}`` accumulation idiom) is **consolidated** into the first
    assignment's line on the changing write — tokens concatenate in order,
    external references (``${CPU_FLAGS_X86}``) are kept verbatim, redundant
    self-references are dropped, comments survive, and the write is atomic
    with every other byte preserved. A ``make.conf`` without any ``USE``
    assignment gets the appended ``USE="${USE} ..."`` line, which keeps the
    profile USE effective. A no-op call changes nothing — and so does not
    consolidate. Refusals (``make_conf_ambiguous``, file untouched):
    ``source`` statements, ``USE`` values that cannot be edited
    conservatively, references whose expansion would change under
    consolidation, and a separate ``/etc/make.conf`` sibling (Portage reads
    both).

    Boundary: ``use.force``/``use.mask`` (and their ``package.use`` variants)
    are applied over everything these tools write — ``flag_off`` cannot turn
    a forced flag off and ``flag_on`` cannot turn a masked flag on, in either
    mode. Verify the effective state with ``get_use_flag_info`` (its
    ``enabled_on_host``, ``forced``, ``masked`` fields are fresh per call).

    Args:
        flags: The USE-flag names to enable (bare form, no leading "-").
        packages: The package atoms to configure — ``category/package``,
            ``=category/package-version`` (exact versions only), or operator
            forms. Omitted: the global ``make.conf`` mode. An empty list is
            ``empty_parameter``.

    Returns:
        Per-package: a dict with ``status`` (``ok``, ``no_active_session``,
        ``empty_parameter``,
        ``invalid_flag``, ``use_expand_unsupported``,
        ``migration_blocked_by_wildcards``), ``reason`` (``null`` when
        ``ok``), ``applied`` (``{atom, added, replaced, already_present,
        removed, not_found, consolidated_from}``) and ``rejected``
        (``{atom, reason, detail, covering}``). Global: a dict with
        ``status`` (adds ``make_conf_ambiguous``), ``reason``, ``file``,
        ``outcomes`` (``{flag, outcome, detail}`` — ``outcome``: ``added``,
        ``replaced``, ``already_present``, ``removed``, ``not_found``) and
        ``use_lines`` (the resulting ``USE`` assignment lines, for the
        audit).
    """
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    return _write("flag_on", FlagOperation.ON, flags, packages, session=session)


def handle_flag_off(flags: list[str], packages: list[str] | None = None) -> dict[str, Any]:
    """Disable USE flags for packages — or for the whole host — so Portage builds them with the flag off.

    The tool guarantees the negated ``-flag`` token for every requested flag:
    it is added when absent, and a record or ``USE`` line carrying the
    positive ``flag`` has it **replaced** (reported as ``replaced``). The
    negated token is the only configuration form that guarantees the flag is
    off whatever the profile enables — removing a flag's tokens instead is
    ``flag_rm``, which returns the flag to its profile default, not to "off".

    A flag token is a bare USE-flag name — letters, digits, and the characters
    + _ @ - (an internal dash is legal: ``test-rust``,
    ``lua_single_target_lua5-4``). A leading "-" is refused: the direction is
    the tool's choice — ``flag_on`` enables, ``flag_off`` disables, ``flag_rm``
    removes — so the request carries bare names only (``invalid_flag``).

    USE_EXPAND value flags (``python_targets_python3_12``,
    ``lua_single_target_lua5-4``) are accepted per package — Portage's
    ``package.use`` parser yields the identical token to the colon-prefix
    form — and refused in global mode (``use_expand_unsupported``): USE_EXPAND
    in ``make.conf`` lives in separate variables this capability does not
    edit. USE_EXPAND variable names (``PYTHON_TARGETS``) are refused in both
    modes.

    With ``packages`` (per-package mode): the guarantee applies to the
    package's record in ``/etc/portage/package.use/<category>`` — created or
    consolidated there, one record per package; records of the same package
    scattered across other files merge into the canonical one and are
    reported under ``consolidated_from`` with file and line provenance. The
    call applies partially: each package is judged on its own, and every
    package the call does not apply comes back with a reason — ``invalid_atom``
    for atoms the ``package.use`` loader refuses (exact versions only; version
    globs and USE-dependency suffixes are not accepted),
    ``category_wildcard_unsupported`` for ``cat/*``/``*/*`` input, and
    ``covered_by_wildcard`` when a covering wildcard record already mentions
    the flag — resolve the wildcard first and consult the operator. A
    single-file ``package.use`` migrates to the directory form before the
    write; wildcard lines in it block the migration untouched
    (``migration_blocked_by_wildcards``).

    Without ``packages`` (global mode): the guarantee applies to the ``USE``
    assignment of ``/etc/portage/make.conf`` under the canonical
    single-assignment form — the only way to guarantee a flag is off
    host-wide. New tokens are edited into the assignment in place; a
    ``make.conf`` carrying several assignments (the manual-era ``${USE}``
    accumulation idiom) is **consolidated** into the first assignment's line
    on the changing write — tokens concatenate in order, external references
    (``${CPU_FLAGS_X86}``) are kept verbatim, redundant self-references are
    dropped, comments survive, and the write is atomic with every other byte
    preserved. A ``make.conf`` without any ``USE`` assignment gets the
    appended ``USE="${USE} -flag"`` line, which keeps the profile USE
    effective. A no-op call changes nothing — and so does not consolidate.
    Refusals (``make_conf_ambiguous``, file untouched): ``source`` statements,
    ``USE`` values that cannot be edited conservatively, references whose
    expansion would change under consolidation, and a separate
    ``/etc/make.conf`` sibling (Portage reads both).

    Boundary: ``use.force``/``use.mask`` (and their ``package.use`` variants)
    are applied over everything these tools write — ``flag_off`` cannot turn
    a forced flag off and ``flag_on`` cannot turn a masked flag on, in either
    mode. Verify the effective state with ``get_use_flag_info`` (its
    ``enabled_on_host``, ``forced``, ``masked`` fields are fresh per call).

    Args:
        flags: The USE-flag names to disable (bare form, no leading "-").
        packages: The package atoms to configure — ``category/package``,
            ``=category/package-version`` (exact versions only), or operator
            forms. Omitted: the global ``make.conf`` mode. An empty list is
            ``empty_parameter``.

    Returns:
        Per-package: a dict with ``status`` (``ok``, ``no_active_session``,
        ``empty_parameter``,
        ``invalid_flag``, ``use_expand_unsupported``,
        ``migration_blocked_by_wildcards``), ``reason`` (``null`` when
        ``ok``), ``applied`` (``{atom, added, replaced, already_present,
        removed, not_found, consolidated_from}``) and ``rejected``
        (``{atom, reason, detail, covering}``). Global: a dict with
        ``status`` (adds ``make_conf_ambiguous``), ``reason``, ``file``,
        ``outcomes`` (``{flag, outcome, detail}`` — ``outcome``: ``added``,
        ``replaced``, ``already_present``, ``removed``, ``not_found``) and
        ``use_lines`` (the resulting ``USE`` assignment lines, for the
        audit).
    """
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    return _write("flag_off", FlagOperation.OFF, flags, packages, session=session)


def handle_flag_rm(flags: list[str], packages: list[str] | None = None) -> dict[str, Any]:
    """Remove USE flags — in either form — from the host's USE configuration.

    The tool removes both the positive and the negated token of every
    requested flag: per package, a record left without tokens is removed and
    the package returns to its profile-default USE state; globally, the flag
    leaves the ``make.conf`` ``USE`` assignment. A flag the target
    configuration does not mention is reported ``not_found`` — globally with
    the explanation that its effective state is set by another configuration
    layer (profile, ``make.globals``, environment), so removing it from
    ``make.conf`` would not change that state. Removal is not "off": use
    ``flag_off`` to guarantee the negated state.

    A flag token is a bare USE-flag name — letters, digits, and the characters
    + _ @ - (an internal dash is legal: ``test-rust``,
    ``lua_single_target_lua5-4``). A leading "-" is refused: the direction is
    the tool's choice — ``flag_on`` enables, ``flag_off`` disables, ``flag_rm``
    removes — so the request carries bare names only (``invalid_flag``).

    USE_EXPAND value flags (``python_targets_python3_12``,
    ``lua_single_target_lua5-4``) are accepted per package — Portage's
    ``package.use`` parser yields the identical token to the colon-prefix
    form — and refused in global mode (``use_expand_unsupported``): USE_EXPAND
    in ``make.conf`` lives in separate variables this capability does not
    edit. USE_EXPAND variable names (``PYTHON_TARGETS``) are refused in both
    modes.

    With ``packages`` (per-package mode): the removal applies to the
    package's record in ``/etc/portage/package.use/<category>`` — created or
    consolidated there, one record per package; records of the same package
    scattered across other files merge into the canonical one and are
    reported under ``consolidated_from`` with file and line provenance. The
    call applies partially: each package is judged on its own, and every
    package the call does not apply comes back with a reason — ``invalid_atom``
    for atoms the ``package.use`` loader refuses (exact versions only; version
    globs and USE-dependency suffixes are not accepted),
    ``category_wildcard_unsupported`` for ``cat/*``/``*/*`` input,
    ``covered_by_wildcard`` when a covering wildcard record already mentions
    the flag in either form (the wildcard would keep configuring it), and
    ``not_found`` for an atom whose records carry none of the named flags. A
    single-file ``package.use`` migrates to the directory form before the
    write; wildcard lines in it block the migration untouched
    (``migration_blocked_by_wildcards``).

    Without ``packages`` (global mode): the removal applies to the ``USE``
    assignment of ``/etc/portage/make.conf`` under the canonical
    single-assignment form. A ``make.conf`` carrying several assignments
    (the manual-era ``${USE}`` accumulation idiom) is **consolidated** into
    the first assignment's line on the changing write — tokens concatenate in
    order, external references (``${CPU_FLAGS_X86}``) are kept verbatim,
    redundant self-references are dropped, comments survive, and the write is
    atomic with every other byte preserved. A call that removes nothing
    changes nothing — and so does not consolidate. Refusals
    (``make_conf_ambiguous``, file untouched): ``source`` statements, ``USE``
    values that cannot be edited conservatively, references whose expansion
    would change under consolidation, and a separate ``/etc/make.conf``
    sibling (Portage reads both).

    Boundary: ``use.force``/``use.mask`` (and their ``package.use`` variants)
    are applied over everything these tools write — ``flag_off`` cannot turn
    a forced flag off and ``flag_on`` cannot turn a masked flag on, in either
    mode. Verify the effective state with ``get_use_flag_info`` (its
    ``enabled_on_host``, ``forced``, ``masked`` fields are fresh per call).

    Args:
        flags: The USE-flag names to remove (bare form, no leading "-").
        packages: The package atoms to configure — ``category/package``,
            ``=category/package-version`` (exact versions only), or operator
            forms. Omitted: the global ``make.conf`` mode. An empty list is
            ``empty_parameter``.

    Returns:
        Per-package: a dict with ``status`` (``ok``, ``no_active_session``,
        ``empty_parameter``,
        ``invalid_flag``, ``use_expand_unsupported``,
        ``migration_blocked_by_wildcards``), ``reason`` (``null`` when
        ``ok``), ``applied`` (``{atom, added, replaced, already_present,
        removed, not_found, consolidated_from}``) and ``rejected``
        (``{atom, reason, detail, covering}``). Global: a dict with
        ``status`` (adds ``make_conf_ambiguous``), ``reason``, ``file``,
        ``outcomes`` (``{flag, outcome, detail}`` — ``outcome``: ``added``,
        ``replaced``, ``already_present``, ``removed``, ``not_found``) and
        ``use_lines`` (the resulting ``USE`` assignment lines, for the
        audit).
    """
    session = session_journal.current_session()
    if session is None:
        return session_journal.refusal()
    return _write("flag_rm", FlagOperation.RM, flags, packages, session=session)


_TOOL_HANDLERS: tuple[tuple[str, Callable[..., dict[str, Any]]], ...] = (
    ("flag_on", handle_flag_on),
    ("flag_off", handle_flag_off),
    ("flag_rm", handle_flag_rm),
)
"""Each tool's client-facing name paired with its handler.

The names follow the ``handle_*`` → tool-name convention ``package_sets``
establishes; the handler's docstring is what MCP clients see as the
description, so the name carries the state the tool guarantees.
"""

TOOL_NAMES: tuple[str, ...] = tuple(name for name, _ in _TOOL_HANDLERS)
"""The three MCP tool names clients see."""


def register(server: MCPServer[None]) -> None:
    """Register the USE-flag write tools on *server*.

    No description string is passed: the SDK takes each handler's
    docstring, which keeps the client-facing description and the API
    reference in sync by construction.
    """
    for name, handler in _TOOL_HANDLERS:
        server.add_tool(handler, name=name)
        logger.debug("registered tool %s", name)
