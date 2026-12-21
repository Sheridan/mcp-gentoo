"""Unit tests for ``mcp_gentoo.config`` (explicit-config-defaults).

The contract under test: the configuration file is the single source of
the server's settings (ADR 0033) — every section and key is required, a
missing or unsupported section or key fails startup naming it, byte-count
and time values accept unit suffixes (case-sensitive, 1024-based bytes;
w = 7 days, y = 365 days), counters accept plain integers only, and the
committed example stays reconciled with the loader's supported set in
both directions. No test here starts a server; the integration suite
(``tests/integration/test_server_live.py``) confirms the failure modes
also keep the socket closed.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import pytest
from conftest import COMPLETE_CONFIG_BODY as COMPLETE

from mcp_gentoo.config import (
    _SUPPORTED_SECTION_KEYS,
    _SUPPORTED_SECTIONS,
    BUILTIN_PROTECTED_PATHS,
    DEV_PLACEHOLDER_TOKEN,
    DEVELOPMENT_CONFIG_PATH,
    PATTERN_MAX_LENGTH,
    PRODUCTION_CONFIG_PATH,
    ConfigError,
    ExtractionConfig,
    FetchConfig,
    ReadLimits,
    SearchConfig,
    Timeouts,
    load_config,
)

VALID_TOKEN = "unit-test-token"


def write_config(tmp_path: Path, body: str, name: str = "config.toml") -> Path:
    """Write *body* as a configuration file and return its path."""
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return path


def without_section(body: str, section: str) -> str:
    """The body with the ``[section]`` block removed."""
    out: list[str] = []
    skipping = False
    for line in body.splitlines():
        if line.startswith("["):
            skipping = line == f"[{section}]"
        if not skipping:
            out.append(line)
    return "\n".join(out) + "\n"


def without_key(body: str, section: str, key: str) -> str:
    """The body with *section*'s ``key = ...`` line removed."""
    out: list[str] = []
    current: str | None = None
    for line in body.splitlines():
        if line.startswith("["):
            current = line
        if current == f"[{section}]" and line.startswith(f"{key} "):
            continue
        out.append(line)
    return "\n".join(out) + "\n"


def with_value(body: str, section: str, key: str, value: str) -> str:
    """The body with *section*'s ``key`` line replaced by *value*."""
    out: list[str] = []
    current: str | None = None
    replaced = False
    for line in body.splitlines():
        if line.startswith("["):
            current = line
        if current == f"[{section}]" and line.startswith(f"{key} "):
            out.append(f"{key} = {value}")
            replaced = True
        else:
            out.append(line)
    assert replaced, f"{section}.{key} not found in the body"
    return "\n".join(out) + "\n"


def with_extra_key(body: str, section: str, key: str, value: str = "1") -> str:
    """The body with an unsupported *key* added to *section*."""
    out: list[str] = []
    for line in body.splitlines():
        out.append(line)
        if line == f"[{section}]":
            out.append(f"{key} = {value}")
    return "\n".join(out) + "\n"


def with_section(body: str, section: str, entries: dict[str, str]) -> str:
    """The body with *section*'s entries replaced by *entries*."""
    out: list[str] = []
    inside = False
    for line in body.splitlines():
        if line.startswith("["):
            inside = line == f"[{section}]"
            out.append(line)
            if inside:
                out.extend(f"{key} = {value}" for key, value in entries.items())
            continue
        if not inside:
            out.append(line)
    return "\n".join(out) + "\n"


# --- the two documented locations ----------------------------------------------------


def test_known_locations() -> None:
    """The two documented locations are the ones the loader's callers use."""
    assert PRODUCTION_CONFIG_PATH == Path("/etc/portage/mcp-gentoo.toml")
    assert DEVELOPMENT_CONFIG_PATH == Path("deployment/config.example.toml")


# --- the complete file loads, every value served --------------------------------------


