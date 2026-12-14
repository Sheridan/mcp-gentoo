"""Unit tests for the shared line-mode slicing core (add-package-documentation
task 1.2): ``text_modes.slice_text`` standalone, and the guarantee that the
streaming ``read_file`` — untouched by the extraction — keeps the same
contract the helper implements.
"""

from __future__ import annotations

import anyio
import pytest

from mcp_gentoo import file_tools, text_modes
from mcp_gentoo.fs_io import LINE_MAX_BYTES


def hundred() -> str:
    return "\n".join(f"line {i:03d}" for i in range(1, 101)) + "\n"


def test_full_mode_returns_the_text() -> None:
    result = text_modes.slice_text(hundred(), "full", 20, None)
    assert result["content"] == hundred()
    assert result["lines"] is None
    assert result["lines_returned"] is None
    assert result["more_exists"] is False


def test_head_mode_positions_and_more() -> None:
    result = text_modes.slice_text(hundred(), "head", 5, None)
    assert result["lines"] == [f"line {i:03d}" for i in range(1, 6)]
    assert result["lines_returned"] == 5
    assert result["more_exists"] is True


def test_tail_mode_positions_and_more() -> None:
    result = text_modes.slice_text(hundred(), "tail", 3, None)
    assert result["lines"] == ["line 098", "line 099", "line 100"]
    assert result["more_exists"] is True


def test_tail_beyond_the_end_returns_everything() -> None:
    result = text_modes.slice_text(hundred(), "tail", 500, None)
    assert result["lines_returned"] == 100
    assert result["more_exists"] is False


def test_range_mode_positions_and_beyond_flags() -> None:
    result = text_modes.slice_text(hundred(), "range", 10, 10)
    assert result["lines"] == [f"line {i:03d}" for i in range(10, 20)]
    assert result["first_line"] == 10
    assert result["last_line"] == 19
    assert result["more_before"] is True
    assert result["more_exists"] is True


def test_range_past_the_end_is_empty_with_a_note() -> None:
    result = text_modes.slice_text(hundred(), "range", 10, 999)
    assert result["lines"] == []
    assert "999" in (result["reason"] or "")
    assert "100" in (result["reason"] or "")


def test_over_long_lines_are_truncated_and_flagged() -> None:
    text = "x" * (LINE_MAX_BYTES + 500) + "\nshort\n"
    result = text_modes.slice_text(text, "head", 5, None)
    assert result["line_truncated"] is True
    assert result["lines"][0] == "x" * LINE_MAX_BYTES


def test_read_file_keeps_the_same_contract_on_a_real_file(tmp_path) -> None:
    """The streaming ``read_file`` and the in-memory helper agree on the
    shape: same modes, same position fields, same truncation cap."""
    target = tmp_path / "doc.txt"
    target.write_text(hundred(), encoding="utf-8")
    file_result = anyio.run(
        lambda: file_tools.handle_read_file(str(target), mode="range", lines=10, start_line=10)
    )
    helper_result = text_modes.slice_text(hundred(), "range", 10, 10)
    assert file_result["status"] == "ok"
    for key in (
        "lines",
        "lines_returned",
        "more_exists",
        "line_truncated",
        "first_line",
        "last_line",
        "more_before",
    ):
        assert file_result[key] == helper_result[key], key


def test_unknown_mode_is_the_callers_problem() -> None:
    # slice_text trusts its validated caller (the handlers raise ValueError
    # on bad modes, the read_file pattern); the range branch requires a
    # start_line.
    with pytest.raises(AssertionError):
        text_modes.slice_text("x\n", "range", 5, None)
