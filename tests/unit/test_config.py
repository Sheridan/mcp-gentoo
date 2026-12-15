"""Unit tests for ``mcp_gentoo.config`` (mcp-server-base tasks 1.1, 1.2).

The contract under test: exactly three keys are supported and nothing else,
and startup fails loudly — with a :class:`ConfigError` carrying an actionable
message — when the file is missing, malformed, or holds a value the server
must not start with. No test here starts a server; the integration suite
(``tests/integration/test_server_live.py``) confirms the failure modes also
keep the socket closed.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from mcp_gentoo.config import (
    BUILTIN_PROTECTED_PATHS,
    DEFAULT_DATA_DIR,
    DEFAULT_EXTRACTION_CONFIG,
    DEFAULT_EXTRACTION_DOWNLOAD_TIMEOUT_SECONDS,
    DEFAULT_EXTRACTION_MAX_FILES,
    DEFAULT_EXTRACTION_MAX_TOTAL_BYTES,
    DEFAULT_EXTRACTION_ROOT,
    DEFAULT_FETCH_CACHE_MAX_BYTES,
    DEFAULT_FETCH_CACHE_TTL_SECONDS,
    DEFAULT_FETCH_CONFIG,
    DEFAULT_FETCH_MAX_BYTES,
    DEFAULT_FETCH_MAX_REDIRECTS,
    DEFAULT_FETCH_TIMEOUT_SECONDS,
    DEFAULT_LOG_LEVEL,
    DEFAULT_RANGE_SCAN_MAX_BYTES,
    DEFAULT_REPOS_BASE,
    DEV_PLACEHOLDER_TOKEN,
    DEVELOPMENT_CONFIG_PATH,
    PATTERN_MAX_LENGTH,
    PRODUCTION_CONFIG_PATH,
    ConfigError,
    ExtractionConfig,
    FetchConfig,
    ServerConfig,
    load_config,
)

VALID_TOKEN = "unit-test-token"


def write_config(tmp_path: Path, body: str, name: str = "config.toml") -> Path:
    """Write *body* as a configuration file and return its path."""
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return path


def test_known_locations() -> None:
    """The two documented locations are the ones the loader's callers use."""
    assert PRODUCTION_CONFIG_PATH == Path("/etc/portage/mcp-gentoo.toml")
    assert DEVELOPMENT_CONFIG_PATH == Path("deployment/config.example.toml")


def test_fully_populated_file_loads(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        f"""
        [server]
        host = "127.0.0.1"
        port = 1337
        token = "{VALID_TOKEN}"
        """,
    )
    config = load_config(path)
    assert config == ServerConfig(host="127.0.0.1", port=1337, token=VALID_TOKEN)


def test_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "no-such-config.toml")


def test_empty_file_raises(tmp_path: Path) -> None:
    path = write_config(tmp_path, "")
    with pytest.raises(ConfigError, match=r"no \[server\] section"):
        load_config(path)


def test_invalid_toml_raises(tmp_path: Path) -> None:
    path = write_config(tmp_path, "[server\nhost = ")
    with pytest.raises(ConfigError, match="not valid TOML"):
        load_config(path)


def test_missing_server_section_raises(tmp_path: Path) -> None:
    """A file without ``[server]`` fails; an unknown section is caught first
    by ``test_unknown_section_rejected``, so use a comment-only file here."""
    path = write_config(tmp_path, "# the configuration file that never was\n")
    with pytest.raises(ConfigError, match=r"no \[server\] section"):
        load_config(path)


def test_unknown_section_rejected(tmp_path: Path) -> None:
    """Any section outside the supported set — a typo, or a stray setting — is
    refused so it cannot hide."""
    path = write_config(
        tmp_path, '[server]\nhost = "127.0.0.1"\nport = 1\ntoken = "t"\n\n[nonsense]\nx = 5\n'
    )
    with pytest.raises(ConfigError, match="unknown section"):
        load_config(path)


def test_unknown_server_key_rejected(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        '[server]\nhost = "127.0.0.1"\nport = 1\ntoken = "t"\ntocken = "typo"\n',
    )
    with pytest.raises(ConfigError, match="unknown .* key"):
        load_config(path)


