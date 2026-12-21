"""The source-extraction engine (capability: ``package-source-extraction``).

No Portage import lives here: the version facts (CPV and SRC_URI) arrive
as parameters from the typed facade, and the download step is an injected
hook — in production ``emerge --fetchonly``, in unit tests a fake. That
keeps the whole engine unit-testable without Gentoo: fabricated archives
in a temporary scratch root, a fabricated DISTDIR, a fabricated fetch.

The engine's job, per version: parse SRC_URI into distfile entries,
download the missing ones through Portage, unpack every archive that is
present under ``<scratch_root>/<category>-<package>-<version>/<stem>/``,
and account for every entry — nothing is silently dropped (the spec: the
result accounts for every distfile). Writes are confined to the scratch
root; the protection model is consulted for it before anything is
created (design decisions 4–5).

Unpacking is safe by construction: tar goes through the stdlib safe
filter (``filter='data'``) **plus** an explicit member validation that
refuses absolute paths and parent traversal outright — the stdlib filter
strips a leading slash instead of refusing, and the spec asks for
refusal. Zip has no stdlib filter, so the same validation guards it.
zstd goes through the external tools (``zstd -d -c`` piped into
``tar -xf -``) with the byte budget enforced by the pump itself; when
``zstd`` is not installed the entry reports ``missing_dependency``
naming the package — the explicit-dependency principle of the earlier
changes (design decisions 5–6).
"""

from __future__ import annotations

import logging
import os
import shutil
import stat
import subprocess
import tarfile
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Any, Literal

from mcp_gentoo.path_protection import MutationRequest, check_mutation

logger = logging.getLogger(__name__)

DEFAULT_SCRATCH_ROOT = "/tmp/mcp-gentoo"
"""The scratch root the extraction lands under when nothing is configured.

``/tmp`` is cleared on reboot, so the cache policy is free — no sweeper,
no registry (design decision 4). An administrator on a tmpfs host can
point the configurable root at disk.
"""

DEFAULT_MAX_TOTAL_BYTES = 512 * 1024 * 1024
"""The per-call extracted-bytes cap default: 512 MiB."""

DEFAULT_MAX_FILES = 20000
"""The per-call extracted-file-count cap default."""

DEFAULT_DOWNLOAD_TIMEOUT_SECONDS = 300
"""The per-version ``emerge --fetchonly`` timeout default: 300 s."""


@dataclass(frozen=True, slots=True)
class ExtractionLimits:
    """The bounds one engine call runs under (design decisions 5, 8)."""

    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES
    max_files: int = DEFAULT_MAX_FILES
    download_timeout_seconds: int = DEFAULT_DOWNLOAD_TIMEOUT_SECONDS


class DistfileStatus(StrEnum):
    """The per-entry outcome statuses the spec fixes.

    The set is the result vocabulary: every distfile of every processed
    version carries exactly one, and the overall status is computed from
    them — nothing is dropped, nothing is implied.
    """

    EXTRACTED = "extracted"
    ALREADY_EXTRACTED = "already_extracted"
    DOWNLOAD_FAILED = "download_failed"
    EXTRACT_FAILED = "extract_failed"
    LIMITS_EXCEEDED = "limits_exceeded"
    MISSING_DEPENDENCY = "missing_dependency"
    UNSUPPORTED_FORMAT = "unsupported_format"
    SKIPPED = "skipped"


#: The statuses that count as failures when computing the overall status.
FAILURE_STATUSES = frozenset(
    {
        DistfileStatus.DOWNLOAD_FAILED,
        DistfileStatus.EXTRACT_FAILED,
        DistfileStatus.LIMITS_EXCEEDED,
        DistfileStatus.MISSING_DEPENDENCY,
        DistfileStatus.UNSUPPORTED_FORMAT,
    }
)


@dataclass(frozen=True, slots=True)
class DistfileSource:
    """One SRC_URI entry, parsed — a pure result, no I/O behind it."""

    uri: str
    """The entry verbatim as SRC_URI records it (``+`` prefixes included)."""

    filename: str
    """The distfile's name in DISTDIR — the rename target when ``=>`` renames."""

    condition: str | None
    """The USE condition gating the entry, or ``None`` when unconditional.

    Nested conditions join with `` and `` (``doc and !debug``); the text
    is reported verbatim so a caller sees what the tree recorded.
    """

    mirror_repository: str | None
    """The configured repository a ``mirror://`` entry names, when it is one.

    Name-level resolution only: the fetch URLs behind a mirror are
    Portage's business (``emerge --fetchonly`` resolves them), and the
    DISTDIR filename is what this tool's world keys on.
    """


