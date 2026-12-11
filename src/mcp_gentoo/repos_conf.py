"""repos.conf configuration writes: adding and removing repository sections.

This is the write side of repository management. It follows the ADR 0009
precedent — configuration data is edited by direct, atomic file writes, never
through a subprocess — and imports no Portage, so it sits outside the typed
adapter boundary (ADR 0003) and needs no sanction in the boundary audit. The
mixed write boundary this forms with the ``emerge`` sync subprocess is recorded
in ADR 0010.

Two operations:

- **add** appends a ``[name]`` section to a server-owned subfile of
  ``repos.conf`` (``mcp-gentoo.conf``), so a repository this server adds never
  edits a file the administrator owns. ``repos.conf`` is normally a directory
  of section files; when it is a single file the section is appended there.
- **remove** excises one section by line surgery across the ``repos.conf``
  files — a section may live in any of them, including one added by ``eselect``
  or by hand — deleting the header and the lines up to the next section header,
  and preserving every other section, comment, and blank line byte-for-byte.

Both write through an atomic tempfile + ``os.replace`` in the target directory,
the same path Portage's own set writer uses (ADR 0009): a reader never sees a
half-written ``repos.conf``, and a failure leaves no litter.

The ``repos.conf`` location defaults to ``<config root>/etc/portage/repos.conf``
with the config root from :data:`CONFIG_ROOT_ENV_VAR` (the integration suite's
isolation seam, shared with the set adapter) or ``/``.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import tempfile
from collections.abc import Mapping

from mcp_gentoo.config import DEFAULT_REPOS_BASE

logger = logging.getLogger(__name__)

CONFIG_ROOT_ENV_VAR = "MCP_GENTOO_PORTAGE_CONFIG_ROOT"
"""The config-root override the integration suite sets to isolate the host.

Shared with the package-set adapter so one variable redirects both; unset, the
daemon's real ``/`` config root applies.
"""

DEFAULT_CONFIG_ROOT = "/"
"""The config root in effect when :data:`CONFIG_ROOT_ENV_VAR` is unset."""

REPOS_BASE_ENV_VAR = "MCP_GENTOO_REPOS_BASE"
"""The environment variable carrying the new-repository base directory.

