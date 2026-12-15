"""The keyword-configuration adapter: the keyword family's engine and read side.

The family-agnostic configuration-file machinery — the line scanner with
file+line provenance, the family-neutral input judge, the file plan and
renderer, the atomic writes, and the crash-safe file-to-directory migration
with orphan recovery — lives in :mod:`mcp_gentoo.config_files`, shared with
the masking adapter so the families cannot drift in their file semantics.
This module owns what is keyword-specific:

- the keyword-token grammar and the token-union merge that maintains the
  one-record-per-package invariant by line surgery across every source
  file, including the legacy ``package.keywords``;
- the covering-wildcard gate and the write engine over the scanned
  configuration;
- the loader-flag ``Atom`` validator binding — this module's Portage touch
  on the write side — and the host's ``ACCEPT_KEYWORDS`` snapshot;
- the read entries: ``list_configured`` (the listing tool's scan) and
  ``keyword_facts_for_version`` (the acceptance formula behind
  ``package_info``'s keyword fields, traps 31–34).

This is one of the sanctioned Portage-access modules (ADR 0003); the
boundary audit in ``tests/unit/test_portage_boundary.py`` sanctions
``portage_keywords.py`` for the matching helpers that reuse Portage's own
configuration view — ``settings.pkeywordsdict``,
``ordered_by_atom_specificity``, the acceptance formula (traps 31–34). The
write side follows the ADR 0009 precedent: keyword records are configuration
data (atom plus keyword tokens per line, Portage's loader the only reader),
edited by direct atomic file operations — tempfile + ``os.replace``, the
``repos_conf.py`` path — and never through an ``emerge`` subprocess, which has
no command that edits keyword configuration at all.

The ``portage`` imports are deliberately lazy — inside the matching helpers —
so this module imports cleanly on a machine without Portage and the unit
suite stays independent of Gentoo (real-Portage coverage lives in
``tests/integration``). The API facts encoded here were verified against
Portage 3.0.83 on the target host by ``trash/spike_keywords.py`` and are
recorded in ``docs/portage-api-traps.md`` (traps 29–34).
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from mcp_gentoo.config_files import (
    _MIGRATION_ORPHAN_SUFFIX as _MIGRATION_ORPHAN_SUFFIX,
)
from mcp_gentoo.config_files import (
    CONFIG_ROOT_ENV_VAR,
    DEFAULT_CONFIG_ROOT,
    InputRefusal,
    _category_of,
    _comment_suffix,
    _FilePlan,
    _record_line,
    _render_file,
    _wildcard_covers,
    _write_atomic,
    ensure_directory_form,
    is_config_wildcard,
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
from mcp_gentoo.config_files import (
    _config_files as _config_files,
)
from mcp_gentoo.config_files import (
    _orphan_path as _orphan_path,
)
from mcp_gentoo.config_files import (
    _parse_line as _parse_line,
)
from mcp_gentoo.config_files import (
    _split_migration as _split_migration,
)
from mcp_gentoo.portage_compat import warn_if_drift
from mcp_gentoo.portage_read import _PORTAGE_LOCK

logger = logging.getLogger(__name__)

_ACCEPT_KEYWORDS_SUBPATH = os.path.join("etc", "portage", "package.accept_keywords")
"""The keyword configuration location under a config root (Portage's global config)."""

_LEGACY_KEYWORDS_SUBPATH = os.path.join("etc", "portage", "package.keywords")
"""The legacy keyword configuration location, still read by Portage (trap 33)."""


class WriteStatus(StrEnum):
    """The call-level outcome of one write invocation (design decision 8).

    ``ok`` carries the per-package ``applied``/``rejected`` detail; the three
    failure statuses short-circuit the whole call — an empty parameter list,
    an invalid keyword token, or wildcard records blocking the migration —
    with a reason instructing the caller.
    """

    OK = "ok"
    EMPTY_PARAMETER = "empty_parameter"
    INVALID_KEYWORD = "invalid_keyword"
    MIGRATION_BLOCKED_BY_WILDCARDS = "migration_blocked_by_wildcards"


class Rejection(StrEnum):
    """Why one package of a batch was not applied (design decision 8).

    ``invalid_atom`` is the grammar refusal, ``category_wildcard_unsupported``
    the policy refusal of ``cat/*`` and ``*/*`` input, ``covered_by_wildcard``
    the gate on an existing wildcard record that grants a requested token,
    and ``not_found`` the removal of an atom no record carries.
    """

    INVALID_ATOM = "invalid_atom"
    CATEGORY_WILDCARD_UNSUPPORTED = "category_wildcard_unsupported"
    COVERED_BY_WILDCARD = "covered_by_wildcard"
    NOT_FOUND = "not_found"


@dataclass(frozen=True, slots=True)
class AppliedKeywords:
    """What one package's write did — the per-package ``applied`` detail."""

    atom: str
    """The package atom the call targeted, as given."""

    added: tuple[str, ...] = ()
    """Tokens newly recorded for the atom (add), in write order."""

    already_present: tuple[str, ...] = ()
    """Requested tokens a record already carried — reported, not duplicated."""

    removed: tuple[str, ...] = ()
    """Tokens withdrawn from the atom's records (remove)."""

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
    """For ``covered_by_wildcard``: the wildcard records that granted a requested token."""


@dataclass(frozen=True, slots=True)
class WriteResult:
    """The outcome of one write invocation: call-level status plus per-package detail."""

    status: WriteStatus
    """The call-level status; ``ok`` carries the per-package lists."""

    reason: str | None = None
    """The instruction for the failure statuses; ``None`` when ``ok``."""

    applied: tuple[AppliedKeywords, ...] = ()
    """The packages the call applied, in request order."""

    rejected: tuple[RejectedPackage, ...] = ()
    """The packages it refused, each with its rejection and provenance."""


def default_accept_keywords_path() -> str:
    """The host's ``package.accept_keywords`` path under the configured config root."""
    config_root = os.environ.get(CONFIG_ROOT_ENV_VAR, DEFAULT_CONFIG_ROOT)
    return os.path.join(config_root, _ACCEPT_KEYWORDS_SUBPATH)


def default_legacy_keywords_path() -> str:
    """The host's legacy ``package.keywords`` path under the configured config root."""
    config_root = os.environ.get(CONFIG_ROOT_ENV_VAR, DEFAULT_CONFIG_ROOT)
    return os.path.join(config_root, _LEGACY_KEYWORDS_SUBPATH)


# --- The keyword grammar: tokens, refusals, the loader-atom validator ---------------

_KEYWORD_TOKEN = re.compile(r"\*\*|~?[A-Za-z0-9][A-Za-z0-9._-]*")
"""The keyword-token grammar (design decision 7).

A token is ``**`` — the accept-anything wildcard Portage gives live ebuilds
(trap 34) — or an architecture name with an optional ``~`` prefix: ``amd64``,
``~amd64``, ``~x64-macos``. The grammar is deliberately open: Portage has no
closed list of architectures to validate against, and a hardcoded one would
be a maintenance burden (product decision). What the grammar refuses is what
cannot be an acceptance token: ``-x86`` (a mask, not an acceptance), a bare
``~``, ``**`` glued to anything, or an empty string.
"""


def is_valid_keyword_token(token: str) -> bool:
    """Whether *token* is a keyword token the grammar accepts (design decision 7)."""
    return _KEYWORD_TOKEN.fullmatch(token) is not None


def first_invalid_keyword(keywords: Sequence[str]) -> str | None:
    """The first *keywords* entry the grammar rejects, or ``None`` when all pass.

    Call-level check: the token list is shared by every package of the call,
    so one bad token fails the whole invocation (design decision 7).
    """
    for token in keywords:
        if not is_valid_keyword_token(token):
            return token
    return None


def dedupe_tokens(tokens: Sequence[str]) -> tuple[str, ...]:
    """The *tokens* with duplicates collapsed, request order kept (design decision 7).

    A token repeated in one request is recorded once and reported once.
    """
    seen: set[str] = set()
    out: list[str] = []
    for token in tokens:
        if token not in seen:
            seen.add(token)
            out.append(token)
    return tuple(out)


def judge_atom(atom: str, validate: Callable[[str], bool]) -> Rejection | None:
    """The per-package refusal for *atom*, or ``None`` when it may proceed.

    The shared judge (:func:`mcp_gentoo.config_files.judge_input_atom`)
    carries the family-neutral policy — the wildcard refusal judged before
    the grammar refusal; this wrapper maps its verdict onto the keyword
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


def check_empty_parameters(packages: Sequence[str], keywords: Sequence[str]) -> str | None:
    """The name of the empty list, or ``None`` when both carry entries.

    An empty list is a call-level refusal (``empty_parameter``) naming the
    parameter — never a silent ``ok`` with an empty result.
    """
    if not packages:
        return "packages"
    if not keywords:
        return "keywords"
    return None


def build_config_atom_validator() -> Callable[[str], bool]:
    """Bind the atom validator to the loader's ``Atom`` flags (trap 29).

    ``grabdict_package`` parses a configuration entry's atom with
    ``Atom(k, allow_wildcard=True, allow_repo=True, allow_build_id=True)`` —
    the exact grammar a record has to pass to be a record. The dep-grammar
    validator in :mod:`mcp_gentoo.portage_read` is the wrong instrument
    here: it refuses ``cat/*`` and ``::repo`` suffixes that the loader
    accepts. Lock-free like its read-adapter counterpart, so callers under
    the module lock can judge input atoms without self-deadlocking.
    """
    from portage.dep import Atom

    def validate(atom: str) -> bool:
        try:
            Atom(atom, allow_wildcard=True, allow_repo=True, allow_build_id=True)
        except Exception as exc:
            warn_if_drift(exc, "portage_keywords.build_config_atom_validator/Atom")
            return False
        return True

    return validate


# --- The consolidation engine: pure file logic over the scanned records -------------

# The engine is a pure function of (targets, tokens, host ACCEPT_KEYWORDS, the
# injected validator, the two configuration paths) over the scanned records.
# Everything Portage-flavoured — the validator, the host's ACCEPT_KEYWORDS —
# arrives injected, so the unit suite exercises the real merge/surgery logic
# without a Portage import (the portage_sets decision-4 pattern). The shared
# line scanner, plan, renderer, and writer come from
# :mod:`mcp_gentoo.config_files`.


def _materialized_tokens(tokens: Sequence[str], accept_keywords: Sequence[str]) -> list[str]:
    """The tokens a record carries, materialising the "~arch" default — pure (trap 32).

    A tokenless record means ``~`` plus each host ``ACCEPT_KEYWORDS`` token
    that lacks a ``~``/``-`` prefix — the loader's own default rule, mirrored
    exactly. Records with tokens pass through unchanged.
    """
    if tokens:
        return list(tokens)
    return ["~" + token for token in accept_keywords if token[:1] not in ("~", "-")]


@dataclass(frozen=True, slots=True)
class _WriteContext:
    """The injected inputs of one write call — everything the engine needs."""

    tokens: tuple[str, ...]
    """The deduplicated, validated keyword tokens, request order."""

    accept_keywords: tuple[str, ...]
    """The host's ACCEPT_KEYWORDS tokens (tokenless materialisation, trap 32)."""

    config_path: str
    """The ``package.accept_keywords`` path (directory form by now)."""

    legacy_path: str
    """The legacy ``package.keywords`` path."""

    records: tuple[ConfigRecord, ...]
    """The scanned records of both configuration sources, in scan order."""

    plans: dict[str, _FilePlan] = field(default_factory=dict)
    """The per-file edit plans accumulated across the batch."""


def _plan(context: _WriteContext, path: str) -> _FilePlan:
    """The edit plan for *path*, created from its scanned content on first touch."""
    return plan_for(context.plans, path)


def _plan_add(
    context: _WriteContext, pkg: str, category: str, exact: list[ConfigRecord]
) -> AppliedKeywords:
    """Plan one package's add: merge, consolidate, and record the outcome — pure."""
    existing: list[str] = []
    for record in exact:
        for token in _materialized_tokens(record.tokens, context.accept_keywords):
            if token not in existing:
                existing.append(token)
    added = [token for token in context.tokens if token not in existing]
    already_present = [token for token in context.tokens if token in existing]
    canonical = os.path.join(context.config_path, category)
    canonical_records = [record for record in exact if record.file == canonical]
    source_records = [record for record in exact if record.file != canonical]

    # Nothing to do: every requested token already sits in the single canonical
    # record and no scattered or duplicate records exist — the call is
    # idempotent and no file is touched.
    if not added and not source_records and len(canonical_records) <= 1:
        return AppliedKeywords(
            atom=pkg,
            added=(),
            already_present=tuple(already_present),
        )

    merged = existing + added
    consolidated: list[ConsolidatedRecord] = []
    for record in source_records:
        _plan(context, record.file).actions[record.line_number] = None
        consolidated.append(
            ConsolidatedRecord(record.file, record.line_number, record.atom, record.tokens)
        )
    plan = _plan(context, canonical)
    if canonical_records:
        first = canonical_records[0]
        plan.actions[first.line_number] = _record_line(pkg, merged, _comment_suffix(first.raw))
        for record in canonical_records[1:]:
            plan.actions[record.line_number] = None
            consolidated.append(
                ConsolidatedRecord(record.file, record.line_number, record.atom, record.tokens)
            )
    else:
        comment = _comment_suffix(source_records[0].raw) if source_records else ""
        plan.appended.append(_record_line(pkg, merged, comment))
    return AppliedKeywords(
        atom=pkg,
        added=tuple(added),
        already_present=tuple(already_present),
        consolidated_from=tuple(consolidated),
    )


def _plan_remove(
    context: _WriteContext, pkg: str, category: str, exact: list[ConfigRecord]
) -> AppliedKeywords | RejectedPackage:
    """Plan one package's remove; returns the rejection when nothing carries the tokens."""
    existing: list[str] = []
    for record in exact:
        for token in _materialized_tokens(record.tokens, context.accept_keywords):
            if token not in existing:
                existing.append(token)
    requested = set(context.tokens)
    found = [token for token in context.tokens if token in existing]
    if not exact or not found:
        if not exact:
            detail = (
                f"No configured record for {pkg!r} was found in "
                f"{context.config_path} or {context.legacy_path}; there is nothing to remove."
            )
        else:
            detail = (
                f"No configured record for {pkg!r} carries the requested tokens; "
                f"its configured tokens are {', '.join(existing) or '(none explicit)'}. "
                "Remove one of those, or leave the package as it is."
            )
        return RejectedPackage(atom=pkg, reason=Rejection.NOT_FOUND, detail=detail)

    remainder = [token for token in existing if token not in requested]
    canonical = os.path.join(context.config_path, category)
    canonical_records = [record for record in exact if record.file == canonical]
    source_records = [record for record in exact if record.file != canonical]
    consolidated: list[ConsolidatedRecord] = []

    def _absorb(record: ConfigRecord) -> None:
        _plan(context, record.file).actions[record.line_number] = None
        consolidated.append(
            ConsolidatedRecord(record.file, record.line_number, record.atom, record.tokens)
        )

    if remainder:
        # The remainder moves to the canonical record — the one-record-per-package
        # invariant holds for removal too (product decision).
        if canonical_records:
            first = canonical_records[0]
            _plan(context, canonical).actions[first.line_number] = _record_line(
                pkg, remainder, _comment_suffix(first.raw)
            )
            for record in canonical_records[1:]:
                _absorb(record)
        else:
            comment = _comment_suffix(exact[0].raw)
            _plan(context, canonical).appended.append(_record_line(pkg, remainder, comment))
        for record in source_records:
            _absorb(record)
    else:
        # Every token goes: all of the atom's records are removed and no file
        # gains a replacement — the package returns to its tree-defined
        # keywords. Nothing is absorbed, so there is no provenance to report.
        for record in exact:
            _plan(context, record.file).actions[record.line_number] = None
    return AppliedKeywords(
        atom=pkg,
        removed=tuple(found),
        consolidated_from=tuple(consolidated),
    )


def call_level_refusal(packages: Sequence[str], keywords: Sequence[str]) -> WriteResult | None:
    """The call-level refusal of a write invocation — pure, or ``None`` to proceed.

    The empty-parameter and invalid-keyword refusals are judged before any
    filesystem or Portage access: a call that will change nothing must not
    migrate anything either.
    """
    empty_name = check_empty_parameters(packages, keywords)
    if empty_name is not None:
        return WriteResult(
            WriteStatus.EMPTY_PARAMETER,
            reason=(
                f"The {empty_name} parameter is empty; call the tool with "
                f"at least one {empty_name}."
            ),
        )
    bad_token = first_invalid_keyword(keywords)
    if bad_token is not None:
        return WriteResult(
            WriteStatus.INVALID_KEYWORD,
            reason=(
                f"{bad_token!r} is not a valid keyword token. Valid forms are "
                '"**" or an architecture name with an optional "~" prefix, '
                'e.g. "~amd64" or "amd64".'
            ),
        )
    return None


def apply_keyword_write(
    packages: Sequence[str],
    keywords: Sequence[str],
    *,
    adding: bool,
    accept_keywords: Sequence[str],
    validate: Callable[[str], bool],
    config_path: str,
    legacy_path: str,
) -> WriteResult:
    """One write invocation of either tool, as pure logic over the scanned configuration.

    The pipeline per package: grammar and wildcard judgement, then the
    covering-wildcard gate, then the add/remove planning (merge with stable
    token order, consolidation into the canonical category file, line surgery
    preserving everything the call does not own). Every touched file is written
    once, atomically, after the whole batch is planned — cross-file partial
    success is possible and reported per package; consolidation is idempotent,
    so a retry converges.
    """
    refusal = call_level_refusal(packages, keywords)
    if refusal is not None:
        return refusal

    tokens = dedupe_tokens(keywords)
    context = _WriteContext(
        tokens=tokens,
        accept_keywords=tuple(accept_keywords),
        config_path=config_path,
        legacy_path=legacy_path,
        records=scan_config(config_path).records + scan_config(legacy_path).records,
        plans={},
    )

    applied: list[AppliedKeywords] = []
    rejected: list[RejectedPackage] = []
    for pkg in dict.fromkeys(packages):
        verdict = judge_atom(pkg, validate)
        if verdict is not None:
            rejected.append(
                RejectedPackage(
                    atom=pkg,
                    reason=verdict,
                    detail=_refusal_detail(pkg, verdict),
                )
            )
            continue
        category = _category_of(pkg)
        exact = [record for record in context.records if record.atom == pkg]
        covering = [
            record
            for record in context.records
            if _wildcard_covers(record.atom, category)
            # A tokenless record grants "~" + the host's ACCEPT_KEYWORDS
            # (trap 32) — the gate must see the materialized tokens the
            # merge logic sees, or a redundant per-package write slips by.
            and not set(_materialized_tokens(record.tokens, context.accept_keywords)).isdisjoint(
                tokens
            )
        ]
        if covering:
            files = sorted({record.file for record in covering})
            rejected.append(
                RejectedPackage(
                    atom=pkg,
                    reason=Rejection.COVERED_BY_WILDCARD,
                    detail=(
                        f"{pkg!r} is already accepted through wildcard record(s) in "
                        f"{', '.join(files)}. Whole-category setup is not supported — "
                        "ask the operator before replacing the wildcard record with "
                        "per-package records."
                    ),
                    covering=tuple(covering),
                )
            )
            continue
        outcome = (
            _plan_add(context, pkg, category, exact)
            if adding
            else _plan_remove(context, pkg, category, exact)
        )
        if isinstance(outcome, RejectedPackage):
            rejected.append(outcome)
        else:
            applied.append(outcome)

    for path in sorted(context.plans):
        plan = context.plans[path]
        if plan.actions or plan.appended:
            _write_atomic(path, _render_file(plan.original, plan.actions, plan.appended))
            logger.debug("wrote keyword configuration %s", path)
    return WriteResult(WriteStatus.OK, applied=tuple(applied), rejected=tuple(rejected))


def _refusal_detail(pkg: str, verdict: Rejection) -> str:
    """The full-sentence refusal text for a judged atom."""
    if verdict is Rejection.CATEGORY_WILDCARD_UNSUPPORTED:
        return (
            f"Setting keywords for a whole category ({pkg!r}) is not supported. "
            "Call the tool once per package instead."
        )
    return (
        f"{pkg!r} is not a valid package atom for the keyword configuration. "
        "Valid forms are category/package, =category/package-version, and "
        "operator forms such as >=category/package-version."
    )


# --- The migration entry: the shared machinery under the keyword voice --------------


def _ensure_directory_form(path: str, validate: Callable[[str], bool]) -> WriteResult | None:
    """Make the keyword configuration a directory before a write (design decision 5).

    The shared machinery (:func:`mcp_gentoo.config_files.ensure_directory_form`)
    runs the crash-safe conversion — orphan recovery, the wildcard gate, the
    verified split — with this module's ``_write_atomic``, resolved from the
    module namespace at call time so the tests can fail the write deliberately.
    The blocking instruction is formatted here in the keyword voice; reads
    never call this.
    """
    block = ensure_directory_form(path, validate, write_atomic=_write_atomic)
    if block is None:
        return None
    listing = "; ".join(f"line {number}: {raw!r}" for number, raw in block.offending)
    return WriteResult(
        WriteStatus.MIGRATION_BLOCKED_BY_WILDCARDS,
        reason=(
            f"The keyword configuration at {block.path} is a single file carrying "
            f"wildcard record(s) the tools do not support — {listing}. "
            "Whole-category and global acceptance are not supported; ask the "
            "operator to replace the wildcard records with per-package ones. "
            "The file was not modified."
        ),
    )


# --- The matching core: pure resolution, no Portage -------------------------------


def flatten_configured_tokens(groups: Sequence[Sequence[str]]) -> tuple[str, ...]:
    """The specificity-ordered token groups → one ordered, deduplicated tuple — pure.

    ``ordered_by_atom_specificity`` returns the matching records' token groups
    least-to-most specific (trap 33); flattening keeps that order and collapses
    repeats, so a version's configured keywords read like its configuration:
    broad grants first, pins last.
    """
    out: list[str] = []
    for group in groups:
        for token in group:
            if token not in out:
                out.append(token)
    return tuple(out)


def resolve_effective_tokens(
    tree_keyword_groups: Sequence[str],
    accept_keywords: Sequence[str],
    config_tokens: Sequence[str],
) -> tuple[str, ...]:
    """The keywords a version is accepted with — pure (traps 31 and 34).

    ``getmaskingstatus``'s keyword model, in its own order: ``**`` in the
    accepted set (host ``ACCEPT_KEYWORDS`` plus configuration tokens) accepts
    regardless of the tree; otherwise the tree tokens that are accepted, in
    sorted order, are the answer; the legacy ``*`` / ``~*`` live-ebuild
    conventions keep their acceptance branches. An empty tuple means no
    accepted token covers the version — a fact, never a masking
    interpretation.
    """
    accepted = set(accept_keywords) | set(config_tokens)
    if "**" in accepted:
        return ("**",)
    matched = sorted(set(tree_keyword_groups) & accepted)
    if matched:
        return tuple(matched)
    if "*" in tree_keyword_groups:
        return ("*",)
    if "~*" in tree_keyword_groups and any(token.startswith("~") for token in accepted):
        return ("~*",)
    return ()


# --- The Portage wiring: the call entry points, under the lock -------------------


def _host_accept_keywords() -> tuple[str, ...]:
    """The host's ``ACCEPT_KEYWORDS`` tokens — the tokenless default's input (trap 32).

    A server-shaped settings snapshot (the ``portage_read._build_settings``
    shape) with the config root from :data:`CONFIG_ROOT_ENV_VAR`, so the
    isolated-root integration exercises this exact path. Called under the
    caller's lock hold (trap 7); the lazy import keeps the module Portage-free
    at import time.
    """
    from portage import config as portage_config

    config_root = os.environ.get(CONFIG_ROOT_ENV_VAR, DEFAULT_CONFIG_ROOT)
    settings = portage_config(config_root=config_root, env=dict(os.environ))
    return tuple(settings.get("ACCEPT_KEYWORDS", "").split())


def keyword_facts_for_version(
    settings: Any, cpv: str, slot: str, keywords: str, repository: str | None
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(configured, effective) keyword tokens for one version — the read wiring.

    Reads only Portage's own configuration view: ``settings.pkeywordsdict``
    (the merged user configuration, materialised — traps 32 and 33) for the
    configured tokens, ``settings._getKeywords`` (tree ``KEYWORDS`` with ``-*``
    stripped, profile groups folded in) and ``getPKeywords`` (configuration
    tokens only — the caller-side seeding of ``ACCEPT_KEYWORDS`` is trap 31)
    for the effective resolution. Read-only by construction: no migration, no
    write, both configuration forms behind the settings snapshot (design
    decision 9). The caller holds the settings snapshot; the lazy imports keep
    the module Portage-free at import time.
    """
    from portage.package.ebuild._config.helper import ordered_by_atom_specificity
    from portage.versions import _pkg_str

    accept_keywords = settings.get("ACCEPT_KEYWORDS", "").split()
    pkg = _pkg_str(cpv, slot=slot, repo=repository)
    cpdict = settings.pkeywordsdict.get(pkg.cp) or {}
    groups = ordered_by_atom_specificity(cpdict, pkg) if cpdict else []
    configured = flatten_configured_tokens(groups)
    metadata = {"SLOT": slot, "KEYWORDS": keywords, "repository": repository}
    tree_groups = settings._getKeywords(cpv, metadata)
    config_tokens = settings._keywords_manager.getPKeywords(
        cpv, slot, repository, settings.get("ACCEPT_KEYWORDS", "")
    )
    return configured, resolve_effective_tokens(tree_groups, accept_keywords, config_tokens)


class ListStatus(StrEnum):
    """The outcome of one listing call.

    ``ok`` carries the entries — possibly empty (an absent or empty
    configuration is a successful empty result, never an error).
    ``invalid_atom`` is the filter the grammar refuses.
    """

    OK = "ok"
    INVALID_ATOM = "invalid_atom"


@dataclass(frozen=True, slots=True)
class ListResult:
    """The configured records a listing call reports.

    ``entries`` carry the full provenance internally; the client-facing
    payload shapes only the atom and the tokens (the file-and-line detail
    lives in the write tools' rejections — product decision).
    """

    status: ListStatus
    """The call-level status."""

    reason: str | None = None
    """The instruction for ``invalid_atom``; ``None`` when ``ok``."""

    entries: tuple[ConfigRecord, ...] = ()
    """The matching records, in scan order: files sorted, lines by number."""


def list_configured(atom: str | None = None) -> ListResult:
    """The configured keyword records — the read entry (spec: ``list_configured_keywords``).

    Reports ``/etc/portage/package.accept_keywords`` in both its forms,
    read-only: a single file is read as-is and never migrated, and nothing is
    consolidated or rewritten. The legacy ``package.keywords`` is out of scope
    (product decision — the canonical location is the listing's answer).

    The filter accepts the configuration-entry forms: omitted or ``*/*``
    lists everything, ``cat/*`` the category's records, an exact atom its
    records. Records whose atom the loader grammar refuses are not records —
    Portage never reads them — and are left out, mirroring the loader.
    """
    validate = build_config_atom_validator()
    records = tuple(
        record
        for record in scan_config(default_accept_keywords_path()).records
        if validate(record.atom)
    )
    if atom is None:
        return ListResult(ListStatus.OK, entries=records)
    if is_config_wildcard(atom):
        category = atom.lstrip("=<>~").split("/", 1)[0]
        if category == "*":
            return ListResult(ListStatus.OK, entries=records)
        return ListResult(
            ListStatus.OK,
            entries=tuple(record for record in records if _category_of(record.atom) == category),
        )
    if not validate(atom):
        return ListResult(
            ListStatus.INVALID_ATOM,
            reason=(
                f"{atom!r} is not a valid atom for the keyword-configuration "
                "filter. Valid forms are category/package, =category/package-version, "
                "operator forms such as >=category/package-version, and the "
                "category/global wildcards cat/* and */*."
            ),
        )
    return ListResult(
        ListStatus.OK,
        entries=tuple(record for record in records if record.atom == atom),
    )


