"""Unit tests for the shared argument domains (unify-argument-misuse-statuses
task 1.1): ``query_args.require_page``, ``query_args.resolve_page``, and
``query_args.require_read_window``.

The misuse paths read no tree and touch no host state, so these tests need
neither Gentoo nor Portage — they pin the two domains at every boundary
(the spec: the ``invalid_page`` and ``invalid_chunk`` requirements) plus
the valid pass-throughs, and the converged reason wording that echoes the
received value (design decision 6).
"""

from __future__ import annotations

import pytest

from mcp_gentoo import query_args
from mcp_gentoo.query_args import (
    INVALID_CHUNK,
    INVALID_PAGE,
    require_page,
    require_read_window,
    resolve_page,
)

# --- the pagination domain -------------------------------------------------------


def test_an_unconfigured_default_limit_is_a_server_fault(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The bridge global starts unset (ADR 0033 — the configuration file is
    the single source): the resolver fails loudly — a server fault, never a
    caller refusal (query-conventions: a fault is not a refusal)."""
    monkeypatch.setattr(query_args, "CONFIGURED_DEFAULT_LIMIT", None)
    with pytest.raises(RuntimeError, match="not configured"):
        query_args.resolve_default_limit()


@pytest.mark.parametrize("offset", [-1, -512])
def test_a_negative_offset_refuses(offset: int) -> None:
    refusal = require_page(offset, 512)
    assert refusal == (INVALID_PAGE, f"offset must be at least 0, got {offset}")


@pytest.mark.parametrize("limit", [0, -1])
def test_a_limit_below_one_refuses(limit: int) -> None:
    refusal = require_page(0, limit)
    assert refusal == (INVALID_PAGE, f"limit must be at least 1, got {limit}")


def test_the_offset_is_reported_first_when_both_misuse() -> None:
    refusal = require_page(-1, 0)
    assert refusal is not None
    assert refusal[0] == INVALID_PAGE
    assert "offset" in refusal[1]


@pytest.mark.parametrize(("offset", "limit"), [(0, 1), (0, 512), (7, 3), (1000, 1)])
def test_in_domain_pages_pass(offset: int, limit: int) -> None:
    assert require_page(offset, limit) is None


def test_an_omitted_limit_resolves_from_the_configured_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The guard resolves an omitted ``limit`` from the bridge global
    (ADR 0033) and reports the effective page size — an in-domain page
    refuses nothing."""
    monkeypatch.setattr(query_args, "CONFIGURED_DEFAULT_LIMIT", 512)
    assert resolve_page(0, None) == (512, None)


def test_an_in_domain_limit_passes_through_unchanged() -> None:
    assert resolve_page(7, 3) == (3, None)


@pytest.mark.parametrize("offset", [-1, -512])
def test_the_guard_refuses_a_negative_offset_with_the_exact_reason(offset: int) -> None:
    resolved, refusal = resolve_page(offset, 512)
    assert resolved == 512
    assert refusal == (INVALID_PAGE, f"offset must be at least 0, got {offset}")


@pytest.mark.parametrize("limit", [0, -1])
def test_the_guard_refuses_a_limit_below_one_with_the_exact_reason(limit: int) -> None:
    resolved, refusal = resolve_page(0, limit)
    assert resolved == limit
    assert refusal == (INVALID_PAGE, f"limit must be at least 1, got {limit}")


def test_the_guard_resolves_before_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolution precedes the domain check: an out-of-domain offset with an
    omitted limit still resolves the default — the effective page size is
    reported even on refusal."""
    monkeypatch.setattr(query_args, "CONFIGURED_DEFAULT_LIMIT", 64)
    resolved, refusal = resolve_page(-1, None)
    assert resolved == 64
    assert refusal == (INVALID_PAGE, "offset must be at least 0, got -1")


def test_an_unconfigured_default_is_a_server_fault_through_the_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The guard hides nothing: the unconfigured-default fault propagates
    unchanged (ADR 0033 — a fault is not a refusal)."""
    monkeypatch.setattr(query_args, "CONFIGURED_DEFAULT_LIMIT", None)
    with pytest.raises(RuntimeError, match="not configured"):
        resolve_page(0, None)


# --- the read-window domain ------------------------------------------------------


@pytest.mark.parametrize("mode", ["middle", "", "Full", "ranges"])
def test_an_unknown_mode_refuses_naming_the_accepted_set(mode: str) -> None:
    refusal = require_read_window(mode, 20, None)
    assert refusal is not None
    status, reason = refusal
    assert status == INVALID_CHUNK
    assert "mode" in reason
    for accepted in ("full", "head", "tail", "range"):
        assert accepted in reason
    assert repr(mode) in reason


@pytest.mark.parametrize("lines", [0, -1, -20])
def test_a_zero_line_count_refuses(lines: int) -> None:
    refusal = require_read_window("head", lines, None)
    assert refusal == (INVALID_CHUNK, f"lines must be at least 1, got {lines}")


def test_a_range_without_a_start_line_refuses() -> None:
    refusal = require_read_window("range", 20, None)
    assert refusal is not None
    status, reason = refusal
    assert status == INVALID_CHUNK
    assert "start_line" in reason
    assert "1-based" in reason


@pytest.mark.parametrize("start_line", [0, -3])
def test_a_zero_start_line_refuses_stating_the_one_based_bound(start_line: int) -> None:
    refusal = require_read_window("range", 20, start_line)
    assert refusal == (INVALID_CHUNK, f"start_line must be at least 1, got {start_line}")


@pytest.mark.parametrize("mode", ["full", "head", "tail"])
def test_a_start_line_outside_the_range_mode_refuses(mode: str) -> None:
    refusal = require_read_window(mode, 20, 3)
    assert refusal is not None
    status, reason = refusal
    assert status == INVALID_CHUNK
    assert "range mode only" in reason
    assert "3" in reason  # the received value is echoed, nothing hidden
    assert mode in reason


def test_the_mode_is_reported_first_when_the_window_misuses() -> None:
    refusal = require_read_window("middle", 0, 0)
    assert refusal is not None
    assert refusal[0] == INVALID_CHUNK
    assert "mode" in refusal[1]


@pytest.mark.parametrize(
    ("mode", "lines", "start_line"),
    [
        ("full", 20, None),
        ("head", 1, None),
        ("tail", 512, None),
        ("range", 20, 1),
        ("range", 1, 99999),
    ],
)
def test_in_domain_windows_pass(mode: str, lines: int, start_line: int | None) -> None:
    assert require_read_window(mode, lines, start_line) is None
