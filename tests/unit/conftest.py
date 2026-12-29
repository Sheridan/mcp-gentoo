"""Shared fixtures and helpers for the unit suite.

The :func:`journal_session` fixture is the session gate's counterpart in
tests (add-session-history): it points the journal at a temporary data
directory and opens a session for the duration of the test, so the gated
mutation tools run the way production runs them — inside a session — and
every mutation they perform lands in the temporary journal. Modules whose
tests call gated handlers opt in with
``pytestmark = pytest.mark.usefixtures("journal_session")``.

The :func:`unit_server_config` helper builds a complete
:class:`~mcp_gentoo.config.ServerConfig` without a configuration file:
the loader is strict and substitutes no code defaults (ADR 0033), so a
test that needs a config object — the server wiring tests — builds one
here with inert values instead of writing a TOML.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any

import pytest

from mcp_gentoo import (
    file_search,
    file_tools,
    fs_io,
    host_info,
    host_info_network,
    interrupted_runs,
    package_documentation,
    package_source_extraction,
    path_protection,
    portage_files,
    portage_news,
    profiles,
    query_args,
    repo_catalog,
    repo_vcs,
    session_journal,
    text_modes,
    toolchains,
    url_fetch,
)
from mcp_gentoo.bind_plan import parse_bind_host
from mcp_gentoo.config import (
    BUILTIN_PROTECTED_PATHS,
    ExtractionConfig,
    FetchConfig,
    ReadLimits,
    SearchConfig,
    ServerConfig,
    Timeouts,
    load_config,
)

COMPLETE_CONFIG_BODY = """\
[server]
host = "127.0.0.1"
port = 1337
token = "unit-test-token"

[repositories]
location = "/var/db/repos"

[protected_paths]
patterns = []
descendant_report_limit = 20

[read_limits]
range_scan_max_bytes = "64M"
full_read_max_bytes = "8M"
line_max_bytes = 4096
mountinfo_max_bytes = "4M"
diff_max_lines = 2000
head_tail_lines = 20
read_timeout_seconds = 5

[query]
default_limit = 64

[search]
max_stored_matches = 10000
max_stored_errors = 100
max_match_lines_per_file = 50
max_tracked_jobs = 256

[fetch]
max_bytes = "4M"
timeout_seconds = 15
max_redirects = 10
cache_ttl_seconds = 300
cache_max_bytes = "32M"

[extraction]
root = "/tmp/mcp-gentoo"
max_total_bytes = "512M"
max_files = 20000
download_timeout_seconds = 300

[logging]
level = "info"

[paths]
data = "/var/lib/mcp-gentoo"

[news]
language = "en"

[sessions]
liveness_window_seconds = 86400

[timeouts]
host_info_command = 10
toolchain_activation = 60
profile_switch = 60
systemctl = 10
doc_convert = 30
netlink = 5
vcs_probe = 20
catalog = 15
"""
"""A complete valid configuration mirroring the shipped example's values.

