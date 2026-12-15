"""The build-diagnostics tools (capability: ``package-build-diagnostics``).

The read-only maps of the evidence a build leaves behind, so the
installation loop's diagnosis leg never has to guess a path:

- :func:`handle_package_install_work_files` maps a package's build work
  directory — its location (the run's own ``Working directory:`` line when
  one was recorded, else the settings-derived scan, never a hardcoded
  ``/var/tmp``), its state (``missing``/``fresh``/``failed``/``stale``), the
  phase markers, the artifact inventory with path/existence/size/mtime, and
  the context (vdb installation, last attempt). The map is the tool's whole
  contract: contents are read with ``list_directory`` and ``read_file``
  (spec: package-build-diagnostics).
- :func:`handle_package_ebuild` maps the ebuild sources: the tree ebuild
  path resolved through Portage (the repository need not live at its
  default location), the ``files/`` inventory with per-file
  ebuild-reference flags, the ``build-info`` snapshot of the ebuild the
  build actually used — authoritative for diagnosing a failed build whose
  tree may have changed since — and the vdb copy for installed packages.

Both tools stay behind the typed facade (ADR 0003): the temporary directory
and the tree/vdb reads come from :mod:`mcp_gentoo.portage_read` and
:mod:`mcp_gentoo.portage_files`, and the ebuild-text scan is a plain stdlib
read of a file the facade located. The work-directory layout the tools map
was verified on the QEMU stand (trap 53 of ``docs/portage-api-traps.md``).
"""

from __future__ import annotations

import logging
import os
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from mcp_types import ToolAnnotations

from mcp_gentoo import install_state, portage_files, portage_read

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

TOOL_NAME_WORK_FILES = "package_install_work_files"
TOOL_NAME_EBUILD = "package_ebuild"
"""The MCP tool names clients see."""

TOOL_NAMES: tuple[str, ...] = (TOOL_NAME_WORK_FILES, TOOL_NAME_EBUILD)

READ_ONLY = ToolAnnotations(read_only_hint=True)
"""Both tools read only — the map they return changes nothing (spec)."""

INVALID_ATOM = "invalid_atom"
PACKAGE_NOT_FOUND = "package_not_found"
VERSION_NOT_FOUND = "version_not_found"
TMPDIR_UNAVAILABLE = "tmpdir_unavailable"
"""The refusal vocabulary of the diagnostics tools (query-conventions)."""

_PHASE_MARKERS: tuple[tuple[str, str], ...] = (
    (".setuped", "setup"),
    (".unpacked", "unpack"),
    (".prepared", "prepare"),
    (".configured", "configure"),
    (".die_hooks", "die_hooks"),
)
"""The work directory's phase markers, in lifecycle order (trap 53)."""

_FILES_LIST_CAP = 2000
"""The explicit cap on the ``files/`` inventory — truncation is flagged."""

_EBUILD_TEXT_CAP = 512 * 1024
"""The read cap for an ebuild's text when scanning FILESDIR references."""

_FILESDIR_REF_RE = re.compile(r"\$\{?FILESDIR\}?['\"]?/([^\s\"'`)\]]+)")
"""One ``${FILESDIR}/name`` reference in ebuild text — the quoting between the
token and the path (``"${FILESDIR}"/x``) is allowed, as real ebuilds write it."""


def _iso(epoch: float | None) -> str | None:
    """Render an epoch as ISO-8601 UTC, the project's timestamp convention."""
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _catpkg(atom: str) -> tuple[str, str] | None:
    """The ``(category, package)`` pair of a validated atom or CPV — heuristic.

    Strips the operator prefix and slot suffix, then peels trailing version
    and revision segments (``-1.0``, ``-r2``) off the package part. The peel
    only removes segments that start with a digit or look like a revision,
    so hyphenated package names survive (``lib32-glibc`` stays whole); a
    package name whose last segment starts with a digit is the known
    limitation, and the scan it feeds degrades to ``missing`` rather than
    guessing wrong.
    """
    text = re.sub(r"^[<>=~!]+", "", atom).split(":", 1)[0]
    if "/" not in text:
        return None
    cat, rest = text.split("/", 1)
    while "-" in rest:
        head, _, tail = rest.rpartition("-")
        if head and (re.match(r"\d", tail) or re.fullmatch(r"r\d+", tail)):
            rest = head
        else:
            break
    if not cat or not rest:
        return None
    return cat, rest


