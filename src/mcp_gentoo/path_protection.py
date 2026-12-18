"""The filesystem protection model (capability: ``filesystem-protection``).

One shared predicate every mutation tool applies before touching the
filesystem — the pattern :mod:`mcp_gentoo.sync_guard` established for the
sync refusal. The rules it enforces, in evaluation order:

1. **Protected patterns** — the effective set is the built-in minimum
   (:data:`mcp_gentoo.config.BUILTIN_PROTECTED_PATHS`) unioned with the
   configured ``[protected_paths]`` entries, installed at startup by
   :func:`configure`. A path is protected when any pattern
   :meth:`re.Pattern.fullmatch`es the path **or any of its ancestor
   directories**, so a pattern matching a directory protects its whole
   subtree. Matching is case-sensitive and anchored: ``/etc/passwd`` does
   not protect ``/etc/passwd-backup``. Both the literal and the
   symlink-resolved form of a target are checked, closing the escape where
   an unprotected path resolves into a protected area.
2. **Root-directory rule** — ``/`` is listing-only: mutations targeting
   ``/`` or its direct children refuse.
3. **Own-configuration rule** — the file the server loaded its
   configuration from refuses delete and rename.
4. **Data-directory rule** — the configured data directory (``[paths]
   data``, the session journal's home) and everything beneath it refuse
   file-tool mutations: the journal is the daemon's persistent state, and
   the rule is automatic — configuration adds protections, it never
   removes this one. Reads, listing, and search stay available.
5. **Pseudo-filesystem rule** — mutations under ``/proc``, ``/sys``, and
   ``/dev`` are limited to regular text files under ``/proc/sys/`` and
   ``/sys/``; reads, listing, and search stay available everywhere.

Recursive mutations of a directory — recursive delete, chown, chmod, and
any directory rename — additionally walk the tree for protected
descendants and refuse the whole operation naming them, so the caller can
act on the unprotected entries individually. The walk does not follow
symlinked directories.

Protection covers mutations only. Reads, listing, stat, and search —
including content search — never consult this module, so protected paths
remain fully readable.

ReDoS posture (design decision 5): the standard-library engine has no
matching timeout, so patterns are bounded by
:data:`mcp_gentoo.config.PATTERN_MAX_LENGTH` at configuration time and by
the tools at call time; the residual risk is accepted for a
token-authenticated loopback admin tool.
"""

from __future__ import annotations

import logging
import os
import re
import stat
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum

from mcp_gentoo.config import BUILTIN_PROTECTED_PATHS
from mcp_gentoo.fs_status import FsStatus

logger = logging.getLogger(__name__)

PROTECTED_PATH = str(FsStatus.PROTECTED_PATH)
"""The status every protection refusal carries (filesystem-tools spec)."""

SPECIAL_FILE = str(FsStatus.SPECIAL_FILE)
"""The status a mutation of — or content read from — a special file carries."""

DESCENDANT_REPORT_LIMIT: int | None = None
"""How many protected descendants a refusal names before it truncates.

Unset until the entry point bridges ``[protected_paths].descendant_report_limit``
at startup (ADR 0033); :func:`resolve_descendant_report_limit` fails loudly
when unconfigured.
"""


def configure_descendant_report_limit(limit: int) -> None:
    """Bridge the configured descendant-report limit; called once at startup.

    The loader has already validated the value (a count, at least 1 — the
    same domain call-time enforcement uses), so this only installs it.
    """
    global DESCENDANT_REPORT_LIMIT
    DESCENDANT_REPORT_LIMIT = limit


def resolve_descendant_report_limit() -> int:
    """The configured descendant-report limit.

    Raises:
        RuntimeError: When unconfigured — a programming error surfacing as
            a server fault, never as a caller refusal.
    """
    if DESCENDANT_REPORT_LIMIT is None:
        raise RuntimeError(
            "the descendant report limit is not configured — the entry point "
            "must bridge [protected_paths].descendant_report_limit before serving"
        )
    return DESCENDANT_REPORT_LIMIT


_PSEUDO_FILESYSTEM_ROOTS = ("/proc", "/sys", "/dev")
"""The trees whose mutation surface the pseudo-filesystem rule limits."""

_PSEUDO_MUTABLE_PREFIXES = ("/proc/sys/", "/sys/")
"""The only subtrees under those roots where mutations are allowed."""