def test_complete_file_loads_every_value(tmp_path: Path) -> None:
    """ADR 0033: the file is the single source — every value is the file's."""
    config = load_config(write_config(tmp_path, COMPLETE))
    assert config.host == "127.0.0.1"
    assert config.port == 1337
    assert config.token == VALID_TOKEN
    assert config.repos_base == "/var/db/repos"
    assert tuple(p.pattern for p in config.protected_patterns) == BUILTIN_PROTECTED_PATHS
    assert config.descendant_report_limit == 20
    assert config.read_limits == ReadLimits(
        range_scan_max_bytes=64 * 1024 * 1024,
        full_read_max_bytes=8 * 1024 * 1024,
        line_max_bytes=4096,
        mountinfo_max_bytes=4 * 1024 * 1024,
        diff_max_lines=2000,
        head_tail_lines=20,
        read_timeout_seconds=5,
    )
    assert config.default_limit == 64
    assert config.search == SearchConfig(
        max_stored_matches=10_000,
        max_stored_errors=100,
        max_match_lines_per_file=50,
        max_tracked_jobs=256,
    )
    assert config.fetch == FetchConfig(
        max_bytes=4 * 1024 * 1024,
        timeout_seconds=15,
        max_redirects=10,
        cache_ttl_seconds=300,
        cache_max_bytes=32 * 1024 * 1024,
    )
    assert config.extraction == ExtractionConfig(
        root="/tmp/mcp-gentoo",
        max_total_bytes=512 * 1024 * 1024,
        max_files=20_000,
        download_timeout_seconds=300,
    )
    assert config.log_level == "info"
    assert config.data_dir == "/var/lib/mcp-gentoo"
    assert config.news_language == "en"
    assert config.liveness_window_seconds == 86_400
    assert config.timeouts == Timeouts(
        host_info_command=10,
        toolchain_activation=60,
        profile_switch=60,
        systemctl=10,
        doc_convert=30,
        netlink=5,
        vcs_probe=20,
        catalog=15,
    )


def test_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "no-such-config.toml")


def test_empty_file_raises(tmp_path: Path) -> None:
    path = write_config(tmp_path, "")
    with pytest.raises(ConfigError, match=r"missing \[server\] section"):
        load_config(path)


def test_invalid_toml_raises(tmp_path: Path) -> None:
    path = write_config(tmp_path, "[server\nhost = ")
    with pytest.raises(ConfigError, match="not valid TOML"):
        load_config(path)


# --- every section is required, every key is required ---------------------------------


def test_unknown_section_rejected(tmp_path: Path) -> None:
    """Any section outside the supported set — a typo, or a stray setting — is
    refused so it cannot hide."""
    path = write_config(tmp_path, COMPLETE + "\n[nonsense]\nx = 5\n")
    with pytest.raises(ConfigError, match="unknown section"):
        load_config(path)


@pytest.mark.parametrize("section", _SUPPORTED_SECTIONS)
def test_missing_section_refuses_startup_naming_it(tmp_path: Path, section: str) -> None:
    """ADR 0033: a missing section fails startup naming it — no default is
    substituted for an absent section."""
    path = write_config(tmp_path, without_section(COMPLETE, section))
    with pytest.raises(ConfigError, match=rf"missing \[{section}\] section"):
        load_config(path)


@pytest.mark.parametrize(
    ("section", "key"),
    [(name, key) for name, keys in _SUPPORTED_SECTION_KEYS.items() for key in sorted(keys)],
)
def test_missing_key_refuses_startup_naming_it(tmp_path: Path, section: str, key: str) -> None:
    """Every key of every supported section is required; the refusal names
    the section and the key (the server-configuration spec's scenario)."""
    path = write_config(tmp_path, without_key(COMPLETE, section, key))
    with pytest.raises(ConfigError, match=rf"missing \[{section}\] key\(s\): {key}"):
        load_config(path)


@pytest.mark.parametrize("section", sorted(_SUPPORTED_SECTION_KEYS))
def test_unknown_key_refused_naming_it(tmp_path: Path, section: str) -> None:
    path = write_config(tmp_path, with_extra_key(COMPLETE, section, "nosuchkey"))
    with pytest.raises(ConfigError, match=rf"unknown \[{section}\] key"):
        load_config(path)


