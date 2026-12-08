"""Audit and unit tests for the logging foundation (tasks 4.1 and 4.2).

The central rule: nothing in this project writes to stdout. These tests
assert that the root logger never carries a stdout handler — and that the
assertion can actually go red when one is injected.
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


def stdout_handlers() -> list[logging.Handler]:
    """Return root-logger handlers whose stream is stdout."""
    return [
        handler
        for handler in logging.getLogger().handlers
        if getattr(handler, "stream", None) is sys.stdout
    ]


def test_setup_installs_single_stderr_handler() -> None:
    logging_setup.setup_logging()

    root = logging.getLogger()
    assert len(root.handlers) == 1
    assert getattr(root.handlers[0], "stream", None) is sys.stderr
    assert stdout_handlers() == []


def test_setup_is_idempotent() -> None:
    logging_setup.setup_logging()
    logging_setup.setup_logging()

    assert len(logging.getLogger().handlers) == 1


def test_injected_stdout_handler_is_detected() -> None:
    # Proves the audit can go red: with a stdout handler injected, the same
    # detection the audit test uses must flag it.
    logging_setup.setup_logging()
    intruder = logging.StreamHandler(sys.stdout)
    logging.getLogger().addHandler(intruder)

    assert stdout_handlers() == [intruder]


def test_reconfiguration_removes_stdout_handler() -> None:
    logging_setup.setup_logging()
    logging.getLogger().addHandler(logging.StreamHandler(sys.stdout))
    assert stdout_handlers()  # sanity: the injection took effect

    logging_setup.setup_logging()  # reconfiguration must clear it

    assert stdout_handlers() == []


def test_level_read_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(logging_setup.LOG_LEVEL_ENV_VAR, "DEBUG")

    logging_setup.setup_logging()

    assert logging.getLogger().level == logging.DEBUG


def test_level_defaults_to_info(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(logging_setup.LOG_LEVEL_ENV_VAR, raising=False)

    logging_setup.setup_logging()

    assert logging.getLogger().level == logging.INFO


def test_invalid_level_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(logging_setup.LOG_LEVEL_ENV_VAR, "LOUD")

    with pytest.raises(ValueError, match=logging_setup.LOG_LEVEL_ENV_VAR):
        logging_setup.setup_logging()


def test_explicit_level_overrides_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(logging_setup.LOG_LEVEL_ENV_VAR, "DEBUG")

    logging_setup.setup_logging(level="ERROR")

    assert logging.getLogger().level == logging.ERROR
