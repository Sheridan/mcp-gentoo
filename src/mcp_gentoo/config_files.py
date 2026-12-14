"""The shared configuration-file machinery for the ``/etc/portage`` config families.

Pure, family-agnostic logic lifted out of :mod:`mcp_gentoo.portage_keywords`
so the keyword family (``package.accept_keywords``) and the masking families
(``package.mask`` / ``package.unmask``) cannot drift in their file semantics:

- the line scanner for both configuration forms — a single file, or a
  directory read recursively under Portage's own file-selection rules (trap
  30) — with file+line provenance for the write tools' reports;
- the family-neutral input judge — the wildcard policy plus loader-grammar
  atom validation — with the validator injected;
- the file plan and renderer, the atomic tempfile + ``os.replace`` writes,
  and the crash-safe file-to-directory migration with its hidden temporary
  backup and orphan recovery.

This module imports no Portage: the atom validator and the atomic writer
arrive injected (the ``portage_sets`` decision-4 pattern), so it stays
outside the boundary audit's sanctioned adapter set and the unit suite
exercises the real scan/plan/migrate logic with fakes. The family adapters
own what is family-specific: the value semantics of the line's remaining
fields (keyword tokens vs mask reasons), the merge rules, the rejection
vocabularies, and the Portage-touching validator binding.

The scanner's file selection mirrors ``portage.util._recursive_file_list``
and the line grammar mirrors the configuration loader's (traps 29–30 in
``docs/portage-api-traps.md``, verified against Portage 3.0.83 on the
target host).
"""

from __future__ import annotations

import contextlib
import logging
import os
import stat
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

logger = logging.getLogger(__name__)

CONFIG_ROOT_ENV_VAR = "MCP_GENTOO_PORTAGE_CONFIG_ROOT"
"""The config-root override the integration suite sets to isolate the host.

Shared with the package-set, repos.conf, keyword, and masking adapters so
one variable redirects all of them; unset, the daemon's real ``/`` config
root applies.
"""

DEFAULT_CONFIG_ROOT = "/"
"""The config root in effect when :data:`CONFIG_ROOT_ENV_VAR` is unset."""

BACKUP_SUFFIX = "~"
"""Editors' backup suffix; the loader skips those files, so does the scanner (trap 30)."""

VCS_DIR_NAMES = ("CVS", "RCS", "SCCS", ".bzr", ".git", ".hg", ".svn")
"""The directory names ``portage.const.VCS_DIRS`` carries; the recursive read skips them (trap 30)."""

_UNCLASSIFIED_NAME = "_unclassified_"
"""The migration's catch-all: orphaned comments and unparseable lines land here."""

_MIGRATION_ORPHAN_SUFFIX = ".mcp-gentoo-migrating"
"""The hidden temporary backup's suffix during a file-to-directory migration."""


class ConfigKind(StrEnum):
    """The form a configuration family takes at a scanned path.

    ``file`` is the legacy single-file form (migrated on the first write);
    ``directory`` is the canonical per-category form; ``absent`` means the
    path does not exist — a successful empty configuration, never an error.
    """

    ABSENT = "absent"
    FILE = "file"
    DIRECTORY = "directory"


@dataclass(frozen=True, slots=True)
class ConfigRecord:
    """One parsed configuration line, with its provenance.

    ``atom`` and ``tokens`` follow the loader's line grammar (trap 29):
    whitespace-split, with every field from the first ``#``-prefixed one on
    dropped. ``raw`` keeps the original line verbatim so untouched content
    survives an edit byte-for-byte. The remaining fields are the family's
    own — keyword tokens for ``package.accept_keywords``, the reason words
    for a ``package.mask`` record — the scanner reports structure, the
    validator reports meaning.
    """

    file: str
    """The absolute path of the file the line came from."""

    line_number: int
    """The 1-based line number within that file."""

    atom: str
    """The first field, as written — ``cat/pkg``, ``=cat/pkg-1.2``, ``cat/*``…"""

    tokens: tuple[str, ...]
    """The remaining fields, empty for a bare record."""

    raw: str
    """The original line, verbatim including any comment."""


@dataclass(frozen=True, slots=True)
class ConfigForm:
    """One configuration family's state at a scanned path.

    ``records`` are in deterministic order — files sorted by path, lines by
    number — so a listing is stable across calls.
    """

    path: str
    """The path that was scanned."""

    kind: ConfigKind
    """The form found: ``file``, ``directory``, or ``absent``."""

    records: tuple[ConfigRecord, ...]
    """Every parsed line of every consumed file, loader-order."""


