"""The package-files adapter (capability: ``package-files``).

Read-only typed facade for the file-listing tool: the installed database's
``CONTENTS`` records, the systemd units those records name, and the
filesystem facts around them. Nothing here mutates by construction — the
module reads the vdb through the same builder pattern the inspection adapter
uses, walks the filesystem, and queries systemd through a read-only
``systemctl show`` (ADR 0012).

Portage access follows the typed-facade conventions (ADR 0003): every
``portage`` import lives inside the builders, every vdb read happens under
the process-wide :data:`_PORTAGE_LOCK` (imported from ``portage_read``, the
same shared lock ``portage_sets`` uses), and the testable core
(:func:`_collect`) receives injected handles and plain values so the unit
suite needs no Gentoo, no systemd, and no real filesystem layout beyond
``tmp_path``.

The runtime-file story (design decisions 5–8): Portage tracks no file a
package creates while running, so runtime directories come from three
sources — the name conventions under the four ``/var`` roots, top-level
entries of those roots owned by one of the package's service users, and the
caller's explicit list. Entries are classified only against the queried
version's own ``CONTENTS``; cross-package attribution is deliberately left
to the caller (design decision 9 and the tool description).
"""

from __future__ import annotations

import grp
import logging
import os
import pwd
import re
import stat
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from mcp_gentoo.portage_compat import warn_if_drift
from mcp_gentoo.portage_read import _PORTAGE_LOCK

logger = logging.getLogger(__name__)

RUNTIME_ROOTS: tuple[str, ...] = ("/var/lib", "/var/log", "/var/cache", "/var/spool")
"""The filesystem roots runtime discovery scans (design decision 5).

The name conventions live under these roots, and the ownership discovery
looks at their top-level entries; recursion happens only inside discovered
runtime directories, never across a whole root. The tuple is a parameter of
the public call so unit tests point it at ``tmp_path``.
"""

SYSTEMCTL = "systemctl"
"""The systemd query command; resolved on the daemon's PATH (ADR 0012)."""

SYSTEMCTL_TIMEOUT_SECONDS: int | None = None
"""How long one ``systemctl show`` query may run before it is killed.

Unset until the entry point bridges ``[timeouts].systemctl`` at startup
(ADR 0033); :func:`resolve_systemctl_timeout` fails loudly when
unconfigured.
"""


def configure_systemctl_timeout(seconds: int) -> None:
    """Bridge the configured systemctl query timeout; called once at startup.

    The loader has already validated the value (positive — the same domain
    call-time enforcement uses), so this only installs it.
    """
    global SYSTEMCTL_TIMEOUT_SECONDS
    SYSTEMCTL_TIMEOUT_SECONDS = seconds


def resolve_systemctl_timeout() -> int:
    """The configured systemctl query timeout.

    Raises:
        RuntimeError: When unconfigured — a programming error surfacing as
            a server fault, never as a caller refusal.
    """
    if SYSTEMCTL_TIMEOUT_SECONDS is None:
        raise RuntimeError(
            "the systemctl timeout is not configured — the entry point must "
            "bridge [timeouts].systemctl before serving"
        )
    return SYSTEMCTL_TIMEOUT_SECONDS


PROGRESS_EVERY = 256
"""How often the runtime walk reports progress and polls the abort flag."""

_UNIT_SUFFIX = ".service"
"""The unit-file suffix the service-user scan reads ``User=`` from."""

_SYSTEMD_MARKER = "/systemd/"
"""The path marker a unit file must carry to be read (design decision 6)."""

_ACCT_USER_TOKEN = re.compile(r"acct-user/[A-Za-z0-9._+-]+")
"""An ``acct-user/*`` reference inside a raw dependency string."""


class FilesStatus(StrEnum):
    """The tool's outcome statuses (spec: package-files)."""

    FOUND = "found"
    NOT_INSTALLED = "not_installed"
    INVALID_ATOM = "invalid_atom"
    INVALID_RUNTIME_PATH = "invalid_runtime_path"


class EntryStatus(StrEnum):
    """Where one listed entry came from (spec: package-files)."""

    INSTALLED = "installed"
    RUNTIME = "runtime"
    MISSING = "missing"


@dataclass(frozen=True, slots=True)
class FileEntry:
    """One file or directory of the file inventory.

    Attributes:
        cpv: The installed version the entry is listed under.
        path: The full path, absolute, as ``CONTENTS`` or the scan recorded
            it (``CONTENTS`` entries already carry ``EPREFIX``).
        type: ``dir``, ``file``, ``symlink``, ``device``, or ``fifo`` —
            what ``lstat`` reports on disk, for every entry that exists. A
            ``missing`` entry keeps the kind its ``CONTENTS`` record
            carries: the disk has nothing left to say. The record is not
            the truth about an entry that exists — the usr-merge alone
            turned 197 recorded ``dir`` paths on the target host into
            symlinks (``/bin -> usr/bin`` and kin), and an entry whose
            mode and size come from the disk must not carry a type from
            the record.
        mode: The symbolic permission string (``stat.filemode``), or
            ``None`` when the entry is missing on disk.
        size: The ``lstat`` size in bytes, or ``None`` when missing.
        owner: The owner's name, or its numeric uid when the name is
            unknown — never ``None`` for an entry that exists.
        group: The group's name, or its numeric gid, likewise.
        status: ``installed``, ``runtime``, or ``missing``.
        target: For symlinks, the ``readlink`` target on disk; ``None``
            otherwise.
    """

    cpv: str
    path: str
    type: str
    mode: str | None
    size: int | None
    owner: str | None
    group: str | None
    status: EntryStatus
    target: str | None = None


