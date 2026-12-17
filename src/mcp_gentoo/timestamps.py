"""Host-local timestamp rendering — the project's single timestamp convention.

Every timestamp the server reports renders in the host system timezone with an
explicit UTC offset (``2026-12-17T14:30:00+03:00``), matching the session
journal's local-time rendering (``local-time-convention``). Persistent storage
stays epoch — the vdb ``BUILD_TIME``, the emerge-log epoch prefixes, the
journal's microsecond ids — and this module is the one place that turns an
epoch into the string a client sees, so the convention has a single source of
truth instead of nine per-module copies.
"""

from __future__ import annotations

from datetime import datetime, tzinfo
from typing import overload


@overload
def format_local(epoch: float, tz: tzinfo | None = ...) -> str: ...


@overload
def format_local(epoch: None, tz: tzinfo | None = ...) -> None: ...


def format_local(epoch: float | None, tz: tzinfo | None = None) -> str | None:
    """Render *epoch* as ISO-8601 host-local time with its UTC offset.

    ``None`` renders as ``None`` — the optional-epoch contract the run-status
    tools rely on. Second precision is the convention's shape (the session
    journal renders the same way). The overloads let a caller that already
    knows its epoch is non-None keep a ``str`` return type.

    *tz* is a test seam: given a zone, the value renders in *tz* instead of the
    system-local one, so a unit test stays deterministic on any host (design
    decision 2). Production omits it and reads the host clock through
    ``datetime.astimezone()``, the same call ``session_journal`` makes.
    """
    if epoch is None:
        return None
    if tz is None:
        return datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="seconds")
    return datetime.fromtimestamp(epoch, tz).isoformat(timespec="seconds")