@pytest.mark.parametrize("missing", ["host", "port", "token"])
def test_missing_key_raises(tmp_path: Path, missing: str) -> None:
    bodies = {
        "host": '[server]\nport = 1\ntoken = "t"\n',
        "port": '[server]\nhost = "127.0.0.1"\ntoken = "t"\n',
        "token": '[server]\nhost = "127.0.0.1"\nport = 1\n',
    }
    path = write_config(tmp_path, bodies[missing])
    with pytest.raises(ConfigError, match=f"missing server\\.{missing}"):
        load_config(path)


@pytest.mark.parametrize("token", ['""', '"   "', '"\\t\\n"'])
def test_empty_credential_raises(tmp_path: Path, token: str) -> None:
    """Task 1.2: an empty credential is a startup failure, never a default."""
    path = write_config(tmp_path, f'[server]\nhost = "127.0.0.1"\nport = 1\ntoken = {token}\n')
    with pytest.raises(ConfigError, match="token is empty"):
        load_config(path)


@pytest.mark.parametrize("host", ['"0.0.0.0"', '"::"', '"192.168.1.1"', '"example.com"', '"*"'])
def test_non_loopback_host_rejected(tmp_path: Path, host: str) -> None:
    """Task 3.1: the service listens on loopback only; wildcards are refused."""
    path = write_config(tmp_path, f'[server]\nhost = {host}\nport = 1\ntoken = "t"\n')
    with pytest.raises(ConfigError, match="loopback"):
        load_config(path)


@pytest.mark.parametrize("host", ['"127.0.0.1"', '"localhost"', '"::1"', '"127.5.5.5"'])
def test_loopback_hosts_accepted(tmp_path: Path, host: str) -> None:
    path = write_config(tmp_path, f'[server]\nhost = {host}\nport = 1\ntoken = "t"\n')
    config = load_config(path)
    assert config.host == host.strip('"')


def test_host_scope_id_rejected(tmp_path: Path) -> None:
    """``::1%lo`` parses as loopback, but the loader refuses scope ids explicitly."""
    path = write_config(tmp_path, '[server]\nhost = "::1%lo"\nport = 1\ntoken = "t"\n')
    with pytest.raises(ConfigError, match="scope id"):
        load_config(path)


@pytest.mark.parametrize("port", ["0", "-1", "70000"])
def test_port_out_of_range_rejected(tmp_path: Path, port: str) -> None:
    path = write_config(tmp_path, f'[server]\nhost = "127.0.0.1"\nport = {port}\ntoken = "t"\n')
    with pytest.raises(ConfigError, match="out of range"):
        load_config(path)


@pytest.mark.parametrize("port", ['"1337"', "true", "13.37"])
def test_port_wrong_type_rejected(tmp_path: Path, port: str) -> None:
    path = write_config(tmp_path, f'[server]\nhost = "127.0.0.1"\nport = {port}\ntoken = "t"\n')
    with pytest.raises(ConfigError, match="must be an integer"):
        load_config(path)


def test_token_value_used_exactly(tmp_path: Path) -> None:
    """The credential is never stripped or normalised: what is configured is what clients present.

    Surrounding whitespace is the exception — HTTP cannot carry it, so the
    loader rejects it (``test_token_surrounding_whitespace_rejected``).
    """
    path = write_config(
        tmp_path, '[server]\nhost = "127.0.0.1"\nport = 1\ntoken = "spaced inner token"\n'
    )
    config = load_config(path)
    assert config.token == "spaced inner token"


@pytest.mark.parametrize("token", ['" padded"', '"padded "', '" padded "', '"\\ttab-padded"'])
def test_token_surrounding_whitespace_rejected(tmp_path: Path, token: str) -> None:
    """HTTP header parsing strips surrounding whitespace, so such a credential could never be presented."""
    path = write_config(tmp_path, f'[server]\nhost = "127.0.0.1"\nport = 1\ntoken = {token}\n')
    with pytest.raises(ConfigError, match="whitespace"):
        load_config(path)


def test_config_repr_does_not_leak_the_credential(tmp_path: Path) -> None:
    """No log record that prints a config object can expose the token."""
    path = write_config(
        tmp_path, f'[server]\nhost = "127.0.0.1"\nport = 1\ntoken = "{VALID_TOKEN}"\n'
    )
    config = load_config(path)
    assert VALID_TOKEN not in repr(config)


SERVER_ONLY = '[server]\nhost = "127.0.0.1"\nport = 1\ntoken = "t"\n'


