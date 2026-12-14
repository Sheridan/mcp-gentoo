"""The license-configuration adapter: the ``package.license`` family's engine and read side.

The family-agnostic configuration-file machinery — the line scanner with
file+line provenance, the file plan and renderer, the atomic writes, and the
crash-safe file-to-directory migration with orphan recovery — lives in
:mod:`mcp_gentoo.config_files`, shared with the keyword and masking adapters
so the families cannot drift in their file semantics. This module owns what
is license-specific:

- the definite two-state write rule: accepting a license records its bare
  token and removes the negated form for the same atom, declining records the
  negated token and removes the bare form — the pair ends in exactly one
  definite state, never both and never left implicit (design decision 3);
- the license-token grammar and the ``@``-group form, with the ``*`` / ``-*``
  accept-all / decline-all tokens;
- the repository discovery behind the read tools: the merge of every
  configured repository's ``licenses/`` directory (the license inventory) and
  the ``license_groups`` definitions (trap 47);
- the host-level acceptance status: Portage's own accept algebra applied over
  the discovered inventory (trap 45), and the group expansion through
  ``LicenseManager`` (trap 46);
- the loader-flag ``Atom`` validator binding — this module's Portage touch on
  the write side.

This is one of the sanctioned Portage-access modules (ADR 0003); the boundary
audit in ``tests/unit/test_portage_boundary.py`` sanctions it as the next
adapter file. The write boundary follows the ADR 0009 precedent: license
records are configuration data (atom plus license tokens per line, Portage's
``LicenseManager`` loader the only reader), edited by direct atomic file
operations — tempfile + ``os.replace``, the ``repos_conf.py`` path — and never
through an ``emerge`` subprocess, which has no command that edits license
configuration at all.

The ``portage`` imports are deliberately lazy — inside the validator binding
and the wiring helpers — so this module imports cleanly on a machine without
Portage and the unit suite stays independent of Gentoo (real-Portage coverage
lives in ``tests/integration``). The API facts encoded here were verified
against Portage 3.0.83 on the target host by ``trash/spike_licenses*.py`` and
are recorded in ``docs/portage-api-traps.md`` (traps 44–47).
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from mcp_gentoo.config_files import (
    CONFIG_ROOT_ENV_VAR,
    DEFAULT_CONFIG_ROOT,
    ConfigRecord,
    ConsolidatedRecord,
    _category_of,
    _comment_suffix,
    _FilePlan,
    _record_line,
    _render_file,
    _write_atomic,
    ensure_directory_form,
    plan_for,
    scan_config,
)
from mcp_gentoo.portage_compat import warn_if_drift
from mcp_gentoo.portage_read import _PORTAGE_LOCK

logger = logging.getLogger(__name__)

_LICENSE_SUBPATH = os.path.join("etc", "portage", "package.license")
"""The license configuration location under a config root (Portage's global config)."""


def default_license_path() -> str:
    """The host's ``package.license`` path under the configured config root."""
    config_root = os.environ.get(CONFIG_ROOT_ENV_VAR, DEFAULT_CONFIG_ROOT)
    return os.path.join(config_root, _LICENSE_SUBPATH)


# --- The statuses ---------------------------------------------------------------------


class WriteStatus(StrEnum):
    """The call-level outcome of one license write.

    ``ok`` carries the definite-state detail; the failure statuses
    short-circuit the whole call with a reason instructing the caller. A
    single license is written per call, so there is no per-package batch: the
    call either records the token or refuses.
    """

    OK = "ok"
    INVALID_ATOM = "invalid_atom"
    LICENSE_NOT_FOUND = "license_not_found"
    GROUP_NOT_FOUND = "group_not_found"


class AcceptanceStatus(StrEnum):
    """A license's host-level acceptance — the binary the tools expose.

    Portage carries a third, implicit state (a license no configuration
    mentions); the tools read it as :attr:`DECLINED` but never write it —
    every write records a definite accepted or declined record (design
    decision 3, trap 45).
    """

    ACCEPTED = "accepted"
    DECLINED = "declined"


class ShowStatus(StrEnum):
    """The call-level outcome of one show tool.

    ``ok`` carries the license text or the group's composition; the two
    not-found statuses short-circuit with the instruction the handler reports.
    """

    OK = "ok"
    LICENSE_NOT_FOUND = "license_not_found"
    GROUP_NOT_FOUND = "group_not_found"


@dataclass(frozen=True, slots=True)
class LicenseWriteResult:
    """The outcome of one license write — the definite two-state detail.

    ``token`` is the recorded token exactly as written (``GPL-2``, ``-GPL-2``,
    ``@FREE``, ``-*`` …). ``added`` and ``already_present`` are mutually
    exclusive: the target token was either newly recorded or already carried.
    ``removed_opposite`` names the records that carried the opposite form the
    call took away; ``consolidated_from`` names the scattered same-atom
    records absorbed into the canonical one. Both carry file and line.
    """

    status: WriteStatus
    """The call-level status; ``ok`` carries the detail."""

    reason: str | None = None
    """The instruction for the failure statuses; ``None`` when ``ok``."""

    atom: str = ""
    """The package atom the call targeted, as given."""

    token: str = ""
    """The recorded token exactly as written."""

    added: bool = False
    """The target token was newly recorded for the atom."""

    already_present: bool = False
    """The atom already carried the target token."""

    removed_opposite: tuple[ConfigRecord, ...] = ()
    """The records that carried the opposite form, with file and line."""

    consolidated_from: tuple[ConsolidatedRecord, ...] = ()
    """The non-canonical records absorbed into the canonical one."""


# --- The license-token grammar --------------------------------------------------------

_LICENSE_TOKEN = re.compile(r"-?(?:@?[A-Za-z0-9][A-Za-z0-9._+-]*|\*)")
"""One license-configuration token — pure grammar.

A token is a license name (``GPL-2``, ``Apache-2.0``), a license group
(``@FREE``), or the accept-all wildcard (``*``), each with an optional ``-``
negation prefix (``-GPL-2``, ``-@FREE``, ``-*``). The grammar is deliberately
open on the license name: the authoritative check is the inventory (the
repositories' ``licenses/`` directories and ``license_groups`` definitions),
not a pattern — a name the grammar accepts but no repository carries is
refused ``license_not_found`` at the wiring layer, not here.
"""


def is_valid_license_token(token: str) -> bool:
    """Whether *token* matches the license-token grammar (design decision 3)."""
    return _LICENSE_TOKEN.fullmatch(token) is not None


def opposite_token(token: str) -> str:
    """The negation of *token* — ``X`` ↔ ``-X`` — pure.

    The definite two-state rule turns on this: accepting ``X`` removes
    ``-X``, declining ``X`` records ``-X`` and removes ``X``.
    """
    return token[1:] if token.startswith("-") else f"-{token}"


def target_token(name: str, *, group: bool, accepting: bool) -> str:
    """The token a write records for *name* — pure.

    A group name carries the ``@`` prefix; an accepting write records the bare
    form and a declining write the negated one. ``*`` and ``-*`` pass through
    as the accept-all / decline-all tokens.
    """
    bare = f"@{name}" if group else name
    if accepting:
        return bare
    return opposite_token(bare)


# --- The input policy: the loader-grammar atom validator ------------------------------


def build_config_atom_validator() -> Callable[[str], bool]:
    """Bind the atom validator to the loader's ``Atom`` flags (trap 44).

    ``LicenseManager._read_user_config`` parses a configuration entry's atom
    with ``Atom(k, allow_wildcard=True, allow_repo=True)`` — the exact grammar
    a record has to pass. Unlike the keyword and masking families, the license
    family does **not** refuse the wildcards: ``*/*`` is the global lever and
    a first-class target, so the policy is the loader's grammar alone.
    Lock-free like its adapter counterparts, so callers under the module lock
    can judge input atoms without self-deadlocking.
    """
    from portage.dep import Atom

    def validate(atom: str) -> bool:
        try:
            Atom(atom, allow_wildcard=True, allow_repo=True, allow_build_id=True)
        except Exception as exc:
            warn_if_drift(exc, "portage_licenses.build_config_atom_validator/Atom")
            return False
        return True

    return validate


def judge_atom(atom: str, validate: Callable[[str], bool]) -> WriteStatus | None:
    """The call-level atom refusal for *atom*, or ``None`` when it may proceed — pure.

    The license family's only input refusal is the grammar: a malformed atom
    is ``invalid_atom``. The wildcards ``cat/*`` and ``*/*`` are valid targets
    here (trap 44), never a policy refusal. The validator is injected so this
    call site stays Portage-free.
    """
    if not validate(atom):
        return WriteStatus.INVALID_ATOM
    return None


def _invalid_atom_detail(atom: str) -> str:
    """The full-sentence refusal text for a malformed atom."""
    return (
        f"{atom!r} is not a valid package atom for the license configuration. "
        "Valid forms are the global wildcard */*, category/package, "
        "=category/package-version, operator forms such as >=category/package-version, "
        "and the category wildcard cat/*."
    )


# --- The write engine: pure logic over the scanned records ----------------------------

# The engine is a pure function of (atom, token, the injected validator, the
# configuration path) over the scanned records. Everything Portage-flavoured —
# the validator — arrives injected, so the unit suite exercises the real
# plan/surgery logic without a Portage import (the portage_sets decision-4
# pattern). The shared line scanner, plan, renderer, and writer come from
# mcp_gentoo.config_files.


@dataclass(frozen=True, slots=True)
class _WriteContext:
    """The injected inputs of one write call — everything the engine needs."""

    atom: str
    """The target atom, as given."""

    token: str
    """The token to record (bare or negated, license or group)."""

    config_path: str
    """The ``package.license`` path (directory form by now)."""

    records: tuple[ConfigRecord, ...]
    """The scanned records, in scan order."""

    plans: dict[str, _FilePlan] = field(default_factory=dict)
    """The per-file edit plans accumulated across the call."""


def _consolidated(record: ConfigRecord) -> ConsolidatedRecord:
    """The record's provenance as a consolidation source."""
    return ConsolidatedRecord(record.file, record.line_number, record.atom, record.tokens)


def apply_license_write(
    atom: str,
    token: str,
    *,
    validate: Callable[[str], bool],
    config_path: str,
) -> LicenseWriteResult:
    """One license write as pure logic over the scanned configuration.

    The definite two-state rule (design decision 3): every record for *atom*
    is merged into one canonical record in ``<config_path>/<category>`` — the
    tokens concatenate in scan order, the opposite of *token* is dropped, and
    *token* is appended when absent — so the atom ends in exactly one definite
    state for the license. Scattered same-atom records are absorbed and
    reported under ``consolidated_from``; the records that carried the
    opposite form are reported under ``removed_opposite``. A call that finds
    the atom already in its target state with no scattered records and no
    opposite anywhere is a no-op reported ``already_present`` — nothing is
    written.
    """
    verdict = judge_atom(atom, validate)
    if verdict is not None:
        return LicenseWriteResult(
            verdict,
            reason=_invalid_atom_detail(atom),
            atom=atom,
            token=token,
        )

    category = _category_of(atom)
    canonical = os.path.join(config_path, category)
    context = _WriteContext(
        atom=atom,
        token=token,
        config_path=config_path,
        records=scan_config(config_path).records,
        plans={},
    )

    exact = [record for record in context.records if record.atom == atom]
    canonical_records = [record for record in exact if record.file == canonical]
    source_records = [record for record in exact if record.file != canonical]

    # Merge the atom's tokens in scan order, dropping the opposite form.
    opposite = opposite_token(token)
    merged: list[str] = []
    for record in exact:
        for tok in record.tokens:
            if tok != opposite and tok not in merged:
                merged.append(tok)
    had_opposite = any(opposite in record.tokens for record in exact)
    target_present = any(token in record.tokens for record in exact)

    removed_opposite = tuple(record for record in exact if opposite in record.tokens)

    # The no-op: the canonical record already carries the target, the opposite
    # is nowhere, and there is nothing to consolidate — idempotent, no write.
    if target_present and not had_opposite and not source_records and len(canonical_records) <= 1:
        return LicenseWriteResult(
            WriteStatus.OK,
            atom=atom,
            token=token,
            added=False,
            already_present=True,
        )

    added = not target_present
    if not target_present:
        merged.append(token)

    consolidated: list[ConsolidatedRecord] = []
    for record in source_records:
        plan_for(context.plans, record.file).actions[record.line_number] = None
        consolidated.append(_consolidated(record))

    plan = plan_for(context.plans, canonical)
    if canonical_records:
        first = canonical_records[0]
        plan.actions[first.line_number] = _record_line(atom, merged, _comment_suffix(first.raw))
        for record in canonical_records[1:]:
            plan.actions[record.line_number] = None
            consolidated.append(_consolidated(record))
    else:
        comment = _comment_suffix(source_records[0].raw) if source_records else ""
        plan.appended.append(_record_line(atom, merged, comment))

    for path in sorted(context.plans):
        file_plan = context.plans[path]
        if file_plan.actions or file_plan.appended:
            _write_atomic(
                path, _render_file(file_plan.original, file_plan.actions, file_plan.appended)
            )
            logger.debug("wrote license configuration %s", path)

    return LicenseWriteResult(
        WriteStatus.OK,
        atom=atom,
        token=token,
        added=added,
        already_present=target_present,
        removed_opposite=removed_opposite,
        consolidated_from=tuple(consolidated),
    )


# --- The listing: the configured records, read-only -----------------------------------


class ListStatus(StrEnum):
    """The outcome of one listing call.

    ``ok`` carries the entries — possibly empty (an absent or empty
    configuration is a successful empty result, never an error).
    ``invalid_atom`` is the filter the grammar refuses.
    """

    OK = "ok"
    INVALID_ATOM = "invalid_atom"


@dataclass(frozen=True, slots=True)
class ConfiguredLicense:
    """One configured ``package.license`` record — the loader's view of one line."""

    atom: str
    """The atom as written."""

    tokens: tuple[str, ...]
    """The license tokens on the line, in order (bare and negated forms both)."""


@dataclass(frozen=True, slots=True)
class ConfiguredListResult:
    """The configured records a listing call reports.

    The entries carry the atom and its tokens; the file-and-line detail lives
    in the write tools' reports (the ``list_configured_keywords`` precedent).
    """

    status: ListStatus
    """The call-level status."""

    reason: str | None = None
    """The instruction for ``invalid_atom``; ``None`` when ``ok``."""

    entries: tuple[ConfiguredLicense, ...] = ()
    """The matching records, in scan order: files sorted, lines by number."""


def list_configured(atom: str | None = None) -> ConfiguredListResult:
    """The configured license records — the read entry (spec: ``list_configured_licenses``).

    Reports ``/etc/portage/package.license`` in both its forms, read-only: a
    single file is read as-is and never migrated, and nothing is consolidated
    or rewritten.

    The filter accepts the configuration-entry forms: omitted or ``*/*`` lists
    everything, ``cat/*`` the category's records, an exact atom its records.
    """
    validate = build_config_atom_validator()
    records = tuple(
        record for record in scan_config(default_license_path()).records if validate(record.atom)
    )
    if atom is None:
        return ConfiguredListResult(ListStatus.OK, entries=_shape_configured(records))
    category = atom.lstrip("=<>~").split("/", 1)[0] if "/*" in atom else None
    if category == "*":
        return ConfiguredListResult(ListStatus.OK, entries=_shape_configured(records))
    if category is not None:
        return ConfiguredListResult(
            ListStatus.OK,
            entries=_shape_configured(r for r in records if _category_of(r.atom) == category),
        )
    if not validate(atom):
        return ConfiguredListResult(
            ListStatus.INVALID_ATOM,
            reason=(
                f"{atom!r} is not a valid atom for the license-configuration "
                "filter. Valid forms are category/package, =category/package-version, "
                "operator forms such as >=category/package-version, and the "
                "category/global wildcards cat/* and */*."
            ),
        )
    return ConfiguredListResult(
        ListStatus.OK,
        entries=_shape_configured(r for r in records if r.atom == atom),
    )


def _shape_configured(records: Iterable[ConfigRecord]) -> tuple[ConfiguredLicense, ...]:
    """Shape scanned records into the configured-license entries — pure."""
    return tuple(ConfiguredLicense(record.atom, tuple(record.tokens)) for record in records)


# --- Repository discovery: the license inventory and the group sources ----------------


def scan_license_names(locations: Sequence[str]) -> frozenset[str]:
    """The merge of every repository's ``licenses/`` directory — pure.

    Each configured repository contributes the names of the regular files in
    its ``licenses/`` directory; a repository without one (or with an unreadable
    one) contributes nothing, never an error. The union is the host's license
    inventory (trap 47).
    """
    names: set[str] = set()
    for location in locations:
        license_dir = os.path.join(location, "licenses")
        try:
            entries = os.scandir(license_dir)
        except OSError:
            continue
        with entries:
            for entry in entries:
                try:
                    if entry.is_file():
                        names.add(entry.name)
                except OSError:
                    continue
    return frozenset(names)


def _repository_locations(settings: Any) -> tuple[str, ...]:
    """The configured repositories' locations, in configuration order — wiring.

    Reads ``settings.repositories`` (the ``RepoConfigLoader``) defensively: a
    repository without a ``location`` is skipped, and a loader that cannot be
    iterated yields no locations rather than failing the call.
    """
    locations: list[str] = []
    try:
        loader = settings.repositories
        for repo in loader:
            location = getattr(repo, "location", None)
            if location:
                locations.append(str(location))
    except Exception as exc:
        warn_if_drift(exc, "portage_licenses._repository_locations")
    return tuple(locations)


def _main_repository_name(settings: Any) -> str | None:
    """The main repository's name (gentoo), or ``None`` — wiring."""
    try:
        main = settings.repositories.mainRepo()
        return str(main.name) if main is not None else None
    except Exception as exc:
        warn_if_drift(exc, "portage_licenses._main_repository_name")
        return None


# --- The acceptance status: Portage's algebra over the inventory -----------------------


def accepted_licenses(inventory: frozenset[str], accept_tokens: Sequence[str]) -> frozenset[str]:
    """The accepted subset of *inventory* under *accept_tokens* — pure (trap 45).

    Portage's own accept algebra (``get_pruned_accept_license``), with the
    inventory materialising ``*``: ``*`` accepts every inventory license, ``-*``
    clears the set, ``-X`` discards one, a bare ``X`` is accepted when the
    inventory carries it. Tokens are processed in order, so ``* -MIT`` and
    ``-MIT *`` resolve the way Portage resolves them.
    """
    accepted: set[str] = set()
    for token in accept_tokens:
        if token == "*":
            accepted.update(inventory)
        elif token == "-*":
            accepted.clear()
        elif token[:1] == "-":
            accepted.discard(token[1:])
        elif token in inventory:
            accepted.add(token)
    return frozenset(accepted)


@dataclass(frozen=True, slots=True)
class LicenseStatus:
    """One inventory license and its host-level acceptance."""

    name: str
    """The license name, as the repositories record it."""

    status: AcceptanceStatus
    """``accepted`` or ``declined`` — the binary the tools expose."""


@dataclass(frozen=True, slots=True)
class LicenseInventory:
    """The full ``list_licenses`` result: every inventory license with its status."""

    licenses: tuple[LicenseStatus, ...]
    """Sorted by name; ``accepted`` first is not implied — the inventory order."""


def _license_manager(settings: Any) -> Any:
    """The settings snapshot's ``LicenseManager`` — wiring (trap 45, 46)."""
    return getattr(settings, "_license_manager", None)


def list_licenses() -> LicenseInventory:
    """Every license the repositories carry, with its host-level status.

    The inventory is the merge of the configured repositories' ``licenses/``
    directories; the status applies Portage's accept algebra (trap 45) over
    the effective accept list — ``settings._license_manager._accept_license``,
    the folded and group-expanded tuple Portage itself evaluates. A license
    the configuration never mentions reads ``declined`` (the undefined-as-
    declined rule, design decision 3). Read only: no configuration is touched.
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        locations = _repository_locations(settings)
        manager = _license_manager(settings)
        accept_tokens = tuple(getattr(manager, "_accept_license", ()) or ())
    inventory = scan_license_names(locations)
    accepted = accepted_licenses(inventory, accept_tokens)
    licenses = tuple(
        LicenseStatus(
            name=name,
            status=(AcceptanceStatus.ACCEPTED if name in accepted else AcceptanceStatus.DECLINED),
        )
        for name in sorted(inventory)
    )
    logger.debug("listed %s licenses", len(licenses))
    return LicenseInventory(licenses=licenses)


def _build_settings() -> Any:
    """Construct the Portage settings snapshot the reads are built on — wiring.

    The shape every adapter uses: the config root with the process environment,
    including the :data:`CONFIG_ROOT_ENV_VAR` seam so an isolated-root
    integration run redirects the repository enumeration and the user config
    the way it redirects every other Portage read. Returns an untyped
    ``portage.config``; the caller holds :data:`_PORTAGE_LOCK`.
    """
    import portage

    config_root = os.environ.get(CONFIG_ROOT_ENV_VAR, DEFAULT_CONFIG_ROOT)
    return portage.config(config_root=config_root, env=dict(os.environ))


# --- License groups: the merged view and the expansion --------------------------------


@dataclass(frozen=True, slots=True)
class GroupInfo:
    """One license group and its merged member tokens."""

    name: str
    """The group name, without the ``@`` prefix."""

    members: tuple[str, ...]
    """The member tokens as defined (licenses and nested ``@GROUP`` references)."""


@dataclass(frozen=True, slots=True)
class GroupInventory:
    """The full ``list_license_groups`` result."""

    groups: tuple[GroupInfo, ...]
    """Sorted by name."""


@dataclass(frozen=True, slots=True)
class ShowGroupResult:
    """The ``show_license_group`` result: the raw members and the expansion.

    A not-found result carries the status, the instruction, and the name; the
    ``members`` and ``licenses`` lists are empty. An ``ok`` result carries the
    raw member tokens as the repositories define them and the fully expanded
    concrete-license list (nested groups resolved).
    """

    status: ShowStatus
    """The call-level status."""

    reason: str | None = None
    """The instruction for ``group_not_found``; ``None`` when ``ok``."""

    name: str = ""
    """The group name, without the ``@`` prefix."""

    members: tuple[str, ...] = ()
    """The raw member tokens as the repositories define them."""

    licenses: tuple[str, ...] = ()
    """The fully expanded concrete-license list (nested groups resolved)."""


def _merged_groups(settings: Any) -> dict[str, tuple[str, ...]]:
    """The merged license-group view — wiring (trap 46).

    Reads ``LicenseManager._license_groups`` — Portage's own merge of every
    repository's ``profiles/license_groups`` plus the user config — so the
    reported composition matches what Portage would expand. A settings snapshot
    without a license manager yields an empty view rather than failing.
    """
    manager = _license_manager(settings)
    raw = getattr(manager, "_license_groups", None) or {}
    return {str(name): tuple(str(m) for m in members) for name, members in raw.items()}


def list_license_groups() -> GroupInventory:
    """Every license group the repositories define, with its merged members.

    The merge is Portage's own (``LicenseManager._license_groups``): same-named
    groups across repositories and the user config union their members (trap
    46). Read only.
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        groups = _merged_groups(settings)
    infos = tuple(GroupInfo(name=name, members=members) for name, members in sorted(groups.items()))
    logger.debug("listed %s license groups", len(infos))
    return GroupInventory(groups=infos)


def show_license_group(name: str) -> ShowGroupResult:
    """One group's raw members and its fully expanded license list — wiring.

    The expansion is Portage's own (``LicenseManager.expandLicenseTokens``,
    trap 46): nested ``@GROUP`` references resolve with the circular-reference
    guard, and an undefined nested group is kept as a bare token. A name no
    repository defines reports ``group_not_found`` with the instruction. Read
    only.
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        manager = _license_manager(settings)
        groups = _merged_groups(settings)
        members = groups.get(name)
        if members is None:
            return ShowGroupResult(
                ShowStatus.GROUP_NOT_FOUND, reason=_group_not_found_detail(name), name=name
            )
        try:
            expanded = tuple(str(t) for t in manager.expandLicenseTokens([f"@{name}"]))
        except Exception as exc:
            warn_if_drift(exc, "portage_licenses.show_license_group/expandLicenseTokens")
            expanded = ()
    return ShowGroupResult(ShowStatus.OK, name=name, members=members, licenses=expanded)


# --- License text: the base repository first, then the overlays ------------------------


@dataclass(frozen=True, slots=True)
class ShowLicenseResult:
    """The ``show_license`` result: one license's text and its source.

    A not-found result carries the status and the instruction; ``text`` and
    ``repository`` are ``None``. An ``ok`` result carries the license text,
    exactly as the repository's ``licenses/`` file carries it, and the
    repository it was read from.
    """

    status: ShowStatus
    """The call-level status."""

    reason: str | None = None
    """The instruction for ``license_not_found``; ``None`` when ``ok``."""

    name: str = ""
    """The license name."""

    text: str | None = None
    """The license text; ``None`` when not found."""

    repository: str | None = None
    """The repository the text was read from; ``None`` when not found."""


def _license_sources(locations: Sequence[str], names: Sequence[str]) -> dict[str, str]:
    """Map each of *names* to the first repository path carrying it — pure.

    *locations* is in precedence order (the base repository first); the first
    location whose ``licenses/`` directory carries *name* wins (design decision
    8, trap 47).
    """
    sources: dict[str, str] = {}
    for name in names:
        for location in locations:
            candidate = os.path.join(location, "licenses", name)
            if os.path.isfile(candidate):
                sources[name] = candidate
                break
    return sources


def _read_license_text(name: str, *, locations: Sequence[str]) -> tuple[str, str] | None:
    """One license's ``(text, repository)``, base repository first — pure.

    *locations* is the repository precedence order (the base repository first,
    then the overlays in configuration order); the first that carries *name*
    wins. Returns ``None`` when no repository carries *name* or its file cannot
    be read. Read only.
    """
    sources = _license_sources(locations, [name])
    path = sources.get(name)
    if path is None:
        return None
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return None
    repository = os.path.basename(os.path.dirname(os.path.dirname(path)))
    return text, repository


def _repository_precedence(settings: Any) -> tuple[str, ...]:
    """The repository locations in ``show_license`` precedence order — wiring.

    The main repository (gentoo) first, then the overlays in configuration
    order (design decision 8, trap 47). A repository without a ``location`` is
    skipped; a loader that cannot be iterated yields the empty tuple rather
    than failing the call.
    """
    main_name = _main_repository_name(settings)
    try:
        repos = list(settings.repositories)
    except Exception as exc:
        warn_if_drift(exc, "portage_licenses._repository_precedence")
        return ()
    main_location: str | None = None
    overlays: list[str] = []
    for repo in repos:
        location = getattr(repo, "location", None)
        if not location:
            continue
        if main_name is not None and str(getattr(repo, "name", "")) == main_name:
            main_location = str(location)
        else:
            overlays.append(str(location))
    # The base repository first, then the overlays in configuration order.
    return ((main_location,) if main_location else ()) + tuple(overlays)


def resolve_license_text(name: str) -> ShowLicenseResult:
    """The ``show_license`` entry: resolve the precedence, then read the text.

    Resolves the repository precedence (the main repository first, then the
    overlays in configuration order — trap 47) and reads the license's text
    from the first repository that carries it. A name no repository carries
    reports ``license_not_found`` with the instruction. Read only.
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        precedence = _repository_precedence(settings)
    found = _read_license_text(name, locations=precedence)
    if found is None:
        return ShowLicenseResult(
            ShowStatus.LICENSE_NOT_FOUND, reason=_license_not_found_detail(name), name=name
        )
    text, repository = found
    return ShowLicenseResult(ShowStatus.OK, name=name, text=text, repository=repository)


# --- The write entries: validation, migration, then the pure engine --------------------


def _license_not_found_detail(name: str) -> str:
    """The full-sentence refusal for a license no repository carries."""
    return (
        f"The license {name!r} is not carried by any configured repository's "
        "licenses/ directory, so it cannot be recorded. Call list_licenses to "
        "see the licenses the host knows, or sync the repositories if the "
        "license is expected to be there."
    )


def _group_not_found_detail(name: str) -> str:
    """The full-sentence refusal for a group no repository defines."""
    return (
        f"The license group {name!r} is not defined by any configured "
        "repository's license_groups, so it cannot be recorded. Call "
        "list_license_groups to see the groups the host knows."
    )


def _write_entry(name: str, atom: str, *, group: bool, accepting: bool) -> LicenseWriteResult:
    """The shared write entry: refusals first, then one lock hold for migrate+write.

    The pipeline per design decision 11: the atom grammar, then the name
    against the discovered inventory (the repositories' ``licenses/``
    directories for a license, the merged ``license_groups`` for a group),
    then the file-to-directory migration — with the license family's wildcard
    seam, so a ``*/*`` or ``cat/*`` record migrates into its category file
    instead of gating the call — and finally the pure engine. Under the lock
    throughout: one settings snapshot backs the validation and the write.
    """
    token = target_token(name, group=group, accepting=accepting)
    with _PORTAGE_LOCK:
        settings = _build_settings()
        validate = build_config_atom_validator()
        verdict = judge_atom(atom, validate)
        if verdict is not None:
            return LicenseWriteResult(
                verdict, reason=_invalid_atom_detail(atom), atom=atom, token=token
            )
        if group:
            if name not in _merged_groups(settings):
                return LicenseWriteResult(
                    WriteStatus.GROUP_NOT_FOUND,
                    reason=_group_not_found_detail(name),
                    atom=atom,
                    token=token,
                )
        else:
            inventory = scan_license_names(_repository_locations(settings))
            if name not in inventory:
                return LicenseWriteResult(
                    WriteStatus.LICENSE_NOT_FOUND,
                    reason=_license_not_found_detail(name),
                    atom=atom,
                    token=token,
                )
        config_path = default_license_path()
        # allow_wildcards=True: the license family's seam — a */* or cat/*
        # record is a first-class target, so the migration never gates on it.
        ensure_directory_form(
            config_path, validate, write_atomic=_write_atomic, allow_wildcards=True
        )
        return apply_license_write(atom, token, validate=validate, config_path=config_path)


def accept_license(name: str, atom: str = "*/*") -> LicenseWriteResult:
    """Record a license as accepted for *atom* (spec: ``accept_license``).

    The bare token is written and any negated form for the same atom removed —
    the definite accepted state (design decision 3). *atom* defaults to the
    global ``*/*``; a per-package atom configures one package.
    """
    return _write_entry(name, atom, group=False, accepting=True)


def decline_license(name: str, atom: str = "*/*") -> LicenseWriteResult:
    """Record a license as declined for *atom* (spec: ``decline_license``).

    The negated token is written and any accepted form for the same atom
    removed — the definite declined state. *atom* defaults to ``*/*``.
    """
    return _write_entry(name, atom, group=False, accepting=False)


def accept_license_group(name: str, atom: str = "*/*") -> LicenseWriteResult:
    """Record a license group as accepted for *atom* (spec: ``accept_license_group``).

    The ``@``-prefixed token is written unexpanded — Portage expands it at
    read time — and any negated form for the same atom removed.
    """
    return _write_entry(name, atom, group=True, accepting=True)


def decline_license_group(name: str, atom: str = "*/*") -> LicenseWriteResult:
    """Record a license group as declined for *atom* (spec: ``decline_license_group``).

    The ``-@``-prefixed token is written and any accepted form for the same
    atom removed.
    """
    return _write_entry(name, atom, group=True, accepting=False)