def add_keywords(packages: Sequence[str], keywords: Sequence[str]) -> WriteResult:
    """Accept keyword tokens for a batch of package atoms (spec: ``add_keywords``).

    The call-level refusals (empty parameter, invalid token) short-circuit
    before any Portage access; everything else runs under the shared Portage
    lock with the loader-grammar validator and the host's ACCEPT_KEYWORDS
    injected into the pure engine.
    """
    return _write_entry(packages, keywords, adding=True)


def remove_keywords(packages: Sequence[str], keywords: Sequence[str]) -> WriteResult:
    """Withdraw keyword tokens from a batch of package atoms (spec: ``remove_keywords``).

    The symmetric counterpart of :func:`add_keywords`: the same validation,
    the same covering-wildcard gate, the same consolidation invariant.
    """
    return _write_entry(packages, keywords, adding=False)


def _write_entry(packages: Sequence[str], keywords: Sequence[str], *, adding: bool) -> WriteResult:
    """The shared write entry: refusals first, then one lock hold for migrate+write.

    The call-level refusals (empty parameter, invalid token) run before any
    filesystem or Portage access, so a call that will change nothing does not
    migrate anything either. Under the lock: the file-to-directory migration
    (blocked → the call returns the blocking result untouched), then the pure
    engine with the loader-grammar validator and the host's ACCEPT_KEYWORDS.
    """
    refusal = call_level_refusal(packages, keywords)
    if refusal is not None:
        return refusal
    with _PORTAGE_LOCK:
        validate = build_config_atom_validator()
        config_path = default_accept_keywords_path()
        blocked = _ensure_directory_form(config_path, validate)
        if blocked is not None:
            return blocked
        return apply_keyword_write(
            packages,
            keywords,
            adding=adding,
            accept_keywords=_host_accept_keywords(),
            validate=validate,
            config_path=config_path,
            legacy_path=default_legacy_keywords_path(),
        )