@pytest.mark.parametrize(
    "section",
    [
        "repositories",
        "protected_paths",
        "read_limits",
        "query",
        "search",
        "fetch",
        "extraction",
        "logging",
        "paths",
        "news",
        "sessions",
        "timeouts",
    ],
)
def test_scalar_section_must_be_a_table(tmp_path: Path, section: str) -> None:
    # A top-level scalar named after the section (before any table) is not a table.
    body = f"{section} = 5\n\n" + without_section(COMPLETE, section)
    path = write_config(tmp_path, body)
    with pytest.raises(ConfigError, match="must be a table"):
        load_config(path)


# --- [server]: the credential and the bind address ------------------------------------


@pytest.mark.parametrize("token", ['""', '"   "', '"\\t\\n"'])
def test_empty_credential_raises(tmp_path: Path, token: str) -> None:
    """No default credential is substituted; an empty one is a startup failure."""
    path = write_config(tmp_path, with_value(COMPLETE, "server", "token", token))
    with pytest.raises(ConfigError, match="token is empty"):
        load_config(path)


@pytest.mark.parametrize("host", ['"10.0.0.16"', '"192.168.1.1"', '"172.16.4.1"', '"2001:db8::1"'])
def test_specific_non_loopback_hosts_accepted(tmp_path: Path, host: str) -> None:
    """A specific interface address is the administrator's bind choice
    (ADR 0037): the loader accepts it and returns it unchanged."""
    path = write_config(tmp_path, with_value(COMPLETE, "server", "host", host))
    config = load_config(path)
    assert config.host == host.strip('"')


@pytest.mark.parametrize(
    ("host", "kind"),
    [
        ('"all"', "dual"),
        ('"0.0.0.0"', "v4-wildcard"),
        ('"::"', "v6-wildcard"),
    ],
)
def test_wildcard_hosts_accepted(tmp_path: Path, host: str, kind: str) -> None:
    """The widened vocabulary (ADR 0038): the magic words are accepted and
    carry their bind-plan kind. The Host/Origin filter runs off for them —
    the transport-security tests pin that."""
    path = write_config(tmp_path, with_value(COMPLETE, "server", "host", host))
    config = load_config(path)
    assert config.host == host.strip('"')
    assert config.bind_plan.kind == kind
    assert config.bind_plan.addresses == ()


def test_interface_name_accepted(tmp_path: Path) -> None:
    """An interface name is accepted when the machine has it — the loader
    checks existence at load time — and the plan carries the interface's
    enumerated bindable addresses."""
    path = write_config(tmp_path, with_value(COMPLETE, "server", "host", '"lo"'))
    config = load_config(path)
    assert config.host == "lo"
    assert config.bind_plan.kind == "interface"
    assert {"127.0.0.1", "::1"} <= set(config.bind_plan.addresses)


@pytest.mark.parametrize("host", ['"nosuchif0"', '"ALL"', '"All"'])
def test_unknown_interface_refused_naming_the_key(tmp_path: Path, host: str) -> None:
    """A name that is no magic word (the words match case-sensitively), no
    address, and no interface of the machine fails startup naming the key —
    the refusal message carries the whole vocabulary."""
    path = write_config(tmp_path, with_value(COMPLETE, "server", "host", host))
    with pytest.raises(ConfigError, match=r"\[server\]\.host"):
        load_config(path)


@pytest.mark.parametrize("host", ['"example.com"', '"*"', '"server.local"'])
def test_hostname_host_rejected(tmp_path: Path, host: str) -> None:
    """Hostnames beyond ``localhost`` are refused unless they name one of
    the machine's interfaces — the key takes an address or an interface
    name, not a name to resolve at bind time."""
    path = write_config(tmp_path, with_value(COMPLETE, "server", "host", host))
    with pytest.raises(ConfigError, match="specific IP address"):
        load_config(path)


@pytest.mark.parametrize("host", ['"127.0.0.1"', '"localhost"', '"::1"', '"127.5.5.5"'])
def test_loopback_hosts_accepted(tmp_path: Path, host: str) -> None:
    path = write_config(tmp_path, with_value(COMPLETE, "server", "host", host))
    config = load_config(path)
    assert config.host == host.strip('"')


