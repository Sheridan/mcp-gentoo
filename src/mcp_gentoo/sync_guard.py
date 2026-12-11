"""The cross-cutting sync guard for tree-reading tools.

While a repository synchronization runs, the package tree is being modified, so
a tool that reads it would report an inconsistent view. The
:func:`guard_during_sync` decorator refuses such a call with the
``sync_in_progress`` status (query-conventions: tree-reading tools refuse while
a sync runs) instead of reading the tree. Config- and network-only tools are not
decorated and keep working mid-sync.

The decorator mirrors the decorated function's kind — an ``async def`` handler
gets an ``async`` wrapper the SDK awaits, a sync handler a sync wrapper — and
uses :func:`functools.wraps`, so the wrapper carries the original signature,
annotations, and docstring. The SDK therefore still builds each tool's input
schema, structured-output shape, and description from the handler it was given,
including an injected ``Context`` parameter. It is typed ``Callable[..., Any]``
in and out so it fits both the sync and async handler tables and ``add_tool``
without a generic type parameter (which Python 3.12's PEP 695 syntax would
require, and which cannot be used as a runtime value inside the body).

This module imports no Portage; it depends only on :mod:`mcp_gentoo.sync_state`.
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable
from typing import Any

from mcp_gentoo import sync_state


def guard_during_sync(func: Callable[..., Any]) -> Callable[..., Any]:
    """Refuse with ``sync_in_progress`` while a sync runs; else call through.

    Apply to a tree-reading tool handler. When :func:`mcp_gentoo.sync_state.is_syncing`
    is true the wrapper returns the refusal payload and never calls *func*; when
    no sync runs it calls *func* unchanged. Sync and async handlers are both
    supported — the wrapper matches *func*'s kind.
    """
    if inspect.iscoroutinefunction(func):

        @functools.wraps(func)
        async def async_guard(*args: Any, **kwargs: Any) -> Any:
            rejection = sync_state.guard_response()
            if rejection is not None:
                return rejection
            return await func(*args, **kwargs)

        return async_guard

    @functools.wraps(func)
    def sync_guard(*args: Any, **kwargs: Any) -> Any:
        rejection = sync_state.guard_response()
        if rejection is not None:
            return rejection
        return func(*args, **kwargs)

    return sync_guard