@dataclass(frozen=True, slots=True)
class ConsolidatedRecord:
    """A record absorbed into the canonical one during consolidation.

    The provenance of one absorbed line, reported under ``consolidated_from``
    so the operator sees where a record used to live — wherever it lived:
    another file of the configuration directory, the legacy file, or a
    duplicate line inside the canonical file itself.
    """

    file: str
    """The file the record was removed from."""

    line_number: int
    """The 1-based line number the record occupied there."""

    atom: str
    """The record's atom as written."""

    tokens: tuple[str, ...]
    """The record's remaining fields as written."""


# --- The scanner: the loader's view of the files (traps 29–30) -------------------


def _loader_skips(name: str) -> bool:
    """Whether the loader's recursive read skips a basename (trap 30).

    Hidden names and ``~``-suffixed editor backups are invisible to Portage;
    the scanner's view of "what is configured" has to match, or consolidation
    would move records Portage never reads.
    """
    return name.startswith(".") or name.endswith(BACKUP_SUFFIX)


def _config_files(directory: str) -> list[str]:
    """The regular files under *directory*, mirroring ``portage.util._recursive_file_list``.

    The walk is recursive; hidden and ``~``-suffixed names are skipped at
    every level, the ``VCS_DIR_NAMES`` directories are not descended into,
    and a permission error propagates exactly where the loader raises
    ``PermissionDenied`` (trap 30). The result is sorted by path.
    """
    files: list[str] = []
    stack = [directory]
    while stack:
        current = stack.pop()
        try:
            entries = sorted(os.scandir(current), key=lambda entry: entry.name)
        except PermissionError:
            raise
        except OSError:
            continue
        for entry in entries:
            if _loader_skips(entry.name):
                continue
            if entry.is_dir(follow_symlinks=True):
                if entry.name in VCS_DIR_NAMES:
                    continue
                stack.append(entry.path)
            elif entry.is_file(follow_symlinks=True):
                files.append(entry.path)
    return sorted(files)


def _read_text(path: str) -> str:
    """Read one configuration file; a vanished file reads as empty (the loader's semantics).

    ``errors="replace"`` so an undecodable byte survives a rewrite rather than
    failing the edit (the ``repos_conf.py`` precedent).
    """
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except FileNotFoundError:
        return ""


def _parse_line(path: str, line_number: int, raw: str) -> ConfigRecord | None:
    """One raw line as a record under the loader's line grammar (trap 29) — pure.

    Whitespace-split; every field from the first ``#``-prefixed one on drops,
    so trailing comments vanish and a comment-only or blank line yields
    ``None``. A line whose only field is the atom survives with empty
    tokens — the tokenless record the keyword family reads as the "~arch"
    default (trap 32).
    """
    kept: list[str] = []
    for part in raw.split():
        if part.startswith("#"):
            break
        kept.append(part)
    if not kept:
        return None
    return ConfigRecord(
        file=path,
        line_number=line_number,
        atom=kept[0],
        tokens=tuple(kept[1:]),
        raw=raw,
    )


def _scan_file(path: str) -> list[ConfigRecord]:
    """The records of one configuration file, in line order."""
    records = []
    for line_number, raw in enumerate(_read_text(path).splitlines(), start=1):
        record = _parse_line(path, line_number, raw)
        if record is not None:
            records.append(record)
    return records


def scan_config(path: str) -> ConfigForm:
    """The configuration family at *path* as the scanner finds it.

    Mirrors the loader's view of the world: a missing path is ``ABSENT`` (a
    successful empty configuration, never an error); a single file is
    ``FILE``; a directory is ``DIRECTORY`` scanned recursively under
    Portage's file-selection rules (trap 30). Atom validity is not judged
    here — the scanner reports structure, the validator reports meaning.
    """
    if not os.path.exists(path):
        return ConfigForm(path=path, kind=ConfigKind.ABSENT, records=())
    if os.path.isdir(path):
        records = tuple(record for file in _config_files(path) for record in _scan_file(file))
        return ConfigForm(path=path, kind=ConfigKind.DIRECTORY, records=records)
    return ConfigForm(path=path, kind=ConfigKind.FILE, records=tuple(_scan_file(path)))


# --- The input judge: wildcard policy and loader grammar, validator injected ------