def test_host_scope_id_rejected(tmp_path: Path) -> None:
    """``::1%lo`` parses as loopback, but the loader refuses scope ids explicitly."""
    path = write_config(tmp_path, with_value(COMPLETE, "server", "host", '"::1%lo"'))
    with pytest.raises(ConfigError, match="scope id"):
        load_config(path)


@pytest.mark.parametrize("host", ["5", "true", "13.37", '["127.0.0.1"]'])
def test_host_non_string_refused_naming_the_key(tmp_path: Path, host: str) -> None:
    """The bind-vocabulary requirement pins the non-string refusal: the
    shape check runs before the vocabulary, failing startup naming the key."""
    path = write_config(tmp_path, with_value(COMPLETE, "server", "host", host))
    with pytest.raises(ConfigError, match=r"\[server\]\.host must be a string"):
        load_config(path)


def test_unspecified_address_spelling_refused(tmp_path: Path) -> None:
    """``::0`` parses as the unspecified address but is not one of the exact
    magic words — refused naming the key, the wildcard binds stay reachable
    only through ``all``/``0.0.0.0``/``::`` (ADR 0038)."""
    path = write_config(tmp_path, with_value(COMPLETE, "server", "host", '"::0"'))
    with pytest.raises(ConfigError, match=r"\[server\]\.host.*unspecified address"):
        load_config(path)


@pytest.mark.parametrize("port", ["0", "-1", "70000"])
def test_port_out_of_range_rejected(tmp_path: Path, port: str) -> None:
    path = write_config(tmp_path, with_value(COMPLETE, "server", "port", port))
    with pytest.raises(ConfigError, match="out of range"):
        load_config(path)


@pytest.mark.parametrize("port", ['"1337"', "true", "13.37"])
def test_port_wrong_type_rejected(tmp_path: Path, port: str) -> None:
    path = write_config(tmp_path, with_value(COMPLETE, "server", "port", port))
    with pytest.raises(ConfigError, match="must be an integer"):
        load_config(path)


def test_token_value_used_exactly(tmp_path: Path) -> None:
    """The credential is never stripped or normalised: what is configured is
    what clients present. Surrounding whitespace is the exception — HTTP
    cannot carry it, so the loader rejects it."""
    path = write_config(tmp_path, with_value(COMPLETE, "server", "token", '"spaced inner token"'))
    config = load_config(path)
    assert config.token == "spaced inner token"


@pytest.mark.parametrize("token", ['" padded"', '"padded "', '" padded "', '"\\ttab-padded"'])
def test_token_surrounding_whitespace_rejected(tmp_path: Path, token: str) -> None:
    path = write_config(tmp_path, with_value(COMPLETE, "server", "token", token))
    with pytest.raises(ConfigError, match="whitespace"):
        load_config(path)


def test_config_repr_does_not_leak_the_credential(tmp_path: Path) -> None:
    """No log record that prints a config object can expose the token."""
    config = load_config(write_config(tmp_path, COMPLETE))
    assert VALID_TOKEN not in repr(config)


# --- the unit-suffix value notation (explicit-config-defaults task 2.1) ---------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("8M", 8 * 1024 * 1024),
        ("64k", 64 * 1024),
        ("2G", 2 * 1024**3),
        ("1T", 1024**4),
    ],
)
def test_byte_suffixes_normalize_to_bytes(tmp_path: Path, value: str, expected: int) -> None:
    path = write_config(
        tmp_path, with_value(COMPLETE, "read_limits", "full_read_max_bytes", f'"{value}"')
    )
    assert load_config(path).read_limits.full_read_max_bytes == expected


def test_quoted_plain_number_refused(tmp_path: Path) -> None:
    """A quoted number is neither a plain integer nor a suffixed string:
    plain counts are written without quotes."""
    path = write_config(
        tmp_path, with_value(COMPLETE, "read_limits", "full_read_max_bytes", '"1024"')
    )
    with pytest.raises(ConfigError, match="quoted number"):
        load_config(path)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("30s", 30),
        ("5m", 300),
        ("2h", 7200),
        ("1d", 86_400),
        ("1w", 7 * 86_400),
        ("1y", 365 * 86_400),
    ],
)
def test_time_suffixes_normalize_to_seconds(tmp_path: Path, value: str, expected: int) -> None:
    path = write_config(
        tmp_path, with_value(COMPLETE, "read_limits", "read_timeout_seconds", f'"{value}"')
    )
    assert load_config(path).read_limits.read_timeout_seconds == expected


