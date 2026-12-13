"""The make.conf writer: the single module that opens ``make.conf`` for writing.

ADR 0017 bounds this file: the ``make.conf`` write boundary, the
permitted-tool list (initially exactly ``flag_on``, ``flag_off``, ``flag_rm``
in global mode), and the canonical single-``USE``-assignment form with its
consolidation rules and refusals. This module is the boundary's one door —
the audit test fails when any other module opens ``make.conf`` for writing.

What lives here (design decision 4 of ``add-use-flag-write-tools``):

- the line-level scanner for the flat ``USE`` assignments of a ``make.conf``
  (``export``-tolerant, comments and blank lines preserved), the conservative
  value allowlist (``"..."``, ``'...'``, bare word; ``${...}`` references kept
  raw), and the ``source``-statement detection;
- the consolidation engine: multiple ``USE`` assignments merge into one at the
  first assignment's position — values concatenate in order, every literal
  token and external reference (``${CPU_FLAGS_X86}``) is kept verbatim, the
  first assignment's own ``${USE}`` is kept (it points at the profile) and the
  redundant self-references of later assignments are dropped, comments survive
  as-is, and the write is crash-safe: the merged content is verified to read
  back before the atomic swap, so the original never leaves the directory
  unproven;
- the refusal rules, all ``make_conf_ambiguous`` with the file untouched:
  ``source`` statements, untokenizable ``USE`` values, lines outside the flat
  grammar, position-dependent references (a variable assigned between the
  ``USE`` assignments that a ``USE`` value references — the spike's S3
  counterexample; a non-``USE`` line between the assignments referencing
  ``${USE}``), and a separate ``/etc/make.conf`` sibling (Portage reads both);
- the zero-assignment append ``USE="${USE} ..."`` — the form the QEMU-guest
  spike verified keeps the profile USE effective (trap 39: a bare append
  turned out equally additive, but the idiom is the operator-expected one and
  keeps the append intent explicit in the file);
- the in-place edit of the single canonical assignment (lines are never moved
  or deleted outside the gated consolidation), with the normalization
  invariant: after a successful write the ``USE`` value carries exactly the
  requested token state — ``flag``, ``-flag``, or neither.

The scanner mirrors what Portage's own ``getconfig`` can parse — a flat
``KEY=VALUE`` grammar with optional ``export`` and emulated ``source`` — so
every line this module refuses is a line Portage would stumble on too; shell
control flow needs no special case (trap 39's host verification covers the
consolidation semantics). The flag-token vocabulary (``FlagOperation``,
``GlobalFlagOutcome``, ``TokenOutcome``) comes from
:mod:`mcp_gentoo.portage_use_flags`; the reverse dependency is lazy, so this
module imports cleanly on a machine without Portage and the unit suite stays
independent of Gentoo (the design rule). Writing follows the ADR 0009
precedent: direct atomic file I/O, never an ``emerge`` subprocess.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import stat
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field

from mcp_gentoo.config_files import (
    CONFIG_ROOT_ENV_VAR,
    DEFAULT_CONFIG_ROOT,
    _render_file,
)
from mcp_gentoo.portage_use_flags import (
    FlagOperation,
    GlobalFlagOutcome,
    TokenOutcome,
)

logger = logging.getLogger(__name__)

_MAKE_CONF_SUBPATH = os.path.join("etc", "portage", "make.conf")
"""The canonical make.conf location under a config root."""

_LEGACY_MAKE_CONF_SUBPATH = os.path.join("etc", "make.conf")
"""The legacy make.conf path — Portage reads both files when they differ."""

_USE_HEAD = re.compile(r"^(?P<head>\s*(?:export\s+)?USE\s*=)(?P<rest>.*)$")
"""One flat ``USE=`` assignment line: the head up to and including ``=``."""

_OTHER_ASSIGNMENT = re.compile(r"^\s*(?:export\s+)?(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*=")
"""Any flat ``KEY=`` assignment line (the scanner needs the variable name)."""

_SOURCE_STATEMENT = re.compile(r"^\s*(?:source|\.)\b")
"""A sourcing statement — ``getconfig(allow_sourcing=True)`` reads the file too."""

_REFERENCE = re.compile(
    r"\$\{(?P<braced>[A-Za-z_][A-Za-z0-9_]*)\}|\$(?P<plain>[A-Za-z_][A-Za-z0-9_]*)"
)
"""A ``${NAME}`` or ``$NAME`` variable reference — the varexpand syntax."""

_USE_SELF_REFERENCE = re.compile(r"\$\{USE\}|\$USE(?![A-Za-z0-9_])")
"""A ``${USE}``/``$USE`` self-reference (the plain form must not eat ``$USEX``)."""

_BARE_FORBIDDEN = frozenset("\"'\\# \t")
"""Characters that make a bare ``USE=`` value exotic — the allowlist refuses them."""

_BARE_FIELD = re.compile(r"\S+")
"""The first whitespace-delimited field of a bare ``USE=`` value."""


@dataclass(frozen=True, slots=True)
class UseAssignment:
    """One parsed ``USE=`` assignment line, with its provenance."""

    line_number: int
    """The 1-based line number within the file."""

    head: str
    """The line's prefix verbatim, up to and including ``=`` (``export`` kept)."""

    value: str
    """The parsed value with quotes removed and ``${...}`` references intact."""

    quote: str
    """The value's quoting: ``"`` or ``'`` — or ``""`` for a bare single word."""

    comment: str
    """The trailing comment with its leading whitespace verbatim, or ``""``."""