def test_repos_base_defaults_when_section_absent(tmp_path: Path) -> None:
    assert load_config(write_config(tmp_path, SERVER_ONLY)).repos_base == DEFAULT_REPOS_BASE


def test_repos_base_defaults_when_location_omitted(tmp_path: Path) -> None:
    # An empty [repositories] table (no keys) still yields the default.
    path = write_config(tmp_path, SERVER_ONLY + "\n[repositories]\n")
    assert load_config(path).repos_base == DEFAULT_REPOS_BASE


def test_repos_base_override(tmp_path: Path) -> None:
    path = write_config(tmp_path, SERVER_ONLY + '\n[repositories]\nlocation = "/srv/repos"\n')
    assert load_config(path).repos_base == "/srv/repos"


def test_repos_base_empty_location_rejected(tmp_path: Path) -> None:
    path = write_config(tmp_path, SERVER_ONLY + '\n[repositories]\nlocation = "  "\n')
    with pytest.raises(ConfigError, match="non-empty string"):
        load_config(path)


def test_repos_base_unknown_key_rejected(tmp_path: Path) -> None:
    path = write_config(tmp_path, SERVER_ONLY + '\n[repositories]\nlocaton = "/srv"\n')
    with pytest.raises(ConfigError, match="unknown .* key"):
        load_config(path)


def test_repositories_section_must_be_a_table(tmp_path: Path) -> None:
    # A top-level scalar named "repositories" (before any table) is not a table.
    path = write_config(tmp_path, "repositories = 5\n\n" + SERVER_ONLY)
    with pytest.raises(ConfigError, match="must be a table"):
        load_config(path)


def test_protected_patterns_absent_section_yields_builtins(tmp_path: Path) -> None:
    # No [protected_paths] section: the built-in minimum is the whole set.
    config = load_config(write_config(tmp_path, SERVER_ONLY))
    assert tuple(p.pattern for p in config.protected_patterns) == BUILTIN_PROTECTED_PATHS


def test_protected_patterns_empty_section_yields_builtins(tmp_path: Path) -> None:
    # An empty [protected_paths] table (no keys) still yields the built-ins.
    path = write_config(tmp_path, SERVER_ONLY + "\n[protected_paths]\n")
    assert tuple(p.pattern for p in load_config(path).protected_patterns) == BUILTIN_PROTECTED_PATHS


def test_protected_patterns_valid_entry_joins_the_builtins(tmp_path: Path) -> None:
    # Literal TOML strings ('...') carry regex backslashes without doubling.
    path = write_config(
        tmp_path,
        SERVER_ONLY + "\n[protected_paths]\npatterns = ['/etc/ssh', '/root/\\.ssh']\n",
    )
    config = load_config(path)
    assert tuple(p.pattern for p in config.protected_patterns) == (
        *BUILTIN_PROTECTED_PATHS,
        "/etc/ssh",
        r"/root/\.ssh",
    )


def test_protected_patterns_builtins_cannot_be_removed(tmp_path: Path) -> None:
    # Configuration adds protections, it never removes them: an empty array
    # still leaves the built-in minimum in effect.
    path = write_config(tmp_path, SERVER_ONLY + "\n[protected_paths]\npatterns = []\n")
    assert tuple(p.pattern for p in load_config(path).protected_patterns) == BUILTIN_PROTECTED_PATHS


def test_protected_patterns_invalid_regex_rejected_naming_the_entry(tmp_path: Path) -> None:
    path = write_config(
        tmp_path, SERVER_ONLY + '\n[protected_paths]\npatterns = ["/etc/ssh", "[unclosed"]\n'
    )
    with pytest.raises(ConfigError, match=r"\[unclosed.*not a valid regular expression"):
        load_config(path)


def test_protected_patterns_patterns_must_be_an_array(tmp_path: Path) -> None:
    path = write_config(tmp_path, SERVER_ONLY + '\n[protected_paths]\npatterns = "/etc/ssh"\n')
    with pytest.raises(ConfigError, match="must be an array of strings"):
        load_config(path)


@pytest.mark.parametrize("entry", ["[5]", "[true]", "[3.5]"])
def test_protected_patterns_non_string_entry_rejected(tmp_path: Path, entry: str) -> None:
    path = write_config(tmp_path, SERVER_ONLY + f"\n[protected_paths]\npatterns = {entry}\n")
    with pytest.raises(ConfigError, match="must be an array of strings"):
        load_config(path)