def test_plain_integers_are_the_canonical_unit(tmp_path: Path) -> None:
    """A plain integer passes through as the key's canonical unit: bytes for
    byte counts, seconds for times (the server-configuration spec's scenario)."""
    path = write_config(
        tmp_path,
        with_section(
            COMPLETE,
            "read_limits",
            {
                "range_scan_max_bytes": "1048576",
                "full_read_max_bytes": "4096",
                "line_max_bytes": "80",
                "mountinfo_max_bytes": "1024",
                "diff_max_lines": "10",
                "head_tail_lines": "5",
                "read_timeout_seconds": "15",
            },
        ),
    )
    limits = load_config(path).read_limits
    assert limits.full_read_max_bytes == 4096
    assert limits.read_timeout_seconds == 15


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("read_timeout_seconds", '"8M"'),
        ("full_read_max_bytes", '"5m"'),
    ],
    ids=["bytes-suffix-on-time-key", "time-suffix-on-byte-key"],
)
def test_wrong_family_suffix_refuses_startup_naming_the_key(
    tmp_path: Path, key: str, value: str
) -> None:
    """The spec's scenario: ``"8M"`` for a time key — the suffix family must
    match the key's type, and the mirror image refuses likewise."""
    path = write_config(tmp_path, with_value(COMPLETE, "read_limits", key, value))
    with pytest.raises(ConfigError, match=rf"{key}.*suffix"):
        load_config(path)


@pytest.mark.parametrize("value", ['"5MB"', '"8ms"', '"8X"'])
def test_unknown_suffix_refuses_startup_naming_the_key(tmp_path: Path, value: str) -> None:
    """The spec's scenario: ``"5MB"`` for a byte-count key."""
    path = write_config(tmp_path, with_value(COMPLETE, "read_limits", "full_read_max_bytes", value))
    with pytest.raises(ConfigError, match=r"full_read_max_bytes.*unknown unit suffix"):
        load_config(path)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("full_read_max_bytes", '"8K"'),
        ("full_read_max_bytes", '"64K"'),
        ("read_timeout_seconds", '"8S"'),
        ("read_timeout_seconds", '"30H"'),
    ],
)
def test_wrong_case_suffix_refuses_startup_naming_the_key(
    tmp_path: Path, key: str, value: str
) -> None:
    path = write_config(tmp_path, with_value(COMPLETE, "read_limits", key, value))
    with pytest.raises(ConfigError, match=rf"{key}.*suffix"):
        load_config(path)


@pytest.mark.parametrize("value", ['"8.5M"', '"1.5h"', '"M"', '"8M5"', '"-1M"', '" 8M"'])
def test_non_integer_body_refuses_startup_naming_the_key(tmp_path: Path, value: str) -> None:
    path = write_config(tmp_path, with_value(COMPLETE, "read_limits", "full_read_max_bytes", value))
    with pytest.raises(ConfigError, match=r"full_read_max_bytes"):
        load_config(path)


@pytest.mark.parametrize("value", ["true", "1.5", '["8M"]', "{a = 1}"])
def test_wrong_type_refuses_startup_naming_the_key(tmp_path: Path, value: str) -> None:
    path = write_config(tmp_path, with_value(COMPLETE, "read_limits", "full_read_max_bytes", value))
    with pytest.raises(ConfigError, match=r"full_read_max_bytes"):
        load_config(path)


@pytest.mark.parametrize("value", ["0", "-5", '"0M"'])
def test_zero_or_negative_unit_value_refused(tmp_path: Path, value: str) -> None:
    path = write_config(tmp_path, with_value(COMPLETE, "read_limits", "full_read_max_bytes", value))
    with pytest.raises(ConfigError, match="out of range"):
        load_config(path)


# --- [repositories] --------------------------------------------------------------------


def test_repos_base_override(tmp_path: Path) -> None:
    path = write_config(tmp_path, with_value(COMPLETE, "repositories", "location", '"/srv/repos"'))
    assert load_config(path).repos_base == "/srv/repos"