_OWN_CONFIG_OPERATIONS = frozenset({"delete", "rename"})
"""The operations the own-configuration rule refuses."""

_DESCENDANT_OPERATIONS = frozenset({"delete", "rename", "chown", "chmod"})
"""The operations whose recursive form walks for protected descendants."""

_checked_paths: dict[str, tuple[str, ...]] = {
    # operation -> which request fields the path rules apply to. A copy's
    # source is a read: only its destination is checked.
    "create": ("target",),
    "edit": ("target",),
    "delete": ("target",),
    "rename": ("target", "destination"),
    "copy": ("destination",),
    "chown": ("target",),
    "chmod": ("target",),
}

_lock = threading.Lock()
_patterns: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern) for pattern in BUILTIN_PROTECTED_PATHS
)
_own_config_path: str | None = None
_data_dir: str | None = None


def builtin_patterns() -> tuple[re.Pattern[str], ...]:
    """The compiled built-in minimum — the set before any configuration."""
    return tuple(re.compile(pattern) for pattern in BUILTIN_PROTECTED_PATHS)


def configure(
    patterns: tuple[re.Pattern[str], ...],
    own_config_path: str | None = None,
    data_dir: str | None = None,
) -> None:
    """Install the effective protected set, own-config path, and data directory.

    The entry point calls this once with the loaded configuration's
    :attr:`~mcp_gentoo.config.ServerConfig.protected_patterns` (the built-in
    minimum unioned with the configured entries), the configuration file's
    path, and the resolved data directory — the journal's home, with the
    ``MCP_GENTOO_DATA_DIR`` override already applied. Until it runs — unit
    tests that never build a server, for instance — the module serves the
    built-in minimum alone, the safe default.
    """
    global _patterns, _own_config_path, _data_dir
    with _lock:
        _patterns = patterns
        _own_config_path = own_config_path
        _data_dir = data_dir
    logger.info(
        "filesystem protection configured: %d pattern(s)%s%s",
        len(patterns),
        f", own-config rule on {own_config_path}" if own_config_path else "",
        f", data-directory rule on {data_dir}" if data_dir else "",
    )


def effective_patterns() -> tuple[re.Pattern[str], ...]:
    """The currently effective compiled patterns."""
    with _lock:
        return _patterns


def own_config_path() -> str | None:
    """The loaded configuration file's path, when :func:`configure` named one."""
    with _lock:
        return _own_config_path


def data_dir() -> str | None:
    """The configured data directory, when :func:`configure` named one."""
    with _lock:
        return _data_dir


class EntryKind(StrEnum):
    """What a path entry is, for the special-file rule and operation semantics."""

    REGULAR = "regular"
    DIRECTORY = "directory"
    SYMLINK = "symlink"
    SPECIAL = "special"


def classify(path: str, *, follow: bool) -> EntryKind:
    """Classify the entry at *path*: regular, directory, symlink, or special.

    ``follow=True`` classifies the symlink's target (what chmod, chown, and
    content reads act on, as POSIX does); ``follow=False`` classifies the
    entry itself (what delete and rename act on — a symlink is deletable,
    its target untouched). Raises :exc:`OSError` when *path* does not exist;
    callers report :data:`~mcp_gentoo.fs_status.NOT_FOUND` themselves.
    """
    info = os.stat(path) if follow else os.lstat(path)
    mode = info.st_mode
    if stat.S_ISREG(mode):
        return EntryKind.REGULAR
    if stat.S_ISDIR(mode):
        return EntryKind.DIRECTORY
    if stat.S_ISLNK(mode):
        return EntryKind.SYMLINK
    return EntryKind.SPECIAL


@dataclass(frozen=True, slots=True)
class ProtectionViolation:
    """One refusal a protection rule produced, phrased for an LLM client.

    Attributes:
        status: The response status — ``protected_path`` for every protection
            rule, ``special_file`` for the special-file refusal.
        rule: The machine-readable rule name (``protected_pattern``,
            ``root_directory``, ``own_config``, ``data_directory``,
            ``pseudo_filesystem``, ``protected_descendants``,
            ``special_file``).
        path: The path that triggered the refusal.
        reason: The human- and LLM-readable reason naming the rule and the
            evidence.
    """

    status: str
    rule: str
    path: str
    reason: str


def _normalize(path: str) -> str:
    """Collapse ``.``/``..`` segments and trailing slashes; absolute required."""
    return os.path.normpath(path)