@dataclass(frozen=True, slots=True)
class MakeConfForm:
    """One make.conf as the scanner finds it — the planner's whole input."""

    path: str
    """The canonical make.conf path the text came from."""

    text: str
    """The file text as read (``""`` when absent — a writable empty state)."""

    lines: tuple[str, ...]
    """The lines with their newlines (``splitlines(keepends=True)`` — the render's view)."""

    assignments: tuple[UseAssignment, ...]
    """Every parsed ``USE`` assignment, in line order."""

    source_line_numbers: tuple[int, ...] = ()
    """Lines carrying a ``source``/``.`` statement — the USE picture is incomplete."""

    unparseable_line_numbers: tuple[int, ...] = ()
    """USE-assignment lines outside the conservative value allowlist."""

    unrecognized_line_numbers: tuple[int, ...] = ()
    """Lines outside the flat grammar — Portage's own parser cannot read them either."""

    other_assignments: dict[str, tuple[int, ...]] = field(default_factory=dict)
    """Every non-USE variable → the lines that assign it (the position checks)."""


@dataclass(frozen=True, slots=True)
class GlobalEdit:
    """The planned edit of one make.conf — the pure product of the planning.

    ``changed`` is false when the call needs no write (every flag already in
    its state, or ``rm`` on nothing) — then ``actions``/``appended`` are empty
    and ``use_lines`` carries the current assignment lines for the audit.
    """

    changed: bool
    """Whether the file must be written for the call to take effect."""

    actions: dict[int, str | None]
    """Line number → replacement text (``None`` deletes the line) — the render's input."""

    appended: list[str]
    """Lines to append at the end (the zero-assignment form)."""

    outcomes: tuple[GlobalFlagOutcome, ...]
    """One entry per requested flag, in request order."""

    use_lines: tuple[str, ...]
    """The resulting (or current) ``USE`` assignment lines, newline-stripped."""

    def render(self, text: str) -> str:
        """The file text after the edit — pure, via the shared renderer."""
        return _render_file(text, self.actions, self.appended)


# --- The paths and the scanner ---------------------------------------------------------


def default_make_conf_path() -> str:
    """The canonical ``make.conf`` path under the configured config root.

    The config root comes from :data:`CONFIG_ROOT_ENV_VAR` (default ``/``) —
    the same test seam the configuration families use, so an isolated-root
    integration run exercises this exact path.
    """
    config_root = os.environ.get(CONFIG_ROOT_ENV_VAR, DEFAULT_CONFIG_ROOT)
    return os.path.join(config_root, _MAKE_CONF_SUBPATH)