def test_repos_base_empty_location_rejected(tmp_path: Path) -> None:
    path = write_config(tmp_path, with_value(COMPLETE, "repositories", "location", '"  "'))
    with pytest.raises(ConfigError, match="non-empty string"):
        load_config(path)


# --- [protected_paths] -----------------------------------------------------------------


def test_protected_patterns_valid_entry_joins_the_builtins(tmp_path: Path) -> None:
    # Literal TOML strings ('...') carry regex backslashes without doubling.
    path = write_config(
        tmp_path,
        with_value(COMPLETE, "protected_paths", "patterns", "['/etc/ssh', '/root/\\.ssh']"),
    )
    config = load_config(path)
    assert tuple(p.pattern for p in config.protected_patterns) == (
        *BUILTIN_PROTECTED_PATHS,
        "/etc/ssh",
        r"/root/\.ssh",
    )


def test_protected_patterns_empty_array_keeps_only_the_builtins(tmp_path: Path) -> None:
    # Configuration adds protections, it never removes them: an empty array
    # still leaves the built-in minimum in effect.
    config = load_config(write_config(tmp_path, COMPLETE))
    assert tuple(p.pattern for p in config.protected_patterns) == BUILTIN_PROTECTED_PATHS


def test_protected_patterns_invalid_regex_rejected_naming_the_entry(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        with_value(COMPLETE, "protected_paths", "patterns", '["/etc/ssh", "[unclosed"]'),
    )
    with pytest.raises(ConfigError, match=r"\[unclosed.*not a valid regular expression"):
        load_config(path)


def test_protected_patterns_patterns_must_be_an_array(tmp_path: Path) -> None:
    path = write_config(tmp_path, with_value(COMPLETE, "protected_paths", "patterns", '"/etc/ssh"'))
    with pytest.raises(ConfigError, match="must be an array of strings"):
        load_config(path)


@pytest.mark.parametrize("entry", ["[5]", "[true]", "[3.5]"])
def test_protected_patterns_non_string_entry_rejected(tmp_path: Path, entry: str) -> None:
    path = write_config(tmp_path, with_value(COMPLETE, "protected_paths", "patterns", entry))
    with pytest.raises(ConfigError, match="must be an array of strings"):
        load_config(path)


def test_protected_patterns_empty_entry_rejected(tmp_path: Path) -> None:
    path = write_config(tmp_path, with_value(COMPLETE, "protected_paths", "patterns", '["  "]'))
    with pytest.raises(ConfigError, match="non-empty strings"):
        load_config(path)


def test_protected_patterns_overlong_entry_rejected(tmp_path: Path) -> None:
    overlong = "a" * (PATTERN_MAX_LENGTH + 1)
    path = write_config(
        tmp_path, with_value(COMPLETE, "protected_paths", "patterns", f'["{overlong}"]')
    )
    with pytest.raises(ConfigError, match="exceeds the 256-character cap"):
        load_config(path)


@pytest.mark.parametrize("value", ["0", "-1", '"20"'])
def test_descendant_report_limit_domain(tmp_path: Path, value: str) -> None:
    path = write_config(
        tmp_path, with_value(COMPLETE, "protected_paths", "descendant_report_limit", value)
    )
    with pytest.raises(ConfigError, match="descendant_report_limit"):
        load_config(path)


# --- [read_limits] ---------------------------------------------------------------------


def test_read_limits_full_override(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        with_section(
            COMPLETE,
            "read_limits",
            {
                "range_scan_max_bytes": '"1M"',
                "full_read_max_bytes": '"2M"',
                "line_max_bytes": "120",
                "mountinfo_max_bytes": '"3M"',
                "diff_max_lines": "500",
                "head_tail_lines": "40",
                "read_timeout_seconds": '"10s"',
            },
        ),
    )
    assert load_config(path).read_limits == ReadLimits(
        range_scan_max_bytes=1024 * 1024,
        full_read_max_bytes=2 * 1024 * 1024,
        line_max_bytes=120,
        mountinfo_max_bytes=3 * 1024 * 1024,
        diff_max_lines=500,
        head_tail_lines=40,
        read_timeout_seconds=10,
    )