def test_protected_patterns_empty_entry_rejected(tmp_path: Path) -> None:
    path = write_config(tmp_path, SERVER_ONLY + '\n[protected_paths]\npatterns = ["  "]\n')
    with pytest.raises(ConfigError, match="non-empty strings"):
        load_config(path)


def test_protected_patterns_overlong_entry_rejected(tmp_path: Path) -> None:
    overlong = "a" * (PATTERN_MAX_LENGTH + 1)
    path = write_config(tmp_path, SERVER_ONLY + f'\n[protected_paths]\npatterns = ["{overlong}"]\n')
    with pytest.raises(ConfigError, match="exceeds the 256-character cap"):
        load_config(path)


# --- 10.5 [read_limits] -------------------------------------------------------


def test_read_limits_absent_section_yields_the_default(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, SERVER_ONLY))
    assert config.range_scan_max_bytes == DEFAULT_RANGE_SCAN_MAX_BYTES


def test_read_limits_empty_section_yields_the_default(tmp_path: Path) -> None:
    # An empty [read_limits] table (no keys) still yields the default.
    path = write_config(tmp_path, SERVER_ONLY + "\n[read_limits]\n")
    assert load_config(path).range_scan_max_bytes == DEFAULT_RANGE_SCAN_MAX_BYTES


def test_read_limits_override(tmp_path: Path) -> None:
    path = write_config(tmp_path, SERVER_ONLY + "\n[read_limits]\nrange_scan_max_bytes = 1048576\n")
    assert load_config(path).range_scan_max_bytes == 1048576


@pytest.mark.parametrize("value", ['"1024"', "true", "false", "1.5", "0", "-5"])
def test_read_limits_bad_value_rejected(tmp_path: Path, value: str) -> None:
    path = write_config(
        tmp_path, SERVER_ONLY + f"\n[read_limits]\nrange_scan_max_bytes = {value}\n"
    )
    with pytest.raises(ConfigError, match="range_scan_max_bytes"):
        load_config(path)


def test_read_limits_unknown_key_rejected(tmp_path: Path) -> None:
    path = write_config(tmp_path, SERVER_ONLY + "\n[read_limits]\nfull_read_max_bytes = 1024\n")
    with pytest.raises(ConfigError, match=r"unknown \[read_limits\] key"):
        load_config(path)


def test_read_limits_section_must_be_a_table(tmp_path: Path) -> None:
    # A top-level scalar named "read_limits" (before any table) is not a table.
    path = write_config(tmp_path, "read_limits = 5\n\n" + SERVER_ONLY)
    with pytest.raises(ConfigError, match="must be a table"):
        load_config(path)


def test_protected_patterns_unknown_key_rejected(tmp_path: Path) -> None:
    path = write_config(tmp_path, SERVER_ONLY + '\n[protected_paths]\npatterng = ["/etc/ssh"]\n')
    with pytest.raises(ConfigError, match="unknown .* key"):
        load_config(path)


def test_protected_paths_section_must_be_a_table(tmp_path: Path) -> None:
    # A top-level scalar named "protected_paths" (before any table) is not a table.
    path = write_config(tmp_path, "protected_paths = 5\n\n" + SERVER_ONLY)
    with pytest.raises(ConfigError, match="must be a table"):
        load_config(path)


# --- add-url-fetch 1.1 [fetch] -------------------------------------------------


def test_fetch_absent_section_yields_the_defaults(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, SERVER_ONLY))
    assert config.fetch == DEFAULT_FETCH_CONFIG
    assert config.fetch.max_bytes == DEFAULT_FETCH_MAX_BYTES
    assert config.fetch.timeout_seconds == DEFAULT_FETCH_TIMEOUT_SECONDS
    assert config.fetch.max_redirects == DEFAULT_FETCH_MAX_REDIRECTS
    assert config.fetch.cache_ttl_seconds == DEFAULT_FETCH_CACHE_TTL_SECONDS
    assert config.fetch.cache_max_bytes == DEFAULT_FETCH_CACHE_MAX_BYTES


