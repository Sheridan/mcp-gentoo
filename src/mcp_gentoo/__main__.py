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
    file_search,
    file_tools,
    fs_io,
    host_info,
    host_info_network,
    package_documentation,
    package_source_extraction,
    path_protection,
    portage_compat,
    portage_files,
    portage_news,
    profiles,
    query_args,
    repo_catalog,
    repo_vcs,
    repos_conf,
    session_journal,
    text_modes,
    toolchains,
    url_fetch,
    warmup,
)
from mcp_gentoo.config import DEFAULT_LOG_LEVEL, PRODUCTION_CONFIG_PATH, ConfigError, load_config
from mcp_gentoo.logging_setup import setup_logging
from mcp_gentoo.server import BindError, build_server, serve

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
        from (an empty credential, a bind host outside the accepted
        vocabulary, an invalid log level), because a wildcard or interface
        bind could not be bound (the error names the value and the
        reason), or because the host's Portage failed the compatibility
        gate (the report names every discrepancy). A listen failure on a
        specific-address bind exits with uvicorn's own non-zero code
        (``3``).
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
        # Bridge the session liveness window: a session lives this long past
        # the modification of its newest file (the shipped one-day window
        # keeps the spec's "modified 25 hours ago" scenario true).
        session_journal.configure_liveness_window(config.liveness_window_seconds)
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
        # Bridge the descendant-report limit: how many protected descendants
        # a refusal names before the report truncates.
        path_protection.configure_descendant_report_limit(config.descendant_report_limit)
        # Bridge the loader's read limits into the file tools and the
        # bounded-read helper: the scan cap, the mount-table cap, and the
        # diff cap land in the file tools; the full-read cap, the per-line
        # cap, and the per-wait timeout land in fs_io. The bridge globals
        # start unset (ADR 0033), so the resolvers fault loudly until this
        # runs — a server fault, never a caller refusal.
        file_tools.configure_read_limits(
            range_scan_max_bytes=config.read_limits.range_scan_max_bytes,
            mountinfo_max_bytes=config.read_limits.mountinfo_max_bytes,
            diff_max_lines=config.read_limits.diff_max_lines,
        )
        fs_io.configure_read_limits(
            full_read_max_bytes=config.read_limits.full_read_max_bytes,
            line_max_bytes=config.read_limits.line_max_bytes,
            read_timeout_seconds=config.read_limits.read_timeout_seconds,
        )
        # Bridge the background search caps into the search module: the
        # per-job match and error caps, the per-file line cap, and the
        # registry size (explicit-config-defaults task 7.1).
        file_search.configure_search_caps(
            max_stored_matches=config.search.max_stored_matches,
            max_stored_errors=config.search.max_stored_errors,
            max_match_lines_per_file=config.search.max_match_lines_per_file,
            max_tracked_jobs=config.search.max_tracked_jobs,
        )
        # Bridge the eight cross-domain timeouts into the modules that spend
        # them (explicit-config-defaults task 8.1): the bridge globals start
        # unset, so the resolvers fault loudly until this runs.
        host_info.configure_command_timeout(config.timeouts.host_info_command)
        toolchains.configure_activation_timeout(config.timeouts.toolchain_activation)
        profiles.configure_switch_timeout(config.timeouts.profile_switch)
        portage_files.configure_systemctl_timeout(config.timeouts.systemctl)
        package_documentation.configure_convert_timeout(config.timeouts.doc_convert)
        host_info_network.configure_netlink_timeout(config.timeouts.netlink)
        repo_vcs.configure_probe_timeout(config.timeouts.vcs_probe)
        repo_catalog.configure_catalog_timeout(config.timeouts.catalog)
        # Bridge the configured news language: the default ``read_news``
        # serves when the caller names none (the English fallback stays the
        # canonical one the news spec pins).
        portage_news.configure_news_language(config.news_language)
        # Bridge the configured default page size into the query conventions:
        # every paginating handler resolves an omitted ``limit`` from it
        # (explicit-config-defaults; the sentinel signatures carry no code
        # default, so an unbridged server faults loudly instead of guessing).
        query_args.configure_default_limit(config.default_limit)
        # Bridge the read-window default line count into the shared text
        # modes: the read-window handlers resolve an omitted ``lines`` from
        # it (the three independent line-count constants collapse into this
        # one configured value).
        text_modes.configure_head_tail_lines(config.read_limits.head_tail_lines)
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
    except BindError as exc:
        # A wildcard or interface bind that cannot be bound aborts startup
        # loudly, before serving — no silent family fallback (design
        # decision 2 of the wildcard-bind-addresses change).
        logger.fatal("startup failed: %s", exc)
        return 1
    except KeyboardInterrupt:
        # uvicorn re-raises the captured signal after a graceful shutdown,
        # so this also fires on a normal Ctrl+C; a signal before uvicorn's
        # handlers were installed lands here too. Either way the shutdown
        # completed cleanly and the exit code is 0.
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
