"""Unit tests for the central logging configuration.

Logging goes to a single stderr handler — a daemon convention rather than a
mandate, since journald collects stdout and stderr alike — and the level comes
from an explicit argument supplied by the two-phase startup. These tests cover
the handler shape, idempotent reconfiguration, level resolution across the five
canonical names, and the ``FATAL`` naming of level 50.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterator

import pytest

from mcp_gentoo import logging_setup


@pytest.fixture(autouse=True)
def restore_root_logger() -> Iterator[None]:
    """Snapshot and restore the root logger around every test."""
    root = logging.getLogger()
    saved_handlers = list(root.handlers)
    saved_level = root.level
    yield
    root.handlers[:] = saved_handlers
    root.setLevel(saved_level)


def test_setup_installs_single_stderr_handler() -> None:
    logging_setup.setup_logging("info")

    root = logging.getLogger()
    assert len(root.handlers) == 1
    assert getattr(root.handlers[0], "stream", None) is sys.stderr


def test_setup_is_idempotent() -> None:
    """Reconfiguration replaces the handler rather than stacking a second one."""
    logging_setup.setup_logging("info")
    logging_setup.setup_logging("debug")

    root = logging.getLogger()
    assert len(root.handlers) == 1
    assert getattr(root.handlers[0], "stream", None) is sys.stderr


def test_setup_sets_the_root_level() -> None:
    logging_setup.setup_logging("warning")

    assert logging.getLogger().level == logging.WARNING


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("fatal", logging.CRITICAL),
        ("error", logging.ERROR),
        ("warning", logging.WARNING),
        ("info", logging.INFO),
        ("debug", logging.DEBUG),
        ("DEBUG", logging.DEBUG),
        ("Fatal", logging.CRITICAL),
    ],
)
def test_resolve_level_accepts_the_five_names(name: str, expected: int) -> None:
    assert logging_setup.resolve_level(name) == expected


@pytest.mark.parametrize("name", ["critical", "warn", "notset", "loud", ""])
def test_resolve_level_rejects_other_names(name: str) -> None:
    """The vocabulary is exactly the five names; aliases and typos fail loudly."""
    with pytest.raises(ValueError, match="invalid log level"):
        logging_setup.resolve_level(name)


def test_level_50_prints_as_fatal() -> None:
    """Level 50 is registered under the taxonomy name, not the canonical CRITICAL."""
    logging_setup.setup_logging("debug")

    record = logging.LogRecord("mcp_gentoo", logging.CRITICAL, "path", 1, "msg", (), None)
    assert record.levelname == "FATAL"