The entry point bridges the ``[repositories] location`` config value into this
variable at startup, so :func:`repos_base` reads it the same way the set and
sync tools read their own settings — and any child process inherits it.
"""

_REPOS_CONF_SUBPATH = os.path.join("etc", "portage", "repos.conf")
"""The ``repos.conf`` location under a config root (Portage's global config)."""

REPOS_CONF_SUBFILE = "mcp-gentoo.conf"
"""The server-owned subfile an added repository's section is written to."""

_BACKUP_SUFFIX = "~"
"""Editors' backup suffix; backup files are never edited."""


def _section_header_pattern(name: str) -> re.Pattern[str]:
    """The regex matching exactly the ``[name]`` section header line."""
    return re.compile(r"^\s*\[\s*" + re.escape(name) + r"\s*\]\s*$")


#: Any section header line (``[something]``), used to find where a removed
#: section's block ends.
_ANY_HEADER = re.compile(r"^\s*\[")


def format_section(name: str, fields: Mapping[str, str]) -> str:
    """Render one ``[name]`` section with ``key = value`` lines — pure.

    The order of *fields* is the order written, so the caller controls the
    section's shape (location, sync-type, sync-uri).
    """
    lines = [f"[{name}]"]
    lines.extend(f"{key} = {value}" for key, value in fields.items())
    return "\n".join(lines) + "\n"


def append_section(existing: str, section: str) -> str:
    """Append *section* to *existing* text, separated by one blank line — pure.

    An empty or whitespace-only *existing* yields just the section; otherwise a
    single blank line separates the two so the file stays readable.
    """
    if not existing.strip():
        return section
    return existing.rstrip("\n") + "\n\n" + section


def strip_section(text: str, name: str) -> tuple[str, bool]:
    """Remove the ``[name]`` section from *text* — pure line surgery.

    The section header and every line up to the next section header (or end of
    text) are dropped; everything else — other sections, comments, blank lines —
    is preserved byte-for-byte. Returns ``(new_text, removed)``, where *removed*
    is ``False`` and *new_text* is *text* unchanged when no such section exists.
    """
    header = _section_header_pattern(name)
    out: list[str] = []
    removed = False
    lines = text.splitlines(keepends=True)
    index = 0
    total = len(lines)
    while index < total:
        line = lines[index]
        if header.match(line):
            removed = True
            index += 1
            while index < total and not _ANY_HEADER.match(lines[index]):
                index += 1
        else:
            out.append(line)
            index += 1
    return "".join(out), removed


def _read_text(path: str) -> str:
    """Read a file's text; a missing file reads as empty.

    ``errors="replace"`` so an undecodable byte survives a rewrite rather than
    failing the edit (the set adapter's precedent).
    """
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except FileNotFoundError:
        return ""


def _write_atomic(path: str, text: str) -> None:
    """Write *text* to *path* atomically (tempfile + ``os.replace``), creating
    the parent directory when absent; a failure removes the tempfile."""
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    handle_fd, tmp = tempfile.mkstemp(dir=directory, prefix=".mcp-gentoo-", suffix=".tmp")
    try:
        with os.fdopen(handle_fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def default_repos_conf_path() -> str:
    """The host's ``repos.conf`` path under the configured config root."""
    config_root = os.environ.get(CONFIG_ROOT_ENV_VAR, DEFAULT_CONFIG_ROOT)
    return os.path.join(config_root, _REPOS_CONF_SUBPATH)


def repos_base() -> str:
    """The base directory a new repository is placed under.

    Read from :data:`REPOS_BASE_ENV_VAR` — which the entry point sets from the
    ``[repositories] location`` config value — falling back to the Portage
    standard :data:`~mcp_gentoo.config.DEFAULT_REPOS_BASE` when unset.
    """
    return os.environ.get(REPOS_BASE_ENV_VAR, DEFAULT_REPOS_BASE)


def new_repo_location(name: str) -> str:
    """The tree location for a new repository named *name*: ``<repos_base()>/<name>``."""
    return os.path.join(repos_base(), name)


def materialize_tree(location: str) -> None:
    """Create a repository's (empty) tree directory at *location*.

    Portage lists a repository in ``settings.repositories`` only when its
    location directory exists, so a repository added but not yet synchronized
    would be invisible to ``list_repositories`` and ``get_repository_info``
    without this. An empty directory reads as tree state ``unsynced``; the first
    synchronization fills it. Idempotent (``exist_ok``).
    """
    os.makedirs(location, exist_ok=True)


def _target_file(repos_conf: str) -> str:
    """The file an added section is written to: the server subfile when
    *repos_conf* is a directory, else *repos_conf* itself."""
    if os.path.isdir(repos_conf):
        return os.path.join(repos_conf, REPOS_CONF_SUBFILE)
    return repos_conf


def _config_files(repos_conf: str) -> list[str]:
    """The regular files a removed section is searched across.

    A directory contributes its non-backup, non-hidden regular files; a single
    file contributes itself. Backup (``*~``) and hidden files are left alone.
    """
    if not os.path.isdir(repos_conf):
        return [repos_conf] if os.path.exists(repos_conf) else []
    files = []
    for entry in sorted(os.scandir(repos_conf), key=lambda item: item.name):
        if not entry.is_file():
            continue
        name = entry.name
        if name.startswith(".") or name.endswith(_BACKUP_SUFFIX):
            continue
        files.append(entry.path)
    return files


def add_section(repos_conf: str, name: str, fields: Mapping[str, str]) -> str:
    """Append a ``[name]`` section to the server-owned config file.

    *repos_conf* is the ``repos.conf`` directory (the section goes into its
    :data:`REPOS_CONF_SUBFILE`) or a single file (the section is appended to
    it). The write is atomic and preserves the file's existing content. Returns
    the path written to.

    Collision is not checked here: the caller decides whether the repository is
    already configured (via the read adapter) before calling.
    """
    target = _target_file(repos_conf)
    existing = _read_text(target)
    section = format_section(name, fields)
    _write_atomic(target, append_section(existing, section))
    logger.debug("added repository section [%s] to %s", name, target)
    return target


def remove_section(repos_conf: str, name: str) -> bool:
    """Excise the ``[name]`` section from every config file; return whether it
    was found.

    Each file the section appears in is rewritten atomically without it, and
    every other section, comment, and blank line is preserved. A file the
    section does not appear in is left untouched; an empty remainder is not
    deleted (the administrator's file layout is respected).
    """
    removed = False
    for path in _config_files(repos_conf):
        text, was_here = strip_section(_read_text(path), name)
        if was_here:
            _write_atomic(path, text)
            removed = True
            logger.debug("removed repository section [%s] from %s", name, path)
    if not removed:
        logger.debug("repository section [%s] not found in %s", name, repos_conf)
    return removed