def _pf_of(cpv: str) -> tuple[str, str] | None:
    """The ``(category, pf)`` of a full CPV — ``pf`` is the work directory's name.

    Through the facade's ``catpkgsplit`` (the only correct splitter —
    package names carry hyphens and revisions carry one), so the build
    directory and the ``build-info`` snapshot name are exact.
    """
    try:
        cat, pkg, ver, rev = portage_read.split_cpv(cpv)
    except Exception:  # a malformed CPV from the state map must not fail the tool
        return None
    pf = f"{pkg}-{ver}" if rev == "r0" else f"{pkg}-{ver}-{rev}"
    return cat, pf


def _latest_build_dir(cat: str, pkg: str, tmpdir: str) -> str | None:
    """The most recently modified ``${PORTAGE_TMPDIR}/portage/<cat>/<pkg>-<pv>`` directory.

    The settings-derived fallback of the work-directory map: the temporary
    directory comes from the Portage settings (the host runs a non-default
    one), and the newest matching directory is the most recent build. An
    unreadable base is ``None`` — ``missing`` is an honest answer.

    Membership is decided by the facade's CPV split, not by a prefix: a
    ``startswith`` match would also claim a longer package name's directory
    in the same category (``openjdk-`` matches ``openjdk-bin-25.0.5.1_p2``'s
    work directory). Names the splitter cannot parse are not work
    directories of this package and are skipped.
    """
    base = os.path.join(tmpdir, "portage", cat)
    try:
        names = os.listdir(base)
    except OSError:
        return None
    best: str | None = None
    best_mtime = -1.0
    prefix = f"{pkg}-"
    for name in names:
        if not name.startswith(prefix):
            continue
        try:
            _, owner, _, _ = portage_read.split_cpv(f"{cat}/{name}")
        except (TypeError, ValueError):
            continue  # the splitter rejects the name — it is no CPV work directory
        if owner != pkg:
            continue
        path = os.path.join(base, name)
        try:
            if not os.path.isdir(path):
                continue
            mtime = os.stat(path).st_mtime
        except OSError:
            continue
        if mtime > best_mtime:
            best, best_mtime = path, mtime
    return best


def _artifact(path: str, kind: str) -> dict[str, Any]:
    """One artifact entry: path, kind, existence, size (files), mtime, symlink target."""
    entry: dict[str, Any] = {
        "path": path,
        "kind": kind,
        "exists": False,
        "size": None,
        "mtime": None,
    }
    try:
        st = os.stat(path)
    except OSError:
        return entry
    entry["exists"] = True
    entry["mtime"] = _iso(st.st_mtime)
    if os.path.isfile(path):
        entry["size"] = st.st_size
    if os.path.islink(path):
        try:
            entry["symlink_to"] = os.readlink(path)
        except OSError:
            pass
    return entry


def _phases_of(build_dir: str) -> dict[str, bool]:
    """The phase markers' presence: which build phases completed (trap 53)."""
    return {marker: os.path.exists(os.path.join(build_dir, marker)) for marker, _ in _PHASE_MARKERS}


# --- the work-directory map ------------------------------------------------------------------


