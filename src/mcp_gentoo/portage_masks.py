"""The mask-configuration adapter: the masking family's engine and read side.

The family-agnostic configuration-file machinery — the line scanner with
file+line provenance, the file plan and renderer, the atomic writes, and
the crash-safe file-to-directory migration with orphan recovery — lives in
:mod:`mcp_gentoo.config_files`, shared with the keyword adapter so the
families cannot drift in their file semantics. This module owns what is
masking-specific:

- the two families' line rendering — a bare atom for every record, the mask
  reason riding as a trailing comment (the loader's only tolerated form:
  free text after the atom makes the record invalid, design decision 4);
- the symmetric write pair: ``mask_package`` records the canonical mask
  entry and removes the exact-atom unmask records that would cancel it;
  ``unmask_package`` removes the mask records and records the canonical
  unmask entry — the override that makes a profile-masked package
  installable;
- the mask family's input policy — negative atoms refused alongside the
  wildcard and grammar refusals — and the covering-wildcard gates;
- the loader-flag ``Atom`` validator binding, the family's Portage touch;
- the read entry ``list_configured_masks`` over both families.

This is one of the sanctioned Portage-access modules (ADR 0003); the
boundary audit in ``tests/unit/test_portage_boundary.py`` sanctions it as
the seventh file. The write boundary follows the ADR 0009 precedent: mask
records are configuration data (Portage's ``MaskManager`` loader the only
reader), edited by direct atomic file operations — tempfile +
``os.replace``, the ``repos_conf.py`` path — and never through an
``emerge`` subprocess, which has no command that edits mask configuration
at all. The masking semantics encoded here — an unmask entry cancels a
matching mask at any level, ``package.unmask`` overriding the user's own
``package.mask`` alike — are ``MaskManager._getMaskAtom``'s behavior,
verified against Portage 3.0.83 on the target host.

The ``portage`` import is deliberately lazy — inside the validator binding —
so this module imports cleanly on a machine without Portage and the unit
suite stays independent of Gentoo (real-Portage coverage lives in
``tests/integration``).
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from mcp_gentoo.config_files import (
    CONFIG_ROOT_ENV_VAR,
    DEFAULT_CONFIG_ROOT,
    ConfigRecord,
    ConsolidatedRecord,
    MigrationBlock,
    _category_of,
    _comment_suffix,
    _FilePlan,
    _record_line,
    _render_file,
    _wildcard_covers,
    _write_atomic,
    ensure_directory_form,
    is_config_wildcard,
    plan_for,
    scan_config,
)
from mcp_gentoo.portage_compat import warn_if_drift
from mcp_gentoo.portage_read import _PORTAGE_LOCK

logger = logging.getLogger(__name__)

_MASK_SUBPATH = os.path.join("etc", "portage", "package.mask")
"""The mask configuration location under a config root (Portage's global config)."""

_UNMASK_SUBPATH = os.path.join("etc", "portage", "package.unmask")
"""The unmask configuration location under a config root."""


class WriteStatus(StrEnum):
    """The call-level outcome of one write invocation.

    ``ok`` carries the per-package ``applied``/``rejected`` detail; the two
    failure statuses short-circuit the whole call — an empty parameter (or
    an empty ``reason`` for ``mask_package``), or wildcard records blocking
    the migration — with a reason instructing the caller.
    """

    OK = "ok"
    EMPTY_PARAMETER = "empty_parameter"
    MIGRATION_BLOCKED_BY_WILDCARDS = "migration_blocked_by_wildcards"


class Rejection(StrEnum):
    """Why one package of a batch was not applied.

    ``invalid_atom`` is the grammar refusal, ``category_wildcard_unsupported``
    the policy refusal of ``cat/*`` and ``*/*`` input,
    ``negative_atom_unsupported`` the policy refusal of Portage's user-level
    mask removals, and ``covered_by_wildcard`` the gate on an existing
    wildcard record that would make the operation a no-op or ineffective.
    There is no ``not_found``: each write tool always records its own entry
    for a valid, un-gated package.
    """

    INVALID_ATOM = "invalid_atom"
    CATEGORY_WILDCARD_UNSUPPORTED = "category_wildcard_unsupported"
    NEGATIVE_ATOM_UNSUPPORTED = "negative_atom_unsupported"
    COVERED_BY_WILDCARD = "covered_by_wildcard"


@dataclass(frozen=True, slots=True)
class RemovedRecord:
    """One record removed during the call — cross-family cleanup provenance.

    ``mask_package`` removes the unmask entries that would cancel the mask;
    ``unmask_package`` removes the mask records the entry replaces. The
    removal is reported with file and line so the client sees exactly what
    the call took away.
    """

    file: str
    """The file the record was removed from."""

    line_number: int
    """The 1-based line number the record occupied there."""

    atom: str
    """The record's atom as written."""

    reason: str
    """The record's trailing comment text — its reason; empty for a bare entry."""


@dataclass(frozen=True, slots=True)
class AppliedPackage:
    """What one package's write did — the per-package ``applied`` detail.

    Every field is present on every result; the handler names the
    tool-specific keys (``already_masked`` versus ``already_present``,
    ``removed_unmask`` versus ``removed_mask``) from the same fields.
    """

    atom: str
    """The package atom the call targeted, as given."""

    added: bool = False
    """The canonical entry was newly recorded for the atom."""

    already_present: bool = False
    """The atom already carried the entry — ``already_masked``/``already_present``."""

    existing_reason: str = ""
    """The preserved reason of an ``already_masked`` record; empty otherwise."""

    removed: tuple[RemovedRecord, ...] = ()
    """The opposite family's exact records the call removed, with provenance."""

    overridden_wildcards: tuple[ConfigRecord, ...] = ()
    """The covering wildcard masks an unmask entry overrides for this package."""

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
    """For ``covered_by_wildcard``: the wildcard records that gated the package."""


@dataclass(frozen=True, slots=True)
class WriteResult:
    """The outcome of one write invocation: call-level status plus per-package detail."""

    status: WriteStatus
    """The call-level status; ``ok`` carries the per-package lists."""

    reason: str | None = None
    """The instruction for the failure statuses; ``None`` when ``ok``."""

    applied: tuple[AppliedPackage, ...] = ()
    """The packages the call applied, in request order."""

    rejected: tuple[RejectedPackage, ...] = ()
    """The packages it refused, each with its rejection and provenance."""


class ListStatus(StrEnum):
    """The outcome of one listing call.

    ``ok`` carries the entries — possibly empty (an absent or empty
    configuration is a successful empty result, never an error).
    ``invalid_atom`` is the filter the grammar refuses.
    """

    OK = "ok"
    INVALID_ATOM = "invalid_atom"


@dataclass(frozen=True, slots=True)
class MaskEntry:
    """One listed configuration record — the loader's view of one line."""

    atom: str
    """The atom as written."""

    reason: str
    """The trailing comment's text — the record's reason; empty when bare."""


@dataclass(frozen=True, slots=True)
class ListResult:
    """The configured records a listing call reports.

    The entries carry the loader's view of each line — the atom and its
    trailing-comment reason; the client-facing payload shapes the atom and
    reason for a mask entry, the atom for an unmask entry (the file-and-line
    detail lives in the write tools' reports — the ``list_configured_keywords``
    precedent).
    """

    status: ListStatus
    """The call-level status."""

    reason: str | None = None
    """The instruction for ``invalid_atom``; ``None`` when ``ok``."""

    masks: tuple[MaskEntry, ...] = ()
    """The mask-family entries, in scan order: files sorted, lines by number."""

    unmasks: tuple[MaskEntry, ...] = ()
    """The unmask-family entries, in scan order."""


def default_mask_path() -> str:
    """The host's ``package.mask`` path under the configured config root."""
    config_root = os.environ.get(CONFIG_ROOT_ENV_VAR, DEFAULT_CONFIG_ROOT)
    return os.path.join(config_root, _MASK_SUBPATH)


def default_unmask_path() -> str:
    """The host's ``package.unmask`` path under the configured config root."""
    config_root = os.environ.get(CONFIG_ROOT_ENV_VAR, DEFAULT_CONFIG_ROOT)
    return os.path.join(config_root, _UNMASK_SUBPATH)


# --- The input policy: wildcard, negative, grammar — validator injected -------------


def build_mask_atom_validator() -> Callable[[str], bool]:
    """Bind the atom validator to the loader's ``Atom`` flags (trap 29).

    ``MaskManager`` reads the user's mask configuration through
    ``grabfile_package``, which parses a configuration entry's atom with
    ``Atom(k, allow_wildcard=True, allow_repo=True, allow_build_id=True)``
    — the exact grammar a record has to pass to be a record, the same flags
    the keyword family binds. Lock-free like its adapter counterparts, so
    callers under the module lock can judge input atoms without
    self-deadlocking.
    """
    from portage.dep import Atom

    def validate(atom: str) -> bool:
        try:
            Atom(atom, allow_wildcard=True, allow_repo=True, allow_build_id=True)
        except Exception as exc:
            warn_if_drift(exc, "portage_masks.build_mask_atom_validator/Atom")
            return False
        return True

    return validate


def judge_mask_atom(atom: str, validate: Callable[[str], bool]) -> Rejection | None:
    """The per-package refusal for *atom*, or ``None`` when it may proceed — pure.

    The mask family's policy adds one refusal over the shared judge: the
    negative atom. Order matters — the wildcard refusal first (``-cat/*``
    is a category wildcard form), then the negative refusal (before the
    grammar, so ``-cat/pkg`` reports its dedicated status whatever the
    loader's ``Atom`` makes of it), then the grammar. The validator is
    injected so this call site stays Portage-free.
    """
    if is_config_wildcard(atom):
        return Rejection.CATEGORY_WILDCARD_UNSUPPORTED
    if atom.startswith("-"):
        return Rejection.NEGATIVE_ATOM_UNSUPPORTED
    if not validate(atom):
        return Rejection.INVALID_ATOM
    return None


def _record_reason(record: ConfigRecord) -> str:
    """The record's trailing comment as its reason — a bare record carries none.

    Portage's ``grabfile`` strips every field from the first ``#`` on, so a
    trailing comment is preserved in the file yet invisible to the loader —
    the only loader-valid place a mask reason can live (design decision 4).
    """
    suffix = _comment_suffix(record.raw)
    return suffix.partition("#")[2].strip() if suffix else ""


def _loader_valid(record: ConfigRecord, validate: Callable[[str], bool]) -> bool:
    """Whether the loader reads *record* — a bare atom, comments stripped.

    ``grabfile_package`` hands the whole comment-stripped line to ``Atom``,
    so free text after the atom makes the line an invalid atom Portage
    ignores: only a bare atom — optionally with a trailing comment — whose
    atom passes the grammar is a record the mask families see. Invalid
    lines stay in their files, untouched, for the operator (design
    decision 4).
    """
    return not record.tokens and validate(record.atom)


def call_level_refusal(packages: Sequence[str], *, reason: str, adding: bool) -> WriteResult | None:
    """The call-level refusal of a write invocation — pure, or ``None`` to proceed.

    The empty-parameter refusals are judged before any filesystem or
    Portage access: a call that will change nothing must not migrate
    anything either. Only ``mask_package`` carries a reason — a mask record
    documents why the package is masked, so an empty one is refused; an
    unmask entry is a bare atom and needs none.
    """
    if not packages:
        return WriteResult(
            WriteStatus.EMPTY_PARAMETER,
            reason="The packages parameter is empty; call the tool with at least one package.",
        )
    if adding and not reason.strip():
        return WriteResult(
            WriteStatus.EMPTY_PARAMETER,
            reason=(
                "The reason parameter is empty; a mask record documents why the "
                "package is masked — call the tool again with a non-empty reason."
            ),
        )
    return None


def _refusal_detail(pkg: str, verdict: Rejection) -> str:
    """The full-sentence refusal text for a judged atom."""
    if verdict is Rejection.CATEGORY_WILDCARD_UNSUPPORTED:
        return (
            f"Setting masking for a whole category ({pkg!r}) is not supported. "
            "Call the tool once per package instead."
        )
    if verdict is Rejection.NEGATIVE_ATOM_UNSUPPORTED:
        return (
            f"Negative atoms ({pkg!r}) are not supported: these tools never write "
            "Portage's user-level mask removals. To withdraw a user mask record, "
            "call unmask_package; to mask a package, call mask_package."
        )
    return (
        f"{pkg!r} is not a valid package atom for the masking configuration. "
        "Valid forms are category/package, =category/package-version, and "
        "operator forms such as >=category/package-version."
    )


def _gate_detail(
    pkg: str,
    covering_mask: list[ConfigRecord],
    covering_unmask: list[ConfigRecord],
    *,
    adding: bool,
) -> str:
    """The full-sentence covering-wildcard gate instruction — what happened, what to do."""
    sentences: list[str] = []
    if adding and covering_mask:
        files = ", ".join(sorted({record.file for record in covering_mask}))
        sentences.append(
            f"{pkg!r} is already masked through wildcard record(s) in {files}; "
            "a per-package record would add nothing."
        )
    if covering_unmask:
        files = ", ".join(sorted({record.file for record in covering_unmask}))
        if adding:
            sentences.append(
                f"wildcard unmask record(s) in {files} would cancel an exact mask for "
                f"{pkg!r}, and wildcard records are never removed."
            )
        else:
            sentences.append(
                f"{pkg!r} is already unmasked through wildcard record(s) in {files}; "
                "an exact entry would add nothing."
            )
    sentences.append(
        "Ask the operator before replacing the wildcard records with per-package ones."
    )
    return " ".join(sentences)


def _migration_blocked(block: MigrationBlock, *, family: str) -> WriteResult:
    """The call-level blocking result, in the family's voice."""
    listing = "; ".join(f"line {number}: {raw!r}" for number, raw in block.offending)
    return WriteResult(
        WriteStatus.MIGRATION_BLOCKED_BY_WILDCARDS,
        reason=(
            f"The {family} configuration at {block.path} is a single file carrying "
            f"wildcard record(s) the tools do not support — {listing}. "
            "Whole-category masking is not supported; ask the operator to replace "
            "the wildcard records with per-package ones. The file was not modified."
        ),
    )


# --- The write engine: pure logic over the scanned records --------------------------

# The engine is a pure function of (targets, reason, the injected validator, the two
# configuration paths) over the scanned records. Everything Portage-flavoured — the
# validator — arrives injected, so the unit suite exercises the real plan/surgery
# logic without a Portage import (the portage_sets decision-4 pattern). The shared
# line scanner, plan, renderer, and writer come from mcp_gentoo.config_files.


@dataclass(frozen=True, slots=True)
class _WriteContext:
    """The injected inputs of one write call — everything the engine needs."""

    reason: str
    """The whitespace-normalized reason for mask records, rendered as a
    trailing comment; unused for unmask."""

    adding: bool
    """True for ``mask_package`` (writes the mask family), False for unmask."""

    mask_path: str
    """The ``package.mask`` path (directory form by now when ``adding``)."""

    unmask_path: str
    """The ``package.unmask`` path (directory form by now when not ``adding``)."""

    mask_records: tuple[ConfigRecord, ...]
    """The scanned records of the mask family, in scan order."""

    unmask_records: tuple[ConfigRecord, ...]
    """The scanned records of the unmask family, in scan order."""

    plans: dict[str, _FilePlan] = field(default_factory=dict)
    """The per-file edit plans accumulated across the batch."""


def _drop(context: _WriteContext, record: ConfigRecord) -> None:
    """Delete one record's line from its file's plan."""
    plan_for(context.plans, record.file).actions[record.line_number] = None


def _consolidated(record: ConfigRecord) -> ConsolidatedRecord:
    """The record's provenance as a consolidation source."""
    return ConsolidatedRecord(record.file, record.line_number, record.atom, record.tokens)


def _remove_records(context: _WriteContext, records: Sequence[ConfigRecord]) -> list[RemovedRecord]:
    """Delete every record's line and report its provenance — cross-family cleanup."""
    removed: list[RemovedRecord] = []
    for record in records:
        _drop(context, record)
        removed.append(
            RemovedRecord(record.file, record.line_number, record.atom, _record_reason(record))
        )
    return removed


def _plan_mask(
    context: _WriteContext,
    pkg: str,
    category: str,
    exact_mask: list[ConfigRecord],
    exact_unmask: list[ConfigRecord],
) -> AppliedPackage:
    """Plan one package's mask: the canonical record, minus the unmask interference — pure.

    A mask an exact unmask record cancels is a no-op (``MaskManager.
    _getMaskAtom``), so the call removes those records — the cleanup that
    makes the mask take effect — and reports each with file and line. An
    existing mask record is preserved as-is: the first in scan order
    survives, scattered duplicates consolidate into the canonical file
    verbatim, and the call's reason is not applied (replacing a reason is
    the ``unmask_package`` then ``mask_package`` round trip).
    """
    canonical = os.path.join(context.mask_path, category)
    removed = tuple(_remove_records(context, exact_unmask))
    if not exact_mask:
        # A bare atom with the reason as a trailing comment — the loader's
        # only tolerated form (design decision 4).
        comment = f" # {context.reason}" if context.reason else ""
        plan_for(context.plans, canonical).appended.append(_record_line(pkg, (), comment))
        return AppliedPackage(atom=pkg, added=True, removed=removed)

    survivor = exact_mask[0]
    consolidated: list[ConsolidatedRecord] = []
    for record in exact_mask[1:]:
        _drop(context, record)
        consolidated.append(_consolidated(record))
    if survivor.file != canonical:
        plan_for(context.plans, canonical).appended.append(survivor.raw)
        _drop(context, survivor)
        consolidated.append(_consolidated(survivor))
    return AppliedPackage(
        atom=pkg,
        already_present=True,
        existing_reason=_record_reason(survivor),
        removed=removed,
        consolidated_from=tuple(consolidated),
    )


def _plan_unmask(
    context: _WriteContext,
    pkg: str,
    category: str,
    exact_mask: list[ConfigRecord],
    exact_unmask: list[ConfigRecord],
    covering_mask: list[ConfigRecord],
) -> AppliedPackage:
    """Plan one package's unmask: the canonical entry, minus the mask records — pure.

    The unmask entry is recorded unconditionally: it is the override that
    makes the package installable against masks the tool cannot see (a
    repository profile), and for a package nothing masks it is inert and
    idempotent. The atoms' mask records are removed so no contradictory
    record survives; a covering wildcard mask does not gate — the entry
    overrides it for that one package, and the wildcards themselves are
    never removed.
    """
    canonical = os.path.join(context.unmask_path, category)
    removed = tuple(_remove_records(context, exact_mask))
    overridden = tuple(covering_mask)
    if not exact_unmask:
        plan_for(context.plans, canonical).appended.append(pkg)
        return AppliedPackage(
            atom=pkg, added=True, removed=removed, overridden_wildcards=overridden
        )

    survivor = exact_unmask[0]
    consolidated: list[ConsolidatedRecord] = []
    for record in exact_unmask[1:]:
        _drop(context, record)
        consolidated.append(_consolidated(record))
    if survivor.file != canonical:
        plan_for(context.plans, canonical).appended.append(survivor.raw)
        _drop(context, survivor)
        consolidated.append(_consolidated(survivor))
    return AppliedPackage(
        atom=pkg,
        already_present=True,
        removed=removed,
        overridden_wildcards=overridden,
        consolidated_from=tuple(consolidated),
    )


def apply_mask_write(
    packages: Sequence[str],
    *,
    reason: str,
    adding: bool,
    validate: Callable[[str], bool],
    mask_path: str,
    unmask_path: str,
) -> WriteResult:
    """One write invocation of either tool, as pure logic over the scanned configuration.

    The pipeline per package: the input judgement (wildcard, negative,
    grammar), then the covering-wildcard gate, then the plan — record the
    canonical entry, remove the opposite family's exact records,
    consolidate scattered records into the canonical category file. Every
    touched file is written once, atomically, after the whole batch is
    planned — cross-file partial success is possible and reported per
    package; the operations are idempotent, so a retry converges.
    """
    refusal = call_level_refusal(packages, reason=reason, adding=adding)
    if refusal is not None:
        return refusal

    # Only the lines the loader reads are records (design decision 4): a
    # bare atom, a trailing comment stripped, free text after the atom
    # invalid. Invalid lines stay in their files, untouched.
    mask_records = tuple(
        record for record in scan_config(mask_path).records if _loader_valid(record, validate)
    )
    unmask_records = tuple(
        record for record in scan_config(unmask_path).records if _loader_valid(record, validate)
    )
    context = _WriteContext(
        reason=" ".join(reason.split()),
        adding=adding,
        mask_path=mask_path,
        unmask_path=unmask_path,
        mask_records=mask_records,
        unmask_records=unmask_records,
        plans={},
    )

    applied: list[AppliedPackage] = []
    rejected: list[RejectedPackage] = []
    for pkg in dict.fromkeys(packages):
        verdict = judge_mask_atom(pkg, validate)
        if verdict is not None:
            rejected.append(
                RejectedPackage(atom=pkg, reason=verdict, detail=_refusal_detail(pkg, verdict))
            )
            continue
        category = _category_of(pkg)
        exact_mask = [record for record in context.mask_records if record.atom == pkg]
        exact_unmask = [record for record in context.unmask_records if record.atom == pkg]
        covering_mask = [
            record for record in context.mask_records if _wildcard_covers(record.atom, category)
        ]
        covering_unmask = [
            record for record in context.unmask_records if _wildcard_covers(record.atom, category)
        ]
        gates = (covering_mask + covering_unmask) if adding else covering_unmask
        if gates:
            rejected.append(
                RejectedPackage(
                    atom=pkg,
                    reason=Rejection.COVERED_BY_WILDCARD,
                    detail=_gate_detail(pkg, covering_mask, covering_unmask, adding=adding),
                    covering=tuple(gates),
                )
            )
            continue
        outcome = (
            _plan_mask(context, pkg, category, exact_mask, exact_unmask)
            if adding
            else _plan_unmask(context, pkg, category, exact_mask, exact_unmask, covering_mask)
        )
        applied.append(outcome)

    for path in sorted(context.plans):
        plan = context.plans[path]
        if plan.actions or plan.appended:
            _write_atomic(path, _render_file(plan.original, plan.actions, plan.appended))
            logger.debug("wrote masking configuration %s", path)
    return WriteResult(WriteStatus.OK, applied=tuple(applied), rejected=tuple(rejected))


# --- The Portage wiring: the call entry points, under the lock -------------------


def _write_entry(packages: Sequence[str], *, reason: str = "", adding: bool) -> WriteResult:
    """The shared write entry: refusals first, then one lock hold for migrate+write.

    The call-level refusals run before any filesystem or Portage access, so
    a call that will change nothing does not migrate anything either. Under
    the lock: the file-to-directory migration of the family this tool
    writes (blocked → the call returns the blocking result untouched), then
    the pure engine with the loader-grammar validator over both families'
    scanned records. The opposite family is removed from in whichever form
    it carries — line surgery needs no migration (design decision 7).
    """
    refusal = call_level_refusal(packages, reason=reason, adding=adding)
    if refusal is not None:
        return refusal
    with _PORTAGE_LOCK:
        validate = build_mask_atom_validator()
        mask_path = default_mask_path()
        unmask_path = default_unmask_path()
        family = mask_path if adding else unmask_path
        family_name = "mask" if adding else "unmask"
        block = ensure_directory_form(family, validate, write_atomic=_write_atomic)
        if block is not None:
            return _migration_blocked(block, family=family_name)
        return apply_mask_write(
            packages,
            reason=reason,
            adding=adding,
            validate=validate,
            mask_path=mask_path,
            unmask_path=unmask_path,
        )


def mask_package(packages: Sequence[str], reason: str) -> WriteResult:
    """Mask a batch of package atoms (spec: ``mask_package``).

    The call-level refusals (empty packages, empty reason) short-circuit
    before any Portage access; everything else runs under the shared Portage
    lock with the loader-grammar validator injected into the pure engine.
    """
    return _write_entry(packages, reason=reason, adding=True)


def unmask_package(packages: Sequence[str]) -> WriteResult:
    """Unmask a batch of package atoms (spec: ``unmask_package``).

    The symmetric counterpart of :func:`mask_package`: the same validation,
    the same consolidation invariant, the same gate set — and the override
    entry recorded unconditionally, so a profile-masked package becomes
    installable without the tool ever evaluating the live masking state.
    """
    return _write_entry(packages, adding=False)


def list_configured_masks(atom: str | None = None) -> ListResult:
    """The configured mask and unmask records — the read entry (spec: ``list_configured_masks``).

    Reports ``/etc/portage/package.mask`` and ``/etc/portage/package.unmask``
    in both their forms, read-only: a single file is read as-is and never
    migrated, and nothing is consolidated or rewritten.

    The filter accepts the configuration-entry forms: omitted or ``*/*``
    lists everything, ``cat/*`` the category's records, an exact atom its
    records. A line is a record only when the loader reads it — a bare
    atom, a trailing comment stripped; free text after the atom is an
    invalid atom Portage never sees, and such lines are left out, mirroring
    the loader.
    """
    validate = build_mask_atom_validator()
    # Only the lines the loader reads are records (design decision 4).
    masks = tuple(
        MaskEntry(record.atom, _record_reason(record))
        for record in scan_config(default_mask_path()).records
        if _loader_valid(record, validate)
    )
    unmasks = tuple(
        MaskEntry(record.atom, _record_reason(record))
        for record in scan_config(default_unmask_path()).records
        if _loader_valid(record, validate)
    )
    if atom is None:
        return ListResult(ListStatus.OK, masks=masks, unmasks=unmasks)
    if is_config_wildcard(atom):
        category = atom.lstrip("=<>~").split("/", 1)[0]
        if category == "*":
            return ListResult(ListStatus.OK, masks=masks, unmasks=unmasks)
        return ListResult(
            ListStatus.OK,
            masks=tuple(entry for entry in masks if _category_of(entry.atom) == category),
            unmasks=tuple(entry for entry in unmasks if _category_of(entry.atom) == category),
        )
    if not validate(atom):
        return ListResult(
            ListStatus.INVALID_ATOM,
            reason=(
                f"{atom!r} is not a valid atom for the masking-configuration "
                "filter. Valid forms are category/package, =category/package-version, "
                "operator forms such as >=category/package-version, and the "
                "category/global wildcards cat/* and */*."
            ),
        )
    return ListResult(
        ListStatus.OK,
        masks=tuple(entry for entry in masks if entry.atom == atom),
        unmasks=tuple(entry for entry in unmasks if entry.atom == atom),
    )