def _filename_of(uri: str) -> str:
    """The DISTDIR filename a URI denotes: the ``=>`` rename or the basename.

    Query and fragment never belong to a distfile name; a rename target
    that is not a plain filename is passed through verbatim — the engine
    refuses such an entry before any path is built from it, so the
    refusal names what SRC_URI actually said.
    """
    cleaned = uri.lstrip("+")
    if "=>" in cleaned:
        # A rename binds to the token before `=>`; the parser hands the
        # raw pair here only in the degenerate single-token case.
        cleaned = cleaned.rsplit("=>", 1)[1].strip()
    head = cleaned.split("?", 1)[0].split("#", 1)[0]
    # `mirror://repo/path/file`, `ftp://host/path/file`, and bare names
    # all yield their last path component; urlparse keeps the scheme's
    # netloc out of the path.
    scheme, _, rest = head.partition("://")
    if scheme and "/" in rest:
        candidate = rest.partition("/")[2]
        name = candidate.rpartition("/")[2]
    else:
        name = rest.rpartition("/")[2]
    return name or cleaned


def parse_src_uri(
    src_uri: str, known_repos: frozenset[str] = frozenset()
) -> tuple[DistfileSource, ...]:
    """Parse a raw SRC_URI string into its distfile entries (pure).

    The grammar this parser handles is the SRC_URI subset ebuilds use:
    whitespace-separated URIs, USE-conditional groups (``flag? ( ... )``,
    ``!flag? ( ... )``, bare and nested parentheses), ``=> rename``
    bindings, and the ``+`` force-download prefix. It is deliberately
    best-effort at the entry level: a token that fits no rule comes
    through as an unconditional entry with its verbatim URI, because a
    visible oddity beats a dropped file (design decision 2). USE-
    conditional entries are reported with their condition text — the
    engine skips them for download and extraction, and says so.
    """
    entries: list[DistfileSource] = []
    conditions: list[str] = []
    pending_condition: str | None = None
    tokens = src_uri.split()
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token == "(":
            conditions.append(pending_condition or "")
            pending_condition = None
            continue
        if token == ")":
            if conditions:
                conditions.pop()
            continue
        if token == "=>":
            rename = tokens[index] if index < len(tokens) else ""
            index += 1
            if entries and rename:
                entries[-1] = DistfileSource(
                    uri=entries[-1].uri,
                    filename=rename,
                    condition=entries[-1].condition,
                    mirror_repository=entries[-1].mirror_repository,
                )
            continue
        if token.endswith("?"):
            pending_condition = token[:-1]
            continue
        condition = (
            " and ".join(
                part
                for part in conditions + ([pending_condition] if pending_condition else [])
                if part
            )
            or None
        )
        uri = token
        filename = _filename_of(uri)
        mirror: str | None = None
        head = uri.lstrip("+")
        if head.startswith("mirror://"):
            rest = head.partition("://")[2]
            name = rest.partition("/")[0]
            if name in known_repos:
                mirror = name
        entries.append(
            DistfileSource(
                uri=uri, filename=filename, condition=condition, mirror_repository=mirror
            )
        )
    return tuple(entries)


# --- the results --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DistfileResult:
    """One distfile entry's outcome — every field the response reports."""

    filename: str
    uri: str
    mirror_repository: str | None
    condition: str | None
    status: str
    reason: str | None
    path: str | None = None
    size_bytes: int | None = None
    file_count: int | None = None


@dataclass(frozen=True, slots=True)
class VersionExtraction:
    """One version's accounted distfiles, in SRC_URI order."""

    cpv: str
    distfiles: tuple[DistfileResult, ...]


@dataclass(frozen=True, slots=True)
class ExtractionOutcome:
    """The whole call's outcome: per-entry statuses, totals, cleanup duty.

    ``status`` is ``ok`` when no entry failed, ``partial`` when some
    succeeded and some failed, and ``failed`` when nothing succeeded;
    ``protected_path`` and ``sync_in_progress`` refusals arrive through
    the tool layer, not here — except the protection refusal, which the
    engine raises into the outcome so one code path shapes it.
    """

    status: str
    reason: str | None
    versions: tuple[VersionExtraction, ...]
    scratch_root: str
    distdir: str
    total_extracted_bytes: int
    total_files: int
    cleanup_hint: str | None


