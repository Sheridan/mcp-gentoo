"""The shared argument domains: pagination and read windows (query-conventions).

Argument misuse — a value outside an accepted domain — refuses with a
status and a reason in the tool's ordinary result, never as an exception
(query-conventions: the client receives the reason, and the server does
not log a crash for caller misuse). Two domains are shared by many tools
and live here once, not restated per tool (the sync-guard precedent):

- the **pagination** domain — ``offset`` at least 0, ``limit`` at least 1
  — refused with :data:`INVALID_PAGE`;
- the **read window** domain — ``mode`` one of ``full``, ``head``,
  ``tail``, ``range``; ``lines`` at least 1; ``start_line`` required in
  range mode and at least 1, refused with any other mode — refused with
  :data:`INVALID_CHUNK`.

The helpers **return** the rejection — ``(status, reason)`` or ``None`` —
so the calling handler shapes it into its own response convention
(design decision 2 of ``unify-argument-misuse-statuses``): no exception
surface grows where a return suffices. The status strings live here and
nowhere else (the :data:`mcp_gentoo.sync_state.SYNC_IN_PROGRESS`
precedent); the reasons name the offending argument and echo the received
value — tool output hides nothing.
"""

from __future__ import annotations

INVALID_PAGE = "invalid_page"
"""The status a paginated tool refuses an out-of-domain ``offset``/``limit`` with (query-conventions)."""

DEFAULT_LIMIT = 64
"""The default page size every paginating tool carries without a ``limit`` (query-conventions: default limit 64).

The single code anchor for the convention default: every module's signature
uses ``limit: int = DEFAULT_LIMIT`` so the value the tool documents, the
value its JSON schema reports, and the value it serves stay one number.
"""

INVALID_CHUNK = "invalid_chunk"
"""The status a read-window tool refuses an out-of-domain ``mode``/``lines``/``start_line`` with (query-conventions)."""

_CHUNK_MODES = ("full", "head", "tail", "range")
"""The accepted read-window modes — the ``read_file`` content contract."""


def require_page(offset: int, limit: int) -> tuple[str, str] | None:
    """The ``invalid_page`` rejection for *offset*/*limit*, or ``None`` in-domain.

    The pagination domain: ``offset`` at least 0, ``limit`` at least 1.
    A violation returns ``(INVALID_PAGE, reason)`` with the reason naming
    the offending argument and its received value; the caller returns it
    as the refusal payload and performs no work.
    """
    if offset < 0:
        return (INVALID_PAGE, f"offset must be at least 0, got {offset}")
    if limit < 1:
        return (INVALID_PAGE, f"limit must be at least 1, got {limit}")
    return None


def require_read_window(mode: str, lines: int, start_line: int | None) -> tuple[str, str] | None:
    """The ``invalid_chunk`` rejection for the read window, or ``None`` in-domain.

    The read-window domain: ``mode`` one of ``full``, ``head``, ``tail``,
    ``range``; ``lines`` at least 1; ``start_line`` required in range
    mode and at least 1 there, refused with any other mode. A violation
    returns ``(INVALID_CHUNK, reason)`` naming the offending argument and
    echoing the received value; the caller returns it as the refusal
    payload and performs no work.
    """
    if mode not in _CHUNK_MODES:
        return (INVALID_CHUNK, f"mode must be one of full, head, tail, range; got {mode!r}")
    if lines < 1:
        return (INVALID_CHUNK, f"lines must be at least 1, got {lines}")
    if mode == "range":
        if start_line is None:
            return (
                INVALID_CHUNK,
                "mode 'range' requires start_line — the 1-based line the chunk starts at",
            )
        if start_line < 1:
            return (INVALID_CHUNK, f"start_line must be at least 1, got {start_line}")
    elif start_line is not None:
        return (
            INVALID_CHUNK,
            f"start_line applies to range mode only; got {start_line!r} with mode {mode!r}",
        )
    return None