def _ancestors(path: str) -> Iterator[str]:
    """Yield *path*'s ancestor directories, innermost first, including ``/``."""
    parent = os.path.dirname(path)
    while True:
        yield parent
        if parent in ("", "/"):
            return
        parent = os.path.dirname(parent)


def _match(
    path: str,
    patterns: tuple[re.Pattern[str], ...],
    *,
    resolve: bool,
) -> tuple[re.Pattern[str], str, str] | None:
    """The first ``(pattern, candidate, form)`` protecting *path*, if any.

    A pattern protects when it fullmatches the path or any ancestor of it,
    checked against the literal form and — when ``resolve`` — against the
    symlink-resolved form. The descendant walk passes ``resolve=False``:
    deleting or renaming a tree removes the entries themselves, and a
    symlinked entry's target is not what the operation destroys.
    """
    forms: tuple[str, ...] = (path,)
    if resolve:
        resolved = os.path.realpath(path)
        if resolved != path:
            forms = (path, resolved)
    for form in forms:
        for candidate in (form, *_ancestors(form)):
            for pattern in patterns:
                if pattern.fullmatch(candidate):
                    return pattern, candidate, form
    return None


def _pattern_violation(path: str, match: tuple[re.Pattern[str], str, str]) -> ProtectionViolation:
    pattern, candidate, form = match
    via = "" if form == path else f" (via the resolved form {form!r})"
    return ProtectionViolation(
        status=PROTECTED_PATH,
        rule="protected_pattern",
        path=path,
        reason=(
            f"the path {path!r} is protected: pattern {pattern.pattern!r} fullmatches "
            f"{candidate!r}, which is the path or an ancestor of it{via}"
        ),
    )


def protection_violation(path: str) -> ProtectionViolation | None:
    """The pattern violation for mutating *path*, or ``None`` when unprotected.

    The single-target check: protected patterns over the literal and resolved
    forms, with the ancestor rule. Existence is irrelevant — creating under a
    protected directory is refused before the target exists.
    """
    normalized = _normalize(path)
    with _lock:
        patterns = _patterns
    match = _match(normalized, patterns, resolve=True)
    return None if match is None else _pattern_violation(normalized, match)


def root_rule_violation(path: str) -> ProtectionViolation | None:
    """The root-directory refusal when *path* is ``/`` or a direct child of it."""
    normalized = _normalize(path)
    if normalized == "/" or os.path.dirname(normalized) == "/":
        return ProtectionViolation(
            status=PROTECTED_PATH,
            rule="root_directory",
            path=normalized,
            reason=(
                f"the path {normalized!r} is under the root-directory rule: / is "
                "listing-only, so mutations targeting / or its direct children are "
                "refused — reads, listing, and search under / remain available"
            ),
        )
    return None


def own_config_violation(path: str, operation: str) -> ProtectionViolation | None:
    """The own-configuration refusal when *operation* deletes or renames it.

    The file the server loaded its configuration from refuses delete and
    rename; editing, chmod, and chown stay under the ordinary rules. Both the
    literal and the resolved forms of *path* are compared, so a symlink to
    the configuration counts as the configuration.
    """
    if operation not in _OWN_CONFIG_OPERATIONS:
        return None
    with _lock:
        own = _own_config_path
    if own is None:
        return None
    target_forms = {_normalize(path), os.path.realpath(path)}
    own_forms = {_normalize(own), os.path.realpath(own)}
    if not target_forms & own_forms:
        return None
    return ProtectionViolation(
        status=PROTECTED_PATH,
        rule="own_config",
        path=_normalize(path),
        reason=(
            f"the path {path!r} is the server's own configuration file: it refuses "
            f"{operation} (hard-coded rule); editing it stays under the ordinary rules"
        ),
    )


def _under(path: str, base: str) -> bool:
    """Whether *path* is *base* itself or lies beneath it (literal forms)."""
    normalized = _normalize(path)
    normalized_base = _normalize(base)
    return normalized == normalized_base or normalized.startswith(normalized_base + "/")


def _data_dir_violation(path: str, data: str) -> ProtectionViolation:
    """The data-directory violation naming the rule and the journal's reason."""
    return ProtectionViolation(
        status=PROTECTED_PATH,
        rule="data_directory",
        path=_normalize(path),
        reason=(
            f"the path {path!r} is under the server's data directory {data!r}: the "
            "session journal is the daemon's persistent state, so file-tool "
            "mutations under it refuse automatically — reads, listing, and search "
            "remain available"
        ),
    )