class InputRefusal(StrEnum):
    """The family-neutral input refusals the shared judge produces.

    ``invalid_atom`` is the grammar refusal, ``category_wildcard_unsupported``
    the policy refusal of ``cat/*`` and ``*/*`` input. Family adapters map
    these onto their own rejection vocabulary and add their family policy
    around them — the mask family refuses negative atoms, the keyword family
    adds ``covered_by_wildcard`` and ``not_found`` inside its engine.
    """

    INVALID_ATOM = "invalid_atom"
    CATEGORY_WILDCARD_UNSUPPORTED = "category_wildcard_unsupported"


def judge_input_atom(atom: str, validate: Callable[[str], bool]) -> InputRefusal | None:
    """The per-package refusal for *atom*, or ``None`` when it may proceed — pure.

    The wildcard policy is judged **before** the grammar: ``cat/*`` and
    ``*/*`` parse under the loader's flags, so a grammar-only verdict would
    call them valid and the policy refusal would never fire. The validator is
    injected so the pure core stays Portage-free (the ``portage_sets``
    decision-4 pattern).
    """
    if is_config_wildcard(atom):
        return InputRefusal.CATEGORY_WILDCARD_UNSUPPORTED
    if not validate(atom):
        return InputRefusal.INVALID_ATOM
    return None


def is_config_wildcard(atom: str) -> bool:
    """Whether *atom* carries the category wildcard (``cat/*``) or the global one (``*/*``).

    Both are first-class forms of a configuration *file* (trap 29) that the
    tools refuse as *input*: whole-category setup is not supported, and the
    refusal carries its own status (``category_wildcard_unsupported``),
    never the generic ``invalid_atom``. The check is the ``/*`` substring:
    package names carry neither ``*`` nor ``/``, so any entry containing it
    is a wildcard form — with or without a slot or repository suffix
    (``cat/*:3``, ``*/*::gentoo``) — or a malformed glob the policy refuses
    just the same. A bare ``*`` carries no ``/*`` and falls through to the
    grammar, which refuses it as ``invalid_atom``.
    """
    return "/*" in atom


def _category_of(atom: str) -> str:
    """The category part of a validated non-wildcard atom — pure.

    Operator and pin prefixes (``=``, ``>=``, ``<=``, ``~``) strip away; the
    category is everything before the first ``/``. The loader grammar
    guarantees a ``/`` survives validation (trap 29).
    """
    return atom.lstrip("=<>~").split("/", 1)[0]


def _wildcard_covers(record_atom: str, category: str) -> bool:
    """Whether a configuration record's atom is a wildcard covering *category* — pure.

    Covers ``cat/*``-shaped records (with any slot or repository suffix, e.g.
    ``cat/*:3``, ``*/*::gentoo``) whose category is ``*`` or the target's.
    Exact-atom records never cover — consolidation matches exact strings only
    (spec: one record per package).
    """
    record_category, slash, name = record_atom.lstrip("=<>~").partition("/")
    if not slash:
        return False
    return record_category == "*" or (record_category == category and name.startswith("*"))


# --- The line renderer and the file plan: line surgery, pure -----------------------


def _comment_suffix(raw: str) -> str:
    """The trailing-comment portion of a record line, comment and all — pure.

    ``"cat/pkg ~amd64 # testing"`` yields ``" # testing"``; rewriting or
    moving the line keeps the operator's note verbatim — the preservation
    promise covers the comments on the lines the call edits, not only the
    untouched ones.
    """
    fields = raw.split()
    for index, part in enumerate(fields):
        if part.startswith("#"):
            return " " + " ".join(fields[index:])
    return ""


def _record_line(atom: str, tokens: Sequence[str], comment: str = "") -> str:
    """Render one canonical record line — pure."""
    if not tokens:
        return f"{atom}{comment}"
    return f"{atom} {' '.join(tokens)}{comment}"


@dataclass
class _FilePlan:
    """The pending edits of one file: per-line replacements, deletions, appends.

    ``original`` is the file text as scanned (``""`` for a file that does not
    exist yet); ``actions`` maps 1-based line numbers to replacement text or
    ``None`` for deletion; ``appended`` are lines to add at the end. The plan
    renders once, at execution, so every file is written atomically from a
    consistent snapshot — comments, blank lines, and other atoms' lines pass
    through byte-for-byte.
    """

    original: str
    actions: dict[int, str | None] = field(default_factory=dict)
    appended: list[str] = field(default_factory=list)


def plan_for(plans: dict[str, _FilePlan], path: str) -> _FilePlan:
    """The edit plan for *path*, created from its scanned content on first touch."""
    plan = plans.get(path)
    if plan is None:
        plan = plans[path] = _FilePlan(original=_read_text(path))
    return plan