def test_fetch_empty_section_yields_the_defaults(tmp_path: Path) -> None:
    # An empty [fetch] table (no keys) still yields the defaults.
    path = write_config(tmp_path, SERVER_ONLY + "\n[fetch]\n")
    assert load_config(path).fetch == DEFAULT_FETCH_CONFIG


def test_fetch_full_override(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        SERVER_ONLY
        + "\n[fetch]\n"
        + "max_bytes = 1048576\n"
        + "timeout_seconds = 5\n"
        + "max_redirects = 3\n"
        + "cache_ttl_seconds = 60\n"
        + "cache_max_bytes = 8388608\n",
    )
    assert load_config(path).fetch == FetchConfig(
        max_bytes=1048576,
        timeout_seconds=5,
        max_redirects=3,
        cache_ttl_seconds=60,
        cache_max_bytes=8388608,
    )


def test_fetch_partial_override_keeps_other_defaults(tmp_path: Path) -> None:
    path = write_config(tmp_path, SERVER_ONLY + "\n[fetch]\nmax_bytes = 2097152\n")
    fetch = load_config(path).fetch
    assert fetch.max_bytes == 2097152
    assert fetch.timeout_seconds == DEFAULT_FETCH_TIMEOUT_SECONDS
    assert fetch.max_redirects == DEFAULT_FETCH_MAX_REDIRECTS
    assert fetch.cache_ttl_seconds == DEFAULT_FETCH_CACHE_TTL_SECONDS
    assert fetch.cache_max_bytes == DEFAULT_FETCH_CACHE_MAX_BYTES


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("max_bytes", '"1024"'),
        ("max_bytes", "true"),
        ("max_bytes", "1.5"),
        ("max_bytes", "0"),
        ("max_bytes", "-5"),
        ("timeout_seconds", "0"),
        ("max_redirects", "0"),
        ("cache_ttl_seconds", "-1"),
        ("cache_max_bytes", "0"),
    ],
)
def test_fetch_bad_value_rejected(tmp_path: Path, key: str, value: str) -> None:
    path = write_config(tmp_path, SERVER_ONLY + f"\n[fetch]\n{key} = {value}\n")
    with pytest.raises(ConfigError, match=key):
        load_config(path)


def test_fetch_unknown_key_rejected(tmp_path: Path) -> None:
    path = write_config(tmp_path, SERVER_ONLY + '\n[fetch]\nuser_agent = "x"\n')
    with pytest.raises(ConfigError, match=r"unknown \[fetch\] key"):
        load_config(path)


def test_fetch_section_must_be_a_table(tmp_path: Path) -> None:
    # A top-level scalar named "fetch" (before any table) is not a table.
    path = write_config(tmp_path, "fetch = 5\n\n" + SERVER_ONLY)
    with pytest.raises(ConfigError, match="must be a table"):
        load_config(path)


# --- add-url-fetch 1.2 the committed example stays loadable --------------------


def test_committed_example_config_parses() -> None:
    """deployment/config.example.toml is read as-is by `make run`; every
    section it documents must stay inside the loader's supported set."""
    example = Path(__file__).resolve().parents[2] / "deployment" / "config.example.toml"
    config = load_config(example)
    assert config.host == "127.0.0.1"
    assert config.fetch == DEFAULT_FETCH_CONFIG


# --- add-token-keygen 1.1 the placeholder constant stays reconciled ----------------


def test_dev_placeholder_token_matches_the_committed_example() -> None:
    """``DEV_PLACEHOLDER_TOKEN`` is the example's literal credential: the
    keygen utility recognizes the placeholder by the constant, so a
    divergence from ``deployment/config.example.toml`` would silently
    disable its no-confirmation replacement path."""
    example = Path(__file__).resolve().parents[2] / "deployment" / "config.example.toml"
    data: dict[str, object] = tomllib.loads(example.read_text(encoding="utf-8"))
    server = data["server"]
    assert isinstance(server, dict)
    assert server["token"] == DEV_PLACEHOLDER_TOKEN


# --- add-source-extraction 5.1 [extraction] ----------------------------------------


