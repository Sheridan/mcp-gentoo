"""Central logging configuration for mcp-gentoo.

This module is the only place in ``src/`` that configures logging. The server
runs as a systemd service whose output journald collects, and logging goes to a
single handler on stderr — a daemon convention rather than a mandate, since
journald collects stdout and stderr alike. The level comes from the
``[logging] level`` configuration key (never hardcoded, never from the
environment). Startup calls :func:`setup_logging` twice: once at a bootstrap
level so a configuration error is still reported, then again with the configured
level.

The taxonomy has five names: ``fatal``, ``error``, ``warning``, ``info``,
``debug``. Level 50's canonical :mod:`logging` name is ``CRITICAL``; this module
registers ``FATAL`` so the highest level prints under the name the taxonomy
gives it.
"""

from __future__ import annotations

import logging
import sys

# Level 50 is canonically named CRITICAL; register FATAL so records at the
# highest level print under the name the taxonomy gives them. Idempotent.
logging.addLevelName(logging.CRITICAL, "FATAL")

_LEVEL_VALUES: dict[str, int] = {
    "FATAL": logging.CRITICAL,
    "ERROR": logging.ERROR,
    "WARNING": logging.WARNING,
    "INFO": logging.INFO,
    "DEBUG": logging.DEBUG,
}
"""The five canonical level names (upper-cased) mapped to their constants."""

LOG_LEVEL_NAMES: frozenset[str] = frozenset(_LEVEL_VALUES)
"""The canonical level names, for configuration validation."""

_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def resolve_level(name: str) -> int:
    """Map one of the five level names to its :mod:`logging` constant.

    Args:
        name: A level name, case-insensitive — one of ``fatal``, ``error``,
            ``warning``, ``info``, ``debug``.

    Raises:
        ValueError: If *name* is not one of the five canonical names. Aliases
            such as ``CRITICAL``, ``WARN``, and ``NOTSET`` are rejected: the
            vocabulary is exactly these five.
    """
    try:
        return _LEVEL_VALUES[name.upper()]
    except KeyError:
        expected = ", ".join(sorted(key.lower() for key in _LEVEL_VALUES))
        raise ValueError(f"invalid log level {name!r}; expected one of: {expected}") from None


def setup_logging(level: str) -> None:
    """Configure the root logger: exactly one stderr handler at *level*.

    Args:
        level: A level name from :data:`LOG_LEVEL_NAMES`, case-insensitive.

    Calling this more than once is safe: existing root handlers are removed
    first, so a reconfiguration cannot leave a stray handler behind. Startup
    calls this twice — bootstrap, then the configured level.
    """
    resolved = resolve_level(level)

    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(_LOG_FORMAT))
    root.addHandler(handler)
    root.setLevel(resolved)
