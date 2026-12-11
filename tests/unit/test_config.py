"""Unit tests for ``mcp_gentoo.config`` (mcp-server-base tasks 1.1, 1.2).

The contract under test: exactly three keys are supported and nothing else,
and startup fails loudly — with a :class:`ConfigError` carrying an actionable
message — when the file is missing, malformed, or holds a value the server
must not start with. No test here starts a server; the integration suite
(``tests/integration/test_server_live.py``) confirms the failure modes also
keep the socket closed.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mcp_gentoo.config import (
    BUILTIN_PROTECTED_PATHS,
    DEFAULT_RANGE_SCAN_MAX_BYTES,
    DEFAULT_REPOS_BASE,
    DEVELOPMENT_CONFIG_PATH,
    PATTERN_MAX_LENGTH,
    PRODUCTION_CONFIG_PATH,
    ConfigError,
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
    """The loader supports ``[server]`` and ``[repositories]``; any other section —
    a typo, or a stray setting — is refused so it cannot hide."""
    path = write_config(
        tmp_path, '[server]\nhost = "127.0.0.1"\nport = 1\ntoken = "t"\n\n[logging]\nlevel = 5\n'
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