def test_extraction_absent_section_yields_the_defaults(tmp_path: Path) -> None:
    config = load_config(write_config(tmp_path, SERVER_ONLY))
    assert config.extraction == DEFAULT_EXTRACTION_CONFIG
    assert config.extraction.root == DEFAULT_EXTRACTION_ROOT
    assert config.extraction.max_total_bytes == DEFAULT_EXTRACTION_MAX_TOTAL_BYTES
    assert config.extraction.max_files == DEFAULT_EXTRACTION_MAX_FILES
    assert config.extraction.download_timeout_seconds == (
        DEFAULT_EXTRACTION_DOWNLOAD_TIMEOUT_SECONDS
    )


def test_extraction_empty_section_yields_the_defaults(tmp_path: Path) -> None:
    path = write_config(tmp_path, SERVER_ONLY + "\n[extraction]\n")
    assert load_config(path).extraction == DEFAULT_EXTRACTION_CONFIG


def test_extraction_full_override(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        SERVER_ONLY
        + "\n[extraction]\n"
        + 'root = "/var/tmp/sources"\n'
        + "max_total_bytes = 1048576\n"
        + "max_files = 100\n"
        + "download_timeout_seconds = 30\n",
    )
    assert load_config(path).extraction == ExtractionConfig(
        root="/var/tmp/sources",
        max_total_bytes=1048576,
        max_files=100,
        download_timeout_seconds=30,
    )


def test_extraction_partial_override_keeps_other_defaults(tmp_path: Path) -> None:
    path = write_config(tmp_path, SERVER_ONLY + "\n[extraction]\nmax_files = 42\n")
    extraction = load_config(path).extraction
    assert extraction.max_files == 42
    assert extraction.root == DEFAULT_EXTRACTION_ROOT
    assert extraction.max_total_bytes == DEFAULT_EXTRACTION_MAX_TOTAL_BYTES
    assert extraction.download_timeout_seconds == DEFAULT_EXTRACTION_DOWNLOAD_TIMEOUT_SECONDS


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("max_total_bytes", '"1024"'),
        ("max_total_bytes", "true"),
        ("max_total_bytes", "1.5"),
        ("max_total_bytes", "0"),
        ("max_total_bytes", "-5"),
        ("max_files", "0"),
        ("download_timeout_seconds", "0"),
    ],
)
def test_extraction_bad_value_rejected(tmp_path: Path, key: str, value: str) -> None:
    path = write_config(tmp_path, SERVER_ONLY + f"\n[extraction]\n{key} = {value}\n")
    with pytest.raises(ConfigError, match=key):
        load_config(path)


@pytest.mark.parametrize("root", ['""', '"relative/path"', '"  "'])
def test_extraction_bad_root_rejected(tmp_path: Path, root: str) -> None:
    path = write_config(tmp_path, SERVER_ONLY + f"\n[extraction]\nroot = {root}\n")
    with pytest.raises(ConfigError, match="root"):
        load_config(path)


def test_extraction_unknown_key_rejected(tmp_path: Path) -> None:
    path = write_config(tmp_path, SERVER_ONLY + '\n[extraction]\ncompression = "zstd"\n')
    with pytest.raises(ConfigError, match=r"unknown \[extraction\] key"):
        load_config(path)


def test_extraction_section_must_be_a_table(tmp_path: Path) -> None:
    path = write_config(tmp_path, "extraction = 5\n\n" + SERVER_ONLY)
    with pytest.raises(ConfigError, match="must be a table"):
        load_config(path)


def test_logging_absent_defaults_to_info(tmp_path: Path) -> None:
    """No ``[logging]`` section yields the documented default level."""
    path = write_config(tmp_path, SERVER_ONLY)
    assert DEFAULT_LOG_LEVEL == "info"
    assert load_config(path).log_level == DEFAULT_LOG_LEVEL


@pytest.mark.parametrize(
    ("level", "expected"),
    [
        ("fatal", "fatal"),
        ("error", "error"),
        ("warning", "warning"),
        ("info", "info"),
        ("debug", "debug"),
        ("DEBUG", "debug"),
        ("FATAL", "fatal"),
        ("Warning", "warning"),
    ],
)
def test_logging_level_accepted(tmp_path: Path, level: str, expected: str) -> None:
    """Each of the five names is accepted case-insensitively and stored lower-cased."""
    path = write_config(tmp_path, SERVER_ONLY + f'\n[logging]\nlevel = "{level}"\n')
    assert load_config(path).log_level == expected