def _render_file(original: str, actions: dict[int, str | None], appended: list[str]) -> str:
    """Apply a file plan to its original text — pure."""
    out: list[str] = []
    for number, line in enumerate(original.splitlines(keepends=True), start=1):
        if number in actions:
            replacement = actions[number]
            if replacement is not None:
                out.append(replacement if replacement.endswith("\n") else replacement + "\n")
            # ``None`` deletes the line.
        else:
            out.append(line)
    body = "".join(out)
    if appended:
        if body and not body.endswith("\n"):
            body += "\n"
        body += "".join(line if line.endswith("\n") else line + "\n" for line in appended)
    return body


def _write_atomic(path: str, text: str) -> None:
    """Write *text* to *path* atomically (tempfile + ``os.replace``).

    An existing file keeps its mode; a new one is created ``0644`` — the
    convention the host's ``/etc/portage`` configuration carries. The parent
    directory is created when absent; a failure removes the tempfile (the
    ``repos_conf.py`` path, ADR 0009).
    """
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    handle_fd, tmp = tempfile.mkstemp(dir=directory, prefix=".mcp-gentoo-", suffix=".tmp")
    try:
        try:
            mode = stat.S_IMODE(os.stat(path).st_mode)
        except FileNotFoundError:
            mode = 0o644
        os.fchmod(handle_fd, mode)
        with os.fdopen(handle_fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


# --- The migration: single file to directory, crash-safe ---------------------------


class MigrationError(RuntimeError):
    """The file-to-directory conversion failed midway; the original is restored.

    The exception carries the failure out of :func:`ensure_directory_form`
    after the best-effort rollback ran; a rollback that cannot complete
    leaves the hidden orphan in place for the next call's recovery.
    """


@dataclass(frozen=True, slots=True)
class MigrationBlock:
    """Wildcard records block the file-to-directory conversion — nothing was touched.

    The family adapter formats its own blocking instruction from ``offending``
    (each entry: the 1-based line number and the raw line) — the shared
    machinery carries the facts, the family carries the voice.
    """

    path: str
    offending: tuple[tuple[int, str], ...]


def _orphan_path(path: str) -> str:
    """The hidden temporary backup beside *path* during a migration.

    ``.package.accept_keywords.mcp-gentoo-migrating`` — hidden, so Portage's
    loader and our scanner both skip it (trap 30), and on the same
    filesystem, so the rename that starts the conversion is atomic.
    """
    parent = os.path.dirname(path) or "."
    return os.path.join(parent, "." + os.path.basename(path) + _MIGRATION_ORPHAN_SUFFIX)


@dataclass(frozen=True, slots=True)
class _MigrationPlan:
    """Where every line of the original file goes — the pure product of the split."""

    files: dict[str, list[str]]
    """Target file name → its raw lines, in original order, verbatim."""

    wildcards: list[tuple[int, str]]
    """The loader-valid wildcard records found: (line number, raw line)."""


def _split_migration(
    text: str, validate: Callable[[str], bool], *, allow_wildcards: bool = False
) -> _MigrationPlan:
    """Split a single-file configuration into per-category file contents — pure.

    Comments attach to the category of the atom line that follows; a comment
    block with no following valid atom, and lines whose atom fails the
    loader grammar, move to ``_unclassified_``; blank lines drop — they carry
    no content. Every atom and comment line lands verbatim: the split loses
    nothing, which is what the post-write verification checks.

    ``allow_wildcards`` is the license family's seam (trap 44): where the
    keyword and masking families refuse wildcards as input and collect them
    into :attr:`_MigrationPlan.wildcards` to gate the migration, the license
    family treats ``cat/*`` and ``*/*`` as first-class targets, so their
    records split into their category file like any other and the gate never
    fires.
    """
    files: dict[str, list[str]] = {}
    wildcards: list[tuple[int, str]] = []
    pending: list[str] = []

    def add(name: str, line: str) -> None:
        files.setdefault(name, []).append(line)

    def flush_pending(target: str) -> None:
        for line in pending:
            add(target, line)
        pending.clear()

    for number, raw in enumerate(text.splitlines(), start=1):
        record = _parse_line("<migration>", 0, raw)
        if record is None:
            if raw.strip():
                pending.append(raw)  # a comment line, awaiting its atom
            continue  # blank lines drop
        if not allow_wildcards and validate(record.atom) and is_config_wildcard(record.atom):
            wildcards.append((number, raw))
            flush_pending(_UNCLASSIFIED_NAME)
            continue
        if not validate(record.atom):
            flush_pending(_UNCLASSIFIED_NAME)
            add(_UNCLASSIFIED_NAME, raw)
            continue
        category = _category_of(record.atom)
        flush_pending(category)
        add(category, raw)
    flush_pending(_UNCLASSIFIED_NAME)
    return _MigrationPlan(files=files, wildcards=wildcards)


def _render_migration_file(lines: Sequence[str]) -> str:
    """Render one planned migration file — every line verbatim, newline-terminated."""
    return "".join(line + "\n" for line in lines)


def _verify_preservation(path: str, plan: _MigrationPlan) -> None:
    """Read every planned file back; its lines must be there, verbatim and in order.

    The durability gate between "written" and "backup deleted": a mismatch
    raises :class:`MigrationError` and the caller restores the original.
    """
    for name, lines in plan.files.items():
        written = _read_text(os.path.join(path, name)).splitlines()
        if written != list(lines):
            raise MigrationError(f"migration verification failed for {name!r}")


def _fsync_dir(path: str) -> None:
    """Make the directory's entries durable before the backup goes away."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_migration(
    path: str, plan: _MigrationPlan, write_atomic: Callable[[str, str], None]
) -> None:
    """Write the planned files, verify them, and fsync the directory."""
    os.makedirs(path, exist_ok=True)
    for name, lines in plan.files.items():
        write_atomic(os.path.join(path, name), _render_migration_file(lines))
    _verify_preservation(path, plan)
    _fsync_dir(path)


def _restore_original(path: str, orphan: str, plan: _MigrationPlan) -> None:
    """Best-effort rollback: remove the partial directory, rename the backup back.

    Only the files the migration itself planned are removed — the directory
    did not exist before the conversion, so everything inside it is the
    conversion's own. A restore that cannot complete leaves the orphan in
    place; the next write operation recovers it.
    """
    if os.path.isdir(path):
        for name in plan.files:
            with contextlib.suppress(OSError):
                os.unlink(os.path.join(path, name))
        with contextlib.suppress(OSError):
            os.rmdir(path)
    if os.path.exists(orphan) and not os.path.lexists(path):
        os.rename(orphan, path)


def _recover_orphan(
    path: str,
    orphan: str,
    validate: Callable[[str], bool],
    write_atomic: Callable[[str, str], None],
    *,
    allow_wildcards: bool = False,
) -> None:
    """Complete a migration a crashed run left half-done, from the orphan's content.

    The wildcard gate ran before the crashed run's rename, so the same
    content cannot newly block; the split is re-run and the files rewritten —
    idempotent over a partial or complete directory alike. ``allow_wildcards``
    matches the run that created the orphan (the license family's seam).
    """
    plan = _split_migration(_read_text(orphan), validate, allow_wildcards=allow_wildcards)
    _write_migration(path, plan, write_atomic)
    os.unlink(orphan)
    logger.debug("completed an interrupted configuration migration at %s", path)


def ensure_directory_form(
    path: str,
    validate: Callable[[str], bool],
    write_atomic: Callable[[str, str], None],
    *,
    allow_wildcards: bool = False,
) -> MigrationBlock | None:
    """Make *path* a directory before a write, migrating the single-file form.

    Returns the :class:`MigrationBlock` when wildcard records prevent the
    migration — nothing is touched in that case — or ``None`` when the write
    may proceed (directory, absent, or freshly migrated). An orphan backup
    from a crashed run is recovered first; reads never call this. The atom
    validator and the atomic writer are injected so the family adapters keep
    their own Portage binding and their tests can fail the write deliberately.

    ``allow_wildcards`` is the license family's seam: where the keyword and
    masking families gate the migration on wildcard records, the license
    family treats them as first-class targets and migrates them into their
    category file, so the gate never fires and the block is always ``None``.
    """
    orphan = _orphan_path(path)
    if os.path.exists(orphan):
        _recover_orphan(path, orphan, validate, write_atomic, allow_wildcards=allow_wildcards)
        return None
    if not os.path.isfile(path):
        return None  # directory or absent — nothing to migrate
    plan = _split_migration(_read_text(path), validate, allow_wildcards=allow_wildcards)
    if plan.wildcards:
        return MigrationBlock(path=path, offending=tuple(plan.wildcards))
    os.rename(path, orphan)
    try:
        _write_migration(path, plan, write_atomic)
    except BaseException:
        _restore_original(path, orphan, plan)
        raise
    os.unlink(orphan)
    logger.debug("migrated configuration %s from file to directory", path)
    return None
