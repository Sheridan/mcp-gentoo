"""The shared argument domains: pagination and read windows (query-conventions).

Argument misuse — a value outside an accepted domain — refuses with a
status and a reason in the tool's ordinary result, never as an exception
(query-conventions: the client receives the reason, and the server does
not log a crash for caller misuse). Two domains are shared by many tools
and live here once, not restated per tool (the sync-guard precedent):

- the **pagination** domain — ``offset`` at least 0, ``limit`` at least 1
  — refused with :data:`INVALID_PAGE`; :func:`resolve_page` bundles the
  default-limit resolution and the domain check the paginated handlers
  run before serving — so a contract fix lands once, not once per handler;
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

CONFIGURED_DEFAULT_LIMIT: int | None = None
"""The configured default page size — unset until the entry point bridges it.

The single source of the convention default is ``[query].default_limit``
(ADR 0033): the bridge global starts unset, and :func:`resolve_default_limit`
fails loudly when unconfigured, so a server that forgot to bridge surfaces
a server fault instead of serving a code default. The tool signatures carry
the sentinel ``limit: int | None = None`` — the schema honestly reports
"optional, server-configured default" — and every paginated response echoes
the effective ``limit``, so the client always sees the value in force.
"""


def configure_default_limit(limit: int) -> None:
    """Bridge the configured default page size; called once at startup.

    The loader has already validated the value (``default_limit`` ≥ 1 — the
    same domain call-time enforcement uses), so this only installs it.
    """
    global CONFIGURED_DEFAULT_LIMIT
    CONFIGURED_DEFAULT_LIMIT = limit


def resolve_default_limit() -> int:
    """The configured default page size for an omitted ``limit``.

    Raises:
        RuntimeError: When unconfigured — a programming error surfacing as
            a server fault, never as a caller refusal (query-conventions:
            a fault is not a refusal).
    """
    if CONFIGURED_DEFAULT_LIMIT is None:
        raise RuntimeError(
            "the default page size is not configured — the entry point must "
            "bridge [query].default_limit before serving"
        )
    return CONFIGURED_DEFAULT_LIMIT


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


def resolve_page(offset: int, limit: int | None) -> tuple[int, tuple[str, str] | None]:
    """The pagination preamble: resolve an omitted ``limit``, then domain-check.

    An omitted ``limit`` resolves from the configured default
    (:func:`resolve_default_limit`), then the pagination domain check
    (:func:`require_page`) runs over the resolved pair. Returns
    ``(limit, refusal | None)`` — the effective page size plus the
    rejection, following the ``query_args`` return-not-raise convention:
    the caller shapes the refusal payload itself. A non-``None`` ``limit``
    passes through resolution unchanged (the check-only internal site).
    """
    if limit is None:
        limit = resolve_default_limit()
    return limit, require_page(offset, limit)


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