def default_legacy_make_conf_path() -> str:
    """The legacy ``/etc/make.conf`` path under the configured config root."""
    config_root = os.environ.get(CONFIG_ROOT_ENV_VAR, DEFAULT_CONFIG_ROOT)
    return os.path.join(config_root, _LEGACY_MAKE_CONF_SUBPATH)


def sibling_conflict_reason(path: str) -> str | None:
    """Why a separate legacy ``make.conf`` blocks the call, or ``None``.

    Portage reads **both** ``etc/make.conf`` and ``etc/portage/make.conf``
    when they are not the same file ("Found 2 make.conf files, using both")
    — the tool sees and edits only the canonical one, so a separate sibling
    makes the USE picture incomplete. A symlink to the canonical file is the
    one legacy form that does not conflict.
    """
    legacy = default_legacy_make_conf_path()
    if not os.path.lexists(legacy):
        return None
    if os.path.lexists(path) and os.path.samefile(path, legacy):
        return None
    return (
        f"both {legacy} and {path} exist as separate files — Portage reads "
        "both, and the tools edit only the canonical /etc/portage/make.conf. "
        "Ask the operator to consolidate them into one file first."
    )


def _parse_value(rest: str) -> tuple[str, str, str] | None:
    """One ``USE=`` value under the conservative allowlist — pure, or ``None``.

    The accepted shapes are the ones Portage's shlex-based ``getconfig``
    reads in a flat pass: a double-quoted value (no backslash escapes), a
    single-quoted value, or a bare single word. The result is
    ``(value, quote, comment)`` — the value with quotes removed and
    ``${...}`` references intact, the quote style for the re-render, and the
    trailing comment verbatim (whitespace included) or ``""``. Anything
    else — an unclosed quote, an escape, a bare word glued to another field,
    an empty value (``USE=`` alone is a parse error for Portage itself) — is
    ``None``: the planner refuses the file rather than guess.
    """
    if not rest:
        return None  # "USE=" with nothing after it: Portage errors on it too
    if rest[0] == '"':
        closing = rest.find('"', 1)
        if closing < 0 or "\\" in rest[1:closing]:
            return None
        value = rest[1:closing]
        remainder = rest[closing + 1 :]
    elif rest[0] == "'":
        closing = rest.find("'", 1)
        if closing < 0:
            return None
        value = rest[1:closing]
        remainder = rest[closing + 1 :]
    else:
        field = _BARE_FIELD.match(rest)
        if field is None:
            return None
        value = field.group(0)
        # Everything after the field — leading whitespace included — is the
        # comment slot: the re-render must reproduce the line byte-for-byte
        # when the value does not change shape.
        remainder = rest[field.end() :]
        if any(character in value for character in _BARE_FORBIDDEN):
            return None
    stripped = remainder.lstrip()
    if stripped and not stripped.startswith("#"):
        return None  # trailing text after the value: not a flat-grammar comment
    return value, rest[0] if rest[0] in "\"'" else "", remainder


def parse_make_conf(text: str, path: str) -> MakeConfForm:
    """Scan one make.conf text into its flat-grammar structure — pure.

    Every line is classified: blank and comment lines are preserved as-is;
    ``source``/``.`` statements are recorded (the USE picture is then
    incomplete — the planner refuses); ``USE=`` assignments are parsed under
    the value allowlist (a failure lands in ``unparseable_line_numbers``);
    every other ``KEY=`` assignment records its variable's line for the
    position checks; anything else lands in ``unrecognized_line_numbers`` —
    lines Portage's own parser cannot read either.
    """
    lines = text.splitlines(keepends=True)
    assignments: list[UseAssignment] = []
    sources: list[int] = []
    unparseable: list[int] = []
    unrecognized: list[int] = []
    others: dict[str, list[int]] = {}
    for number, raw in enumerate(lines, start=1):
        line = raw.rstrip("\n").rstrip("\r")
        if not line.strip():
            continue
        if line.lstrip().startswith("#"):
            continue
        if _SOURCE_STATEMENT.match(line):
            sources.append(number)
            continue
        use_match = _USE_HEAD.match(line)
        if use_match is not None:
            parsed = _parse_value(use_match.group("rest"))
            if parsed is None:
                unparseable.append(number)
            else:
                value, quote, comment = parsed
                assignments.append(
                    UseAssignment(number, use_match.group("head"), value, quote, comment)
                )
            others.setdefault("USE", []).append(number)
            continue
        other_match = _OTHER_ASSIGNMENT.match(line)
        if other_match is not None:
            others.setdefault(other_match.group("name"), []).append(number)
            continue
        unrecognized.append(number)
    return MakeConfForm(
        path=path,
        text=text,
        lines=tuple(lines),
        assignments=tuple(assignments),
        source_line_numbers=tuple(sources),
        unparseable_line_numbers=tuple(unparseable),
        unrecognized_line_numbers=tuple(unrecognized),
        other_assignments={name: tuple(nums) for name, nums in others.items()},
    )