The loader is strict — every section and key is required (ADR 0033) — so
every test that feeds ``main()`` or ``load_config`` a file starts from
this body. Two deliberate deviations from the example: the data directory
is inert (the unit session fixture redirects it under ``tmp_path_factory``)
and the credential is the unit-test token, never the development
placeholder. ``test_config.py`` mutates it to exercise every refusal.
"""


@pytest.fixture
def journal_session(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Iterator[str]:
    """An open journal session under a temporary data directory.

    Yields the session id. ``MCP_GENTOO_DATA_DIR`` points the journal at a
    fresh ``tmp_path_factory`` directory — a sibling of the test's own
    ``tmp_path``, so modules asserting that directory's exact contents stay
    untouched, and no test writes under ``/var/lib``.

    The session is deliberately left open: every test gets a fresh journal
    directory, and closing in teardown would write through whatever the test
    patched — the atomic-write failure tests explode ``os.replace`` process-
    wide, and a journal close must not collide with a test's failure
    simulation.
    """
    data = tmp_path_factory.mktemp("journal-data")
    monkeypatch.setenv(session_journal.DATA_DIR_ENV_VAR, str(data))
    session_journal.configure(str(data))
    yield session_journal.start_session()


@pytest.fixture(autouse=True)
def clean_interrupted_pointer() -> Iterator[None]:
    """The interrupted-run pointer never leaks between tests.

    The pointer file lives under the data directory, and the data-directory
    resolution persists across tests (the ``MCP_GENTOO_DATA_DIR`` override is
    restored, the configured value is not) — so a pointer one test wrote
    would be visible to the next test that reads it, turning a plain ``idle``
    assertion into an order-dependent coin flip. Unlinking before and after
    each test keeps every test's pointer view empty at its edges, exactly
    like the PID-file and tracker resets the module fixtures do.
    """
    _unlink_interrupted_pointer()
    yield
    _unlink_interrupted_pointer()


def _unlink_interrupted_pointer() -> None:
    """Remove the pointer file of the data directory in effect; never raises."""
    try:
        interrupted_runs.pointer_path().unlink(missing_ok=True)
    except OSError:
        pass


@pytest.fixture(scope="session", autouse=True)
def bridged_configuration(tmp_path_factory: pytest.TempPathFactory) -> None:
    """Load a complete fixture configuration and run every ``configure_*`` bridge.

    The configuration file is the single source of served values (ADR
    0033): the code defaults that used to keep the tool modules sane
    before the bridge are gone, so the unit suite's stand-in for the
    entry point's startup bridging is this session fixture. It writes a
    complete fixture TOML mirroring the shipped example's values — with
    an inert data directory under ``tmp_path_factory``, so no test writes
    under ``/var/lib`` and the suite stays independent of Gentoo and
    Portage — loads it through :func:`load_config`, and bridges every
    module the entry point bridges. Tests needing different values
    monkeypatch the specific bridge global (the existing pattern).
    """
    data = tmp_path_factory.mktemp("unit-config")
    body = COMPLETE_CONFIG_BODY.replace('data = "/var/lib/mcp-gentoo"', f'data = "{data / "data"}"')
    config_path = data / "config.toml"
    config_path.write_text(body, encoding="utf-8")
    config = load_config(config_path)
    session_journal.configure(config.data_dir)
    session_journal.configure_liveness_window(config.liveness_window_seconds)
    path_protection.configure(
        config.protected_patterns,
        own_config_path=str(config_path),
        data_dir=str(session_journal.resolve_data_dir()),
    )
    path_protection.configure_descendant_report_limit(config.descendant_report_limit)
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
    file_search.configure_search_caps(
        max_stored_matches=config.search.max_stored_matches,
        max_stored_errors=config.search.max_stored_errors,
        max_match_lines_per_file=config.search.max_match_lines_per_file,
        max_tracked_jobs=config.search.max_tracked_jobs,
    )
    host_info.configure_command_timeout(config.timeouts.host_info_command)
    toolchains.configure_activation_timeout(config.timeouts.toolchain_activation)
    profiles.configure_switch_timeout(config.timeouts.profile_switch)
    portage_files.configure_systemctl_timeout(config.timeouts.systemctl)
    package_documentation.configure_convert_timeout(config.timeouts.doc_convert)
    host_info_network.configure_netlink_timeout(config.timeouts.netlink)
    repo_vcs.configure_probe_timeout(config.timeouts.vcs_probe)
    repo_catalog.configure_catalog_timeout(config.timeouts.catalog)
    portage_news.configure_news_language(config.news_language)
    query_args.configure_default_limit(config.default_limit)
    text_modes.configure_head_tail_lines(config.read_limits.head_tail_lines)
    url_fetch.configure_fetch(config.fetch)
    package_source_extraction.configure_extraction(config.extraction)


def unit_server_config(
    *, host: str = "127.0.0.1", port: int = 1337, token: str = "unit-test-token"
) -> ServerConfig:
    """A complete :class:`ServerConfig` carrying inert unit-test values.

    The configuration file is the single source of served values (ADR
    0033), so ``ServerConfig`` has no code defaults and the loader is the
    only ordinary way to build one; tests that need a config object for
    server wiring use this helper instead of writing a TOML. The values
    mirror the shipped example; only host, port, and token vary. The bind
    plan is derived from *host* through the loader's own parser, so a
    helper-built config carries the plan production would derive.
    """
    plan = parse_bind_host(host)
    return ServerConfig(
        host=plan.host,
        bind_plan=plan,
        port=port,
        token=token,
        repos_base="/var/db/repos",
        protected_patterns=tuple(re.compile(pattern) for pattern in BUILTIN_PROTECTED_PATHS),
        descendant_report_limit=20,
        read_limits=ReadLimits(
            range_scan_max_bytes=64 * 1024 * 1024,
            full_read_max_bytes=8 * 1024 * 1024,
            line_max_bytes=4096,
            mountinfo_max_bytes=4 * 1024 * 1024,
            diff_max_lines=2000,
            head_tail_lines=20,
            read_timeout_seconds=5,
        ),
        default_limit=64,
        search=SearchConfig(
            max_stored_matches=10_000,
            max_stored_errors=100,
            max_match_lines_per_file=50,
            max_tracked_jobs=256,
        ),
        fetch=FetchConfig(
            max_bytes=4 * 1024 * 1024,
            timeout_seconds=15,
            max_redirects=10,
            cache_ttl_seconds=300,
            cache_max_bytes=32 * 1024 * 1024,
        ),
        extraction=ExtractionConfig(
            root="/tmp/mcp-gentoo",
            max_total_bytes=512 * 1024 * 1024,
            max_files=20_000,
            download_timeout_seconds=300,
        ),
        log_level="info",
        data_dir="/var/lib/mcp-gentoo",
        news_language="en",
        liveness_window_seconds=24 * 3600,
        timeouts=Timeouts(
            host_info_command=10,
            toolchain_activation=60,
            profile_switch=60,
            systemctl=10,
            doc_convert=30,
            netlink=5,
            vcs_probe=20,
            catalog=15,
        ),
    )


def read_journal_entries() -> dict[str, Any]:
    """The active session's recorded calls, in write order — ``{}`` when none.

    The helper adapted modules assert against: the fixture's journal must
    carry an entry for every mutation the test performed under it.
    """
    session = session_journal.current_session()
    if session is None:
        return {}
    raw = (session_journal.journal_root() / session / session_journal.CALLS_FILE).read_text(
        encoding="utf-8"
    )
    entries: dict[str, Any] = json.loads(raw)
    return entries
