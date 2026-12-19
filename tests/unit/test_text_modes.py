"""Unit tests for the shared line-mode slicing core (add-package-documentation
task 1.2): ``text_modes.slice_text`` standalone, and the guarantee that the
streaming ``read_file`` — untouched by the extraction — keeps the same
contract the helper implements.
"""

from __future__ import annotations

import anyio
import pytest

from mcp_gentoo import file_tools, fs_io, text_modes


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
    cap = fs_io.resolve_line_max_bytes()
    text = "x" * (cap + 500) + "\nshort\n"
    result = text_modes.slice_text(text, "head", 5, None)
    assert result["line_truncated"] is True
    assert result["lines"][0] == "x" * cap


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


# --- the read-window default bridge (explicit-config-defaults task 5.1) --------------


def test_omitted_lines_serves_the_configured_default(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bridge test: a non-default configured line count is served when
    ``lines`` is omitted — the handler resolves the sentinel from the
    bridge global, no code default anywhere (ADR 0033)."""
    target = tmp_path / "doc.txt"
    target.write_text(hundred(), encoding="utf-8")
    monkeypatch.setattr(text_modes, "HEAD_TAIL_LINES", 7)
    result = anyio.run(lambda: file_tools.handle_read_file(str(target), mode="head"))
    assert result["status"] == "ok"
    assert result["lines_returned"] == 7
    assert result["lines"] == [f"line {i:03d}" for i in range(1, 8)]


def test_unconfigured_head_tail_default_is_a_server_fault(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unconfigured resolver surfaces a server fault (a ``RuntimeError``
    from the bridge global), never a caller refusal — query-conventions:
    a fault is not a refusal."""
    target = tmp_path / "doc.txt"
    target.write_text(hundred(), encoding="utf-8")
    monkeypatch.setattr(text_modes, "HEAD_TAIL_LINES", None)
    with pytest.raises(RuntimeError, match="head_tail_lines"):
        anyio.run(lambda: file_tools.handle_read_file(str(target), mode="head"))


# --- the shared envelope helpers (extract-shared-read-window-shape) -------------------


def test_mode_shape_seeds_the_five_base_keys() -> None:
    """``full``, ``head``, and ``tail`` seed exactly the five base keys —
    the range keys belong to range mode only."""
    expected = {
        "content": None,
        "lines": None,
        "lines_returned": 0,
        "more_exists": False,
        "line_truncated": False,
    }
    for mode in ("full", "head", "tail"):
        assert text_modes.mode_shape(mode) == expected


def test_mode_shape_adds_the_range_keys_only_in_range_mode() -> None:
    shape = text_modes.mode_shape("range")
    assert shape == {
        "content": None,
        "lines": None,
        "lines_returned": 0,
        "more_exists": False,
        "line_truncated": False,
        "first_line": None,
        "last_line": None,
        "more_before": False,
    }


def test_mode_shape_returns_a_fresh_dict_per_call() -> None:
    """The handlers merge and mutate their own copies — the seed never
    aliases between calls."""
    first = text_modes.mode_shape("head")
    second = text_modes.mode_shape("head")
    assert first == second
    assert first is not second


def test_resolve_read_window_resolves_an_omitted_lines_from_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(text_modes, "HEAD_TAIL_LINES", 7)
    lines, refusal = text_modes.resolve_read_window("head", None, None)
    assert lines == 7
    assert refusal is None


def test_resolve_read_window_passes_a_given_count_through_and_returns_in_domain() -> None:
    lines, refusal = text_modes.resolve_read_window("range", 5, 3)
    assert lines == 5
    assert refusal is None


def test_resolve_read_window_refuses_out_of_domain_arguments() -> None:
    """The domain check runs through the bundle: every violation returns
    the ``invalid_chunk`` rejection with the reason naming the offending
    argument; the resolved count comes back either way."""
    bad_mode = text_modes.resolve_read_window("middle", 5, None)
    assert bad_mode[0] == 5
    assert bad_mode[1] is not None
    assert bad_mode[1][0] == "invalid_chunk"
    assert "mode must be one of full, head, tail, range" in bad_mode[1][1]

    bad_lines = text_modes.resolve_read_window("head", 0, None)
    assert bad_lines[1] is not None
    assert bad_lines[1][0] == "invalid_chunk"
    assert "lines must be at least 1, got 0" in bad_lines[1][1]

    missing_start = text_modes.resolve_read_window("range", 5, None)
    assert missing_start[1] is not None
    assert missing_start[1][0] == "invalid_chunk"
    assert "start_line" in missing_start[1][1]

    stray_start = text_modes.resolve_read_window("head", 5, 2)
    assert stray_start[1] is not None
    assert stray_start[1][0] == "invalid_chunk"
    assert "range mode only" in stray_start[1][1]