def data_dir_violation(path: str) -> ProtectionViolation | None:
    """The data-directory refusal when *path* is the data directory or beneath it.

    The configured data directory (``[paths] data``) holds the daemon's
    persistent state — the session journal — so file-tool mutations under it
    refuse: the rule is automatic, and configuration adds protections but
    never removes this one. Both the literal and the symlink-resolved forms
    are checked, closing the escape where an unprotected path resolves into
    the journal.
    """
    with _lock:
        data = _data_dir
    if data is None:
        return None
    resolved = os.path.realpath(path)
    data_forms = {_normalize(data), os.path.realpath(data)}
    for form in (_normalize(path), resolved):
        if any(form == base or form.startswith(base + "/") for base in data_forms):
            return _data_dir_violation(path, data)
    return None


def pseudo_filesystem_violation(path: str) -> ProtectionViolation | None:
    """The pseudo-filesystem refusal when *path* lies outside the mutable scope.

    Under ``/proc``, ``/sys``, and ``/dev`` mutations are allowed only for
    regular text files under ``/proc/sys/`` and ``/sys/`` — the kernel-
    tunable surface. Anything else under those roots refuses: a special
    file — device node, fifo, socket — reports ``special_file``, the
    requirement's specific clause; every other path reports ``protected_path``
    naming the pseudo-filesystem rule. Whether the allowed path is a regular
    text file is the content checks' business, not this rule's.
    """
    normalized = _normalize(path)
    under_pseudo = any(
        normalized == root or normalized.startswith(root + "/") for root in _PSEUDO_FILESYSTEM_ROOTS
    )
    if not under_pseudo:
        return None
    if any(normalized.startswith(prefix) for prefix in _PSEUDO_MUTABLE_PREFIXES):
        return None
    # The requirement's specific clause: a special file under the pseudo
    # trees refuses as special_file, not the catch-all below. A path that
    # does not exist yet (the create case) is no special file — classify
    # raises OSError and the catch-all refuses it.
    try:
        special = special_file_violation(path, follow=False)
    except OSError:
        special = None
    if special is not None:
        return special
    return ProtectionViolation(
        status=PROTECTED_PATH,
        rule="pseudo_filesystem",
        path=normalized,
        reason=(
            f"the path {normalized!r} is under the pseudo-filesystem rule: mutations "
            "under /proc, /sys, and /dev are limited to regular text files under "
            "/proc/sys/ and /sys/ — listing, reading, and search stay available"
        ),
    )


def special_file_violation(path: str, *, follow: bool) -> ProtectionViolation | None:
    """The special-file refusal when the entry is neither regular nor a directory.

    ``follow`` selects the semantics: ``True`` for operations that act on a
    symlink's target (chmod, chown, content reads), ``False`` for operations
    that act on the entry itself (delete, rename). A fifo, socket, or device
    node refuses either way.
    """
    kind = classify(path, follow=follow)
    if kind is not EntryKind.SPECIAL:
        return None
    return ProtectionViolation(
        status=SPECIAL_FILE,
        rule="special_file",
        path=path,
        reason=(
            f"the path {path!r} is a special file (fifo, socket, or device node): "
            "mutations and content reads refuse it — stat, listing, and name-only "
            "search over it remain available"
        ),
    )


@dataclass(frozen=True, slots=True)
class DescendantScan:
    """The outcome of a protected-descendant walk.

    Attributes:
        violations: Up to :data:`DESCENDANT_REPORT_LIMIT` violations naming
            protected descendants; a protected subdirectory is reported once
            and its subtree pruned, so one violation may cover many paths.
        truncated: Whether the walk stopped early at the report limit.
    """

    violations: tuple[ProtectionViolation, ...]
    truncated: bool


def _walk_violation(
    path: str,
    patterns: tuple[re.Pattern[str], ...],
    data: str | None,
) -> ProtectionViolation | None:
    """The pattern or data-directory violation for one walked directory.

    The descendant walk is literal — entry paths are matched as given, never
    resolved — so the data-directory check compares literal forms too.
    """
    match = _match(path, patterns, resolve=False)
    if match is not None:
        return _pattern_violation(path, match)
    if data is not None and _under(path, data):
        return _data_dir_violation(path, data)
    return None


