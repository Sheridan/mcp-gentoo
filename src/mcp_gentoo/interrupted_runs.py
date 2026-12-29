"""The interrupted-run shape: the vocabulary, the payload, and the pointer store.

One owner for everything the ``interrupted`` terminal state carries
(``interrupt-runs-on-shutdown``, ADR 0039), so the journal record, the
pointer file, and the four status tools can never drift apart:

- the **vocabulary** — :data:`INTERRUPTED_STATUS`, :data:`INTERRUPTED_REASON`,
  and the two recovery lines (package runs and the synchronization);
- the **payload builder** — :func:`interrupted_payload`, the one shape the
  shutdown interrupt finalizes a journal record with and the status tools
  echo back;
- the **pointer store** — a small JSON file under the configured data
  directory (``<data>/interrupted-runs.json``) that carries the interruption
  across the restart: at most one slot run and one sync entry, each naming
  the kind, the targets, the finalized record's ``(session, record_id)``,
  and the interrupted-at time. A status tool's idle path reads it through
  :func:`read_slot` / :func:`read_sync`; a new run claiming the slot
  (``install_state.try_begin``) or a sync starting clears its entry, so the
  report lives exactly until it is superseded.

The pointer is the lookup, never the story: the journal record stays the
full picture (design decision 4), and an unreadable record degrades the
report to the pointer-only fields rather than dropping it.

The file lives under the data directory — never inside the journal's
``history`` tree — and follows the journal's write conventions: root-only
permissions and a tempfile-plus-``os.replace`` atomic write.
``MCP_GENTOO_DATA_DIR`` (via :func:`mcp_gentoo.session_journal.resolve_data_dir`)
is the test-isolation seam, the same one the journal uses.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp_gentoo import session_journal, timestamps

logger = logging.getLogger(__name__)

INTERRUPTED_STATUS = "interrupted"
"""The terminal status of an interrupted run — its own vocabulary.