# --- the download hook -----------------------------------------------------------------


#: The download contract: one CPV in, ``(succeeded, detail)`` out. The
#: production hook shells out to ``emerge --fetchonly``; unit tests inject
#: a fake (design decision 1).
FetchHook = Callable[[str], tuple[bool, str]]


def emerge_fetchonly(cpv: str, timeout_seconds: int) -> tuple[bool, str]:
    """The production download hook: ``emerge --fetchonly =<cpv>``.

    Documented CLI on purpose: it brings mirror selection, Manifest
    verification, and resume from Portage itself (design decision 1).
    The exact ``=cpv`` atom is passed — never a widened one. A non-zero
    exit carries the tail of Portage's output into the detail, including
    the lock-contention message when another emerge holds the lock; the
    engine reports that, never retries it (spec: lock contention).
    """
    emerge = shutil.which("emerge")
    if emerge is None:
        return (
            False,
            "emerge is not on PATH — the package system itself (sys-apps/portage) is missing",
        )
    argv = [emerge, "--fetchonly", "--quiet", "--color=n", f"={cpv}"]
    try:
        proc = subprocess.run(argv, capture_output=True, timeout=timeout_seconds, check=False)
    except subprocess.TimeoutExpired:
        return (
            False,
            f"emerge --fetchonly for ={cpv} timed out after {timeout_seconds}s — "
            "the download may still be running; check DISTDIR before retrying",
        )
    except OSError as exc:
        return False, f"emerge --fetchonly could not run: {exc}"
    if proc.returncode != 0:
        # emerge splits its story across both streams — the news notices
        # and fetch errors go to stdout under --quiet, the "!!!" failures
        # to stderr — so the detail carries the tail of both.
        tail = (
            proc.stderr.decode("utf-8", "replace").strip()
            or proc.stdout.decode("utf-8", "replace").strip()
        )[-400:]
        return (
            False,
            f"emerge --fetchonly for ={cpv} exited {proc.returncode}"
            + (f": {tail}" if tail else ""),
        )
    return True, ""


# --- format detection -------------------------------------------------------------------


_TarMode = Literal["r:gz", "r:bz2", "r:xz", "r:"]
"""The tarfile open modes the sniffed formats map onto — a Literal so the
strict type-checker accepts the dynamic call site."""


@dataclass(frozen=True, slots=True)
class _Format:
    kind: str
    tar_mode: _TarMode | None = None


_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
_XZ_MAGIC = b"\xfd7zXZ\x00"
_ZIP_MAGIC = b"PK\x03\x04"


def sniff_format(path: str) -> _Format | None:
    """The archive format a file's magic bytes denote, or ``None``.

    Detection is by content, never by the file's name (spec: formats are
    detected by content): gzip, bzip2, and xz wrap a tar; zstd is
    reported as ``zstd`` for the external-tool path; a bare zip by its
    local-file header; a plain tar by the ``ustar`` marker at offset
    257. Anything else is unrecognized — the caller reports
    ``unsupported_format`` rather than guessing.
    """
    try:
        with open(path, "rb") as handle:
            head = handle.read(512)
    except OSError:
        return None
    if head.startswith(b"\x1f\x8b"):
        return _Format("tar.gz", "r:gz")
    if head.startswith(b"BZh"):
        return _Format("tar.bz2", "r:bz2")
    if head.startswith(_XZ_MAGIC):
        return _Format("tar.xz", "r:xz")
    if head.startswith(_ZSTD_MAGIC):
        return _Format("zstd")
    if head.startswith(_ZIP_MAGIC):
        return _Format("zip")
    if head[257:262] == b"ustar":
        return _Format("tar", "r:")
    return None


# --- member safety -----------------------------------------------------------------------