def handle_package_install_work_files(atom: str) -> dict[str, Any]:
    """Map the build work directory of a package's most recent build — a map, not the contents.

    Reports where the build directory is, what state it is in, which phases
    completed, and which artifacts it holds — with existence, size, and
    modification time per artifact — so a failed build can be diagnosed with
    the filesystem tools: ``list_directory`` to walk it and ``read_file``
    (head/tail) to read ``temp/build.log`` and ``temp/environment``. The
    tool itself never inlines file contents. The directory location comes
    from the run's own ``Working directory:`` output line when one was
    recorded, else from the host's Portage temporary directory resolved
    through the settings — never a hardcoded path (the host's is not the
    default). The state tells the story: ``fresh`` — a run is building it
    now; ``failed`` — it exists and the version is not installed (the build
    failed or was interrupted); ``stale`` — the version is installed and
    the directory is a leftover; ``missing`` — no build directory at all.

    Args:
        atom: A package atom — the work directory of its most recent build
            is mapped, newest first when several exist.

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``invalid_atom``,
        ``tmpdir_unavailable``), ``atom``, ``package``, ``build_dir`` and
        ``build_dir_source`` (``run_output`` or ``settings_scan``) when one
        was found, ``build_state``, ``phases`` (marker presence),
        ``artifacts``, and ``context`` (``installed_in_vdb``,
        ``last_attempt``).
    """
    if not portage_read.is_valid_atom(atom):
        return {
            "status": INVALID_ATOM,
            "atom": atom,
            "reason": (
                f"{atom!r} is not a valid package atom — the accepted forms are "
                "category/package, =category/package-version, operator forms, slot "
                "suffixes, and USE-dependency suffixes (query conventions)"
            ),
        }
    catpkg = _catpkg(atom)
    if catpkg is None:
        return {
            "status": INVALID_ATOM,
            "atom": atom,
            "reason": f"the category/package pair cannot be derived from {atom!r}",
        }
    cat, pkg = catpkg
    try:
        tmpdir = portage_read.get_tmpdir()
    except RuntimeError as exc:
        return {"status": TMPDIR_UNAVAILABLE, "reason": str(exc)}

    run = install_state.status()
    build_dir: str | None = None
    source = "settings_scan"
    if run is not None:
        for cpv, path in run.work_dirs.items():
            if _catpkg(cpv) == (cat, pkg) and os.path.isdir(path):
                build_dir, source = path, "run_output"
                break
    if build_dir is None:
        build_dir = _latest_build_dir(cat, pkg, tmpdir)
    if build_dir is None:
        return {
            "status": "ok",
            "atom": atom,
            "package": f"{cat}/{pkg}",
            "build_state": "missing",
            "phases": {},
            "artifacts": [],
            "context": {"installed_in_vdb": False, "last_attempt": None},
            "reason": (
                f"no build directory for {cat}/{pkg} under the host's Portage "
                "temporary directory — nothing was built, or it was cleaned"
            ),
        }

    pf = os.path.basename(build_dir)
    records = portage_files.installed_records(f"{cat}/{pkg}") or ()
    installed_pf = any(_pf_of(record.cpv) == (cat, pf) for record in records)
    fresh = (
        run is not None
        and run.outcome is None
        and run.current_package is not None
        and _catpkg(run.current_package) == (cat, pkg)
    )
    build_state = "fresh" if fresh else ("stale" if installed_pf else "failed")

    build_info = os.path.join(build_dir, "build-info", f"{pf}.ebuild")
    artifacts = [
        _artifact(os.path.join(build_dir, "temp", "build.log"), "file"),
        _artifact(os.path.join(build_dir, "temp", "environment"), "file"),
        _artifact(build_info, "file"),
        _artifact(os.path.join(build_dir, "work"), "directory"),
        _artifact(os.path.join(build_dir, "files"), "symlink"),
    ]
    try:
        last_attempt = _iso(os.stat(build_dir).st_mtime)
    except OSError:
        last_attempt = None
    return {
        "status": "ok",
        "atom": atom,
        "package": f"{cat}/{pkg}",
        "build_dir": build_dir,
        "build_dir_source": source,
        "build_state": build_state,
        "phases": _phases_of(build_dir),
        "artifacts": artifacts,
        "context": {
            "installed_in_vdb": installed_pf,
            "last_attempt": last_attempt,
            "note": (
                "the map is the contract — read the artifacts with list_directory "
                "and read_file; the build directory is 0700 portage:portage"
            ),
        },
    }


# --- the ebuild-source map ---------------------------------------------------------------------


def _filesdir_references(ebuild_path: str) -> frozenset[str]:
    """The basenames the ebuild text references under ``FILESDIR``.

    A plain capped text read of the file the facade located — ``${FILESDIR}/x``
    and ``$FILESDIR/x`` tokens, basenames only. An unreadable or oversized
    ebuild yields the empty set: the inventory still lists every file, just
    without reference flags, and the flags are best effort by contract.
    """
    try:
        with open(ebuild_path, encoding="utf-8", errors="replace") as handle:
            text = handle.read(_EBUILD_TEXT_CAP)
    except OSError:
        return frozenset()
    return frozenset(match.group(1).rsplit("/", 1)[-1] for match in _FILESDIR_REF_RE.finditer(text))