Never ``cancelled`` (an operator's ``cancel_install``) and never
``orphaned`` (a live survivor): the three terminal stories answer different
questions — who stopped the run, what survived, what to do next.
"""

INTERRUPTED_REASON = "the service was stopped; the run's process group was terminated"
"""The reason an interrupted run carries, verbatim in the journal and the report."""

PACKAGE_RECOVERY = "restart the run — already-merged packages are skipped"
"""The recovery line of an interrupted package run (install, update, uninstall, depclean)."""

SYNC_RECOVERY = "restart the synchronization"
"""The recovery line of an interrupted synchronization."""

SYNC_KIND = "sync"
"""The pointer entry's kind for a synchronization — the slot kinds are the
:attr:`~mcp_gentoo.install_state.RunKind` names."""

INTERRUPTED_FILE = "interrupted-runs.json"
"""The pointer file's name under the data directory."""

SLOT_KEY = "slot"
SYNC_KEY = "sync"
"""The pointer file's two entries: the single run slot and the synchronization."""

_FILE_MODE = 0o600
"""The pointer file is root-only, mirroring the journal's file mode."""

_DIR_MODE = 0o700
"""Directories the pointer store creates are root-only, as the journal's are."""

_lock = threading.Lock()
"""Serializes the pointer file's read-modify-write cycles (clear versus write)."""


def interrupted_payload(
    *,
    kind: str,
    targets: Sequence[str],
    started_at: float | None,
    interrupted_at: float,
    recovery: str,
) -> dict[str, Any]:
    """The ``interrupted`` result — one builder for every kind of run.

    The shutdown interrupt finalizes the journal record with this shape, and
    the status tools echo the same fields, so the story is stable wherever
    it is read:

    - ``status``: :data:`INTERRUPTED_STATUS`;
    - ``kind``: the run's kind (a :attr:`~mcp_gentoo.install_state.RunKind`
      name) or :data:`SYNC_KIND` for a synchronization;
    - ``targets``: the run's targets — for a sync, the repository names;
    - ``started_at`` / ``interrupted_at``: host-local ISO-8601 with offset
      (the timestamp convention), the run's start and the interruption;
    - ``reason``: :data:`INTERRUPTED_REASON` — the service's own stop;
    - ``recovery``: the recovery line — *recovery* selects the package or
      the sync one.
    """
    return {
        "status": INTERRUPTED_STATUS,
        "kind": kind,
        "targets": list(targets),
        "started_at": timestamps.format_local(started_at),
        "interrupted_at": timestamps.format_local(interrupted_at),
        "reason": INTERRUPTED_REASON,
        "recovery": recovery,
    }


# --- the pointer store -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PointerEntry:
    """One interrupted run as the pointer file carries it.

    Attributes:
        kind: The run's kind — a :attr:`~mcp_gentoo.install_state.RunKind`
            name for a slot run, :data:`SYNC_KIND` for a synchronization.
        targets: The run's targets — repository names for a sync.
        session: The initiating session of the finalized journal record,
            ``None`` when the run carried no record.
        record_id: The finalized record's id, ``None`` likewise.
        interrupted_at: Epoch seconds the shutdown interrupt fired.
    """

    kind: str
    targets: tuple[str, ...]
    session: str | None
    record_id: str | None
    interrupted_at: float


def pointer_path() -> Path:
    """The pointer file's path: ``<data>/interrupted-runs.json``.

    The data directory comes from :func:`mcp_gentoo.session_journal.resolve_data_dir`
    — the configured ``[paths] data`` or ``MCP_GENTOO_DATA_DIR`` — never
    inside the journal's ``history`` tree.
    """
    return session_journal.resolve_data_dir() / INTERRUPTED_FILE


def _atomic_write_json(path: Path, value: Any) -> None:
    """Write *value* to *path* atomically, root-only — the journal's pattern."""
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(value, ensure_ascii=False, indent=1) + "\n")
        os.chmod(tmp, _FILE_MODE)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _read_raw() -> dict[str, Any]:
    """The pointer file's raw content, ``{}`` when missing or malformed."""
    try:
        raw = json.loads(pointer_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _entry_from(raw: Any) -> PointerEntry | None:
    """One raw pointer value as a :class:`PointerEntry`, ``None`` when malformed."""
    if not isinstance(raw, dict):
        return None
    kind = raw.get("kind")
    targets = raw.get("targets")
    interrupted_at = raw.get("interrupted_at")
    if not isinstance(kind, str) or not isinstance(targets, list):
        return None
    if isinstance(interrupted_at, bool) or not isinstance(interrupted_at, (int, float)):
        return None
    session = raw.get("session")
    record_id = raw.get("record_id")
    return PointerEntry(
        kind=kind,
        targets=tuple(str(target) for target in targets),
        session=session if isinstance(session, str) else None,
        record_id=record_id if isinstance(record_id, str) else None,
        interrupted_at=float(interrupted_at),
    )


def _entry_to_raw(entry: PointerEntry) -> dict[str, Any]:
    """A :class:`PointerEntry` as the pointer file's JSON value."""
    return {
        "kind": entry.kind,
        "targets": list(entry.targets),
        "session": entry.session,
        "record_id": entry.record_id,
        "interrupted_at": entry.interrupted_at,
    }


def read_slot() -> PointerEntry | None:
    """The slot run's pointer entry, ``None`` when nothing names one."""
    return _entry_from(_read_raw().get(SLOT_KEY))


def read_sync() -> PointerEntry | None:
    """The synchronization's pointer entry, ``None`` when nothing names one."""
    return _entry_from(_read_raw().get(SYNC_KEY))


def report_fields(entry: PointerEntry) -> dict[str, Any]:
    """The interrupted report's fields for one pointer entry.

    When the entry names a finalized journal record and it can be read, the
    record carries the full story — kind, targets, start time, reason, and
    recovery line — and its values win. When the record cannot be read
    (missing, malformed, or the session gone), the report degrades to the
    pointer-only fields: still ``interrupted``, still honest, minus the start
    time the record held (design decision 4).
    """
    recovery = SYNC_RECOVERY if entry.kind == SYNC_KIND else PACKAGE_RECOVERY
    fields: dict[str, Any] = {
        "kind": entry.kind,
        "targets": list(entry.targets),
        "started_at": None,
        "interrupted_at": timestamps.format_local(entry.interrupted_at),
        "reason": INTERRUPTED_REASON,
        "recovery": recovery,
    }
    if entry.session is not None and entry.record_id is not None:
        try:
            record = session_journal.read_record(entry.session, entry.record_id)
        except session_journal.SessionNotFound:
            record = None
        result = record.get("result") if record is not None else None
        if isinstance(result, dict) and result.get("status") == INTERRUPTED_STATUS:
            for key in ("kind", "targets", "started_at", "reason", "recovery"):
                if key in result:
                    fields[key] = result[key]
    return fields


def slot_report(kinds: Sequence[str], observed_at: str) -> dict[str, Any] | None:
    """The slot run's interrupted report, when the pointer names one of *kinds*.

    The idle path of the three package status tools: no in-memory run and no
    live orphan pid — the pointer is the only memory of the previous daemon's
    stop. ``None`` when nothing names a run of these kinds, and the caller
    reports plain ``idle``; a new run's claim cleared the entry, so the
    report lives exactly until it is superseded.
    """
    entry = read_slot()
    if entry is None or entry.kind not in kinds:
        return None
    return {"status": INTERRUPTED_STATUS, "observed_at": observed_at, **report_fields(entry)}


def sync_report(observed_at: str) -> dict[str, Any] | None:
    """The interrupted sync's report from the pointer, when one names a sync.

    The sync side of :func:`slot_report`, in ``sync_status``'s own
    vocabulary: the targets ride as ``repositories``, and the run never
    finished — ``finished_at`` and ``elapsed`` stay ``None`` and the
    interruption moment rides as ``interrupted_at``.
    """
    entry = read_sync()
    if entry is None:
        return None
    fields = report_fields(entry)
    targets = fields.pop("targets")
    started_at = fields.pop("started_at")
    return {
        "status": INTERRUPTED_STATUS,
        "observed_at": observed_at,
        "running": False,
        "repositories": targets,
        "started_at": started_at,
        "finished_at": None,
        "elapsed": None,
        "results": [],
        **fields,
    }


def save(entries: dict[str, PointerEntry]) -> None:
    """Merge *entries* into the pointer file, replacing the keys they name.

    The shutdown interrupt calls this once with the slot and/or sync entry it
    wrote; an entry from an earlier interruption that this stop did not
    supersede survives (the two entries are cleared independently — by the
    next slot claim and the next sync start). The caller has already made
    the host-state decision; a failure here is logged, never raised
    (design decision 6: the audit is best effort).
    """
    path = pointer_path()
    try:
        with _lock:
            path.parent.mkdir(parents=True, mode=_DIR_MODE, exist_ok=True)
            raw = _read_raw()
            raw.update({key: _entry_to_raw(entry) for key, entry in entries.items()})
            _atomic_write_json(path, raw)
    except OSError as exc:
        logger.warning("could not write the interrupted-run pointer %s: %s", path, exc)


def clear(key: str) -> None:
    """Remove one entry from the pointer file; a missing file is not an error.

    ``install_state.try_begin`` clears :data:`SLOT_KEY` when a new run claims
    the slot and ``sync_state.try_begin`` clears :data:`SYNC_KEY` when a sync
    starts — the interruption report lives exactly until it is superseded.
    The file is removed once both entries are gone.
    """
    path = pointer_path()
    try:
        with _lock:
            raw = _read_raw()
            if key not in raw:
                return
            del raw[key]
            if raw:
                _atomic_write_json(path, raw)
            else:
                path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("could not clear the interrupted-run pointer %s: %s", path, exc)
