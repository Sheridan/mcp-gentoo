"""Central logging configuration for mcp-gentoo.

Project rule (see ``docs/adr/0002-stderr-only-logging.md``): the server runs
as a systemd service whose stderr is collected by journald. Nothing in this
package may write to stdout — stray stdout writes are untraceable in
production — and this module is the only place in ``src/`` that configures
logging.
"""

from __future__ import annotations

import logging
import os
import sys

LOG_LEVEL_ENV_VAR = "MCP_GENTOO_LOG_LEVEL"
DEFAULT_LOG_LEVEL = "INFO"

_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def resolve_level(name: str) -> int:
    """Map a level name such as ``"DEBUG"`` to its :mod:`logging` constant.

    Raises:
        ValueError: If *name* is not a known logging level name.
    """
    levels = logging.getLevelNamesMapping()
    try:
        return levels[name.upper()]
    except KeyError:
        expected = ", ".join(sorted(levels))
        raise ValueError(
            f"invalid log level {name!r} in {LOG_LEVEL_ENV_VAR}; expected one of: {expected}"
        ) from None


def setup_logging(level: str | None = None) -> None:
    """Configure the root logger: exactly one stderr handler, nothing on stdout.

    Args:
        level: Level name to use. When ``None`` (the default), the level is
            read from the ``MCP_GENTOO_LOG_LEVEL`` environment variable and
            falls back to ``"INFO"``.

    Calling this more than once is safe: existing root handlers are removed
    first, so a stray stdout handler cannot survive a reconfiguration.
    """
    if level is None:
        level = os.environ.get(LOG_LEVEL_ENV_VAR, DEFAULT_LOG_LEVEL)
    resolved = resolve_level(level)

    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(_LOG_FORMAT))
    root.addHandler(handler)
    root.setLevel(resolved)