@dataclass(frozen=True, slots=True)
class PackageFilesResult:
    """The adapter's answer for one atom (spec: package-files).

    Attributes:
        status: The outcome — ``found``, ``not_installed``, ``invalid_atom``,
            or ``invalid_runtime_path``.
        package: The requested atom, echoed back.
        reason: The human- and LLM-readable reason for a non-``found``
            status; ``None`` when found.
        cpvs: The matched installed versions, sorted; empty unless found.
        entries: Every entry across every matched version, sorted by
            ``(cpv, path)`` — the full list, before pagination.
        total_size: The sum of the sizes of the existing non-directory
            entries over the full list (spec).
        runtime_directories: The directories the runtime scan walked,
            sorted — where the ``runtime`` entries came from.
        service_users: The service users the resolution settled on, sorted.
        warnings: Degraded-resolution notes (an unavailable systemd query,
            an unreadable unit file) — what the spec's graceful-degradation
            requirement asks the result to report.
    """

    status: FilesStatus
    package: str
    reason: str | None
    cpvs: tuple[str, ...]
    entries: tuple[FileEntry, ...]
    total_size: int
    runtime_directories: tuple[str, ...]
    service_users: tuple[str, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ContentsEntry:
    """One parsed ``CONTENTS`` line.

    Attributes:
        kind: The record kind — ``dir``, ``dev``, ``fif``, ``obj``, or
            ``sym`` (the grammar verified against ``dblink._contents_re``).
        path: The recorded absolute path, spaces included.
        target: For ``sym`` records, the recorded symlink target; ``None``
            for every other kind. The on-disk ``readlink`` value wins in
            the entry facts — the record is the package's claim, the disk
            is the current truth.
        md5: For ``obj`` records, the recorded md5 — recovered while the
            two trailing fields are split off the right; ``None`` for
            every other kind. The config-updates owner lookup reports it.
    """

    kind: str
    path: str
    target: str | None = None
    md5: str | None = None


@dataclass(frozen=True, slots=True)
class _Facts:
    """The ``lstat`` facts of one path that exists on disk."""

    type: str
    mode: str
    size: int
    owner: str
    group: str
    target: str | None


@dataclass(frozen=True, slots=True)
class _VdbFacts:
    """Everything the locked vdb phase reads, handed to the core.

    Attributes:
        cpvs: The matched installed versions, sorted.
        contents: Per CPV, the raw ``CONTENTS`` body (``""`` when the
            version records none).
        deps: Per CPV, the raw ``(DEPEND, RDEPEND)`` pair.
        pkg_name: The atom's package name — the name convention's key.
        acct_users: The installed ``acct-user`` CPs the naming convention
            named (``acct-user/<pkg>`` and ``acct-user/_<pkg>``).
    """

    cpvs: tuple[str, ...]
    contents: dict[str, str]
    deps: dict[str, tuple[str, str]]
    pkg_name: str
    acct_users: tuple[str, ...]


# --- CONTENTS parsing: pure, no Portage -----------------------------------


_CONTENT_KINDS = frozenset({"dir", "dev", "fif", "obj", "sym"})
"""The record kinds the ``CONTENTS`` grammar carries (verified against
``dblink._contents_re`` in Portage 3.0.83)."""

_KIND_TO_TYPE: dict[str, str] = {
    "dir": "dir",
    "dev": "device",
    "fif": "fifo",
    "obj": "file",
    "sym": "symlink",
}
"""Maps a ``CONTENTS`` kind onto the entry ``type`` vocabulary."""


def parse_contents(raw: str) -> tuple[ContentsEntry, ...]:
    """Parse a ``CONTENTS`` body into entries; malformed lines are skipped.

    The line grammar (task 1.1, verified against ``dblink._contents_re``
    and the target host's 2172 ``CONTENTS`` files):

    - ``dir|dev|fif <path>`` — a directory, device, or FIFO record; the
      path may contain spaces and runs to end of line.
    - ``obj <path> <md5> <mtime>`` — a regular file; the two trailing
      fields are fixed, so the path is whatever precedes them (spaces
      included).
    - ``sym <path> -> <target> <mtime>`` — a symlink; the legacy stat-tuple
      form of ``<mtime>`` is tolerated because the target split does not
      depend on it.

    An unrecognized line is logged to stderr and skipped: a corrupted
    ``CONTENTS`` must not fail the call, and the log keeps it visible.
    """
    entries: list[ContentsEntry] = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        parsed = parse_contents_line(line)
        if parsed is None:
            logger.warning("skipping malformed CONTENTS line: %r", line)
            continue
        entries.append(parsed)
    return tuple(entries)


def parse_contents_line(line: str) -> ContentsEntry | None:
    """One ``CONTENTS`` line as a :class:`ContentsEntry`, or ``None`` when
    it does not parse.

    The line grammar is shared with the config-updates owner lookup (the
    five forms, verified against ``dblink._contents_re``): ``dir``/``dev``/
    ``fif`` carry the path to end of line; ``obj`` splits its fixed
    ``<md5> <mtime>`` trailing fields off the right so the path keeps its
    spaces and the md5 rides on the record; ``sym`` partitions on
    ``" -> "`` and tolerates the legacy stat-tuple ``<mtime>`` by detecting
    its opening parenthesis instead of splitting on spaces.
    """
    kind, _, rest = line.partition(" ")
    if kind not in _CONTENT_KINDS or not rest:
        return None
    if kind in ("dir", "dev", "fif"):
        return ContentsEntry(kind=kind, path=rest)
    if kind == "obj":
        # obj <path> <md5> <mtime>: the two trailing fields are fixed, so
        # split them off the right and the path is whatever precedes.
        head, sep, _mtime = rest.rpartition(" ")
        path, sep2, md5 = head.rpartition(" ")
        if not sep or not sep2 or not path:
            return None
        return ContentsEntry(kind=kind, path=path, md5=md5)
    # sym <path> -> <target> <mtime>; the legacy form carries a stat tuple
    # instead of the mtime. The tuple contains spaces, so it is detected by
    # its opening parenthesis rather than split on spaces.
    path, arrow, tail = rest.partition(" -> ")
    if not arrow or not path:
        return None
    tuple_at = tail.find(" (")
    if tuple_at != -1 and tail.endswith(")"):
        target = tail[:tuple_at]
    else:
        target, sep, _mtime = tail.rpartition(" ")
        if not sep:
            return None
    if not target:
        return None
    return ContentsEntry(kind=kind, path=path, target=target)


# --- Filesystem facts ------------------------------------------------------


def _owner_name(uid: int) -> str:
    """The owner name for *uid*, falling back to the numeric id."""
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def _group_name(gid: int) -> str:
    """The group name for *gid*, falling back to the numeric id."""
    try:
        return grp.getgrgid(gid).gr_name
    except KeyError:
        return str(gid)


def _type_of(st: os.stat_result) -> str:
    """The entry ``type`` for an ``lstat`` result."""
    if stat.S_ISDIR(st.st_mode):
        return "dir"
    if stat.S_ISLNK(st.st_mode):
        return "symlink"
    if stat.S_ISCHR(st.st_mode) or stat.S_ISBLK(st.st_mode):
        return "device"
    if stat.S_ISFIFO(st.st_mode):
        return "fifo"
    return "file"


def _facts_of(st: os.stat_result, path: str) -> _Facts:
    """Build the facts of one ``lstat`` result; symlink targets via
    ``readlink`` — the on-disk truth (design decision 4)."""
    target: str | None = None
    if stat.S_ISLNK(st.st_mode):
        try:
            target = os.readlink(path)
        except OSError as exc:  # pragma: no cover — lstat succeeded a moment ago
            logger.warning("cannot read the link target of %s: %s", path, exc)
    return _Facts(
        type=_type_of(st),
        mode=stat.filemode(st.st_mode),
        size=st.st_size,
        owner=_owner_name(st.st_uid),
        group=_group_name(st.st_gid),
        target=target,
    )


def _lstat_facts(path: str) -> _Facts | None:
    """The facts of *path* on disk; ``None`` when it cannot be stat'ed."""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return _facts_of(st, path)


def _user_exists(name: str) -> bool:
    """Whether *name* resolves to an account — a name, or a numeric uid
    string (``User=%i`` on ``user@.service`` yields uids)."""
    try:
        pwd.getpwnam(name)
        return True
    except KeyError:
        pass
    try:
        pwd.getpwuid(int(name))
        return True
    except (KeyError, ValueError):
        return False


# --- Service users: units, dependencies, naming convention ----------------


def _is_unit_file(entry: ContentsEntry) -> bool:
    """Whether a ``CONTENTS`` entry is a systemd unit file to read."""
    return (
        entry.kind == "obj" and entry.path.endswith(_UNIT_SUFFIX) and _SYSTEMD_MARKER in entry.path
    )


def _read_unit_users(path: str) -> tuple[list[str], list[str]] | None:
    """The ``User=`` values of one unit file, split into plain and
    templated; ``None`` when the file cannot be read.

    ``root`` and empty values are dropped here (spec: a root user is
    ignored); values carrying a ``%`` specifier need an instance and are
    returned for template resolution (design decision 6).
    """
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError as exc:
        logger.warning("cannot read unit file %s: %s", path, exc)
        return None
    plain: list[str] = []
    templated: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("User="):
            continue
        value = line[len("User=") :].strip()
        if not value or value == "root":
            continue
        (templated if "%" in value else plain).append(value)
    return plain, templated


def _template_prefix(unit_path: str) -> str | None:
    """The prefix of a ``<prefix>@.service`` template unit, else ``None``."""
    name = os.path.basename(unit_path)
    if not name.endswith("@.service"):
        return None
    return name[: -len("@.service")]


def _expand_user_template(template: str, prefix: str, unit_name: str) -> str | None:
    """Expand the systemd specifiers of one ``User=`` template for one
    instance; ``None`` when the template carries a specifier this module
    does not know (the value is then discarded, never guessed).

    Supported: ``%%`` (literal), ``%i``/``%I`` (the instance name), ``%n``
    (the full unit name), ``%p`` (the prefix).
    """
    if not unit_name.startswith(f"{prefix}@") or not unit_name.endswith(".service"):
        return None
    instance = unit_name[len(prefix) + 1 : -len(".service")]
    out: list[str] = []
    i = 0
    while i < len(template):
        char = template[i]
        if char != "%":
            out.append(char)
            i += 1
            continue
        if i + 1 >= len(template):
            return None
        following = template[i + 1]
        if following == "%":
            out.append("%")
        elif following in ("i", "I"):
            out.append(instance)
        elif following == "n":
            out.append(unit_name)
        elif following == "p":
            out.append(prefix)
        else:
            return None
        i += 2
    return "".join(out)


def _spawn(command: list[str]) -> subprocess.Popen[bytes]:
    """Spawn *command*, capturing its streams; the unit suite replaces this
    (the ``repo_sync._spawn`` pattern, ADR 0012)."""
    return subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def _query_systemctl(pattern: str) -> str | None:
    """One read-only ``systemctl show`` query for a unit glob.

    Returns the decoded stdout, or ``None`` when the query degrades — the
    binary missing, a non-zero exit, or a timeout (spec: systemd
    unavailability degrades gracefully; the contribution disappears, the
    call does not).
    """
    command = [
        SYSTEMCTL,
        "show",
        pattern,
        "--property=Id",
        "--property=ActiveState",
        "--property=UnitFileState",
    ]
    try:
        process = _spawn(command)
    except OSError as exc:
        logger.warning("systemctl query unavailable (%s): %s", pattern, exc)
        return None
    try:
        stdout, _stderr = process.communicate(timeout=resolve_systemctl_timeout())
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        logger.warning("systemctl query timed out: %s", pattern)
        return None
    if process.returncode != 0:
        logger.warning("systemctl query %s exited %s", pattern, process.returncode)
        return None
    return stdout.decode("utf-8", errors="replace")


@dataclass(frozen=True, slots=True)
class _Instance:
    """One unit instance ``systemctl show`` reported.

    Attributes:
        id: The unit id, e.g. ``ly@tty11.service``.
        active: Its ``ActiveState``.
        unit_file: Its ``UnitFileState``.
    """

    id: str
    active: str
    unit_file: str


def _parse_instances(output: str) -> list[_Instance]:
    """Parse ``systemctl show`` key=value output into instances.

    A new ``Id=`` line starts a new instance; the other properties follow
    it. Unknown keys are ignored — the parse is tolerant of format drift
    (design: risks).
    """
    instances: list[_Instance] = []
    current: dict[str, str] = {}

    def flush() -> None:
        unit_id = current.get("Id")
        if unit_id:
            instances.append(
                _Instance(
                    id=unit_id,
                    active=current.get("ActiveState", ""),
                    unit_file=current.get("UnitFileState", ""),
                )
            )

    for line in output.splitlines():
        line = line.strip()
        if not line or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if key == "Id":
            flush()
            current = {}
        current[key] = value.strip()
    flush()
    return instances


def _resolve_template_users(
    templates: dict[str, list[str]],
) -> tuple[list[str], list[str]]:
    """Resolve templated ``User=`` values through the instances of their
    unit templates; returns ``(users, warnings)``.

    Only active or enabled instances contribute (spec: the volume of
    instances); a query that degrades yields a warning and no users, a
    query that finds no instances simply contributes nothing.
    """
    users: list[str] = []
    warnings: list[str] = []
    for prefix in sorted(templates):
        values = templates[prefix]
        output = _query_systemctl(f"{prefix}@*")
        if output is None:
            warnings.append(
                f"the systemctl query for {prefix}@* failed; its template "
                "User= values were not resolved"
            )
            continue
        for instance in _parse_instances(output):
            if not (instance.active == "active" or instance.unit_file == "enabled"):
                continue
            for template in values:
                expanded = _expand_user_template(template, prefix, instance.id)
                if expanded is not None:
                    users.append(expanded)
    return users, warnings


def _acct_user_packages(raw_deps: str, dep_cp: Callable[[str], str | None]) -> list[str]:
    """The package names of the ``acct-user/*`` references inside raw
    dependency strings, via the injected Portage atom parser."""
    names: list[str] = []
    for match in _ACCT_USER_TOKEN.finditer(raw_deps):
        cp = dep_cp(match.group(0))
        if cp is None:
            continue
        category, _, package = cp.partition("/")
        if category == "acct-user" and package:
            names.append(package)
    return names


# --- Runtime discovery and walk (design decisions 5, 8) -------------------


def _discover_runtime_dirs(
    pkg_name: str,
    roots: Sequence[str],
    users: frozenset[str],
    explicit: Sequence[str],
) -> list[str]:
    """The runtime directories to walk, sorted and deduplicated.

    Three sources, unioned (spec): the name conventions
    (``<root>/<pkg_name>``), the top-level entries of the roots owned by
    any service user, and the caller's explicit paths. A root that cannot
    be scanned is logged and skipped; an explicit path that does not exist
    contributes nothing at walk time.
    """
    found: set[str] = set()
    for root in roots:
        candidate = os.path.join(root, pkg_name)
        if os.path.isdir(candidate):
            found.add(candidate)
        try:
            entries = list(os.scandir(root))
        except OSError as exc:
            logger.debug("cannot scan runtime root %s: %s", root, exc)
            continue
        for entry in entries:
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError as exc:
                logger.warning("cannot stat %s: %s", entry.path, exc)
                continue
            if _owner_name(st.st_uid) in users:
                # A directory becomes a walk root; a stray file directly
                # under a root is a runtime candidate on its own (the walk
                # records non-directory discoveries as-is).
                found.add(entry.path)
    found.update(explicit)
    return sorted(found)


@dataclass
class _RuntimeScan:
    """Mutable state of one runtime walk.

    Attributes:
        candidates: ``(path, facts)`` pairs for every entry the walk
            recorded — files, symlinks, devices, FIFOs, and directories
            alike (the output lists directories too, spec).
        seen: The recorded paths, for deduplication when two discovered
            directories nest (an explicit path inside another explicit
            path).
        count: Entries recorded so far — the progress counter.
    """

    candidates: list[tuple[str, _Facts]]
    seen: set[str]
    count: int = 0

    def record(self, path: str, facts: _Facts) -> None:
        if path not in self.seen:
            self.seen.add(path)
            self.candidates.append((path, facts))
            self.count += 1


def _scan_runtime_dirs(
    dirs: Sequence[str],
    *,
    progress: Callable[[int, int], None] | None,
    should_abort: Callable[[], bool] | None,
) -> _RuntimeScan:
    """Walk every discovered runtime directory and record its entries.

    The walk is explicit: ``lstat`` on every discovered path (recorded
    first — the runtime root itself is an entry like any other), ``scandir``
    per directory, and recursion only into directories — a symlink to a
    directory is recorded, never followed (``followlinks=False``). Progress
    is reported every :data:`PROGRESS_EVERY` entries and the abort flag is
    polled per path; an abort stops the walk with what it has (the
    scan-runner convention: cancellation is a request, not a command).
    """
    scan = _RuntimeScan(candidates=[], seen=set())
    stack = list(dirs)
    next_report = PROGRESS_EVERY
    while stack:
        if should_abort is not None and should_abort():
            break
        path = stack.pop()
        try:
            st = os.lstat(path)
        except OSError as exc:
            logger.debug("runtime path %s vanished or is unreadable: %s", path, exc)
            continue
        facts = _facts_of(st, path)
        scan.record(path, facts)
        if facts.type == "dir":
            stack.extend(_scan_one_level(path, scan))
        if progress is not None and scan.count >= next_report:
            progress(scan.count, 0)
            next_report += PROGRESS_EVERY
    return scan


def _scan_one_level(directory: str, scan: _RuntimeScan) -> list[str]:
    """Record one directory's entries; returns its subdirectories to walk.

    An unreadable directory is logged and skipped — one bad subtree never
    fails the call, and the log keeps it visible (nothing hidden).
    """
    subdirs: list[str] = []
    try:
        entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
    except OSError as exc:
        logger.warning("cannot scan runtime directory %s: %s", directory, exc)
        return subdirs
    for entry in entries:
        try:
            st = entry.stat(follow_symlinks=False)
        except OSError as exc:
            logger.warning("cannot stat %s: %s", entry.path, exc)
            continue
        facts = _facts_of(st, entry.path)
        scan.record(entry.path, facts)
        if facts.type == "dir":
            subdirs.append(entry.path)
    return subdirs


# --- The testable core: injected handles and plain values ------------------


def _automatic_service_users(
    facts: _VdbFacts,
    parsed: dict[str, tuple[ContentsEntry, ...]],
    dep_cp: Callable[[str], str | None],
) -> tuple[frozenset[str], list[str]]:
    """Resolve the service users automatically; returns ``(users, warnings)``.

    The union of the three automatic sources (design decision 6): ``User=``
    values from the package's own unit files — plain values as-is, templated
    values through their instances — ``acct-user/*`` packages named in the
    installed versions' dependency records, and the naming convention
    (``acct-user/<pkg>`` / ``acct-user/_<pkg>``, resolved in the locked
    phase). Resolved users that do not exist on the host are discarded.
    """
    users: set[str] = set()
    templates: dict[str, list[str]] = {}
    warnings: list[str] = []
    for cpv in facts.cpvs:
        for entry in parsed[cpv]:
            if not _is_unit_file(entry):
                continue
            read = _read_unit_users(entry.path)
            if read is None:
                warnings.append(f"cannot read the unit file {entry.path}")
                continue
            plain, templated = read
            users.update(plain)
            if not templated:
                continue
            prefix = _template_prefix(entry.path)
            if prefix is None:
                warnings.append(
                    f"the unit file {entry.path} carries a templated User= "
                    "outside a template unit; it was ignored"
                )
                continue
            templates.setdefault(prefix, []).extend(templated)
    for cpv in facts.cpvs:
        depend, rdepend = facts.deps[cpv]
        users.update(_acct_user_packages(f"{depend} {rdepend}", dep_cp))
    users.update(facts.acct_users)
    template_users, template_warnings = _resolve_template_users(templates)
    users.update(template_users)
    warnings.extend(template_warnings)
    known = frozenset(name for name in users if _user_exists(name))
    return known, warnings


def _collect(
    atom: str,
    runtime_paths: Sequence[str],
    service_users: Sequence[str] | None,
    facts: _VdbFacts,
    dep_cp: Callable[[str], str | None],
    *,
    roots: Sequence[str],
    progress: Callable[[int, int], None] | None,
    should_abort: Callable[[], bool] | None,
) -> PackageFilesResult:
    """Assemble the file inventory from injected handles — no Portage
    import here, which is what lets the unit suite exercise the whole path
    with fakes and a ``tmp_path`` filesystem."""
    # 1. Parse every matched version's CONTENTS (design decision 3).
    parsed = {cpv: parse_contents(facts.contents[cpv]) for cpv in facts.cpvs}

    # 2. The installed entries: every CONTENTS record, stat'ed on the spot
    #    (design decision 4); a record whose path is gone becomes `missing`.
    #    The type of an entry that exists is what the disk says, never what
    #    the record claimed: the usr-merge turned 197 recorded `dir` paths
    #    on the target host into symlinks, and an entry whose mode and size
    #    come from the disk must not carry a type from the record.
    entries: list[FileEntry] = []
    for cpv in facts.cpvs:
        for record in parsed[cpv]:
            found = _lstat_facts(record.path)
            if found is None:
                # Gone from disk: the record's kind is the only type there
                # is — the disk has nothing left to say.
                entries.append(
                    FileEntry(
                        cpv=cpv,
                        path=record.path,
                        type=_KIND_TO_TYPE[record.kind],
                        mode=None,
                        size=None,
                        owner=None,
                        group=None,
                        status=EntryStatus.MISSING,
                    )
                )
                continue
            entries.append(
                FileEntry(
                    cpv=cpv,
                    path=record.path,
                    type=found.type,
                    mode=found.mode,
                    size=found.size,
                    owner=found.owner,
                    group=found.group,
                    status=EntryStatus.INSTALLED,
                    target=found.target if found.type == "symlink" else None,
                )
            )

    # 3. The service users: the parameter overrides, the automatic sources
    #    union otherwise (spec; design decision 6).
    warnings: list[str] = []
    if service_users is not None:
        users = frozenset(service_users)
    else:
        users, warnings = _automatic_service_users(facts, parsed, dep_cp)

    # 4. Runtime discovery and walk (design decisions 5, 8).
    discovered = _discover_runtime_dirs(facts.pkg_name, roots, users, runtime_paths)
    scan = _scan_runtime_dirs(discovered, progress=progress, should_abort=should_abort)

    # 5. Classification: a discovered path recorded for the queried version
    #    keeps `installed` (spec: precedence); everything else is `runtime`,
    #    listed under every matched version.
    for cpv in facts.cpvs:
        own = {record.path for record in parsed[cpv]}
        for path, found in scan.candidates:
            if path in own:
                continue
            entries.append(
                FileEntry(
                    cpv=cpv,
                    path=path,
                    type=found.type,
                    mode=found.mode,
                    size=found.size,
                    owner=found.owner,
                    group=found.group,
                    status=EntryStatus.RUNTIME,
                    target=found.target if found.type == "symlink" else None,
                )
            )

    # 6. Deterministic order and totals (design decision 9).
    entries.sort(key=lambda entry: (entry.cpv, entry.path))
    total_size = sum(
        entry.size for entry in entries if entry.size is not None and entry.type != "dir"
    )
    return PackageFilesResult(
        status=FilesStatus.FOUND,
        package=atom,
        reason=None,
        cpvs=facts.cpvs,
        entries=tuple(entries),
        total_size=total_size,
        runtime_directories=tuple(discovered),
        service_users=tuple(sorted(users)),
        warnings=tuple(warnings),
    )


# --- Portage wiring: the only place ``portage`` is imported ----------------


def _build_atom_validator() -> Callable[[str], bool]:
    """Bind the atom validator to ``portage.dep.Atom`` — the same shape
    ``portage_read`` uses: ``Atom`` refuses exactly the forms
    query-conventions rejects, and the exception type varies across Portage
    versions, so any failure counts as invalid."""
    from portage.dep import Atom

    def validate(atom: str) -> bool:
        try:
            Atom(atom)
        except Exception as exc:
            warn_if_drift(exc, "portage_files._build_atom_validator/Atom")
            return False
        return True

    return validate


def _build_dep_cp() -> Callable[[str], str | None]:
    """Bind the dependency-token parser: ``Atom(token).cp`` normalises an
    ``acct-user/*`` reference (operator, slot suffix, USE bracket included)
    to its bare ``category/package``; an unparseable token yields ``None``
    and is dropped."""
    from portage.dep import Atom

    def dep_cp(token: str) -> str | None:
        try:
            cp: str = Atom(token).cp
            return cp or None
        except Exception as exc:
            warn_if_drift(exc, "portage_files._build_dep_cp/Atom")
            return None

    return dep_cp


def _build_package_name() -> Callable[[str], str]:
    """Bind the atom package-name reader: the name the runtime conventions
    key on (``=dev-libs/libev-4.33`` → ``libev``)."""
    from portage.dep import Atom

    def package_name(atom: str) -> str:
        name: str = Atom(atom).package_name
        return name

    return package_name


def _read_vdb(atom: str) -> _VdbFacts | None:
    """The locked vdb phase: match the atom and read every record the core
    needs, all under :data:`_PORTAGE_LOCK` (trap 7 serialisation). The
    caller validates the atom before calling and shapes the outcomes.

    Returns ``None`` when the atom matches no installed version — the
    installed database is the only source of file records, so that outcome
    is definitive (spec: ``not_installed``).
    """
    settings = _build_settings()
    vardb = _build_vardb(settings)
    cpvs = tuple(sorted(vardb.match(atom)))
    if not cpvs:
        return None
    pkg_name: str = _build_package_name()(atom)
    contents = {cpv: vardb.aux_get(cpv, ("CONTENTS",))[0] for cpv in cpvs}
    deps = {cpv: tuple(vardb.aux_get(cpv, ("DEPEND", "RDEPEND"))) for cpv in cpvs}
    # The naming convention (design decision 6): the user an acct-user
    # package creates is the package's own name — `acct-user/postgres`
    # gives `postgres`, `acct-user/_postgres` gives `_postgres`.
    acct_users = tuple(
        candidate.partition("/")[2]
        for candidate in (f"acct-user/{pkg_name}", f"acct-user/_{pkg_name}")
        if vardb.match(candidate)
    )
    return _VdbFacts(
        cpvs=cpvs,
        contents=contents,
        deps=deps,
        pkg_name=pkg_name,
        acct_users=acct_users,
    )


def _build_settings() -> Any:
    """Construct the settings snapshot — the ``portage_read`` shape, trap
    19's ``config_root="/"`` with the process environment."""
    import portage

    return portage.config(config_root="/", env=dict(os.environ))


def _build_vardb(settings: Any) -> Any:
    """Open the installed database.

    Trap 1: the class is ``vardbapi`` and lives in ``vartree``.
    Trap 7: bind settings as a keyword — the first positional parameter is
    an unused legacy ``categories``, and a positional call silently falls
    back to the racy global-settings proxy.
    """
    from portage.dbapi.vartree import vardbapi

    return vardbapi(settings=settings)


# --- The installed-records call (package-documentation) ----------------------


@dataclass(frozen=True, slots=True)
class InstalledRecord:
    """One installed version's documentation-relevant records.

    Attributes:
        cpv: The full ``category/package-version`` identifier.
        entries: The parsed ``CONTENTS`` records — every kind the grammar
            carries; the caller classifies what is documentation.
        vdb_ebuild: The path of the installed database's copy of the
            version's ebuild (``<vdb>/<cat>/<pf>/<pf>.ebuild``).
    """

    cpv: str
    entries: tuple[ContentsEntry, ...]
    vdb_ebuild: str


def installed_records(atom: str) -> tuple[InstalledRecord, ...] | None:
    """The installed database's records for the atom's matched versions.

    The package-documentation map needs exactly this slice of the vdb:
    per installed CPV, the parsed CONTENTS and the ebuild copy's path —
    no runtime walk, no systemd queries (``list_package_files`` is the
    tool for the full inventory). One locked phase, one settings
    snapshot, deterministic CPV order.

    Args:
        atom: A validated package atom in the query-conventions grammar.

    Returns:
        One :class:`InstalledRecord` per matched installed version, or
        ``None`` when no installed version matches — the definitive
        not-installed outcome, never an empty tuple that could be
        mistaken for "installed with no records".
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        vardb = _build_vardb(settings)
        cpvs = tuple(sorted(vardb.match(atom)))
        if not cpvs:
            return None
        return tuple(
            InstalledRecord(
                cpv=cpv,
                entries=parse_contents(vardb.aux_get(cpv, ("CONTENTS",))[0]),
                vdb_ebuild=_vdb_ebuild_path(vardb, cpv),
            )
            for cpv in cpvs
        )


def _vdb_ebuild_path(vardb: Any, cpv: str) -> str:
    """The vdb's ebuild copy for one CPV, via Portage's own path API.

    The filename is the package's ``pf`` (package-version with its
    revision when there is one) — ``catpkgsplit`` is the only correct
    splitter (package names carry hyphens). The path is reported whether
    or not the file exists; the caller's stat decides.
    """
    from portage.versions import catpkgsplit

    _cat, pkg, ver, rev = catpkgsplit(cpv)
    pf = f"{pkg}-{ver}" if rev == "r0" else f"{pkg}-{ver}-{rev}"
    return str(vardb.getpath(cpv, f"{pf}.ebuild"))


# --- The public call --------------------------------------------------------


def _empty_result(status: FilesStatus, atom: str, reason: str) -> PackageFilesResult:
    """A payload-free result: every error status carries empty lists and a
    reason (spec: structured rejections, nothing silent)."""
    return PackageFilesResult(
        status=status,
        package=atom,
        reason=reason,
        cpvs=(),
        entries=(),
        total_size=0,
        runtime_directories=(),
        service_users=(),
        warnings=(),
    )


def list_package_files(
    atom: str,
    runtime_paths: Sequence[str] = (),
    service_users: Sequence[str] | None = None,
    *,
    progress: Callable[[int, int], None] | None = None,
    should_abort: Callable[[], bool] | None = None,
    roots: Sequence[str] = RUNTIME_ROOTS,
) -> PackageFilesResult:
    """List the files one package owns — installed records and runtime
    content alike (spec: package-files).

    Read only by construction: nothing is created, modified, or deleted,
    the installed database is never written, and the systemd query is
    ``systemctl show`` — a read (ADR 0012). The repository tree is never
    read, so no sync guard applies (design decision 2).

    Args:
        atom: A package atom in the query-conventions grammar.
        runtime_paths: Additional runtime directories, unioned with the
            discovered sources; every path must be absolute.
        service_users: Named service users; when given, automatic
            resolution is skipped entirely (spec: the override).
        progress: The scan runner's progress callback, ``(done, total)``.
        should_abort: The scan runner's cooperative abort poll.
        roots: The runtime roots — the injectable seam unit tests use
            (design decision 5); the daemon keeps :data:`RUNTIME_ROOTS`.

    Returns:
        A :class:`PackageFilesResult` — the full entry list before
        pagination, the totals, the runtime directories walked, the service
        users settled on, and any degradation warnings.
    """
    # 1. The explicit runtime paths are validated before any work: a
    #    relative path is caller misuse, rejected with a structured reason
    #    and no scan (spec).
    for path in runtime_paths:
        if not os.path.isabs(path):
            return _empty_result(
                FilesStatus.INVALID_RUNTIME_PATH,
                atom,
                f"the runtime path {path!r} is not absolute — runtime paths are "
                "used exactly as given, never resolved against a directory",
            )

    # 2. The locked vdb phase: validation, matching, and every record read
    #    happen here; the filesystem walk and the systemd queries run
    #    outside the lock so one call never blocks the other tools' Portage
    #    access for the walk's duration.
    with _PORTAGE_LOCK:
        if not _build_atom_validator()(atom):
            return _empty_result(
                FilesStatus.INVALID_ATOM,
                atom,
                f"{atom!r} is not a valid package atom — the accepted forms are "
                "category/package, =category/package-version, operator forms, "
                "slot suffixes, and USE-dependency suffixes (query conventions)",
            )
        vdb_facts = _read_vdb(atom)
    if vdb_facts is None:
        return _empty_result(
            FilesStatus.NOT_INSTALLED,
            atom,
            f"no installed version matches {atom!r} — the installed database is "
            "the only source of file records, so a tree-only package has no "
            "files to list",
        )

    # 3. The testable core, with the injected atom parser.
    return _collect(
        atom,
        runtime_paths,
        service_users,
        vdb_facts,
        _build_dep_cp(),
        roots=roots,
        progress=progress,
        should_abort=should_abort,
    )