# --- The position checks: the position-dependent-reference refusals -------------------


def _referenced_names(value: str) -> set[str]:
    """The variable names a value references via ``${NAME}`` or ``$NAME`` — pure."""
    return {
        (match.group("braced") or match.group("plain") or "")
        for match in _REFERENCE.finditer(value)
    }


def _position_refusal(form: MakeConfForm) -> str | None:
    """Why consolidating *form* would change what it expands to, or ``None`` — pure.

    Consolidation moves the USE content to the first assignment's position,
    so a reference must expand to the same value there as it did at its own
    line. Two rules, both empirical (the QEMU spike's S3 counterexample and
    its sibling):

    - a variable referenced inside a ``USE`` value and assigned between the
      ``USE`` assignments would expand empty (or stale) at the merged
      position — ``USE="a"`` / ``FOO=x`` / ``USE="${USE} ${FOO}"`` merges to
      a line where ``${FOO}`` is not yet assigned;
    - a non-``USE`` assignment between the ``USE`` assignments referencing
      ``${USE}`` would see the full accumulated value instead of the partial
      one.

    References assigned before the first assignment or after the last are
    position-independent and pass — the host's ``${CPU_FLAGS_X86}`` (assigned
    before the first ``USE`` line) is the common safe shape.
    """
    first_ln = form.assignments[0].line_number
    last_ln = form.assignments[-1].line_number
    referenced: set[str] = set()
    for assignment in form.assignments:
        referenced |= _referenced_names(assignment.value)
    referenced.discard("USE")
    for name, numbers in sorted(form.other_assignments.items()):
        if name == "USE" or name not in referenced:
            continue
        inside = [number for number in numbers if first_ln < number <= last_ln]
        if inside:
            return (
                f"the USE assignments of {form.path} reference ${{{name}}}, and "
                f"the file assigns {name} on line {inside[0]} — between the USE "
                "assignments. Consolidating them into the first position would "
                "expand the reference before that assignment and change what "
                f"the file means; assign {name} before the first USE assignment "
                "(or remove the interleaved assignment) first. "
                "Nothing was modified."
            )
    use_lines = {assignment.line_number for assignment in form.assignments}
    for number in range(first_ln + 1, last_ln):
        if number in use_lines:
            continue
        line = form.lines[number - 1].rstrip("\n").rstrip("\r")
        match = _OTHER_ASSIGNMENT.match(line)
        if match is None or match.group("name") == "USE":
            continue
        if _USE_SELF_REFERENCE.search(line):
            return (
                f"line {number} of {form.path} is a non-USE assignment between "
                "the USE assignments referencing ${USE} — after consolidation "
                "it would expand to the full accumulated value instead of the "
                "partial one, changing what the file does. Move the line out "
                "of the USE block or drop the ${USE} reference first. "
                "Nothing was modified."
            )
    return None


# --- The planner: the canonical form, the consolidation, the operation -----------------

_NOT_FOUND_DETAIL = (
    "no USE assignment in {path} carries {flag!r} literally — its effective "
    "state is set by another configuration layer (profile, make.globals, "
    "environment), so removing it from make.conf would not change that state"
)