class _UnsafeMember(Exception):
    """A member the validation refuses outright — absolute or traversing."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


def _validate_member(name: str) -> None:
    """Refuse absolute paths and parent traversal before any filter runs.

    The stdlib ``data`` filter strips a leading slash instead of
    refusing, and the spec asks for refusal; validating first keeps tar
    and zip under one semantics and the reason names the member (design
    decision 5). The filter stays behind as the second line: links
    escaping the destination still raise through it.
    """
    if os.path.isabs(name) or name.startswith("/") or name.startswith("\\"):
        raise _UnsafeMember(name)
    parts = PurePosixPath(name.replace("\\", "/")).parts
    if ".." in parts:
        raise _UnsafeMember(name)


# --- the budget ----------------------------------------------------------------------------


@dataclass
class _Budget:
    """The call-wide extraction budget, spent as files land."""

    max_total_bytes: int
    max_files: int
    spent_bytes: int = 0
    spent_files: int = 0

    def room_bytes(self) -> int:
        return self.max_total_bytes - self.spent_bytes

    def room_files(self) -> int:
        return self.max_files - self.spent_files

    def over(self, size: int, files: int) -> bool:
        return (
            self.spent_bytes + size > self.max_total_bytes
            or self.spent_files + files > self.max_files
        )


class _LimitHit(Exception):
    """The member loop stopped on the budget; carries what was reached."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# --- measurement ----------------------------------------------------------------------------


def measure_directory(root: str) -> tuple[int, int]:
    """The tree's total regular-file bytes and count, deterministically."""
    total_bytes = 0
    total_files = 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            path = os.path.join(dirpath, name)
            try:
                info = os.lstat(path)
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                total_bytes += info.st_size
                total_files += 1
    return total_bytes, total_files


# --- the extractors ----------------------------------------------------------------------------


def _extract_tar(path: str, target: str, fmt: _Format, budget: _Budget) -> int:
    """Unpack a tar family archive member by member under the budget.

    Every member is validated before extraction; the stdlib safe filter
    (``filter='data'``) runs behind the validation as the second line.
    A refused member raises ``extract_failed`` naming it, and whatever
    landed before the refusal stays on disk flagged — silent rollback
    would hide what happened (design decision 5). Returns the declared
    (header) byte total, which the caller reconciles against the
    measured one.
    """
    declared = 0
    with tarfile.open(path, fmt.tar_mode or "r") as archive:
        for member in archive:
            _validate_member(member.name)
            size = member.size if member.isreg() else 0
            if budget.over(size, 1 if size else 0):
                raise _LimitHit(
                    f"the extraction budget was reached after {budget.spent_files} file(s) "
                    f"and {budget.spent_bytes} byte(s); member {member.name!r} would exceed "
                    f"the cap of {budget.max_files} file(s) / {budget.max_total_bytes} byte(s)"
                )
            try:
                archive.extract(member, target, filter="data")
            except (tarfile.TarError, OSError) as exc:
                raise _ExtractFailure(
                    f"member {member.name!r} was refused by the safe filter: {exc}"
                ) from exc
            budget.spent_bytes += size
            budget.spent_files += 1 if size else 0
            declared += size
    return declared


class _ExtractFailure(Exception):
    """An extraction refusal that names its member or tool failure."""


def _extract_zip(path: str, target: str, _fmt: _Format, budget: _Budget) -> int:
    """Unpack a zip under the budget with the same member validation.

    ``zipfile`` has no stdlib safe filter, so the validation is the
    guard: absolute paths and traversal refuse, and zip entries are
    written as regular files even when they denote links — a zip cannot
    smuggle a symlink through this door (design decision 5). Returns the
    declared (header) byte total for the caller's reconciliation.
    """
    declared = 0
    try:
        with zipfile.ZipFile(path) as archive:
            for info in archive.infolist():
                if info.filename.endswith("/"):
                    continue  # a directory entry: nothing lands for it
                _validate_member(info.filename)
                size = info.file_size
                if budget.over(size, 1):
                    raise _LimitHit(
                        f"the extraction budget was reached after {budget.spent_files} file(s) "
                        f"and {budget.spent_bytes} byte(s); member {info.filename!r} would "
                        f"exceed the cap of {budget.max_files} file(s) / {budget.max_total_bytes} byte(s)"
                    )
                archive.extract(info, target)
                budget.spent_bytes += size
                budget.spent_files += 1
                declared += size
    except zipfile.BadZipFile as exc:
        raise _ExtractFailure(f"the zip could not be opened: {exc}") from exc
    except OSError as exc:
        raise _ExtractFailure(f"the zip could not be read: {exc}") from exc
    return declared


