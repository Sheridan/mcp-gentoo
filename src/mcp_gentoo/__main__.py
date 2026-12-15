"""Command-line entry point for the mcp-gentoo server.

Runs the server in the foreground over Streamable HTTP. The configuration
path defaults to the production location, so the systemd unit needs no
arguments — the server reads its own configuration. Development passes the
committed example explicitly (``make run``).

Startup fails loudly when the configuration file or its credential is
missing or empty: the process exits non-zero and never opens a socket.
There is no default credential. Startup also refuses when the host's
Portage fails the call-contract compatibility gate
(:mod:`mcp_gentoo.portage_compat`, ADR 0023): the full discrepancy report
goes to stderr, the process exits non-zero, and no host state is touched
— the gate runs before the journal, the protection rules, and the server.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

from mcp_gentoo import (
    file_tools,
    package_source_extraction,
    path_protection,
    portage_compat,
    repos_conf,
    session_journal,
    url_fetch,
    warmup,
)
from mcp_gentoo.config import DEFAULT_LOG_LEVEL, PRODUCTION_CONFIG_PATH, ConfigError, load_config
from mcp_gentoo.logging_setup import setup_logging
from mcp_gentoo.server import build_server, serve

logger = logging.getLogger("mcp_gentoo")


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="mcp-gentoo-server",
        description="MCP server for Gentoo package management, over Streamable HTTP.",
    )
    parser.add_argument(
        "-C",
        "--config",
        type=Path,
        default=PRODUCTION_CONFIG_PATH,
        metavar="PATH",
        help=(
            "configuration file to read (default: %(default)s); "
            "the file must exist and carry a non-empty credential"
        ),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the server. Returns the process exit code.

    Args:
        argv: Command-line arguments; ``None`` means ``sys.argv``.

    Returns:
        ``0`` on a clean shutdown or interruption, ``1`` when startup failed
        because the configuration is missing, malformed, or unsafe to serve
        from (an empty credential, a non-loopback host, an invalid log
        level), or because the host's Portage failed the compatibility gate
        (the report names every discrepancy). A bind failure exits with
        uvicorn's own non-zero code (``3``).
    """
    args = _parse_args(argv)

    # Logging is two-phase: a bootstrap at the default level so every later
    # failure is reported through the stderr handler, then the configured level
    # once the file is read. Configuring before the SDK's constructor also makes
    # its logging.basicConfig a no-op, keeping the project's level and format.
    try:
        setup_logging(DEFAULT_LOG_LEVEL)
        config = load_config(args.config)
        # Reconfigure at the configured level now that the file is read, before
        # the steps below run, so their records obey it.
        setup_logging(config.log_level)
        # The compatibility gate (add-portage-compat-gate, ADR 0023): verify
        # the host's Portage against the call-contract manifest before any
        # host state is touched — the journal directory, the protection
        # rules, the server itself — and before a socket could open. A
        # mismatch is the fatal tier: the full report on stderr, exit 1.
        compatible, report = portage_compat.run_gate()
        if not compatible:
            logger.fatal("%s", report)
            return 1
        # Bridge the configured new-repository base directory into the
        # environment so the repository tools read it — and any child process
        # inherits it — the same way they read their other settings. The config
        # file stays the single source of truth; this only transports the value.
        os.environ[repos_conf.REPOS_BASE_ENV_VAR] = config.repos_base
        # Bridge the data directory and create the session journal root
        # (add-session-history): the MCP_GENTOO_DATA_DIR override wins over
        # the configured value, and a root that cannot be created fails
        # startup loudly rather than serving mutations whose audit trail is
        # broken. Runs before the protection install, which protects the
        # resolved data directory.
        session_journal.configure(config.data_dir)
        # Install the filesystem protection model: the configured union of the
        # built-in minimum and the [protected_paths] patterns, plus the path
        # of the own-config rule and the data directory — the journal's home,
        # resolved with the MCP_GENTOO_DATA_DIR override applied, so the
        # automatic protection follows the effective value. The module serves
        # the built-in minimum until this runs, so a caller that never builds
        # a server stays safe.
        path_protection.configure(
            config.protected_patterns,
            own_config_path=str(args.config),
            data_dir=str(session_journal.resolve_data_dir()),
        )
        # Bridge the loader's read limits into the file tools: the range-mode
        # scan cap, validated at load time. The tools serve the config default
        # until this runs, so a caller that never builds a server stays sane.
        file_tools.configure_read_limits(config.range_scan_max_bytes)
        # Bridge the loader's fetch bounds into the fetch tool the same way
        # (add-url-fetch): transfer cap, timeouts, redirect cap, cache bounds.
        url_fetch.configure_fetch(config.fetch)
        # Bridge the loader's extraction bounds into the source-extraction
        # tool (add-source-extraction): scratch root, budgets, download timeout.
        package_source_extraction.configure_extraction(config.extraction)
        server = build_server(config)
    except (ConfigError, ValueError) as exc:
        # Loud failure, no listening: the server refuses to serve an
        # unauthenticated API rather than substitute a default credential.
        # The service is not coming up, so this is the taxonomy's fatal tier;
        # if logging setup itself failed, the lastResort handler still puts
        # this on stderr.
        logger.fatal("startup failed: %s", exc)
        return 1

    # The USE-flag tools scan the whole tree per call; the warm-up thread
    # pre-reads the tree's metadata files into the page cache so the first
    # real request runs warm (~8 s) instead of cold (~157 s on the target
    # host). Best-effort and non-blocking: requests arriving mid-warm-up
    # are served normally (design decision 12 of add-use-flags).
    warmup.start_warmup()

    try:
        asyncio.run(serve(server, config))
    except KeyboardInterrupt:
        # uvicorn re-raises the captured signal after a graceful shutdown,
        # so this also fires on a normal Ctrl+C; a signal before uvicorn's
        # handlers were installed lands here too. Either way the shutdown
        # completed cleanly and the exit code is 0.
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