def test_logging_empty_section_defaults_to_info(tmp_path: Path) -> None:
    """A ``[logging]`` table with no ``level`` key falls back to the default."""
    path = write_config(tmp_path, SERVER_ONLY + "\n[logging]\n")
    assert load_config(path).log_level == DEFAULT_LOG_LEVEL


@pytest.mark.parametrize("level", ['"loud"', '"critical"', '"warn"', '""', '"NOTSET"'])
def test_logging_bad_level_rejected(tmp_path: Path, level: str) -> None:
    """A name outside the five — including the CRITICAL/WARN/NOTSET aliases — fails
    startup rather than silently leaving the service at the wrong verbosity."""
    path = write_config(tmp_path, SERVER_ONLY + f"\n[logging]\nlevel = {level}\n")
    with pytest.raises(ConfigError, match="log level"):
        load_config(path)


def test_logging_non_string_level_rejected(tmp_path: Path) -> None:
    path = write_config(tmp_path, SERVER_ONLY + "\n[logging]\nlevel = 5\n")
    with pytest.raises(ConfigError, match="log level"):
        load_config(path)


def test_logging_unknown_key_rejected(tmp_path: Path) -> None:
    path = write_config(tmp_path, SERVER_ONLY + '\n[logging]\nlevel = "info"\nfoo = 1\n')
    with pytest.raises(ConfigError, match=r"unknown \[logging\] key"):
        load_config(path)


def test_logging_section_must_be_a_table(tmp_path: Path) -> None:
    path = write_config(tmp_path, "logging = 5\n\n" + SERVER_ONLY)
    with pytest.raises(ConfigError, match="must be a table"):
        load_config(path)


# --- [paths] (add-session-history) ------------------------------------------------


def test_paths_absent_section_yields_the_default(tmp_path: Path) -> None:
    """No ``[paths]`` section yields the documented default data directory."""
    path = write_config(tmp_path, SERVER_ONLY)
    assert DEFAULT_DATA_DIR == "/var/lib/mcp-gentoo"
    assert load_config(path).data_dir == DEFAULT_DATA_DIR


def test_paths_empty_section_yields_the_default(tmp_path: Path) -> None:
    path = write_config(tmp_path, SERVER_ONLY + "\n[paths]\n")
    assert load_config(path).data_dir == DEFAULT_DATA_DIR


def test_paths_data_override(tmp_path: Path) -> None:
    path = write_config(tmp_path, SERVER_ONLY + '\n[paths]\ndata = "/srv/mcp-gentoo-state"\n')
    assert load_config(path).data_dir == "/srv/mcp-gentoo-state"


@pytest.mark.parametrize(
    "value",
    ['""', '"   "', '"relative/path"', '"var/lib/mcp-gentoo"', '"~/mcp-gentoo"'],
)
def test_paths_bad_value_rejected(tmp_path: Path, value: str) -> None:
    path = write_config(tmp_path, SERVER_ONLY + f"\n[paths]\ndata = {value}\n")
    with pytest.raises(ConfigError, match=r"\[paths\]\.data"):
        load_config(path)


@pytest.mark.parametrize("value", ["5", "true", "1.5", '["x"]', "{a = 1}"])
def test_paths_non_string_rejected(tmp_path: Path, value: str) -> None:
    path = write_config(tmp_path, SERVER_ONLY + f"\n[paths]\ndata = {value}\n")
    with pytest.raises(ConfigError, match=r"\[paths\]\.data"):
        load_config(path)


def test_paths_unknown_key_rejected(tmp_path: Path) -> None:
    path = write_config(tmp_path, SERVER_ONLY + '\n[paths]\ndata-dir = "/x"\n')
    with pytest.raises(ConfigError, match=r"unknown \[paths\] key"):
        load_config(path)


def test_paths_section_must_be_a_table(tmp_path: Path) -> None:
    path = write_config(tmp_path, "paths = 5\n\n" + SERVER_ONLY)
    with pytest.raises(ConfigError, match="must be a table"):
        load_config(path)


def test_fully_populated_file_includes_paths(tmp_path: Path) -> None:
    """The new section composes with every other section in one file."""
    path = write_config(
        tmp_path,
        SERVER_ONLY
        + '\n[repositories]\nlocation = "/var/db/repos"\n'
        + '\n[paths]\ndata = "/srv/state"\n',
    )
    config = load_config(path)
    assert config.data_dir == "/srv/state"
    assert config.repos_base == "/var/db/repos"