@pytest.mark.parametrize("key", ["diff_max_lines", "head_tail_lines"])
def test_line_counts_accept_plain_integers_only(tmp_path: Path, key: str) -> None:
    path = write_config(tmp_path, with_value(COMPLETE, "read_limits", key, '"20"'))
    with pytest.raises(ConfigError, match="plain integer"):
        load_config(path)


# --- [query], [search], [sessions], [timeouts] — the new sections ----------------------


def test_default_limit_override(tmp_path: Path) -> None:
    path = write_config(tmp_path, with_value(COMPLETE, "query", "default_limit", "128"))
    assert load_config(path).default_limit == 128


@pytest.mark.parametrize("value", ["0", "-1", '"64"'])
def test_default_limit_domain(tmp_path: Path, value: str) -> None:
    path = write_config(tmp_path, with_value(COMPLETE, "query", "default_limit", value))
    with pytest.raises(ConfigError, match="default_limit"):
        load_config(path)


def test_search_caps_override(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        with_section(
            COMPLETE,
            "search",
            {
                "max_stored_matches": "100",
                "max_stored_errors": "10",
                "max_match_lines_per_file": "5",
                "max_tracked_jobs": "8",
            },
        ),
    )
    assert load_config(path).search == SearchConfig(
        max_stored_matches=100,
        max_stored_errors=10,
        max_match_lines_per_file=5,
        max_tracked_jobs=8,
    )


def test_liveness_window_accepts_suffixes(tmp_path: Path) -> None:
    path = write_config(
        tmp_path, with_value(COMPLETE, "sessions", "liveness_window_seconds", '"1d"')
    )
    assert load_config(path).liveness_window_seconds == 86_400


def test_timeouts_override(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        with_section(
            COMPLETE,
            "timeouts",
            {
                "host_info_command": "20",
                "toolchain_activation": '"1m"',
                "profile_switch": "30",
                "systemctl": "5",
                "doc_convert": "45",
                "netlink": '"10s"',
                "vcs_probe": "25",
                "catalog": "20",
            },
        ),
    )
    assert load_config(path).timeouts == Timeouts(
        host_info_command=20,
        toolchain_activation=60,
        profile_switch=30,
        systemctl=5,
        doc_convert=45,
        netlink=10,
        vcs_probe=25,
        catalog=20,
    )


@pytest.mark.parametrize("key", sorted(_SUPPORTED_SECTION_KEYS["timeouts"]))
def test_timeout_zero_refused_naming_the_key(tmp_path: Path, key: str) -> None:
    path = write_config(tmp_path, with_value(COMPLETE, "timeouts", key, "0"))
    with pytest.raises(ConfigError, match=key):
        load_config(path)


# --- [news] ----------------------------------------------------------------------------


def test_news_language_override(tmp_path: Path) -> None:
    path = write_config(tmp_path, with_value(COMPLETE, "news", "language", '"de"'))
    assert load_config(path).news_language == "de"


@pytest.mark.parametrize(
    "value",
    ['""', '"a/b"', '".hidden"', '".."', "5", "true"],
    ids=["empty", "separator", "leading-dot", "dotdot", "int", "bool"],
)
def test_news_language_domain_refused(tmp_path: Path, value: str) -> None:
    """The loader enforces the same domain the news tool enforces at call
    time: a single path component."""
    path = write_config(tmp_path, with_value(COMPLETE, "news", "language", value))
    with pytest.raises(ConfigError, match="language"):
        load_config(path)


# --- [fetch] ---------------------------------------------------------------------------


def test_fetch_full_override(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        with_section(
            COMPLETE,
            "fetch",
            {
                "max_bytes": '"1M"',
                "timeout_seconds": "5",
                "max_redirects": "3",
                "cache_ttl_seconds": "60",
                "cache_max_bytes": '"8M"',
            },
        ),
    )
    assert load_config(path).fetch == FetchConfig(
        max_bytes=1024 * 1024,
        timeout_seconds=5,
        max_redirects=3,
        cache_ttl_seconds=60,
        cache_max_bytes=8 * 1024 * 1024,
    )


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("max_bytes", "0"),
        ("max_bytes", "true"),
        ("timeout_seconds", "0"),
        ("max_redirects", "0"),
        ("cache_ttl_seconds", "-1"),
        ("cache_max_bytes", "0"),
    ],
)
def test_fetch_bad_value_rejected(tmp_path: Path, key: str, value: str) -> None:
    path = write_config(tmp_path, with_value(COMPLETE, "fetch", key, value))
    with pytest.raises(ConfigError, match=key):
        load_config(path)


