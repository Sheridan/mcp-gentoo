"""The config-updates adapter (capability: ``config-file-updates``).

The Portage-facing half of the config-file-updates tools: the host's
CONFIG_PROTECT snapshot — the directories and file entries whose
``._cfgNNNN_`` pending updates the scanner walks — and the reverse
file→package owner lookup over the installed database's ``CONTENTS``
records.

Two verified stand facts shape this adapter (traps 58–59 of
``docs/portage-api-traps.md``):

- emerge's end-of-run notice scans the same state the tools scan, but it
  arrives in two shapes and attributes subdirectory files to the parent
  directory, so the state glob scan in :mod:`mcp_gentoo.config_updates` is
  the source of truth; this adapter only feeds that scan the host's
  CONFIG_PROTECT / CONFIG_PROTECT_MASK / EROOT;
- after a conflict merge the vdb ``CONTENTS`` entry records the *new
  default's* md5, not the kept live file's — the owner lookup reports the
  record as it is, and the caller compares it with the live file to learn
  whether the conflict is still unresolved.

All Portage access goes through the shared builders in
:mod:`mcp_gentoo.portage_read` under the process-wide ``_PORTAGE_LOCK``
(ADR 0003; the trap-7 serialisation), and the parsing core is pure — the
unit tests need no Gentoo and no Portage. The ``CONTENTS`` grammar mirror
(``obj``/``sym`` lines, paths with spaces included) is the one
``portage_files`` verified against ``dblink._contents_re`` on 3.0.83.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from mcp_gentoo.portage_read import _PORTAGE_LOCK, _build_settings, _build_vardb

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ConfigProtectSnapshot:
    """The host's effective CONFIG_PROTECT state, from one settings read.

    Attributes:
        protect: The ``CONFIG_PROTECT`` entries, whitespace-split and
            verbatim — directory entries and single-file entries alike, in
            the host's order.
        mask: The ``CONFIG_PROTECT_MASK`` entries, whitespace-split and
            verbatim.
        root: The ``EROOT`` the entries are relative to (``/`` on a normal
            host).
    """

    protect: tuple[str, ...]
    mask: tuple[str, ...]
    root: str


def config_protect_snapshot() -> ConfigProtectSnapshot:
    """Read the host's CONFIG_PROTECT snapshot through the typed facade.

    Returns:
        The snapshot; an empty ``protect`` tuple means the host declares no
        protected paths and nothing can be pending.
    """
    with _PORTAGE_LOCK:
        settings = _build_settings()
        protect = tuple(str(settings.get("CONFIG_PROTECT", "") or "").split())
        mask = tuple(str(settings.get("CONFIG_PROTECT_MASK", "") or "").split())
        root = str(settings.get("EROOT", "") or "/") or "/"
    return ConfigProtectSnapshot(protect=protect, mask=mask, root=root)


@dataclass(frozen=True, slots=True)
class OwnedRecord:
    """One installed package's ``CONTENTS`` claim about a path.

    Attributes:
        cpv: The owning version, ``category/package-version``.
        kind: The record kind — ``obj`` for a regular file, ``sym`` for a
            symlink.
        md5: For ``obj`` records, the recorded md5. Trap 59: after a
            conflict merge this is the *new default's* md5, never the kept
            live file's. ``None`` for ``sym`` records.
        target: For ``sym`` records, the recorded symlink target. ``None``
            for ``obj`` records.
    """

    cpv: str
    kind: str
    md5: str | None
    target: str | None


_CONTENT_KINDS = frozenset({"obj", "sym"})
"""The record kinds the owner lookup matches; ``dir``/``dev``/``fif`` lines
carry no config claim."""


def _parse_record(line: str) -> tuple[str, str, str | None, str | None] | None:
    """One ``obj``/``sym`` ``CONTENTS`` line as ``(path, kind, md5, target)``.

    The grammar mirrors ``portage_files._parse_contents_line``: an ``obj``
    line is ``obj <path> <md5> <mtime>`` with the two trailing fields split
    off the right so paths keep their spaces, and a ``sym`` line is
    ``sym <path> -> <target> <mtime>`` with the legacy stat-tuple form
    detected by its opening parenthesis. Malformed lines return ``None`` —
    the same honest degradation ``parse_contents`` applies.
    """
    kind, _, rest = line.partition(" ")
    if kind not in _CONTENT_KINDS or not rest:
        return None
    if kind == "obj":
        head, sep, _mtime = rest.rpartition(" ")
        path, sep2, md5 = head.rpartition(" ")
        if not sep or not sep2 or not path:
            return None
        return (path, kind, md5, None)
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
    return (path, kind, None, target)


def owners_from_contents(
    contents: Mapping[str, str], paths: frozenset[str]
) -> dict[str, tuple[OwnedRecord, ...]]:
    """The pure core: match *paths* against per-CPV ``CONTENTS`` bodies.

    Args:
        contents: Per installed CPV, the raw ``CONTENTS`` body (``""`` when
            the version records none).
        paths: The absolute live paths to look up.

    Returns:
        Every requested path maps to its records sorted by CPV — empty for
        a path the installed database names no owner of, which the caller
        reports as unknown rather than dropping (spec: list rows).
    """
    found: dict[str, list[OwnedRecord]] = {path: [] for path in paths}
    for cpv, body in contents.items():
        for line in body.splitlines():
            parsed = _parse_record(line)
            if parsed is None:
                continue
            path, kind, md5, target = parsed
            records = found.get(path)
            if records is not None:
                records.append(OwnedRecord(cpv=cpv, kind=kind, md5=md5, target=target))
    return {
        path: tuple(sorted(records, key=lambda record: record.cpv))
        for path, records in found.items()
    }


def lookup_owned(paths: Sequence[str]) -> dict[str, tuple[OwnedRecord, ...]]:
    """The reverse file→package lookup over the installed database.

    One pass over every installed version's ``CONTENTS`` serves all
    requested paths — the same shape ``qfile`` performs, since Gentoo keeps
    no file→package index. A version whose ``CONTENTS`` cannot be read is
    logged and skipped: its paths simply stay ownerless, which the caller
    reports honestly.

    Args:
        paths: The absolute live paths to look up.

    Returns:
        The :func:`owners_from_contents` mapping for the requested paths.
    """
    wanted = frozenset(paths)
    if not wanted:
        return {}
    with _PORTAGE_LOCK:
        settings = _build_settings()
        vardb = _build_vardb(settings)
        contents: dict[str, str] = {}
        for cpv in vardb.cpv_all():
            try:
                body = str(vardb.aux_get(cpv, ["CONTENTS"])[0] or "")
            except Exception:
                logger.warning("CONTENTS read failed for %s", cpv, exc_info=True)
                continue
            contents[cpv] = body
    return owners_from_contents(contents, wanted)
