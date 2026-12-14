"""The USE-flag-configuration adapter: the package-use family's engine.

The family-agnostic configuration-file machinery — the line scanner with
file+line provenance, the family-neutral input judge, the crash-safe
file-to-directory migration with orphan recovery, and the atomic tempfile +
``os.replace`` writer — lives in :mod:`mcp_gentoo.config_files`, shared with
the keyword and masking adapters so the families cannot drift in their file
semantics. The cross-module import of the ``_FilePlan``/``_render_file``/
``_write_atomic`` helpers follows the keywords precedent and is what the
make.conf writer (:mod:`mcp_gentoo.portage_make_conf`) reuses too (design
decision 10; the boundary and the permitted-tool list live in ADR 0017).
This module owns what is USE-specific:

- the flag-token semantics of the three tools — ``flag_on`` guarantees the
  positive token, ``flag_off`` the negated one, ``flag_rm`` removes either
  (design decision 11's normalization invariant: no contradicting literal
  occurrence survives a successful call);
- the write-target policy — ``packages`` present writes the per-package
  family in ``package.use``, omitted routes to the global ``make.conf``
  writer (design decisions 2 and 4);
- the USE_EXPAND classification — variable names refused in both modes,
  value flags accepted per-package only; prefix matching on the
  dash-stripped, case-insensitive name, never the read facade's
  documented-value-precise ``_expand_of`` (trap 38);
- the loader-grammar ``Atom`` validator binding for ``package.use`` (trap
  36: exact versions only — version globs are refused; USE-bracket atoms
  are refused by the loader's ``allow_use=False``).

This is one of the sanctioned Portage-access modules (ADR 0003); the
boundary audit in ``tests/unit/test_portage_boundary.py`` sanctions
``portage_use_flags.py``. The write side follows the ADR 0009 precedent:
USE records are configuration data (atom plus flag tokens per line,
Portage's loader the only reader), edited by direct atomic file operations
— tempfile + ``os.replace``, the ``repos_conf.py`` path — and never through
an ``emerge`` subprocess, which has no command that edits USE configuration
at all. The global ``make.conf`` target obeys ADR 0017's write boundary.

The ``portage`` imports are deliberately lazy — inside the validator and
the host-settings helpers — so this module imports cleanly on a machine
without Portage and the unit suite stays independent of Gentoo (real-Portage
coverage lives in ``tests/integration``). The API facts encoded here were
verified against Portage 3.0.83 on the target host by the two task-1 spikes
(``trash/spike_use_flags.py`` on the host, ``trash/spike_use_flags_vm.py``
in the QEMU VM) and are recorded in ``docs/portage-api-traps.md`` (traps
36–39).
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from mcp_gentoo.config_files import (
    CONFIG_ROOT_ENV_VAR,
    DEFAULT_CONFIG_ROOT,
    InputRefusal,
    _category_of,
    _comment_suffix,
    _FilePlan,
    _read_text,
    _record_line,
    _render_file,
    _wildcard_covers,
    _write_atomic,
    ensure_directory_form,
    judge_input_atom,
    plan_for,
    scan_config,
)
from mcp_gentoo.config_files import (
    ConfigForm as ConfigForm,
)
from mcp_gentoo.config_files import (
    ConfigKind as ConfigKind,
)
from mcp_gentoo.config_files import (
    ConfigRecord as ConfigRecord,
)
from mcp_gentoo.config_files import (
    ConsolidatedRecord as ConsolidatedRecord,
)
from mcp_gentoo.config_files import (
    MigrationError as MigrationError,
)
from mcp_gentoo.portage_compat import warn_if_drift
from mcp_gentoo.portage_read import _PORTAGE_LOCK, _build_settings

logger = logging.getLogger(__name__)

_PACKAGE_USE_SUBPATH = os.path.join("etc", "portage", "package.use")
"""The package-use configuration location under a config root (Portage's global config)."""


class WriteStatus(StrEnum):
    """The call-level outcome of one write invocation (design decision 8).

    ``ok`` carries the applied/rejected detail (per-package) or the
    per-flag outcomes (global). The five failure statuses short-circuit the
    whole call before any write — an empty parameter list, an invalid flag
    token, the USE_EXPAND policy refusal, the ``make.conf`` ambiguity
    refusal, or wildcard records blocking the migration — each with a
    reason instructing the caller.
    """

    OK = "ok"
    EMPTY_PARAMETER = "empty_parameter"
    INVALID_FLAG = "invalid_flag"
    USE_EXPAND_UNSUPPORTED = "use_expand_unsupported"
    MAKE_CONF_AMBIGUOUS = "make_conf_ambiguous"
    MIGRATION_BLOCKED_BY_WILDCARDS = "migration_blocked_by_wildcards"


class Rejection(StrEnum):
    """Why one package of a batch was not applied (design decision 8).

    ``invalid_atom`` is the grammar refusal (the forms the ``package.use``
    loader accepts — trap 36), ``category_wildcard_unsupported`` the policy
    refusal of ``cat/*`` and ``*/*`` input, ``covered_by_wildcard`` the gate
    on an existing wildcard record that mentions a requested flag in either
    form, and ``not_found`` the removal of a flag no record carries.
    """

    INVALID_ATOM = "invalid_atom"
    CATEGORY_WILDCARD_UNSUPPORTED = "category_wildcard_unsupported"
    COVERED_BY_WILDCARD = "covered_by_wildcard"
    NOT_FOUND = "not_found"


class FlagOperation(StrEnum):
    """What one call does to each requested flag (design decision 1).

    ``on`` guarantees the positive token, ``off`` the negated one (the only
    form that guarantees a flag is off whatever the profile enables), and
    ``rm`` removes both forms, returning the flag to its profile default.
    """

    ON = "on"
    OFF = "off"
    RM = "rm"


class TokenOutcome(StrEnum):
    """One flag's result in a call — the per-flag vocabulary.

    The same five words the per-package ``applied`` detail carries, plus
    ``not_found`` for ``rm`` on a flag the target configuration does not
    mention (design decision 8 — the removal reports the other layer, never
    a silent success).
    """

    ADDED = "added"
    REPLACED = "replaced"
    ALREADY_PRESENT = "already_present"
    REMOVED = "removed"
    NOT_FOUND = "not_found"


@dataclass(frozen=True, slots=True)
class AppliedUseFlags:
    """What one package's write did — the per-package ``applied`` detail."""

    atom: str
    """The package atom the call targeted, as given."""

    added: tuple[str, ...] = ()
    """Tokens newly written for the atom, in request order."""

    replaced: tuple[str, ...] = ()
    """Opposite-form tokens replaced by the requested state (on↔off)."""

    already_present: tuple[str, ...] = ()
    """Requested tokens the configuration already carried in the desired form."""

    removed: tuple[str, ...] = ()
    """Tokens ``rm`` withdrew (either form), in request order."""

    not_found: tuple[str, ...] = ()
    """``rm`` flags the atom's records do not mention — reported per flag,
    never substituted by another status (the atom is only a ``not_found``
    rejection when no flag of the call was found)."""

    consolidated_from: tuple[ConsolidatedRecord, ...] = ()
    """The non-canonical records absorbed into the canonical one, with provenance."""


@dataclass(frozen=True, slots=True)
class RejectedPackage:
    """Why one package of a batch was not applied — the per-package ``rejected`` detail."""

    atom: str
    """The package atom the call targeted, as given."""

    reason: Rejection
    """The refusal status the handler shapes into its reason text."""

    detail: str = ""
    """The full-sentence reason for this package: what happened, what to do."""

    covering: tuple[ConfigRecord, ...] = ()
    """For ``covered_by_wildcard``: the wildcard records that mention a requested flag."""


@dataclass(frozen=True, slots=True)
class GlobalFlagOutcome:
    """One flag's result in a global (``make.conf``) call."""

    flag: str
    """The requested flag name, as given (bare form, no leading ``-``)."""

    outcome: TokenOutcome
    """What the call did with it — the same vocabulary as the per-package detail."""

    detail: str = ""
    """The full-sentence explanation — for ``not_found``: why removing from
    ``make.conf`` would not change the effective state (design decision 8)."""


@dataclass(frozen=True, slots=True)
class WriteResult:
    """The outcome of one per-package write invocation (``packages`` given).

    Call-level statuses carry ``reason`` only; ``ok`` carries the
    per-package ``applied``/``rejected`` lists — present and empty on a
    call-level refusal, so clients parse one shape for every outcome.
    """

    status: WriteStatus
    """The call-level status; ``ok`` carries the per-package lists."""

    reason: str | None = None
    """The instruction for the failure statuses; ``None`` when ``ok``."""

    applied: tuple[AppliedUseFlags, ...] = ()
    """The packages the call applied, in request order."""

    rejected: tuple[RejectedPackage, ...] = ()
    """The packages it refused, each with its rejection and provenance."""


@dataclass(frozen=True, slots=True)
class GlobalWriteResult:
    """The outcome of one global write invocation (``packages`` omitted).

    ``file`` names the ``make.conf`` the call targeted (``None`` only when
    the refusal happened before the file was in play); ``outcomes`` carries
    one entry per requested flag, in request order; ``use_lines`` carries
    the resulting ``USE`` assignment lines for the operator's audit (design
    decision 11).
    """

    status: WriteStatus
    """The call-level status; ``ok`` carries the per-flag outcomes."""

    reason: str | None = None
    """The instruction for the failure statuses; ``None`` when ``ok``."""

    file: str | None = None
    """The ``make.conf`` path the call targeted, when it was in play."""

    outcomes: tuple[GlobalFlagOutcome, ...] = ()
    """One entry per requested flag, in request order."""

    use_lines: tuple[str, ...] = ()
    """The resulting ``USE`` assignment lines, for the audit trail."""


AnyWriteResult = WriteResult | GlobalWriteResult
"""The two result shapes: per-package (``packages`` given) or global (omitted)."""


def default_package_use_path() -> str:
    """The host's ``package.use`` path under the configured config root.

    The config root comes from :data:`CONFIG_ROOT_ENV_VAR` (default ``/``)
    — the test seam shared with the keyword, masking, sets, and repos.conf
    adapters, so an isolated-root integration run exercises the real code
    path instead of the host's configuration.
    """
    config_root = os.environ.get(CONFIG_ROOT_ENV_VAR, DEFAULT_CONFIG_ROOT)
    return os.path.join(config_root, _PACKAGE_USE_SUBPATH)


# --- The flag grammar: tokens, refusals, the USE_EXPAND classification ---------------

_FLAG_NAME = re.compile(r"[A-Za-z0-9_@+][A-Za-z0-9_@+-]*\Z")
"""The write-side flag grammar (design decision 1).

The PMS flag-name alphabet — letters, digits, and ``+ _ @ -`` — with the
leading ``-`` refused: the direction of the call is expressed by the tool
choice (``flag_on``/``flag_off``/``flag_rm``), never by the token form, so
``-ssl`` in a request is a refusal with an instruction, not a negation. An
internal ``-`` is legal (``test-rust``, ``lua_single_target_lua5-4``). The
read-side grammar (``use_flags.py``) accepts a leading ``-`` because it
reports metadata for any name; the write side is deliberately stricter.
"""


def is_valid_flag(flag: str) -> bool:
    """Whether *flag* passes the write-side grammar (design decision 1)."""
    return _FLAG_NAME.fullmatch(flag) is not None


def first_invalid_flag(flags: Sequence[str]) -> str | None:
    """The first *flags* entry the grammar rejects, or ``None`` when all pass.

    Call-level check: the flag list is shared by every package of the call,
    so one bad flag fails the whole invocation — the ``invalid_keyword``
    precedent of the keyword family.
    """
    for flag in flags:
        if not is_valid_flag(flag):
            return flag
    return None


def dedupe_flags(flags: Sequence[str]) -> tuple[str, ...]:
    """The *flags* with duplicates collapsed, request order kept.

    A flag repeated in one request is written once and reported once.
    """
    seen: set[str] = set()
    out: list[str] = []
    for flag in flags:
        if flag not in seen:
            seen.add(flag)
            out.append(flag)
    return tuple(out)


def check_empty_parameters(flags: Sequence[str], packages: Sequence[str] | None) -> str | None:
    """The name of the empty list, or ``None`` when the call carries entries.

    ``flags`` empty always refuses; ``packages`` empty refuses only when
    present — an omitted ``packages`` is the global mode, never an empty
    list (design decision 2).
    """
    if not flags:
        return "flags"
    if packages is not None and not packages:
        return "packages"
    return None


def classify_use_expand(flag: str, use_expand: Sequence[str]) -> str | None:
    """The USE_EXPAND variable *flag* belongs to, or ``None`` — pure (trap 38).

    Prefix matching on the dash-stripped name, case-insensitive: the
    classification covers undocumented values (``python_targets_zzundoc999``
    classifies like a documented one) and negated or upper-case forms,
    which the read facade's documented-value-precise ``_expand_of`` misses.
    A bare stem (``python_targets``) matches nothing and stays a plain flag.
    """
    name = flag[1:] if flag.startswith("-") else flag
    lowered = name.lower()
    for variable in use_expand:
        if lowered.startswith(variable.lower() + "_"):
            return variable
    return None


def judge_use_expand(flag: str, use_expand: Sequence[str], *, global_mode: bool) -> str | None:
    """The ``use_expand_unsupported`` reason for *flag*, or ``None`` to proceed — pure.

    The write-target policy (design decision 7): a USE_EXPAND variable name
    (exact membership in the host's ``USE_EXPAND`` setting) is refused in
    both modes — as a record token it would be meaningless noise, and the
    variables are edited outside this capability; a value flag is accepted
    per-package (the ``package.use`` parser yields the identical token to
    the colon-prefix form — trap 37) and refused globally (USE_EXPAND in
    ``make.conf`` lives in separate variables).
    """
    if flag in use_expand:
        return (
            f"{flag!r} is the name of a USE_EXPAND variable, not a USE flag. "
            "The tools manage flag tokens only — set USE_EXPAND variables "
            "through the operator's make.conf, outside this capability."
        )
    variable = classify_use_expand(flag, use_expand)
    if variable is not None and global_mode:
        return (
            f"{flag!r} is a USE_EXPAND value flag (a value of {variable!r}). "
            f"USE_EXPAND in make.conf lives in the separate {variable!r} "
            "variable, which this capability does not edit; call the tool "
            "with packages to record the flag for individual packages instead."
        )
    return None


def judge_atom(atom: str, validate: Callable[[str], bool]) -> Rejection | None:
    """The per-package refusal for *atom*, or ``None`` when it may proceed.

    The shared judge (:func:`mcp_gentoo.config_files.judge_input_atom`)
    carries the family-neutral policy — the wildcard refusal judged before
    the grammar refusal; this wrapper maps its verdict onto the family
    vocabulary, which adds ``covered_by_wildcard`` and ``not_found`` inside
    the write engine. The validator is injected so this call site stays
    Portage-free (the ``portage_sets`` decision-4 pattern).
    """
    refusal = judge_input_atom(atom, validate)
    if refusal is None:
        return None
    if refusal is InputRefusal.CATEGORY_WILDCARD_UNSUPPORTED:
        return Rejection.CATEGORY_WILDCARD_UNSUPPORTED
    return Rejection.INVALID_ATOM


def build_package_use_validator() -> Callable[[str], bool]:
    """Bind the atom validator to the ``package.use`` loader's grammar (trap 36).

    ``grabdict_package`` parses a configuration entry's atom with
    ``Atom(k, allow_wildcard=True, allow_repo=True, allow_build_id=True)``
    and then drops atoms that carry USE brackets (the loader's
    ``allow_use=False``) — the record has to pass **both** gates to be a
    record. Note the divergence from the read-side query-conventions grammar:
    the loader takes exact versions only, so a version glob
    (``=cat/pkg-1.2.*``) is ``invalid_atom`` here even though the read tools
    accept it. Lock-free like its siblings, so callers under the module lock
    can judge input atoms without self-deadlocking.
    """
    from portage.dep import Atom

    def validate(atom: str) -> bool:
        try:
            parsed = Atom(atom, allow_wildcard=True, allow_repo=True, allow_build_id=True)
        except Exception as exc:
            warn_if_drift(exc, "portage_use_flags.build_package_use_validator/Atom")
            return False
        return not parsed.use

    return validate


# --- The call-level refusals: the pure pre-flight, shaped for the mode ----------------


def _invalid_flag_reason(flag: str) -> str:
    """The ``invalid_flag`` instruction for one offending token (design decision 1)."""
    if flag.startswith("-"):
        return (
            f'{flag!r} is not a USE flag name for this tool: a leading "-" is '
            "refused — the direction is expressed by the tool choice (flag_on "
            "enables, flag_off disables, flag_rm removes). Pass the bare name."
        )
    return (
        f"{flag!r} is not a USE flag name: the grammar is letters, digits, and "
        'the characters + _ @ -, with no leading "-".'
    )


def _refusal_verdict(
    flags: Sequence[str], packages: Sequence[str] | None, use_expand: Sequence[str]
) -> tuple[WriteStatus, str] | None:
    """The whole call-level pre-flight as ``(status, reason)``, or ``None`` — pure.

    Judged in order and before any filesystem or Portage access: an empty
    parameter list, a grammar-invalid flag, then the USE_EXPAND policy
    (variable names in both modes, value flags in global mode — design
    decision 7). A call that will change nothing must not migrate anything
    either. An empty ``use_expand`` makes the policy check a no-op, so the
    wired entry can run the pure half before the lock.
    """
    empty = check_empty_parameters(flags, packages)
    if empty is not None:
        return (
            WriteStatus.EMPTY_PARAMETER,
            f"The {empty} parameter is empty; call the tool with at least one {empty}.",
        )
    bad = first_invalid_flag(flags)
    if bad is not None:
        return (WriteStatus.INVALID_FLAG, _invalid_flag_reason(bad))
    global_mode = packages is None
    for flag in dedupe_flags(flags):
        reason = judge_use_expand(flag, use_expand, global_mode=global_mode)
        if reason is not None:
            return (WriteStatus.USE_EXPAND_UNSUPPORTED, reason)
    return None


def call_level_refusal(
    flags: Sequence[str], packages: Sequence[str] | None, *, use_expand: Sequence[str]
) -> AnyWriteResult | None:
    """The call-level refusal shaped for the mode — ``None`` when the call proceeds.

    ``packages`` omitted is the global call (``GlobalWriteResult``); given,
    the per-package call (``WriteResult``). Both shapes carry the empty
    ``applied``/``rejected``/``outcomes`` lists, so clients parse one shape
    for every outcome (design decision 11).
    """
    verdict = _refusal_verdict(flags, packages, use_expand)
    if verdict is None:
        return None
    status, reason = verdict
    if packages is None:
        return GlobalWriteResult(status, reason=reason)
    return WriteResult(status, reason=reason)


# --- The per-package write engine: pure file logic over the scanned records ------------

# The engine is a pure function of (operation, flags, packages, the injected
# validator, the injected USE_EXPAND names, the configuration path) over the
# scanned records. Everything Portage-flavoured arrives injected, so the unit
# suite exercises the real merge/surgery logic without a Portage import (the
# portage_sets decision-4 pattern). The shared line scanner, plan, renderer,
# and writer come from :mod:`mcp_gentoo.config_files`.


@dataclass(frozen=True, slots=True)
class _WriteContext:
    """The injected inputs of one write call — everything the engine needs."""

    operation: FlagOperation
    """What the call does to each flag (on / off / rm)."""

    flags: tuple[str, ...]
    """The deduplicated, validated flag names, request order (bare form)."""

    config_path: str
    """The ``package.use`` path (directory form by now)."""

    records: tuple[ConfigRecord, ...]
    """The scanned records, in scan order: files sorted, lines by number."""

    plans: dict[str, _FilePlan] = field(default_factory=dict)
    """The per-file edit plans accumulated across the batch."""


def _plan(context: _WriteContext, path: str) -> _FilePlan:
    """The edit plan for *path*, created from its scanned content on first touch."""
    return plan_for(context.plans, path)


def _existing_tokens(records: Sequence[ConfigRecord]) -> list[str]:
    """The ordered union of the records' tokens, duplicates collapsed — pure."""
    out: list[str] = []
    for record in records:
        for token in record.tokens:
            if token not in out:
                out.append(token)
    return out


def _final_tokens(
    existing: Sequence[str], operation: FlagOperation, flags: Sequence[str]
) -> list[str]:
    """The token list the call normalises the records to — pure (decision 11).

    ``rm`` removes both forms of every flag; ``on``/``off`` strip the
    opposite form and append the desired one when absent, so the result
    carries exactly the requested state and no contradicting literal.
    Tokens the call does not own pass through in their original order.
    """
    if operation is FlagOperation.RM:
        banned = {token for flag in flags for token in (flag, f"-{flag}")}
        return [token for token in existing if token not in banned]
    desired = [flag if operation is FlagOperation.ON else f"-{flag}" for flag in flags]
    opposite = {f"-{flag}" if operation is FlagOperation.ON else flag for flag in flags}
    out = [token for token in existing if token not in opposite]
    for token in desired:
        if token not in out:
            out.append(token)
    return out


def _plan_package(
    context: _WriteContext, pkg: str, category: str, exact: list[ConfigRecord]
) -> AppliedUseFlags | RejectedPackage:
    """Plan one package's write; returns the rejection when nothing applies — pure."""
    flags = context.flags
    operation = context.operation
    existing = _existing_tokens(exact)

    added: list[str] = []
    replaced: list[str] = []
    already_present: list[str] = []
    removed: list[str] = []
    not_found: list[str] = []
    for flag in flags:
        has_pos = flag in existing
        has_neg = f"-{flag}" in existing
        if operation is FlagOperation.ON:
            if has_pos and not has_neg:
                already_present.append(flag)
            elif has_neg:
                replaced.append(flag)
            else:
                added.append(flag)
        elif operation is FlagOperation.OFF:
            if has_neg and not has_pos:
                already_present.append(flag)
            elif has_pos:
                replaced.append(flag)
            else:
                added.append(flag)
        else:
            if has_pos or has_neg:
                removed.append(flag)
            else:
                not_found.append(flag)

    # rm on a flag the records do not mention: the atom is a not_found
    # rejection when no flag of the call was found — no write, no
    # consolidation (the keywords family's precedent for removals).
    if operation is FlagOperation.RM and not removed:
        if not exact:
            detail = (
                f"No configured record for {pkg!r} was found in {context.config_path}; "
                "there is nothing to remove."
            )
        else:
            detail = (
                f"No configured record for {pkg!r} carries any of the requested flags; "
                f"its configured tokens are {', '.join(existing) or '(none explicit)'}. "
                "Remove one of those, or leave the package as it is."
            )
        return RejectedPackage(atom=pkg, reason=Rejection.NOT_FOUND, detail=detail)

    canonical = os.path.join(context.config_path, category)
    canonical_records = [record for record in exact if record.file == canonical]
    source_records = [record for record in exact if record.file != canonical]

    # Nothing to do: the desired state already holds, no scattered or
    # duplicate records exist — idempotent, no file is touched.
    if (
        operation is not FlagOperation.RM
        and not added
        and not replaced
        and not source_records
        and len(canonical_records) <= 1
    ):
        return AppliedUseFlags(atom=pkg, already_present=tuple(already_present))

    final = _final_tokens(existing, operation, flags)
    consolidated: list[ConsolidatedRecord] = []

    def _absorb(record: ConfigRecord) -> None:
        _plan(context, record.file).actions[record.line_number] = None
        consolidated.append(
            ConsolidatedRecord(record.file, record.line_number, record.atom, record.tokens)
        )

    if final:
        plan = _plan(context, canonical)
        if canonical_records:
            first = canonical_records[0]
            plan.actions[first.line_number] = _record_line(pkg, final, _comment_suffix(first.raw))
            for record in canonical_records[1:]:
                _absorb(record)
        else:
            comment = _comment_suffix(source_records[0].raw) if source_records else ""
            plan.appended.append(_record_line(pkg, final, comment))
        for record in source_records:
            _absorb(record)
    else:
        # rm consumed the atom's last token: every record goes and no file
        # gains a replacement — the package returns to its profile default.
        # Nothing is absorbed, so there is no provenance to report.
        for record in exact:
            _plan(context, record.file).actions[record.line_number] = None

    return AppliedUseFlags(
        atom=pkg,
        added=tuple(added),
        replaced=tuple(replaced),
        already_present=tuple(already_present),
        removed=tuple(removed),
        not_found=tuple(not_found),
        consolidated_from=tuple(consolidated),
    )


def apply_package_use_write(
    operation: FlagOperation,
    flags: Sequence[str],
    packages: Sequence[str],
    *,
    use_expand: Sequence[str],
    validate: Callable[[str], bool],
    config_path: str,
) -> WriteResult:
    """One per-package write invocation, as pure logic over the scanned configuration.

    The pipeline per package: grammar and wildcard judgement, then the
    covering-wildcard gate (a wildcard record mentioning the flag in either
    form — wildcard records are never consolidated or moved), then the
    operation planning (normalisation invariant, consolidation into the
    canonical category file, line surgery preserving everything the call does
    not own). Every touched file is written once, atomically, after the whole
    batch is planned — cross-file partial success is possible and reported
    per package; consolidation is idempotent, so a retry converges.
    """
    verdict = _refusal_verdict(flags, packages, use_expand)
    if verdict is not None:
        status, reason = verdict
        return WriteResult(status, reason=reason)

    context = _WriteContext(
        operation=operation,
        flags=dedupe_flags(flags),
        config_path=config_path,
        records=scan_config(config_path).records,
        plans={},
    )
    mentioned = {token for flag in context.flags for token in (flag, f"-{flag}")}

    applied: list[AppliedUseFlags] = []
    rejected: list[RejectedPackage] = []
    for pkg in dict.fromkeys(packages):
        atom_verdict = judge_atom(pkg, validate)
        if atom_verdict is not None:
            rejected.append(
                RejectedPackage(
                    atom=pkg,
                    reason=atom_verdict,
                    detail=_atom_refusal_detail(pkg, atom_verdict),
                )
            )
            continue
        category = _category_of(pkg)
        exact = [record for record in context.records if record.atom == pkg]
        covering = [
            record
            for record in context.records
            if _wildcard_covers(record.atom, category)
            and not set(record.tokens).isdisjoint(mentioned)
        ]
        if covering:
            files = sorted({record.file for record in covering})
            rejected.append(
                RejectedPackage(
                    atom=pkg,
                    reason=Rejection.COVERED_BY_WILDCARD,
                    detail=(
                        f"{pkg!r} is already configured through wildcard record(s) in "
                        f"{', '.join(files)} that mention the requested flag(s). "
                        "Whole-category setup is not supported — ask the operator "
                        "before replacing the wildcard record with per-package ones."
                    ),
                    covering=tuple(covering),
                )
            )
            continue
        outcome = _plan_package(context, pkg, category, exact)
        if isinstance(outcome, RejectedPackage):
            rejected.append(outcome)
        else:
            applied.append(outcome)

    for path in sorted(context.plans):
        plan = context.plans[path]
        if plan.actions or plan.appended:
            _write_atomic(path, _render_file(plan.original, plan.actions, plan.appended))
            logger.debug("wrote USE configuration %s", path)
    return WriteResult(WriteStatus.OK, applied=tuple(applied), rejected=tuple(rejected))


def _atom_refusal_detail(pkg: str, verdict: Rejection) -> str:
    """The full-sentence refusal text for a judged atom."""
    if verdict is Rejection.CATEGORY_WILDCARD_UNSUPPORTED:
        return (
            f"Setting USE flags for a whole category ({pkg!r}) is not supported. "
            "Call the tool once per package instead."
        )
    return (
        f"{pkg!r} is not a valid package atom for the USE configuration. "
        "Valid forms are category/package, =category/package-version with an "
        "exact version, and operator forms such as >=category/package-version — "
        "version globs and USE-dependency suffixes are not accepted."
    )


# --- The migration entry: the shared machinery under the USE voice ---------------------


def ensure_package_use_directory(path: str, validate: Callable[[str], bool]) -> WriteResult | None:
    """Make the USE configuration a directory before a write (design decision 10).

    The shared machinery (:func:`mcp_gentoo.config_files.ensure_directory_form`)
    runs the crash-safe conversion — orphan recovery, the wildcard gate, the
    verified split — with this family's ``_write_atomic``, resolved from the
    module namespace at call time so the tests can fail the write deliberately.
    The blocking instruction is formatted here in the USE voice; the global
    ``make.conf`` target has no directory form and never calls this.
    """
    block = ensure_directory_form(path, validate, write_atomic=_write_atomic)
    if block is None:
        return None
    listing = "; ".join(f"line {number}: {raw!r}" for number, raw in block.offending)
    return WriteResult(
        WriteStatus.MIGRATION_BLOCKED_BY_WILDCARDS,
        reason=(
            f"The USE configuration at {block.path} is a single file carrying "
            f"wildcard record(s) the tools do not support — {listing}. "
            "Whole-category and global setup is not supported; ask the "
            "operator to replace the wildcard records with per-package ones. "
            "The file was not modified."
        ),
    )


# --- The Portage wiring: the per-package entry, under the lock --------------------------


def _host_use_expand() -> tuple[str, ...]:
    """The host's ``USE_EXPAND`` variable names — the classification's input (trap 38).

    A server-shaped settings snapshot (``portage_read._build_settings`` — the
    daemon's per-call pattern, config root from :data:`CONFIG_ROOT_ENV_VAR`)
    so the isolated-root integration exercises this exact path. Called under
    the caller's lock hold (trap 7); the read facade keeps the Portage import
    lazy, so this module stays Portage-free at import time.
    """
    settings = _build_settings()
    return tuple(str(settings.get("USE_EXPAND", "")).split())


def write_flags(
    operation: FlagOperation,
    flags: Sequence[str],
    packages: Sequence[str] | None = None,
) -> AnyWriteResult:
    """The wired entry for the three tools (spec: package-use-flags).

    ``packages`` omitted is the global call — the ``USE`` assignments of
    ``make.conf`` through the sanctioned writer (ADR 0017's boundary);
    given, the per-package call — the ``package.use`` family under the
    shared Portage lock. The refusals that need no host data (empty
    parameter, invalid flag) run before any Portage access; a call that
    will change nothing must not migrate or edit anything either. Each mode
    then does its own USE_EXPAND policy check at the point where the host
    read is safe: the global mode only after the ``make.conf`` plan
    (a file Portage itself cannot parse must be refused by the scanner,
    never crash the settings snapshot — the VM's finding), the per-package
    mode before the migration.
    """
    verdict = _refusal_verdict(flags, packages, ())
    if verdict is not None:
        return _shaped(packages, verdict)
    with _PORTAGE_LOCK:
        if packages is None:
            return _global_write(operation, flags)
        use_expand = _host_use_expand()
        verdict = _refusal_verdict(flags, packages, use_expand)
        if verdict is not None:
            return _shaped(packages, verdict)
        return _per_package_write(operation, flags, packages, use_expand)


def _shaped(packages: Sequence[str] | None, verdict: tuple[WriteStatus, str]) -> AnyWriteResult:
    """A call-level verdict shaped for the mode: ``packages`` omitted is global."""
    status, reason = verdict
    if packages is None:
        return GlobalWriteResult(status, reason=reason)
    return WriteResult(status, reason=reason)


def _per_package_write(
    operation: FlagOperation,
    flags: Sequence[str],
    packages: Sequence[str],
    use_expand: Sequence[str],
) -> WriteResult:
    """The per-package path under the lock: validator, migration, engine.

    The loader-grammar validator (trap 36) and the file-to-directory
    migration (blocked → the blocking result, untouched) precede the pure
    engine; the engine re-runs the call-level checks idempotently over the
    injected inputs.
    """
    validate = build_package_use_validator()
    config_path = default_package_use_path()
    blocked = ensure_package_use_directory(config_path, validate)
    if blocked is not None:
        return blocked
    return apply_package_use_write(
        operation,
        flags,
        packages,
        use_expand=use_expand,
        validate=validate,
        config_path=config_path,
    )


def _global_write(operation: FlagOperation, flags: Sequence[str]) -> GlobalWriteResult:
    """The global path under the lock: the sanctioned ``make.conf`` writer.

    The import is lazy on purpose — ``portage_make_conf`` takes the flag
    vocabulary from this module, so the reverse edge stays lazy and neither
    module fails to import. The sibling check precedes the read: a separate
    legacy ``make.conf`` makes the USE picture incomplete (Portage reads
    both), and the call refuses without touching anything.

    The order matters: the file is scanned and planned **before** the
    settings snapshot is read, because a ``make.conf`` Portage itself
    cannot parse (a ``source`` statement to a missing file, an exotic
    value) would crash the snapshot — and the scanner's refusal is the
    promise, not an internal error. Everything the scanner accepts is
    flat-grammar, so by the time the snapshot runs the file cannot trip
    it; the USE_EXPAND policy check follows, still before any write.
    """
    from mcp_gentoo import portage_make_conf

    path = portage_make_conf.default_make_conf_path()
    sibling = portage_make_conf.sibling_conflict_reason(path)
    if sibling is not None:
        return GlobalWriteResult(WriteStatus.MAKE_CONF_AMBIGUOUS, reason=sibling, file=path)
    form = portage_make_conf.parse_make_conf(_read_text(path), path)
    plan = portage_make_conf.plan_global_write(form, operation, flags)
    if isinstance(plan, str):
        return GlobalWriteResult(WriteStatus.MAKE_CONF_AMBIGUOUS, reason=plan, file=path)
    use_expand = _host_use_expand()
    verdict = _refusal_verdict(flags, None, use_expand)
    if verdict is not None:
        status, reason = verdict
        return GlobalWriteResult(status, reason=reason, file=path)
    if plan.changed:
        portage_make_conf.write_global_edit(path, form, plan)
    return GlobalWriteResult(
        WriteStatus.OK,
        file=path,
        outcomes=plan.outcomes,
        use_lines=plan.use_lines,
    )
