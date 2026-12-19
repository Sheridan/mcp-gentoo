"""The shared line-mode slicing core (add-package-documentation task 1.2).

One implementation of the ``read_file`` mode contract for text that is
already in memory: ``full``, ``head``, ``tail``, and ``range`` with the
same position fields, beyond-flags, and per-line truncation cap the
streaming ``read_file`` reports — an LLM that learned one tool transfers
the knowledge to the other for free (design decision 5 of
add-url-fetch, applied to add-package-documentation).

``read_file`` itself keeps its streaming implementation — it reads from
descriptors under scan caps and must not be re-plumbed through an
in-memory helper; the contract's shared home is the spec, and the shape
lives here for every in-memory consumer (the fetch tool, the
documentation reader, and the session comment reader).

The envelope helpers live here too (extract-shared-read-window-shape):
:func:`mode_shape` seeds the mode-fragment keys every mode response
carries, and :func:`resolve_read_window` bundles the default-limit
resolution and the read-window domain check the read handlers run before
slicing — so a contract fix lands once, not once per handler.
"""

from __future__ import annotations

from typing import Any

from mcp_gentoo.fs_io import resolve_line_max_bytes
from mcp_gentoo.query_args import require_read_window

HEAD_TAIL_LINES: int | None = None
"""The configured head/tail default line count — unset until the bridge runs.

The single source of the read-window default is ``[read_limits].head_tail_lines``
(ADR 0033): the three independent copies the change replaces collapse into
one configured value. The bridge global starts unset and
:func:`resolve_head_tail_lines` fails loudly when unconfigured; the
read-window handlers carry the sentinel ``lines: int | None = None`` and
resolve an omitted count from here before the domain check runs.
"""


def configure_head_tail_lines(lines: int) -> None:
    """Bridge the configured head/tail default line count; called once at startup.

    The loader has already validated the value (``head_tail_lines`` ≥ 1 —
    the same domain call-time enforcement uses), so this only installs it.
    """
    global HEAD_TAIL_LINES
    HEAD_TAIL_LINES = lines


def resolve_head_tail_lines() -> int:
    """The configured default line count for head and tail modes.

    Raises:
        RuntimeError: When unconfigured — a programming error surfacing as
            a server fault, never as a caller refusal (query-conventions:
            a fault is not a refusal).
    """
    if HEAD_TAIL_LINES is None:
        raise RuntimeError(
            "the head/tail default line count is not configured — the entry "
            "point must bridge [read_limits].head_tail_lines before serving"
        )
    return HEAD_TAIL_LINES


def resolve_read_window(
    mode: str, lines: int | None, start_line: int | None
) -> tuple[int, tuple[str, str] | None]:
    """The read-window preamble: resolve an omitted ``lines``, then domain-check.

    An omitted ``lines`` resolves from the configured default
    (:func:`resolve_head_tail_lines`), then the read-window domain check
    (:func:`mcp_gentoo.query_args.require_read_window`) runs over the
    resolved triple. Returns ``(lines, refusal | None)`` — the resolved
    count plus the rejection, following the ``query_args`` return-not-raise
    convention: the caller shapes the bare ``{"status", "reason"}`` refusal
    itself, and ``invalid_chunk`` stays shapeless.
    """
    if lines is None:
        lines = resolve_head_tail_lines()
    return lines, require_read_window(mode, lines, start_line)


def mode_shape(mode: str) -> dict[str, Any]:
    """The mode-fragment envelope seed — every key a mode response carries.

    The five base keys (``content``, ``lines``, ``lines_returned``,
    ``more_exists``, ``line_truncated``), plus ``first_line``/``last_line``/
    ``more_before`` in range mode. The seed values are the "nothing read
    yet" defaults; :func:`slice_text`'s fragment replaces them on success.
    The ``mode`` echo is the caller's own key — the fragment never carries
    it, so each handler keeps its identity keys and its JSON key order
    (design decision 1 of extract-shared-read-window-shape). A fresh dict
    per call: the handlers merge and mutate their own copies.
    """
    shape: dict[str, Any] = {
        "content": None,
        "lines": None,
        "lines_returned": 0,
        "more_exists": False,
        "line_truncated": False,
    }
    if mode == "range":
        shape["first_line"] = None
        shape["last_line"] = None
        shape["more_before"] = False
    return shape


def truncate_lines(lines: list[str]) -> tuple[list[str], bool]:
    """Cap each line at the configured per-line cap; report whether any was cut."""
    cap = resolve_line_max_bytes()
    result: list[str] = []
    truncated = False
    for line in lines:
        if len(line) > cap:
            result.append(line[:cap])
            truncated = True
        else:
            result.append(line)
    return result, truncated


def slice_text(text: str, mode: str, lines: int, start_line: int | None) -> dict[str, Any]:
    """Apply the read_file mode contract to in-memory *text*.

    The same modes, the same defaults, the same position and truncation
    flags as ``read_file``. The text is already in memory, so no
    streaming bounds apply — the caller's transfer or size cap already
    bounded what arrived. A range start past the end returns zero lines
    with the line count in ``reason``, exactly as ``read_file`` does.

    Args:
        text: The full text to slice.
        mode: ``full``, ``head``, ``tail``, or ``range``.
        lines: The line count for head, tail, and range (at least 1).
        start_line: The 1-based start of the range chunk; required in
            range mode, unused elsewhere.

    Returns:
        The mode-fragment dict: ``content`` (full mode, else ``null``),
        ``lines`` (head/tail/range, else ``null``), ``lines_returned``,
        ``more_exists``, ``line_truncated``, ``reason`` — and, in range
        mode, ``first_line``, ``last_line``, ``more_before``.
    """
    all_lines = text.splitlines()
    total = len(all_lines)
    if mode == "full":
        return {
            "content": text,
            "lines": None,
            "lines_returned": None,
            "more_exists": False,
            "line_truncated": False,
            "reason": None,
        }
    if mode == "head":
        returned, truncated = truncate_lines(all_lines[:lines])
        return {
            "content": None,
            "lines": returned,
            "lines_returned": len(returned),
            "more_exists": total > lines,
            "line_truncated": truncated,
            "reason": None,
        }
    if mode == "tail":
        returned, truncated = truncate_lines(all_lines[-lines:] if lines < total else all_lines)
        return {
            "content": None,
            "lines": returned,
            "lines_returned": len(returned),
            "more_exists": total > lines,
            "line_truncated": truncated,
            "reason": None,
        }
    # range
    assert start_line is not None  # validated by the caller
    start = start_line - 1
    if start >= total:
        return {
            "content": None,
            "lines": [],
            "lines_returned": 0,
            "more_exists": False,
            "line_truncated": False,
            "first_line": start_line,
            "last_line": None,
            "more_before": start_line > 1,
            "reason": (
                f"the range starts at line {start_line} but the content has "
                f"{total} line{'' if total == 1 else 's'} — the range starts past the end"
            ),
        }
    chunk = all_lines[start : start + lines]
    returned, truncated = truncate_lines(chunk)
    return {
        "content": None,
        "lines": returned,
        "lines_returned": len(returned),
        "more_exists": start + len(chunk) < total,
        "line_truncated": truncated,
        "first_line": start_line,
        "last_line": start_line + len(chunk) - 1,
        "more_before": start_line > 1,
        "reason": None,
    }