def protected_descendants(root: str) -> DescendantScan:
    """Walk *root* for protected paths below it, without following symlinked directories.

    The recursive-operation guard: a recursive delete, a directory rename, a
    recursive chown or chmod would destroy or move protected content —
    including the data directory and the journal inside it — so the
    whole operation refuses when this finds anything. The walk is literal —
    entry paths are matched as given, never resolved — because these
    operations act on the entries themselves, and a symlinked entry's target
    is not what they destroy.
    """
    normalized = _normalize(root)
    with _lock:
        patterns = _patterns
        data = _data_dir
    violations: list[ProtectionViolation] = []
    truncated = False
    for dirpath, dirnames, filenames in os.walk(normalized, followlinks=False):
        if dirpath != normalized:
            violation = _walk_violation(dirpath, patterns, data)
            if violation is not None:
                violations.append(violation)
                dirnames.clear()  # the whole subtree is covered; prune it
                if len(violations) >= resolve_descendant_report_limit():
                    truncated = True
                    break
                continue
        for name in filenames:
            candidate = os.path.join(dirpath, name)
            match = _match(candidate, patterns, resolve=False)
            if match is not None:
                violations.append(_pattern_violation(candidate, match))
                if len(violations) >= resolve_descendant_report_limit():
                    truncated = True
                    break
        if truncated:
            break
    return DescendantScan(tuple(violations), truncated)


def _descendants_reason(scan: DescendantScan) -> str:
    listed = "; ".join(violation.reason for violation in scan.violations)
    suffix = (
        f" (the scan stopped at {resolve_descendant_report_limit()} violation(s); more may exist)"
        if scan.truncated
        else ""
    )
    return f"the operation would touch protected paths inside the target: {listed}{suffix}"


@dataclass(frozen=True, slots=True)
class MutationRequest:
    """One mutation the protection model is asked about.

    Attributes:
        operation: ``create``, ``edit``, ``delete``, ``rename``, ``copy``,
            ``chown``, or ``chmod``.
        target: The path being mutated — a rename's source, a copy's
            destination source, every other operation's subject.
        destination: The rename or copy destination, when the operation has
            one.
        recursive: Whether the caller asked for the recursive form.
    """

    operation: str
    target: str
    destination: str | None = None
    recursive: bool = False


def check_mutation(request: MutationRequest) -> ProtectionViolation | None:
    """The first protection violation for *request*, or ``None`` when allowed.

    The single entry point mutation tools call before touching the filesystem.
    Rules apply in order — root-directory, pseudo-filesystem, own-
    configuration, data-directory, protected patterns — to every path the
    operation mutates (a copy's source is a read and is not checked), then the
    descendant walk when the operation recursively touches a directory or
    renames one: a directory rename always moves its subtree, so it walks
    even without the flag.
    """
    checked = _checked_paths.get(request.operation)
    if checked is None:
        raise ValueError(f"unknown mutation operation {request.operation!r}")
    for field in checked:
        path = request.target if field == "target" else request.destination
        if path is None:
            continue
        for check in (root_rule_violation, pseudo_filesystem_violation):
            violation = check(path)
            if violation is not None:
                return violation
        if request.operation in _OWN_CONFIG_OPERATIONS:
            violation = own_config_violation(path, request.operation)
            if violation is not None:
                return violation
        violation = data_dir_violation(path)
        if violation is not None:
            return violation
        violation = protection_violation(path)
        if violation is not None:
            return violation
    if _descendant_check_needed(request):
        scan = protected_descendants(request.target)
        if scan.violations:
            return ProtectionViolation(
                status=PROTECTED_PATH,
                rule="protected_descendants",
                path=_normalize(request.target),
                reason=_descendants_reason(scan),
            )
    return None


def _descendant_check_needed(request: MutationRequest) -> bool:
    """Whether *request*'s operation walks the target for protected descendants."""
    if request.operation not in _DESCENDANT_OPERATIONS:
        return False
    # A directory rename always moves the subtree; the others only when the
    # caller asked for the recursive form.
    recursive = request.recursive or request.operation == "rename"
    if not recursive:
        return False
    try:
        return classify(request.target, follow=False) is EntryKind.DIRECTORY
    except OSError:
        # A missing or unclassifiable target: the tool's existence check
        # reports it; there is no subtree to protect.
        return False