def handle_package_ebuild(atom: str, version: str | None = None) -> dict[str, Any]:
    """Map a package's ebuild sources: the tree ebuild, its ``files/`` references, the build snapshot.

    Reports, per version: the ebuild path resolved through Portage (the
    carrying repository need not live at its default location), the
    package's ``files/`` directory inventory with a per-file
    ``referenced_in_ebuild`` flag, the ``build-info`` snapshot of the
    ebuild the most recent build of that version actually used — marked
    ``authoritative``: for diagnosing a failed build the snapshot is what
    was built, while the tree may have changed since — and the vdb copy for
    installed versions. The file-reference flags are a best-effort scan of
    ``FILESDIR`` tokens in the ebuild text; the inventory itself lists every
    file in ``files/``.

    Args:
        atom: A package atom in the query-conventions grammar.
        version: One version to map; omitted maps every version the tree
            carries (the inspection convention).

    Returns:
        A JSON-compatible dict with ``status`` (``ok``, ``invalid_atom``,
        ``package_not_found``, ``version_not_found``, ``tmpdir_unavailable``),
        ``atom``, and ``versions`` — one entry per version with ``cpv``,
        ``ebuild_path``, ``repo_location``, ``files_dir``, ``files``,
        ``files_truncated``, ``build_snapshot``, ``snapshot_authoritative``,
        ``installed_copy``, and ``installed``.
    """
    if not portage_read.is_valid_atom(atom):
        return {
            "status": INVALID_ATOM,
            "atom": atom,
            "reason": (
                f"{atom!r} is not a valid package atom — the accepted forms are "
                "category/package, =category/package-version, operator forms, slot "
                "suffixes, and USE-dependency suffixes (query conventions)"
            ),
        }
    inspection = portage_read.inspect_package(atom, version)
    if inspection.status is portage_read.InspectionStatus.PACKAGE_NOT_FOUND:
        return {
            "status": PACKAGE_NOT_FOUND,
            "atom": atom,
            "reason": f"no package matches {atom!r} in any configured repository",
        }
    if inspection.status is portage_read.InspectionStatus.VERSION_NOT_FOUND:
        return {
            "status": VERSION_NOT_FOUND,
            "atom": atom,
            "version": version,
            "reason": f"the tree carries no version of {atom!r} named {version!r}",
        }
    assert inspection.package is not None  # FOUND always carries the package
    records = {record.cpv: record for record in portage_files.installed_records(atom) or ()}
    locations = {
        loc.cpv: loc
        for loc in portage_read.locate_ebuilds([info.cpv for info in inspection.package.versions])
    }
    try:
        tmpdir: str | None = portage_read.get_tmpdir()
    except RuntimeError:
        tmpdir = None  # the snapshot scan degrades; the tree map still answers

    entries: list[dict[str, Any]] = []
    for info in inspection.package.versions:
        loc = locations.get(info.cpv)
        ebuild_path = loc.ebuild if loc is not None else None
        entries.append(
            _ebuild_entry(
                info.cpv,
                ebuild_path,
                loc.repo_location if loc is not None else None,
                records,
                tmpdir,
            )
        )
    return {
        "status": "ok",
        "atom": atom,
        "package": inspection.package.package,
        "versions": entries,
    }


def _ebuild_entry(
    cpv: str,
    ebuild_path: str | None,
    repo_location: str | None,
    records: dict[str, Any],
    tmpdir: str | None,
) -> dict[str, Any]:
    """One version's ebuild-source entry — the documented response shape."""
    files_dir: str | None = None
    files: list[dict[str, Any]] = []
    truncated = False
    if ebuild_path is not None:
        candidate = os.path.join(os.path.dirname(ebuild_path), "files")
        if os.path.isdir(candidate):
            files_dir = candidate
            referenced = _filesdir_references(ebuild_path)
            try:
                names = sorted(os.listdir(candidate))
            except OSError:
                names = []
            for name in names[:_FILES_LIST_CAP]:
                files.append(
                    {
                        "path": os.path.join(candidate, name),
                        "referenced_in_ebuild": name in referenced,
                    }
                )
            truncated = len(names) > _FILES_LIST_CAP

    build_snapshot: str | None = None
    catpf = _pf_of(cpv)
    if tmpdir is not None and catpf is not None:
        cat, pf = catpf
        build_dir = os.path.join(tmpdir, "portage", cat, pf)
        if os.path.isdir(build_dir):
            candidate = os.path.join(build_dir, "build-info", f"{pf}.ebuild")
            if os.path.isfile(candidate):
                build_snapshot = candidate

    record = records.get(cpv)
    return {
        "cpv": cpv,
        "ebuild_path": ebuild_path,
        "repo_location": repo_location,
        "files_dir": files_dir,
        "files": files,
        "files_truncated": truncated,
        "build_snapshot": build_snapshot,
        "snapshot_authoritative": build_snapshot is not None,
        "installed_copy": record.vdb_ebuild if record is not None else None,
        "installed": record is not None,
        "note": (
            "build_snapshot is the ebuild the most recent build actually used — "
            "authoritative for diagnosing a failed build whose tree may have "
            "changed since; snapshot_authoritative is true when it is present"
        )
        if build_snapshot is not None
        else None,
    }


# --- registration ------------------------------------------------------------------------------

_TOOL_HANDLERS: tuple[tuple[str, Any], ...] = (
    (TOOL_NAME_WORK_FILES, handle_package_install_work_files),
    (TOOL_NAME_EBUILD, handle_package_ebuild),
)
"""Each diagnostics tool's client-facing name paired with its handler."""


def register(server: MCPServer[None]) -> None:
    """Register the build-diagnostics tools on *server*.

    No description string is passed: the SDK takes each handler's docstring,
    which keeps the client-facing description and the API reference in sync by
    construction.
    """
    for name, handler in _TOOL_HANDLERS:
        server.add_tool(handler, name=name, annotations=READ_ONLY)
        logger.debug("registered tool %s", name)