def _outcomes(
    form: MakeConfForm, operation: FlagOperation, flags: Sequence[str]
) -> tuple[tuple[GlobalFlagOutcome, ...], bool]:
    """The per-flag outcomes and whether the call changes the file — pure.

    ``rm`` on a flag no assignment carries is ``not_found`` with the
    layer explanation (design decision 8) — never a silent success, and
    never a status substituted for another.
    """
    existing: list[str] = []
    for assignment in form.assignments:
        for token in assignment.value.split():
            if token not in existing:
                existing.append(token)
    outcomes: list[GlobalFlagOutcome] = []
    changed = False
    for flag in flags:
        has_pos = flag in existing
        has_neg = f"-{flag}" in existing
        if operation is FlagOperation.RM:
            if has_pos or has_neg:
                outcomes.append(GlobalFlagOutcome(flag, TokenOutcome.REMOVED))
                changed = True
            else:
                outcomes.append(
                    GlobalFlagOutcome(
                        flag,
                        TokenOutcome.NOT_FOUND,
                        detail=_NOT_FOUND_DETAIL.format(path=form.path, flag=flag),
                    )
                )
            continue
        if operation is FlagOperation.ON:
            has_desired, opposite_form = has_pos, has_neg
        else:
            has_desired, opposite_form = has_neg, has_pos
        if has_desired and not opposite_form:
            outcomes.append(GlobalFlagOutcome(flag, TokenOutcome.ALREADY_PRESENT))
        elif opposite_form:
            outcomes.append(GlobalFlagOutcome(flag, TokenOutcome.REPLACED))
            changed = True
        else:
            outcomes.append(GlobalFlagOutcome(flag, TokenOutcome.ADDED))
            changed = True
    return tuple(outcomes), changed


def _merged_tokens(form: MakeConfForm, operation: FlagOperation, flags: Sequence[str]) -> list[str]:
    """The consolidated token list after the operation — pure (decision 4).

    The assignments' values concatenate in order — the first assignment's
    ``${USE}`` kept verbatim (it points at the profile), the later
    self-references dropped as redundant; external references ride along as
    plain tokens. The operation then normalises: ``rm`` removes both forms,
    ``on``/``off`` strip the opposite form and append the desired one.
    """
    parts: list[list[str]] = []
    for index, assignment in enumerate(form.assignments):
        value = assignment.value
        if index > 0:
            value = _USE_SELF_REFERENCE.sub("", value)
        parts.append(value.split())
    tokens = [token for part in parts for token in part]
    if operation is FlagOperation.RM:
        banned = {token for flag in flags for token in (flag, f"-{flag}")}
        return [token for token in tokens if token not in banned]
    if operation is FlagOperation.ON:
        opposite = {f"-{flag}" for flag in flags}
        desired: list[str] = list(flags)
    else:
        opposite = set(flags)
        desired = [f"-{flag}" for flag in flags]
    final = [token for token in tokens if token not in opposite]
    for token in desired:
        if token not in final:
            final.append(token)
    return final


def _render_value(tokens: Sequence[str], quote1: str) -> str | None:
    """One merged value back into its quoting — pure, or ``None`` when unsafe.

    The first assignment's quote style is preferred; the other is the
    fallback when the value contains the preferred character (a
    single-quoted value may carry ``"``, a double-quoted one ``'``). A
    value containing **both** cannot be re-rendered safely — the planner
    refuses it. An empty value always quotes (a bare ``USE=`` is a parse
    error for Portage); a bare single-token value stays bare.
    """
    value = " ".join(tokens)
    if not value:
        return '""'
    if quote1 == "" and len(tokens) == 1 and not any(c in value for c in _BARE_FORBIDDEN):
        return value
    preferred = quote1 if quote1 in ("'", '"') else '"'
    alternative = "'" if preferred == '"' else '"'
    if preferred not in value:
        return f"{preferred}{value}{preferred}"
    if alternative not in value:
        return f"{alternative}{value}{alternative}"
    return None