# --- [extraction] ----------------------------------------------------------------------


def test_extraction_full_override(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        with_section(
            COMPLETE,
            "extraction",
            {
                "root": '"/var/tmp/sources"',
                "max_total_bytes": '"1M"',
                "max_files": "100",
                "download_timeout_seconds": "30",
            },
        ),
    )
    assert load_config(path).extraction == ExtractionConfig(
        root="/var/tmp/sources",
        max_total_bytes=1024 * 1024,
        max_files=100,
        download_timeout_seconds=30,
    )


@pytest.mark.parametrize("root", ['""', '"relative/path"', '"  "'])
def test_extraction_bad_root_rejected(tmp_path: Path, root: str) -> None:
    path = write_config(tmp_path, with_value(COMPLETE, "extraction", "root", root))
    with pytest.raises(ConfigError, match="root"):
        load_config(path)


# --- [logging] --------------------------------------------------------------------------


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
    path = write_config(tmp_path, with_value(COMPLETE, "logging", "level", f'"{level}"'))
    assert load_config(path).log_level == expected


@pytest.mark.parametrize("level", ['"loud"', '"critical"', '"warn"', '""', '"NOTSET"', "5"])
def test_logging_bad_level_rejected(tmp_path: Path, level: str) -> None:
    """A name outside the five — including the CRITICAL/WARN/NOTSET aliases — fails
    startup rather than silently leaving the service at the wrong verbosity."""
    path = write_config(tmp_path, with_value(COMPLETE, "logging", "level", level))
    with pytest.raises(ConfigError, match="log level"):
        load_config(path)


# --- [paths] ---------------------------------------------------------------------------


def test_paths_data_override(tmp_path: Path) -> None:
    path = write_config(tmp_path, with_value(COMPLETE, "paths", "data", '"/srv/mcp-gentoo-state"'))
    assert load_config(path).data_dir == "/srv/mcp-gentoo-state"


@pytest.mark.parametrize(
    "value",
    ['""', '"   "', '"relative/path"', '"var/lib/mcp-gentoo"', '"~/mcp-gentoo"'],
)
def test_paths_bad_value_rejected(tmp_path: Path, value: str) -> None:
    path = write_config(tmp_path, with_value(COMPLETE, "paths", "data", value))
    with pytest.raises(ConfigError, match=r"\[paths\]\.data"):
        load_config(path)


# --- the committed example: loadable and reconciled ------------------------------------


def test_committed_example_config_parses(tmp_path: Path) -> None:
    """deployment/config.example.toml is read as-is by ``make run`` and
    installed by the ebuild as the production file: the strict loader
    accepts it, and it carries the shipped values."""
    example = Path(__file__).resolve().parents[2] / "deployment" / "config.example.toml"
    config = load_config(example)
    assert config.host == "127.0.0.1"
    assert config.default_limit == 64
    assert config.news_language == "en"
    assert config.read_limits.range_scan_max_bytes == 64 * 1024 * 1024
    assert config.fetch.max_bytes == 4 * 1024 * 1024


def test_example_config_reconciles_with_the_loader() -> None:
    """The example's section/key set equals the loader's supported set in
    both directions: a supported key the example does not carry fails the
    strict loader, and an example key the loader does not support fails the
    unsupported-key rule — so the two cannot drift (explicit-config-defaults
    task 3.3)."""
    example = Path(__file__).resolve().parents[2] / "deployment" / "config.example.toml"
    data: dict[str, Any] = tomllib.loads(example.read_text(encoding="utf-8"))
    assert set(data) == set(_SUPPORTED_SECTIONS)
    for section, keys in _SUPPORTED_SECTION_KEYS.items():
        assert set(data[section]) == set(keys), f"[{section}] key set drifted from the loader"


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