def _extract_zstd(path: str, target: str, _fmt: _Format, budget: _Budget) -> int:
    """Unpack a zstd archive through ``zstd -d -c`` piped into ``tar -xf -``.

    The pump enforces the byte budget itself — the CLI pair cannot —
    killing both ends the moment the decompressed stream would pass it.
    Missing tools report ``missing_dependency`` naming the package: the
    explicit-dependency principle of the earlier changes (design
    decision 6). The file count cannot be capped mid-stream; the
    post-extraction measurement reports it honestly. Returns the
    decompressed byte total for the caller's reconciliation.
    """
    zstd = shutil.which("zstd")
    if zstd is None:
        raise _MissingDependency(
            "a zstd-compressed archive needs the zstd tool, which is not installed — "
            "install app-arch/zstd"
        )
    tar = shutil.which("tar")
    if tar is None:
        raise _MissingDependency(
            "a zstd-compressed archive needs tar to unpack, which is not installed — "
            "install app-arch/tar"
        )
    decompressor = subprocess.Popen(
        [zstd, "-d", "-c", path], stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    assert decompressor.stdout is not None
    unpacker: subprocess.Popen[bytes] | None = None
    spent = 0
    try:
        unpacker = subprocess.Popen(
            [tar, "-xf", "-", "-C", target],
            stdin=subprocess.PIPE,
            # tar extracts to the filesystem and writes nothing to stdout; assign
            # the stream explicitly so it never inherits the daemon's (ADR 0019).
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        assert unpacker.stdin is not None
        try:
            while True:
                chunk = decompressor.stdout.read(65536)
                if not chunk:
                    break
                spent += len(chunk)
                if spent > budget.room_bytes():
                    raise _LimitHit(
                        f"the decompressed stream passed the remaining extraction budget "
                        f"({budget.room_bytes()} byte(s) left of {budget.max_total_bytes})"
                    )
                unpacker.stdin.write(chunk)
        finally:
            unpacker.stdin.close()
            decompressor.stdout.close()
        unpacker_stderr = unpacker.stderr.read() if unpacker.stderr else b""
        try:
            unpacker.wait(timeout=30)
            decompressor.wait(timeout=30)
        except subprocess.TimeoutExpired as exc:
            raise _ExtractFailure(f"the zstd/tar pipeline timed out: {exc}") from exc
        if unpacker.returncode != 0:
            tail = unpacker_stderr.decode("utf-8", "replace").strip()[-400:]
            raise _ExtractFailure(
                "tar rejected the decompressed stream" + (f": {tail}" if tail else "")
            )
        if decompressor.returncode not in (0, None):
            raise _ExtractFailure(
                f"zstd exited {decompressor.returncode} while decompressing the archive"
            )
        budget.spent_bytes += spent
        return spent
    finally:
        for proc in (decompressor, unpacker):
            if proc is not None and proc.poll() is None:
                proc.kill()
        decompressor.wait(timeout=10)
        if unpacker is not None:
            unpacker.wait(timeout=10)


class _MissingDependency(Exception):
    """An external tool the format needs is not installed."""


# --- the engine ----------------------------------------------------------------------------


def _cpv_dirname(cpv: str) -> str:
    """The collision-free scratch directory name for one CPV.

    ``app-misc/hello-2.12.1`` becomes ``app-misc-hello-2.12.1``: the
    full CPV with its separator flattened, so two categories can never
    share a directory (design decision 3).
    """
    return cpv.replace("/", "-")


_ARCHIVE_STEMS = (
    ".tar.gz",
    ".tar.bz2",
    ".tar.xz",
    ".tar.zst",
    ".tar",
    ".tgz",
    ".tbz2",
    ".txz",
    ".tzs",
    ".zip",
    ".zst",
)


def _stem(filename: str) -> str:
    """The extraction subdirectory name: the filename minus its archive suffix."""
    lowered = filename.lower()
    for suffix in _ARCHIVE_STEMS:
        if lowered.endswith(suffix):
            return filename[: len(filename) - len(suffix)]
    return filename


def _safe_filename(filename: str) -> str | None:
    """``None`` when a filename is not a plain name — the entry is refused.

    SRC_URI comes from the tree, not from nowhere: a rename target
    carrying a separator or a traversal component must never reach a
    ``join`` (design decision 5's no-writes-outside rule, at the door).
    """
    if not filename or filename in (".", ".."):
        return None
    if os.path.isabs(filename) or os.sep in filename or (os.altsep and os.altsep in filename):
        return None
    if "\0" in filename:
        return None
    return filename


def _is_nonempty_dir(path: str) -> bool:
    """Whether *path* is an existing directory with at least one entry."""
    try:
        with os.scandir(path) as scanner:
            return next(scanner, None) is not None
    except OSError:
        return False


def _human_size(size: int) -> str:
    """A compact, deterministic size phrase for the cleanup hint."""
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MiB ({size} bytes)"
    if size >= 1024:
        return f"{size / 1024:.1f} KiB ({size} bytes)"
    return f"{size} bytes"


def build_cleanup_hint(extracted: Sequence[DistfileResult], scratch_root: str) -> str | None:
    """The caller's cleanup obligation, as one LLM-readable instruction.

    Lists every extracted or already-extracted directory with its size
    and file count, anchored to an observable moment — when the caller
    reports the extraction results — asks the user for permission
    before deleting, and names the delete tool and its recursive form.
    The stakes are stated, not feared: /tmp is also cleared on reboot,
    and leaving the directories in place is harmless (spec: every
    successful extraction reports the cleanup obligation).
    """
    if not extracted:
        return None
    lines = [
        f"- {entry.path} — {_human_size(entry.size_bytes or 0)}, {entry.file_count or 0} file(s)"
        for entry in extracted
    ]
    return (
        "Extracted source tree(s) under "
        f"{scratch_root}: " + "; ".join(lines) + ". "
        "These are temporary files: /tmp is also cleared on reboot, and "
        "leaving them in place is harmless. When you report the extraction "
        "results, ask the user for permission and then delete each "
        "directory with delete_path(recursive=true)."
    )


def extract_versions(
    versions: Sequence[tuple[str, str]],
    *,
    distdir: str,
    scratch_root: str = DEFAULT_SCRATCH_ROOT,
    limits: ExtractionLimits | None = None,
    known_repos: frozenset[str] = frozenset(),
    fetch: FetchHook | None = None,
    progress: Callable[[int, int], None] | None = None,
    should_abort: Callable[[], bool] | None = None,
) -> ExtractionOutcome:
    """Resolve, download, and extract every version's distfiles.

    Args:
        versions: ``(cpv, src_uri)`` pairs in the deterministic order the
            facade produced — the engine preserves it.
        distdir: The DISTDIR the facade resolved; distfiles are looked
            up here and downloads land here through Portage.
        scratch_root: The absolute root extractions land under; the
            protection model is consulted for it before anything is
            created (design decision 4).
        limits: The per-call budgets; the defaults when ``None``.
        known_repos: The configured repository names, for name-level
            ``mirror://`` resolution in the parse.
        fetch: The download hook; the production ``emerge --fetchonly``
            when ``None``. Unit tests inject a fake.
        progress: The scan-runner progress callback, when hosted.
        should_abort: The scan-runner cooperative stop, polled between
            distfiles.

    Returns:
        The :class:`ExtractionOutcome`: per-entry statuses for every
        distfile of every version, the totals, and the cleanup hint
        when anything was extracted.
    """
    limits = limits or ExtractionLimits()
    if fetch is None:
        download_timeout = limits.download_timeout_seconds

        def fetch(cpv: str) -> tuple[bool, str]:
            return emerge_fetchonly(cpv, download_timeout)

    violation = check_mutation(
        MutationRequest(operation="create", target=scratch_root, recursive=True)
    )
    if violation is not None:
        return ExtractionOutcome(
            status="protected_path",
            reason=(
                f"the scratch root {scratch_root!r} is a protected path — extraction "
                f"refuses to write there: {violation.reason}"
            ),
            versions=(),
            scratch_root=scratch_root,
            distdir=distdir,
            total_extracted_bytes=0,
            total_files=0,
            cleanup_hint=None,
        )

    budget = _Budget(max_total_bytes=limits.max_total_bytes, max_files=limits.max_files)
    parsed_versions = [(cpv, parse_src_uri(src_uri, known_repos)) for cpv, src_uri in versions]
    total = sum(len(sources) for _cpv, sources in parsed_versions)
    version_results: list[VersionExtraction] = []
    extracted_entries: list[DistfileResult] = []
    aborted = False
    done = 0

    for cpv, sources in parsed_versions:
        results: list[DistfileResult] = []

        # One download attempt per version, only when an unconditional
        # entry is missing; its detail rides into every entry's reason, so
        # the refusal carries Portage's own output (spec: download
        # failures carry the tail). Entries whose filename is not a plain
        # name are never looked up in DISTDIR at all — a crafted rename
        # must not steer a path join, not even a missing-file check.
        fetch_detail: str | None = None
        missing = [
            s
            for s in sources
            if s.condition is None
            and _safe_filename(s.filename) is not None
            and not os.path.isfile(os.path.join(distdir, s.filename))
        ]
        if missing:
            ok, detail = fetch(cpv)
            if not ok:
                fetch_detail = detail or "the download failed without a reason from Portage"

        for source in sources:
            if aborted:
                results.append(
                    DistfileResult(
                        filename=source.filename,
                        uri=source.uri,
                        mirror_repository=source.mirror_repository,
                        condition=source.condition,
                        status=str(DistfileStatus.SKIPPED),
                        reason="the call was cancelled before this entry was processed",
                    )
                )
                done += 1
                continue
            result = _process_entry(
                source,
                cpv=cpv,
                distdir=distdir,
                scratch_root=scratch_root,
                budget=budget,
                extracted_entries=extracted_entries,
                fetch_detail=fetch_detail,
            )
            results.append(result)
            done += 1
            if progress is not None:
                progress(done, total)
            if should_abort is not None and should_abort():
                aborted = True

        version_results.append(VersionExtraction(cpv=cpv, distfiles=tuple(results)))

    successes = sum(
        1
        for version in version_results
        for entry in version.distfiles
        if entry.status
        in (
            str(DistfileStatus.EXTRACTED),
            str(DistfileStatus.ALREADY_EXTRACTED),
            str(DistfileStatus.SKIPPED),
        )
    )
    failures = sum(
        1
        for version in version_results
        for entry in version.distfiles
        if entry.status in {str(s) for s in FAILURE_STATUSES}
    )
    if failures == 0:
        status = "ok"
        reason = None
    elif successes:
        status = "partial"
        reason = (
            f"{failures} of {successes + failures} distfile entries failed; "
            "every entry carries its own status and reason"
        )
    else:
        status = "failed"
        reason = f"no distfile entry could be resolved; {failures} entr{'y' if failures == 1 else 'ies'} failed"
    if aborted:
        reason = ((reason + "; ") if reason else "") + "the call was cancelled mid-way"

    return ExtractionOutcome(
        status=status,
        reason=reason,
        versions=tuple(version_results),
        scratch_root=scratch_root,
        distdir=distdir,
        total_extracted_bytes=budget.spent_bytes,
        total_files=budget.spent_files,
        cleanup_hint=build_cleanup_hint(extracted_entries, scratch_root),
    )


def _process_entry(
    source: DistfileSource,
    *,
    cpv: str,
    distdir: str,
    scratch_root: str,
    budget: _Budget,
    extracted_entries: list[DistfileResult],
    fetch_detail: str | None = None,
) -> DistfileResult:
    """One distfile entry's whole journey: skip, download-check, extract."""

    def entry(status: DistfileStatus, reason: str | None, **facts: Any) -> DistfileResult:
        return DistfileResult(
            filename=source.filename,
            uri=source.uri,
            mirror_repository=source.mirror_repository,
            condition=source.condition,
            status=str(status),
            reason=reason,
            **facts,
        )

    if source.condition is not None:
        return entry(
            DistfileStatus.SKIPPED,
            f"USE-conditional entry ({source.condition}) — not downloaded or extracted; "
            "the tree records it behind that condition",
        )

    filename = _safe_filename(source.filename)
    if filename is None:
        return entry(
            DistfileStatus.EXTRACT_FAILED,
            f"the distfile name {source.filename!r} is not a plain filename — "
            "refused before any path was built from it",
        )

    distfile = os.path.join(distdir, filename)
    if not os.path.isfile(distfile):
        reason = f"{filename} is not in DISTDIR and the download did not produce it"
        if fetch_detail is not None:
            reason = f"{reason}: {fetch_detail}"
        return entry(DistfileStatus.DOWNLOAD_FAILED, reason)

    target = os.path.join(scratch_root, _cpv_dirname(cpv), _stem(filename))
    if os.path.isdir(target):
        if _is_nonempty_dir(target):
            size, count = measure_directory(target)
            already = entry(
                DistfileStatus.ALREADY_EXTRACTED,
                f"{target} already holds an extraction — nothing was refreshed, "
                "overwritten, or deleted",
                path=target,
                size_bytes=size,
                file_count=count,
            )
            # The directory occupies the scratch root no matter when it was
            # made — the cleanup obligation covers it (design decision 12).
            extracted_entries.append(already)
            return already
        # An existing empty directory is a clean slate; extraction fills it.
    elif os.path.exists(target):
        return entry(
            DistfileStatus.EXTRACT_FAILED,
            f"{target} exists but is not a directory — refused",
        )

    distfile_size = os.path.getsize(distfile)
    if distfile_size > budget.room_bytes():
        return entry(
            DistfileStatus.LIMITS_EXCEEDED,
            f"{filename} is {distfile_size} bytes but only {budget.room_bytes()} byte(s) "
            f"of the {budget.max_total_bytes}-byte budget remain",
        )

    fmt = sniff_format(distfile)
    if fmt is None:
        with open(distfile, "rb") as handle:
            head = handle.read(16)
        return entry(
            DistfileStatus.UNSUPPORTED_FORMAT,
            f"{filename} is not a recognized archive — first bytes {head!r}; "
            "supported: tar.gz, tar.bz2, tar.xz, tar, zip, and zstd (with the zstd tool)",
        )
    if fmt.kind == "zstd" and shutil.which("zstd") is None:
        return entry(
            DistfileStatus.MISSING_DEPENDENCY,
            f"{filename} is zstd-compressed and the zstd tool is not installed — "
            "install app-arch/zstd",
        )

    try:
        os.makedirs(target, exist_ok=True)
    except OSError as exc:
        return entry(
            DistfileStatus.EXTRACT_FAILED, f"the target directory could not be created: {exc}"
        )

    try:
        if fmt.kind == "zip":
            declared = _extract_zip(distfile, target, fmt, budget)
        elif fmt.kind == "zstd":
            declared = _extract_zstd(distfile, target, fmt, budget)
        else:
            declared = _extract_tar(distfile, target, fmt, budget)
    except _UnsafeMember as exc:
        return entry(
            DistfileStatus.EXTRACT_FAILED,
            f"member {exc.name!r} was refused — absolute paths and parent traversal "
            "never enter the scratch root",
            path=target,
        )
    except _LimitHit as exc:
        return entry(
            DistfileStatus.LIMITS_EXCEEDED,
            exc.reason,
            path=target,
            **{"size_bytes": budget.spent_bytes, "file_count": budget.spent_files},
        )
    except _MissingDependency as exc:
        return entry(DistfileStatus.MISSING_DEPENDENCY, str(exc), path=target)
    except _ExtractFailure as exc:
        return entry(
            DistfileStatus.EXTRACT_FAILED,
            f"{exc} — what was written stays on disk, flagged as partial",
            path=target,
        )
    except (tarfile.TarError, zipfile.BadZipFile, OSError) as exc:
        return entry(
            DistfileStatus.EXTRACT_FAILED,
            f"the archive could not be unpacked: {exc} — what was written stays "
            "on disk, flagged as partial",
            path=target,
        )

    size, count = measure_directory(target)
    # The in-loop caps tracked header-declared sizes; the measured tree is
    # what landed — reconcile the budget onto measured bytes.
    budget.spent_bytes += size - declared
    if size > budget.max_total_bytes or count > budget.max_files:
        return entry(
            DistfileStatus.LIMITS_EXCEEDED,
            f"the measured extraction ({_human_size(size)}, {count} file(s)) passed the "
            f"call caps ({budget.max_total_bytes} bytes / {budget.max_files} files) — "
            "the content stays on disk for cleanup",
            path=target,
            size_bytes=size,
            file_count=count,
        )
    extracted = entry(
        DistfileStatus.EXTRACTED,
        None,
        path=target,
        size_bytes=size,
        file_count=count,
    )
    extracted_entries.append(extracted)
    return extracted