def plan_global_write(
    form: MakeConfForm, operation: FlagOperation, flags: Sequence[str]
) -> GlobalEdit | str:
    """Plan one global write — pure: a ``GlobalEdit`` or the refusal reason.

    The adapter's pre-flight (empty parameter, flag grammar, USE_EXPAND
    policy) is not repeated here; ``flags`` must be grammar-valid bare
    names. The plan enforces the canonical form (design decision 4): zero
    assignments get the appended ``USE="${USE} ..."`` line — ``rm`` writes
    nothing and changes nothing; one assignment is edited in place; several
    are consolidated, after the position checks, into the first assignment's
    line with the operation applied to the merged token list. A no-op call
    (every flag already in its state) changes nothing — and so does not
    consolidate.
    """
    if form.source_line_numbers:
        number = form.source_line_numbers[0]
        raw = form.lines[number - 1].strip()
        return (
            f"{form.path} carries a source statement (line {number}: {raw!r}) — "
            "USE may also be set in a file it sources, so the tools cannot see "
            "the whole picture. Nothing was modified."
        )
    if form.unparseable_line_numbers:
        number = form.unparseable_line_numbers[0]
        raw = form.lines[number - 1].strip()
        return (
            f"the USE assignment on line {number} of {form.path} is not a form "
            f"the tools can edit conservatively ({raw!r}) — exotic quoting or "
            "escaping. Nothing was modified."
        )
    if form.unrecognized_line_numbers:
        number = form.unrecognized_line_numbers[0]
        raw = form.lines[number - 1].strip()
        return (
            f"line {number} of {form.path} is not a line of the flat "
            f"configuration grammar ({raw!r}) — Portage's own parser cannot "
            "read it either. Nothing was modified."
        )

    unique_flags = tuple(dict.fromkeys(flags))
    outcomes, changed = _outcomes(form, operation, unique_flags)
    current_lines = tuple(
        form.lines[assignment.line_number - 1].rstrip("\n").rstrip("\r")
        for assignment in form.assignments
    )
    if not changed:
        return GlobalEdit(False, {}, [], outcomes, current_lines)

    if not form.assignments:
        desired = (
            list(unique_flags)
            if operation is FlagOperation.ON
            else [f"-{flag}" for flag in unique_flags]
        )
        value = " ".join(["${USE}", *desired])
        line = f'USE="{value}"'
        return GlobalEdit(True, {}, [line], outcomes, (line,))

    if len(form.assignments) > 1:
        refusal = _position_refusal(form)
        if refusal is not None:
            return refusal

    first = form.assignments[0]
    tokens = _merged_tokens(form, operation, unique_flags)
    rendered_value = _render_value(tokens, first.quote)
    if rendered_value is None:
        return (
            f"the merged USE value of {form.path} contains both quote characters "
            "and cannot be re-rendered safely. Nothing was modified."
        )
    replacement = first.head + rendered_value + first.comment
    actions: dict[int, str | None] = {first.line_number: replacement}
    for assignment in form.assignments[1:]:
        actions[assignment.line_number] = None
    return GlobalEdit(True, actions, [], outcomes, (replacement,))


# --- The writer: the boundary's one door -----------------------------------------------


def _write_verified_atomic(path: str, text: str) -> None:
    """Write *text* to *path* atomically, with the read-back verified first.

    The merge-correctness gate the shared ``_write_atomic`` does not carry:
    the tempfile is written, fsynced, and read back equal to the plan before
    the atomic swap — a failed verification removes the tempfile and leaves
    the original untouched, so a crash at any point leaves either the
    original or the complete merged file, never a half state. The directory
    entry is fsynced after the swap, mirroring the migration pattern's
    durability. An existing file keeps its mode; a new one is created
    ``0644`` — the host's ``/etc/portage`` convention.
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
            handle.flush()
            os.fsync(handle.fileno())
        with open(tmp, encoding="utf-8", errors="replace") as handle:
            if handle.read() != text:
                raise OSError(f"verification failed for {path!r}")
        os.replace(tmp, path)
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def write_global_edit(path: str, form: MakeConfForm, edit: GlobalEdit) -> None:
    """Render the planned edit over the scanned text and write it atomically.

    The only function in the shipped package that writes ``make.conf`` —
    the audit test of task 3.4 enforces it.
    """
    _write_verified_atomic(path, edit.render(form.text))
    logger.debug("wrote make.conf USE configuration %s", path)
