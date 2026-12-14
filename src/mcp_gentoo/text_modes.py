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
lives here for every in-memory consumer (the fetch tool and the
documentation reader).
"""

from __future__ import annotations

from typing import Any

from mcp_gentoo.fs_io import LINE_MAX_BYTES

HEAD_TAIL_DEFAULT_LINES = 20
"""The line count head and tail modes default to (the read_file default)."""


def truncate_lines(lines: list[str]) -> tuple[list[str], bool]:
    """Cap each line at ``LINE_MAX_BYTES`` characters; report whether any was cut."""
    result: list[str] = []
    truncated = False
    for line in lines:
        if len(line) > LINE_MAX_BYTES:
            result.append(line[:LINE_MAX_BYTES])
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
