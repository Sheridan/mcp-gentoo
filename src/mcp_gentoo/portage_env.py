"""The env-configuration adapter (capability: ``package-env``).

The Portage-facing half of the ``package-env`` tools: the host's per-package
environment overrides — the atom→env-name records in ``/etc/portage/package.env``
and the env files they reference under ``/etc/portage/env``. Per
ADR 0028 this is the only module that writes those paths; the read paths
(``list_configured_envs``, ``inspect_env``) and the ``inspect_package`` env
facts are pure scans over the same records.

The family rides the shared ``config_files.py`` machinery — the loader-view
scanner with file+line provenance, the injected-validator input judge, the
crash-safe file→directory migration, and the atomic tempfile + ``os.replace``
writer — so the file semantics cannot drift from the keyword and mask families.
The one fact that shapes the read side is trap 62: ``grabdict_package`` merges
a same-atom record across every file that names it, and ``package.env``'s
loader keeps USE-bracket atoms (``allow_use`` defaults True), which the write
side refuses because per-package env carries no USE support.

The ``portage`` import is deliberately lazy — inside the validator binding and
the env matcher — so the module imports clean and the pure core is unit-testable
without Gentoo (the ``portage_sets`` decision-4 pattern). Every Portage call
runs under the process-wide ``_PORTAGE_LOCK`` (ADR 0003; trap 7).
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from mcp_gentoo.config_files import (
    CONFIG_ROOT_ENV_VAR,
    DEFAULT_CONFIG_ROOT,
    ConfigRecord,
    ConsolidatedRecord,
    InputRefusal,
    MigrationBlock,
    _category_of,
    _comment_suffix,
    _config_files,
    _FilePlan,
    _record_line,
    _render_file,
    _write_atomic,
    ensure_directory_form,
    is_config_wildcard,
    judge_input_atom,
    plan_for,
    scan_config,
)
from mcp_gentoo.portage_compat import warn_if_drift
from mcp_gentoo.portage_read import _PORTAGE_LOCK

logger = logging.getLogger(__name__)

_PACKAGE_ENV_SUBPATH = os.path.join("etc", "portage", "package.env")
"""The ``package.env`` location under a config root (Portage's user config)."""

_ENV_DIR_SUBPATH = os.path.join("etc", "portage", "env")
"""The env-file directory under a config root; env names are relative to it."""


# --- The listing result: the read core's typed output -------------------------------


class ListStatus(StrEnum):
    """The outcome of one ``list_configured_envs`` call.

    ``ok`` carries the entries — possibly empty (an absent or empty
    configuration is a successful empty result, never an error).
    ``invalid_atom`` is the atom filter the grammar refuses.
    """

    OK = "ok"
    INVALID_ATOM = "invalid_atom"


@dataclass(frozen=True, slots=True)
class EnvFileEntry:
    """One env file under ``/etc/portage/env`` — the listing's file side."""

    name: str
    """The env name as referenced from ``package.env``, relative to the env dir."""

    path: str
    """The absolute path of the file under the env directory."""

    referenced_by: tuple[str, ...]
    """The atoms whose ``package.env`` records name this env, in scan order."""

    orphan: bool
    """No record references this env file (flagged, never deleted by a read)."""


@dataclass(frozen=True, slots=True)
class EnvRecordEntry:
    """One ``package.env`` record — the loader's view of one line."""

    atom: str
    """The atom as written."""

    envs: tuple[str, ...]
    """The env names the record assigns, in the order written."""

    file: str
    """The ``package.env`` file the record was read from."""

    line_number: int
    """The 1-based line number within that file."""

    dangling: bool
    """At least one named env file is absent from ``/etc/portage/env``."""


@dataclass(frozen=True, slots=True)
class EnvListResult:
    """Both sides of the env configuration a listing call reports.

    ``env_files`` is always the full directory listing — the atom filter narrows
    the ``records`` side only, because orphan and dangling status are facts about
    the whole configuration, not about a filtered view of it.
    """

    status: ListStatus
    """The call-level status."""

    reason: str | None = None
    """The instruction for ``invalid_atom``; ``None`` when ``ok``."""

    env_files: tuple[EnvFileEntry, ...] = ()
    """The env files under the env directory, in path order."""

    records: tuple[EnvRecordEntry, ...] = ()
    """The loader-valid ``package.env`` records, in scan order, after the filter."""


# --- The inspect result: the reverse lookup's typed output ---------------------------


class InspectStatus(StrEnum):
    """The outcome of one ``inspect_env`` call.

    ``ok`` carries the file status and the referencing atoms; ``not_found`` is
    the successful result for an env with no file under the env directory and no
    referencing record — a fact, never an error.
    """

    OK = "ok"
    NOT_FOUND = "not_found"


@dataclass(frozen=True, slots=True)
class EnvAtomReference:
    """One config atom referencing the inspected env — with its full env list."""

    atom: str
    """The atom as written in its ``package.env`` record."""

    envs: tuple[str, ...]
    """The atom's whole env list, for application-order context."""

    file: str
    """The ``package.env`` file the record was read from."""

    line_number: int
    """The 1-based line number within that file."""


@dataclass(frozen=True, slots=True)
class EnvInspectResult:
    """What ``inspect_env`` reports for one env name.

    ``file_exists`` is False for a dangling env (a record references it but the
    file is absent) as well as a not-found one; ``referencing`` carries the atoms
    in the former case and is empty in the latter.
    """

    status: InspectStatus
    """The call-level status."""

    reason: str | None = None
    """The explanation for ``not_found``; ``None`` when ``ok``."""

    env_name: str = ""
    """The env name the call asked about."""

    file_path: str = ""
    """The path the env name resolves to under the env directory."""

    file_exists: bool = False
    """Whether the env file is present under ``/etc/portage/env``."""

    referencing: tuple[EnvAtomReference, ...] = ()
    """The config atoms whose records name this env, in scan order."""


# --- The host paths ----------------------------------------------------------------


def default_package_env_path() -> str:
    """The host's ``package.env`` path under the configured config root."""
    config_root = os.environ.get(CONFIG_ROOT_ENV_VAR, DEFAULT_CONFIG_ROOT)
    return os.path.join(config_root, _PACKAGE_ENV_SUBPATH)


def default_env_dir() -> str:
    """The host's ``/etc/portage/env`` directory under the configured config root."""
    config_root = os.environ.get(CONFIG_ROOT_ENV_VAR, DEFAULT_CONFIG_ROOT)
    return os.path.join(config_root, _ENV_DIR_SUBPATH)


# --- The input policy: grammar minus USE brackets — validator injected --------------


def build_env_atom_validator() -> Callable[[str], bool]:
    """Bind the atom validator to the ``package.env`` loader grammar, less USE.

    The loader parses a record's atom with ``Atom(k, allow_wildcard=True,
    allow_repo=True, allow_build_id=True)`` and does not pass ``allow_use``, so
    its ``True`` default keeps USE-bracket atoms (trap 62). Per-package env
    carries no USE support — a ``cat/pkg[foo]`` record applies regardless of
    ``foo`` — so the validator refuses a bracketed atom the way ``package.use``
    does (design decision 11). Lock-free like its siblings, so callers under the
    module lock can judge input atoms without self-deadlocking.
    """
    from portage.dep import Atom

    def validate(atom: str) -> bool:
        try:
            parsed = Atom(atom, allow_wildcard=True, allow_repo=True, allow_build_id=True)
        except Exception as exc:
            warn_if_drift(exc, "portage_env.build_env_atom_validator/Atom")
            return False
        return not parsed.use

    return validate


def _env_record_valid(record: ConfigRecord, validate: Callable[[str], bool]) -> bool:
    """Whether the loader reads *record* as an env assignment — pure.

    A ``package.env`` line is a record when its atom passes the grammar; the
    remaining fields are the env names. A bare atom (no env name) is degenerate
    for env — there is nothing to apply — but the loader still reads it, so the
    listing reports it with an empty ``envs`` rather than hiding a line Portage
    sees. Free text that makes the atom invalid is not a record (the loader
    drops it), mirroring the mask family's ``_loader_valid``.
    """
    return validate(record.atom)


def _env_file_exists(env_dir: str, name: str) -> bool:
    """Whether env *name* resolves to a regular file under *env_dir* — pure."""
    return os.path.isfile(os.path.join(env_dir, name))


def _scan_env_files(env_dir: str) -> list[tuple[str, str]]:
    """The ``(name, path)`` of every env file under *env_dir*, in path order.

    Mirrors the loader's recursive file selection (hidden and ``~``-suffixed
    names skipped, VCS directories not descended) so the listing sees the env
    files Portage can reference. A missing directory yields no files.
    """
    if not os.path.isdir(env_dir):
        return []
    return [(os.path.relpath(path, env_dir), path) for path in _config_files(env_dir)]


def list_configured_envs(atom: str | None = None) -> EnvListResult:
    """The host's env configuration — the read entry (spec: ``list_configured_envs``).

    Reports both sides read-only: the env files under ``/etc/portage/env`` (each
    with the atoms referencing it and an orphan flag) and the ``package.env``
    records (each with its atom, env names, provenance, and a dangling flag when
    a named env file is absent). A single-file ``package.env`` is read as-is and
    never migrated; nothing is consolidated or rewritten.

    The filter accepts the configuration-entry forms: omitted or ``*/*`` lists
    every record, ``cat/*`` the category's records, an exact atom its records.
    Wildcard records the host already carries are listed like any other; a filter
    outside the grammar reports ``invalid_atom``. The ``env_files`` side is
    always full — orphan and dangling status are facts about the whole
    configuration.
    """
    validate = build_env_atom_validator()
    env_dir = default_env_dir()

    # The env-file side: a full recursive listing, cross-referenced with the
    # records to learn who references each file (and which are orphaned).
    env_files = _scan_env_files(env_dir)
    referenced_by: dict[str, list[str]] = {name: [] for name, _ in env_files}

    records_scan = scan_config(default_package_env_path()).records
    all_records = [record for record in records_scan if _env_record_valid(record, validate)]
    for record in all_records:
        for env_name in record.tokens:
            if env_name in referenced_by:
                referenced_by[env_name].append(record.atom)

    env_file_entries = tuple(
        EnvFileEntry(
            name=name,
            path=path,
            referenced_by=tuple(referenced_by[name]),
            orphan=not referenced_by[name],
        )
        for name, path in env_files
    )

    existing = {name for name, _ in env_files}
    record_entries = tuple(
        EnvRecordEntry(
            atom=record.atom,
            envs=tuple(record.tokens),
            file=record.file,
            line_number=record.line_number,
            dangling=any(env not in existing for env in record.tokens),
        )
        for record in all_records
    )

    if atom is None:
        return EnvListResult(ListStatus.OK, env_files=env_file_entries, records=record_entries)
    if is_config_wildcard(atom):
        category = atom.lstrip("=<>~").split("/", 1)[0]
        if category == "*":
            return EnvListResult(ListStatus.OK, env_files=env_file_entries, records=record_entries)
        return EnvListResult(
            ListStatus.OK,
            env_files=env_file_entries,
            records=tuple(e for e in record_entries if _category_of(e.atom) == category),
        )
    if not validate(atom):
        return EnvListResult(
            ListStatus.INVALID_ATOM,
            reason=(
                f"{atom!r} is not a valid atom for the env-configuration filter. "
                "Valid forms are category/package, =category/package-version, "
                "operator forms such as >=category/package-version, and the "
                "category/global wildcards cat/* and */*. USE-bracket atoms are "
                "not accepted."
            ),
        )
    return EnvListResult(
        ListStatus.OK,
        env_files=env_file_entries,
        records=tuple(e for e in record_entries if e.atom == atom),
    )


def inspect_env(name: str) -> EnvInspectResult:
    """The reverse lookup of one env — the read entry (spec: ``inspect_env``).

    Reports the env file's path under ``/etc/portage/env`` and whether it exists,
    plus every config atom referencing *name* — each with provenance and its full
    env list for application-order context. The env-file existence is judged
    against the loader's view of the directory (``_scan_env_files``), so a name
    that escapes the directory simply is not there. An env with no file and no
    referencing record is ``not_found`` — a successful result, never an error. A
    record references the env but the file is absent: a dangling env, reported
    ``ok`` with ``file_exists`` False. Read-only; nothing is migrated or written.
    """
    validate = build_env_atom_validator()
    env_dir = default_env_dir()
    existing = {env_name for env_name, _ in _scan_env_files(env_dir)}
    file_path = os.path.join(env_dir, name)
    file_exists = name in existing

    records_scan = scan_config(default_package_env_path()).records
    referencing = [
        record
        for record in records_scan
        if _env_record_valid(record, validate) and name in record.tokens
    ]

    if not file_exists and not referencing:
        return EnvInspectResult(
            status=InspectStatus.NOT_FOUND,
            reason=(
                f"no env file {name!r} under /etc/portage/env and no package.env "
                "record references it"
            ),
            env_name=name,
            file_path=file_path,
            file_exists=False,
        )

    return EnvInspectResult(
        status=InspectStatus.OK,
        env_name=name,
        file_path=file_path,
        file_exists=file_exists,
        referencing=tuple(
            EnvAtomReference(
                atom=record.atom,
                envs=tuple(record.tokens),
                file=record.file,
                line_number=record.line_number,
            )
            for record in referencing
        ),
    )


def search_records(pattern: re.Pattern[str] | None) -> tuple[EnvRecordEntry, ...]:
    """The ``package.env`` records whose atom or any env name matches *pattern*.

    The env scope of ``search_packages``: a pure, read-only scan over the
    configuration. A record matches when the pattern searches its atom or any of
    its env names; ``None`` matches every loader-valid record. Wildcard records
    the host already carries match like any other, and atoms are reported as
    written — never expanded into the tree.
    """
    validate = build_env_atom_validator()
    existing = {name for name, _ in _scan_env_files(default_env_dir())}
    matches: list[EnvRecordEntry] = []
    for record in scan_config(default_package_env_path()).records:
        if not _env_record_valid(record, validate):
            continue
        if pattern is not None and not (
            pattern.search(record.atom) or any(pattern.search(env) for env in record.tokens)
        ):
            continue
        matches.append(
            EnvRecordEntry(
                atom=record.atom,
                envs=tuple(record.tokens),
                file=record.file,
                line_number=record.line_number,
                dangling=any(env not in existing for env in record.tokens),
            )
        )
    return tuple(matches)


# --- The per-version env facts: inspect_package's envs field -------------------------


def _grouped_env_names(
    records: Sequence[ConfigRecord], validate: Callable[[str], bool]
) -> tuple[dict[str, tuple[str, ...]], tuple[str, ...]]:
    """Group loader-valid records by atom with the loader's cross-file merge — pure.

    ``grabdict_package`` merges a same-atom record across every file that names
    it (trap 62): the env names concatenate in scan order. The scanner already
    returns records file-sorted then line-numbered, so iterating them in order
    *is* scan-file order; this mirrors the merge and dedupes each atom's env
    names keeping order, so a multi-file duplicate is not a second application.
    The global ``*/*`` record is separated out: the loader pops it into the
    global conf and never makes it a matcher key (trap 62), so the scan is the
    only source for its env names. Returns ``(cpdict, global_envs)`` — the
    non-global atoms mapped to their merged env names, and the ``*/*`` env
    names in scan order. Records whose atom the loader grammar refuses are not
    records (the loader drops them) and are left out, mirroring the read side.
    """
    cpdict: dict[str, list[str]] = {}
    global_envs: list[str] = []
    for record in records:
        if not validate(record.atom):
            continue
        if _category_of(record.atom) == "*":
            bucket = global_envs
        else:
            bucket = cpdict.setdefault(record.atom, [])
        for env in record.tokens:
            if env not in bucket:
                bucket.append(env)
    return (
        {atom: tuple(envs) for atom, envs in cpdict.items()},
        tuple(global_envs),
    )


def _flatten_matching_envs(
    global_envs: Sequence[str], groups: Sequence[Sequence[str]]
) -> tuple[str, ...]:
    """The cumulative env list — pure: the ``*/*`` envs first, then the matched
    groups least-to-most specific, deduped keeping order.

    ``ordered_by_atom_specificity`` returns the matching records' env-name groups
    least-to-most specific (trap 33), so the ``*/*`` envs (the least specific of
    all, recovered from the scan) go first and the result reads like the
    configuration applies: broad grants first, pins last. A repeated env name —
    a multi-file merge duplicate, or a global and a per-package record naming the
    same file — is reported once, never as a second application.
    """
    ordered: list[str] = list(global_envs)
    for group in groups:
        ordered.extend(group)
    seen: set[str] = set()
    out: list[str] = []
    for env in ordered:
        if env not in seen:
            seen.add(env)
            out.append(env)
    return tuple(out)


def env_facts_for_version(cpv: str, slot: str, repository: str | None) -> tuple[str, ...]:
    """The env files that apply to one version — ``inspect_package``'s ``envs``.

    The record source is the adapter's own ``package.env`` scan, not
    ``settings._penvdict`` (private, and it has popped ``*/*`` into the global
    conf — trap 62). The scanned records are grouped by atom with the loader's
    cross-file merge (:func:`_grouped_env_names`), then a version's ``cp`` is
    matched with Portage's own ``ordered_by_atom_specificity`` (compat-gated,
    trap 33) over a ``_pkg_str`` — so the atom matching cannot drift from the
    engine on pinned, repository, slot, and build-id forms. The ``*/*`` env names
    are prepended and the whole list deduped keeping order
    (:func:`_flatten_matching_envs`): the result is the cumulative application
    order, least-to-most specific — the order ``setcpv`` sources the env files
    in. Read-only; the caller holds ``_PORTAGE_LOCK`` (the ``inspect_package``
    path does), and the lazy imports keep the module Portage-free at import time.
    """
    from portage.dep import Atom
    from portage.package.ebuild._config.helper import ordered_by_atom_specificity
    from portage.versions import _pkg_str

    cpdict, global_envs = _grouped_env_names(
        scan_config(default_package_env_path()).records, build_env_atom_validator()
    )
    pkg = _pkg_str(cpv, slot=slot, repo=repository)
    atom_cpdict = {
        Atom(atom, allow_wildcard=True, allow_repo=True, allow_build_id=True): envs
        for atom, envs in cpdict.items()
    }
    groups = ordered_by_atom_specificity(atom_cpdict, pkg) if atom_cpdict else []
    return _flatten_matching_envs(global_envs, groups)


# --- The write vocabulary: status, rejection, results ------------------------------


class WriteStatus(StrEnum):
    """The call-level outcome of one env write invocation.

    ``ok`` carries the per-package ``applied``/``rejected`` detail; the failure
    statuses short-circuit the whole call — an empty parameter or an unsafe env
    name, or wildcard records blocking the migration — with a reason instructing
    the caller.
    """

    OK = "ok"
    EMPTY_PARAMETER = "empty_parameter"
    INVALID_ENV_NAME = "invalid_env_name"
    MIGRATION_BLOCKED_BY_WILDCARDS = "migration_blocked_by_wildcards"


class Rejection(StrEnum):
    """Why one package of a batch was not applied.

    ``invalid_atom`` is the grammar refusal (including a USE-bracket atom, which
    per-package env carries no support for), ``category_wildcard_unsupported``
    the policy refusal of ``cat/*`` and ``*/*`` input. There is no
    ``not_found``: a removal of an env the records do not carry is an
    idempotent no-op, not a refusal.
    """

    INVALID_ATOM = "invalid_atom"
    CATEGORY_WILDCARD_UNSUPPORTED = "category_wildcard_unsupported"


@dataclass(frozen=True, slots=True)
class AppliedEnvPackage:
    """What one package's env write did — the per-package ``applied`` detail."""

    atom: str
    """The package atom the call targeted, as given."""

    added: bool = False
    """Add: at least one new env name was assigned to the atom."""

    already_present: bool = False
    """Add: every named env was already on the atom — nothing new was assigned."""

    removed_envs: tuple[str, ...] = ()
    """Remove: the env names detached from the atom by this call."""

    record_removed: bool = False
    """Remove: the atom's record was deleted because its env list emptied."""

    consolidated_from: tuple[ConsolidatedRecord, ...] = ()
    """The scattered records absorbed into the canonical one, with provenance."""


@dataclass(frozen=True, slots=True)
class RejectedEnvPackage:
    """Why one package of a batch was not applied — the per-package ``rejected``."""

    atom: str
    """The package atom the call targeted, as given."""

    reason: Rejection
    """The refusal status the handler shapes into its reason text."""

    detail: str = ""
    """The full-sentence reason: what happened, what to do."""


@dataclass(frozen=True, slots=True)
class EnvWriteResult:
    """The outcome of one env write: call-level status plus per-package detail.

    ``created_env_files`` (add) and ``deleted_env_files`` (remove) are
    call-level: env names are one list shared across the call, and orphan
    deletion is a whole-configuration fact, so neither belongs to a single
    package.
    """

    status: WriteStatus
    """The call-level status; ``ok`` carries the per-package lists."""

    reason: str | None = None
    """The instruction for the failure statuses; ``None`` when ``ok``."""

    applied: tuple[AppliedEnvPackage, ...] = ()
    """The packages the call applied, in request order."""

    rejected: tuple[RejectedEnvPackage, ...] = ()
    """The packages it refused, each with its rejection."""

    created_env_files: tuple[str, ...] = ()
    """Add: env files created empty because they were absent, in env order."""

    deleted_env_files: tuple[str, ...] = ()
    """Remove: env files deleted because this call orphaned them, by path."""


# --- The write input policy: env names and atoms — pure ----------------------------


def validate_env_name(name: str) -> bool:
    """Whether *name* is a safe relative env reference under the env dir — pure.

    Unsafe: empty or whitespace-only, containing any whitespace (the loader is
    whitespace-delimited, so a space would split the record), an absolute path
    (it would escape the env dir), or a ``..`` component (traversal). A safe
    name is relative to the env dir, subdirectories allowed.
    """
    if not name or name != name.strip() or any(char.isspace() for char in name):
        return False
    if os.path.isabs(name):
        return False
    return ".." not in name.replace("\\", "/").split("/")


def first_unsafe_env_name(envs: Sequence[str]) -> str | None:
    """The first unsafe env name in *envs*, or ``None`` when all are safe — pure."""
    return next((name for name in envs if not validate_env_name(name)), None)


def judge_env_atom(atom: str, validate: Callable[[str], bool]) -> Rejection | None:
    """The per-package refusal for *atom*, or ``None`` when it may proceed — pure.

    Wraps the shared judge: the wildcard refusal maps to
    ``category_wildcard_unsupported``, the grammar refusal (which the env
    validator sharpens to also refuse a USE-bracket atom) to ``invalid_atom``.
    """
    refusal = judge_input_atom(atom, validate)
    if refusal is None:
        return None
    if refusal is InputRefusal.CATEGORY_WILDCARD_UNSUPPORTED:
        return Rejection.CATEGORY_WILDCARD_UNSUPPORTED
    return Rejection.INVALID_ATOM


def _refusal_detail(atom: str, verdict: Rejection) -> str:
    """The full-sentence refusal text for a judged atom."""
    if verdict is Rejection.CATEGORY_WILDCARD_UNSUPPORTED:
        return (
            f"Setting env for a whole category ({atom!r}) is not supported. "
            "Call the tool once per package instead."
        )
    return (
        f"{atom!r} is not a valid package atom for the env configuration. "
        "Valid forms are category/package, =category/package-version, and "
        "operator forms such as >=category/package-version; USE-bracket atoms "
        "are not accepted."
    )


def _existing_envs(records: Sequence[ConfigRecord]) -> list[str]:
    """The ordered union of the records' env names, duplicates collapsed — pure."""
    out: list[str] = []
    for record in records:
        for env in record.tokens:
            if env not in out:
                out.append(env)
    return out


def _drop(context: dict[str, _FilePlan], record: ConfigRecord) -> None:
    """Delete one record's line from its file's plan."""
    plan_for(context, record.file).actions[record.line_number] = None


def _consolidated(record: ConfigRecord) -> ConsolidatedRecord:
    """The record's provenance as a consolidation source."""
    return ConsolidatedRecord(record.file, record.line_number, record.atom, record.tokens)


def _call_refusal(
    packages: Sequence[str], envs: Sequence[str] | None, *, adding: bool
) -> EnvWriteResult | None:
    """The call-level refusal, judged before any filesystem access — pure.

    A call that will change nothing must not migrate anything either: empty
    packages, an empty ``envs`` for ``add`` (an explicit empty list for
    ``remove``, whose ``None`` means "detach every env"), and an unsafe env
    name all short-circuit here.
    """
    if not packages:
        return EnvWriteResult(
            WriteStatus.EMPTY_PARAMETER,
            reason="The packages parameter is empty; call the tool with at least one package.",
        )
    if adding:
        if not envs:
            return EnvWriteResult(
                WriteStatus.EMPTY_PARAMETER,
                reason="The envs parameter is empty; assign at least one env name.",
            )
    elif envs is not None and not envs:
        return EnvWriteResult(
            WriteStatus.EMPTY_PARAMETER,
            reason=(
                "The envs parameter is an empty list; omit it to detach every "
                "env, or name the env(s) to remove."
            ),
        )
    if envs:
        unsafe = first_unsafe_env_name(envs)
        if unsafe is not None:
            return EnvWriteResult(
                WriteStatus.INVALID_ENV_NAME,
                reason=(
                    f"The env name {unsafe!r} is not a safe relative path under "
                    "/etc/portage/env: whitespace, absolute paths, and '..' "
                    "components are refused. The call changed nothing."
                ),
            )
    return None


def _plan_add(
    plans: dict[str, _FilePlan],
    pkg: str,
    category: str,
    exact: list[ConfigRecord],
    envs: Sequence[str],
    package_env_path: str,
) -> AppliedEnvPackage:
    """Plan one package's add: merge the env names into one canonical record — pure.

    New env names append to the atom's existing list (the application order);
    an env already present is not added twice. Scattered records for the atom
    consolidate into the canonical ``<category>`` file, reported under
    ``consolidated_from``. A no-op when every env is present and nothing is
    scattered.
    """
    existing = _existing_envs(exact)
    new = [env for env in envs if env not in existing]
    final = existing + new
    canonical = os.path.join(package_env_path, category)
    canonical_records = [record for record in exact if record.file == canonical]
    source_records = [record for record in exact if record.file != canonical]
    if not new and not source_records and len(canonical_records) <= 1:
        return AppliedEnvPackage(atom=pkg, already_present=True)

    consolidated: list[ConsolidatedRecord] = []
    plan = plan_for(plans, canonical)
    if canonical_records:
        first = canonical_records[0]
        plan.actions[first.line_number] = _record_line(pkg, final, _comment_suffix(first.raw))
        others = [record for record in exact if record is not first]
    else:
        comment = _comment_suffix(source_records[0].raw) if source_records else ""
        plan.appended.append(_record_line(pkg, final, comment))
        others = exact
    for record in others:
        _drop(plans, record)
        consolidated.append(_consolidated(record))
    return AppliedEnvPackage(
        atom=pkg, added=bool(new), already_present=not new, consolidated_from=tuple(consolidated)
    )


def _plan_remove(
    plans: dict[str, _FilePlan],
    pkg: str,
    category: str,
    exact: list[ConfigRecord],
    envs: Sequence[str] | None,
    package_env_path: str,
) -> tuple[AppliedEnvPackage, list[str]]:
    """Plan one package's remove; returns the outcome and the surviving envs — pure.

    The named envs (or every env when ``envs`` is None) are detached from the
    atom's records. A removal of an env the records do not carry is an
    idempotent no-op — never a ``not_found``. When the atom's env list empties,
    its records are deleted; when envs survive, the atom consolidates into one
    canonical record carrying them. The second element feeds the call-level
    orphan computation.
    """
    current = _existing_envs(exact)
    to_remove = set(envs) if envs else set(current)
    removed = [env for env in current if env in to_remove]
    if not exact or not removed:
        return AppliedEnvPackage(atom=pkg), current
    final = [env for env in current if env not in to_remove]
    consolidated: list[ConsolidatedRecord] = []
    if final:
        canonical = os.path.join(package_env_path, category)
        canonical_records = [record for record in exact if record.file == canonical]
        plan = plan_for(plans, canonical)
        if canonical_records:
            first = canonical_records[0]
            plan.actions[first.line_number] = _record_line(pkg, final, _comment_suffix(first.raw))
            others = [record for record in exact if record is not first]
        else:
            plan.appended.append(_record_line(pkg, final, _comment_suffix(exact[0].raw)))
            others = exact
        for record in others:
            _drop(plans, record)
            consolidated.append(_consolidated(record))
        return (
            AppliedEnvPackage(
                atom=pkg, removed_envs=tuple(removed), consolidated_from=tuple(consolidated)
            ),
            final,
        )
    for record in exact:
        _drop(plans, record)
    return AppliedEnvPackage(atom=pkg, removed_envs=tuple(removed), record_removed=True), final


def _create_missing_env_files(envs: Sequence[str], env_dir: str) -> tuple[str, ...]:
    """Create each named env file that is absent, empty; returns the created names.

    An existing file is never touched — its content is the operator's. The
    atomic writer creates the parent directories and the 0644 file.
    """
    created: list[str] = []
    for name in envs:
        path = os.path.join(env_dir, name)
        if os.path.exists(path):
            continue
        _write_atomic(path, "")
        created.append(name)
    return tuple(created)


def _delete_orphan_env_files(
    records: Sequence[ConfigRecord],
    final_by_target: dict[str, list[str]],
    removed_env_names: set[str],
    env_dir: str,
) -> tuple[str, ...]:
    """Delete the env files this removal orphaned; returns their paths.

    An env file is orphaned by the call only when an env name it carried was
    detached and no record — the target's surviving envs, every other atom's
    record, and the hand-written wildcards alike — references it any more. A
    file already orphaned before the call is never touched. Deletion is
    confined to a regular file whose real path stays under the env dir (no
    symlink escape).
    """
    referenced: set[str] = set()
    for record in records:
        if record.atom in final_by_target:
            referenced.update(final_by_target[record.atom])
        else:
            referenced.update(record.tokens)
    orphans = sorted(removed_env_names - referenced)
    env_real = os.path.realpath(env_dir)
    deleted: list[str] = []
    for name in orphans:
        path = os.path.join(env_dir, name)
        if not os.path.isfile(path):
            continue
        if not os.path.realpath(path).startswith(env_real + os.sep):
            continue  # a symlink escape — never delete
        os.unlink(path)
        deleted.append(path)
    return tuple(deleted)


def _migration_blocked(block: MigrationBlock) -> EnvWriteResult:
    """The call-level blocking result, in the family's voice."""
    listing = "; ".join(f"line {number}: {raw!r}" for number, raw in block.offending)
    return EnvWriteResult(
        WriteStatus.MIGRATION_BLOCKED_BY_WILDCARDS,
        reason=(
            f"The package.env configuration at {block.path} is a single file "
            f"carrying wildcard record(s) the tools do not support — {listing}. "
            "Whole-category and global env assignment is not supported; ask the "
            "operator to replace the wildcard records with per-package ones. The "
            "file was not modified."
        ),
    )


def apply_env_write(
    packages: Sequence[str],
    envs: Sequence[str] | None,
    *,
    adding: bool,
    validate: Callable[[str], bool],
    package_env_path: str,
    env_dir: str,
) -> EnvWriteResult:
    """One env write invocation, as pure logic over the scanned configuration.

    The pipeline per package: the input judgement (wildcard, grammar/USE), then
    the plan — merge or detach the env names, consolidate the atom's records
    into the canonical category file. Every touched file is written once,
    atomically, after the whole batch is planned; cross-file partial success is
    possible and reported per package; the operations are idempotent, so a retry
    converges. Add creates the missing env files; remove deletes the env files
    this call orphaned.
    """
    refusal = _call_refusal(packages, envs, adding=adding)
    if refusal is not None:
        return refusal

    records = tuple(
        record
        for record in scan_config(package_env_path).records
        if _env_record_valid(record, validate)
    )
    plans: dict[str, _FilePlan] = {}
    applied: list[AppliedEnvPackage] = []
    rejected: list[RejectedEnvPackage] = []
    final_by_target: dict[str, list[str]] = {}
    removed_env_names: set[str] = set()

    for pkg in dict.fromkeys(packages):
        verdict = judge_env_atom(pkg, validate)
        if verdict is not None:
            rejected.append(RejectedEnvPackage(pkg, verdict, _refusal_detail(pkg, verdict)))
            continue
        category = _category_of(pkg)
        exact = [record for record in records if record.atom == pkg]
        if adding:
            applied.append(_plan_add(plans, pkg, category, exact, envs or (), package_env_path))
        else:
            outcome, final = _plan_remove(plans, pkg, category, exact, envs, package_env_path)
            applied.append(outcome)
            final_by_target[pkg] = final
            removed_env_names.update(outcome.removed_envs)

    for path in sorted(plans):
        plan = plans[path]
        if plan.actions or plan.appended:
            _write_atomic(path, _render_file(plan.original, plan.actions, plan.appended))
            logger.debug("wrote env configuration %s", path)

    created = _create_missing_env_files(envs or (), env_dir) if adding else ()
    deleted = (
        _delete_orphan_env_files(records, final_by_target, removed_env_names, env_dir)
        if not adding
        else ()
    )
    return EnvWriteResult(
        WriteStatus.OK,
        applied=tuple(applied),
        rejected=tuple(rejected),
        created_env_files=created,
        deleted_env_files=deleted,
    )


def _write_entry(
    packages: Sequence[str], envs: Sequence[str] | None, *, adding: bool
) -> EnvWriteResult:
    """The shared write entry: refusals first, then one lock hold for migrate+write."""
    refusal = _call_refusal(packages, envs, adding=adding)
    if refusal is not None:
        return refusal
    with _PORTAGE_LOCK:
        validate = build_env_atom_validator()
        package_env_path = default_package_env_path()
        env_dir = default_env_dir()
        block = ensure_directory_form(package_env_path, validate, write_atomic=_write_atomic)
        if block is not None:
            return _migration_blocked(block)
        return apply_env_write(
            packages,
            envs,
            adding=adding,
            validate=validate,
            package_env_path=package_env_path,
            env_dir=env_dir,
        )


def add_package_env(packages: Sequence[str], envs: Sequence[str]) -> EnvWriteResult:
    """Assign env file(s) to package atom(s) (spec: ``add_package_env``)."""
    return _write_entry(packages, envs, adding=True)


def remove_package_env(
    packages: Sequence[str], envs: Sequence[str] | None = None
) -> EnvWriteResult:
    """Detach env from package atom(s) (spec: ``remove_package_env``)."""
    return _write_entry(packages, envs, adding=False)
