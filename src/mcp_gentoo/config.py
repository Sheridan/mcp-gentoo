"""Configuration loading for mcp-gentoo.

One TOML file, two known locations (design decision 11 in
`openspec/changes/archive/2026-12-08-add-project-foundation/design.md`):

- production: ``/etc/portage/mcp-gentoo.toml``, created by the administrator;
- development: ``deployment/config.example.toml``, committed, read as-is.

The configuration file is the single source of the server's settings
(ADR 0033): every section and key is required, a missing or unsupported
section or key fails startup naming it, and no code default is ever
substituted for an absent setting. The supported sections:

- ``[server]`` — ``host``, ``port``, ``token``, all required;
- ``[repositories]`` — ``location``, the base directory new repositories
  are placed under;
- ``[protected_paths]`` — ``patterns``, case-sensitive regular expressions
  added to the always-active built-in protection minimum, plus
  ``descendant_report_limit``, how many protected descendants a refusal
  names before it truncates;
- ``[read_limits]`` — the file tools' bounds: ``range_scan_max_bytes``,
  ``full_read_max_bytes``, ``line_max_bytes``, ``mountinfo_max_bytes``,
  ``diff_max_lines``, ``head_tail_lines``, ``read_timeout_seconds``;
- ``[query]`` — ``default_limit``, the default page size every paginating
  tool carries without a ``limit`` argument;
- ``[search]`` — the background search caps: ``max_stored_matches``,
  ``max_stored_errors``, ``max_match_lines_per_file``, ``max_tracked_jobs``;
- ``[fetch]`` — the ``fetch_url`` bounds: ``max_bytes``, ``timeout_seconds``,
  ``max_redirects``, ``cache_ttl_seconds``, ``cache_max_bytes``;
- ``[extraction]`` — the ``extract_package_source`` bounds: ``root``, the
  absolute scratch root extractions land under, plus ``max_total_bytes``,
  ``max_files``, ``download_timeout_seconds``;
- ``[logging]`` — ``level``, one of the five canonical names;
- ``[paths]`` — ``data``, the absolute root the daemon keeps its persistent
  state under (the session-history journal lives at ``<data>/history``);
- ``[news]`` — ``language``, the item language ``read_news`` serves when
  the caller names none;
- ``[sessions]`` — ``liveness_window_seconds``, how long a session lives
  past the modification of its newest file;
- ``[timeouts]`` — the cross-domain timeouts, in seconds (section-level
  unit): ``host_info_command``, ``toolchain_activation``, ``profile_switch``,
  ``systemctl``, ``doc_convert``, ``netlink``, ``vcs_probe``, ``catalog``.

Byte-count values accept a plain integer (bytes) or a string carrying the
case-sensitive suffix ``k``/``M``/``G``/``T`` (1024-based); time values
accept a plain integer (seconds) or ``s``/``m``/``h``/``d``/``w``/``y``
(w = 7 days, y = 365 days); counters accept plain integers only. A plain
integer is always the key's canonical unit, and the loader normalizes
everything to plain integers at load time — the runtime never sees a
string. A wrong-family, unknown, or wrongly-cased suffix fails startup
naming the key.

The documented exceptions that stay outside the file (ADR 0033): the
bootstrap log level (it runs before the file is read), the configuration
file's own path, the development placeholder credential, the security
skeleton (the built-in protection minimum, the pattern length cap, the
journal's file modes), and the ``MCP_GENTOO_*`` environment seams with
their fallbacks. Nothing else is supported: transport security is
deliberately not configurable (design decision 3 in the ``mcp-server-base``
change), and unknown sections and keys are rejected so a typo cannot
silently disable a setting.

Startup fails loudly when the file or its credential is missing or empty.
There is no default credential and no environment-variable channel.
"""

from __future__ import annotations

import ipaddress
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mcp_gentoo.logging_setup import LOG_LEVEL_NAMES

PRODUCTION_CONFIG_PATH = Path("/etc/portage/mcp-gentoo.toml")
"""The configuration file the deployed service reads. Created by the administrator."""

DEVELOPMENT_CONFIG_PATH = Path("deployment/config.example.toml")
"""The committed development configuration, read as-is by ``make run``."""

DEV_PLACEHOLDER_TOKEN = "dev-placeholder-not-a-real-token"
"""The obviously-non-secret placeholder credential in the committed example.

Safe to commit and to document — it protects nothing on loopback — and it
must never reach production. ``mcp-gentoo-keygen`` recognizes this exact
value and replaces it without confirmation; a unit test reconciles the
constant against ``deployment/config.example.toml`` so the two cannot drift.
"""

DEFAULT_LOG_LEVEL = "info"
"""The startup bootstrap log level — the one documented logging exception.

``setup_logging`` runs at this level before the configuration is read, so
a configuration error is still reported, then runs again at the configured
``[logging]`` level, which is required (ADR 0033).
"""

DEFAULT_REPOS_BASE = "/var/db/repos"
"""The Portage-standard base directory new repositories are placed under.

The environment-seam fallback (ADR 0033): ``mcp_gentoo.repos_conf`` reads
the ``MCP_GENTOO_REPOS_BASE`` variable the entry point bridges from the
required ``[repositories].location``, and falls back to this standard when
the variable is unset. The loader itself substitutes nothing.
"""

DEFAULT_DATA_DIR = "/var/lib/mcp-gentoo"
"""The data-directory seam's fallback (ADR 0033).

The required ``[paths].data`` is the served value; ``MCP_GENTOO_DATA_DIR``
overrides it (the test-isolation seam), and this standard location is what
:meth:`mcp_gentoo.session_journal.resolve_data_dir` reports when neither
is present — a direct-use fallback, never a loader default.
"""

BUILTIN_PROTECTED_PATHS: tuple[str, ...] = (
    "/boot",
    "/etc/passwd",
    "/etc/shadow",
    "/etc/group",
    "/etc/gshadow",
)
"""The protection minimum that is always in effect and configuration cannot remove.

With the systemd unit's sandbox removed (ADR 0013), configuration is the only
filesystem guard left, so an empty default would mean "everything writable";
these five paths are the hard floor. The effective protected set is this
minimum unioned with the ``[protected_paths]`` patterns — configuration adds
protections, it never removes them.
"""

PATTERN_MAX_LENGTH = 256
"""The length cap on every protected-path pattern, configured or built-in.

The cap bounds the ReDoS surface of the backtracking standard-library engine
(design decision 5): configuration entries are checked against it at startup
and tool parameters at call time, both reported as configuration or pattern
errors rather than surprises at match time.
"""

_BUILTIN_PROTECTED_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern) for pattern in BUILTIN_PROTECTED_PATHS
)
"""The compiled :data:`BUILTIN_PROTECTED_PATHS`, the union's built-in half."""

_SERVER_SECTION = "server"
_REPOSITORIES_SECTION = "repositories"
_PROTECTED_PATHS_SECTION = "protected_paths"
_READ_LIMITS_SECTION = "read_limits"
_QUERY_SECTION = "query"
_SEARCH_SECTION = "search"
_FETCH_SECTION = "fetch"
_EXTRACTION_SECTION = "extraction"
_LOGGING_SECTION = "logging"
_PATHS_SECTION = "paths"
_NEWS_SECTION = "news"
_SESSIONS_SECTION = "sessions"
_TIMEOUTS_SECTION = "timeouts"

_SUPPORTED_SECTIONS: tuple[str, ...] = (
    _SERVER_SECTION,
    _REPOSITORIES_SECTION,
    _PROTECTED_PATHS_SECTION,
    _READ_LIMITS_SECTION,
    _QUERY_SECTION,
    _SEARCH_SECTION,
    _FETCH_SECTION,
    _EXTRACTION_SECTION,
    _LOGGING_SECTION,
    _PATHS_SECTION,
    _NEWS_SECTION,
    _SESSIONS_SECTION,
    _TIMEOUTS_SECTION,
)
"""Every supported section, in validation order. All thirteen are required."""

_SUPPORTED_SECTION_KEYS: dict[str, frozenset[str]] = {
    _SERVER_SECTION: frozenset({"host", "port", "token"}),
    _REPOSITORIES_SECTION: frozenset({"location"}),
    _PROTECTED_PATHS_SECTION: frozenset({"patterns", "descendant_report_limit"}),
    _READ_LIMITS_SECTION: frozenset(
        {
            "range_scan_max_bytes",
            "full_read_max_bytes",
            "line_max_bytes",
            "mountinfo_max_bytes",
            "diff_max_lines",
            "head_tail_lines",
            "read_timeout_seconds",
        }
    ),
    _QUERY_SECTION: frozenset({"default_limit"}),
    _SEARCH_SECTION: frozenset(
        {
            "max_stored_matches",
            "max_stored_errors",
            "max_match_lines_per_file",
            "max_tracked_jobs",
        }
    ),
    _FETCH_SECTION: frozenset(
        {
            "max_bytes",
            "timeout_seconds",
            "max_redirects",
            "cache_ttl_seconds",
            "cache_max_bytes",
        }
    ),
    _EXTRACTION_SECTION: frozenset(
        {"root", "max_total_bytes", "max_files", "download_timeout_seconds"}
    ),
    _LOGGING_SECTION: frozenset({"level"}),
    _PATHS_SECTION: frozenset({"data"}),
    _NEWS_SECTION: frozenset({"language"}),
    _SESSIONS_SECTION: frozenset({"liveness_window_seconds"}),
    _TIMEOUTS_SECTION: frozenset(
        {
            "host_info_command",
            "toolchain_activation",
            "profile_switch",
            "systemctl",
            "doc_convert",
            "netlink",
            "vcs_probe",
            "catalog",
        }
    ),
}
"""The supported section → key map. Required in both directions: the
reconciliation test pins the committed example against it, so the example
and the loader cannot drift."""

_BYTE_SUFFIX_MULTIPLIERS: dict[str, int] = {
    "k": 1024,
    "M": 1024**2,
    "G": 1024**3,
    "T": 1024**4,
}
"""The case-sensitive byte-suffix table — 1024-based, the systemd and
``du -h`` precedent of SI letters with binary semantics."""

_TIME_SUFFIX_MULTIPLIERS: dict[str, int] = {
    "s": 1,
    "m": 60,
    "h": 3600,
    "d": 86400,
    "w": 7 * 86400,
    "y": 365 * 86400,
}
"""The time-suffix table — plain integers are seconds; w = 7 days and
y = 365 days are the documented approximations (config windows, not
calendar arithmetic)."""

_UNIT_FAMILIES: dict[str, dict[str, int]] = {
    "bytes": _BYTE_SUFFIX_MULTIPLIERS,
    "time": _TIME_SUFFIX_MULTIPLIERS,
}
"""The suffix families: a key's type decides which table its string value
must draw from; a wrong-family suffix fails startup naming the key."""

_SUFFIXED_COUNT_RE = re.compile(r"(\d+)([A-Za-z]*)")
"""A count's string form: an integer body plus an optional suffix."""

_MIN_PORT = 1
_MAX_PORT = 65535


class ConfigError(Exception):
    """The configuration file is missing, malformed, or unsafe to serve from."""


@dataclass(frozen=True, slots=True)
class FetchConfig:
    """The bounds of the ``fetch_url`` tool — the validated ``[fetch]`` table.

    Every field is a required positive integer count: the loader requires
    all five keys (ADR 0033 — no code default is substituted), and the
    entry point bridges the whole object into :mod:`mcp_gentoo.url_fetch`
    at startup.
    """

    max_bytes: int
    timeout_seconds: int
    max_redirects: int
    cache_ttl_seconds: int
    cache_max_bytes: int


@dataclass(frozen=True, slots=True)
class ExtractionConfig:
    """The bounds of the ``extract_package_source`` tool — the validated
    ``[extraction]`` table.

    ``root`` is the required absolute scratch root extractions land under;
    the three numeric bounds are required positive integer counts (ADR
    0033 — no code default is substituted). The entry point bridges the
    object into the tool at startup.
    """

    root: str
    max_total_bytes: int
    max_files: int
    download_timeout_seconds: int


@dataclass(frozen=True, slots=True)
class ReadLimits:
    """The file tools' bounds — the validated ``[read_limits]`` table.

    Byte counts and the read timeout accept unit suffixes (see the module
    docstring); the line counts are plain integers. The entry point
    bridges the values into :mod:`mcp_gentoo.fs_io`,
    :mod:`mcp_gentoo.file_tools`, and :mod:`mcp_gentoo.text_modes` at
    startup.
    """

    range_scan_max_bytes: int
    full_read_max_bytes: int
    line_max_bytes: int
    mountinfo_max_bytes: int
    diff_max_lines: int
    head_tail_lines: int
    read_timeout_seconds: int


@dataclass(frozen=True, slots=True)
class SearchConfig:
    """The background search caps — the validated ``[search]`` table.

    Plain integer counts, bridged into :mod:`mcp_gentoo.file_search` at
    startup.
    """

    max_stored_matches: int
    max_stored_errors: int
    max_match_lines_per_file: int
    max_tracked_jobs: int


@dataclass(frozen=True, slots=True)
class Timeouts:
    """The cross-domain timeouts — the validated ``[timeouts]`` table.

    Seconds, the section-level unit: plain integers or time-suffixed
    strings, all positive. Each value is bridged into the module that
    spends it at startup.
    """

    host_info_command: int
    toolchain_activation: int
    profile_switch: int
    systemctl: int
    doc_convert: int
    netlink: int
    vcs_probe: int
    catalog: int


@dataclass(frozen=True, slots=True)
class ServerConfig:
    """The fully validated contents of a configuration file.

    Every field is the file's value — no code default is substituted
    (ADR 0033). The token is excluded from the generated ``repr`` so that
    no log record or error message that prints a config object can leak
    the credential. ``repos_base`` is the base directory new repositories
    are placed under; the entry point bridges it to the environment so the
    repository tools read it the same way they read their other settings.
    ``protected_patterns`` is the compiled protected-path set: the built-in
    minimum unioned with the ``[protected_paths]`` entries, in that order.
    ``descendant_report_limit`` bounds how many protected descendants a
    refusal names. ``read_limits``, ``default_limit``, ``search``,
    ``fetch``, ``extraction``, ``timeouts``, ``news_language``, and
    ``liveness_window_seconds`` carry their sections' validated values for
    the entry point to bridge into the tool modules. ``log_level`` is the
    ``[logging]`` level name (lower-cased); ``data_dir`` is the ``[paths]``
    root the daemon keeps its persistent state under.
    """

    host: str
    port: int
    token: str = field(repr=False)
    repos_base: str
    protected_patterns: tuple[re.Pattern[str], ...]
    descendant_report_limit: int
    read_limits: ReadLimits
    default_limit: int
    search: SearchConfig
    fetch: FetchConfig
    extraction: ExtractionConfig
    log_level: str
    data_dir: str
    news_language: str
    liveness_window_seconds: int
    timeouts: Timeouts


def load_config(path: Path) -> ServerConfig:
    """Read and validate the configuration file at *path*.

    Args:
        path: File to read. The caller decides which location applies; this
            function substitutes nothing.

    Returns:
        The validated :class:`ServerConfig` — every value the file carries.

    Raises:
        ConfigError: If the file is missing or unreadable, is not valid TOML,
            is missing or carries an unsupported section or key, or holds a
            value the server must not start with — including an empty
            credential, a wildcard or non-address bind host, an out-of-range
            port, a malformed unit suffix, or a protected-path pattern that
            cannot compile.
    """
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raise ConfigError(f"configuration file not found: {path}") from None
    except OSError as exc:
        raise ConfigError(f"cannot read configuration file {path}: {exc}") from exc

    try:
        data: Any = tomllib.loads(raw.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise ConfigError(f"configuration file {path} is not valid UTF-8: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"configuration file {path} is not valid TOML: {exc}") from exc

    data = _check_top_level(path, data)
    server = _require_table(path, data, _SERVER_SECTION)
    host = _validate_host(path, server)
    port = _validate_port(path, server)
    token = _validate_token(path, server)
    repositories = _require_table(path, data, _REPOSITORIES_SECTION)
    repos_base = _validate_repos_base(path, repositories)
    protected = _require_table(path, data, _PROTECTED_PATHS_SECTION)
    protected_patterns = _validate_protected_patterns(path, protected)
    descendant_report_limit = _validate_count(
        path,
        _PROTECTED_PATHS_SECTION,
        "descendant_report_limit",
        protected["descendant_report_limit"],
    )
    read_limits = _validate_read_limits(path, data)
    query = _require_table(path, data, _QUERY_SECTION)
    default_limit = _validate_count(path, _QUERY_SECTION, "default_limit", query["default_limit"])
    search = _validate_search(path, data)
    fetch = _validate_fetch(path, data)
    extraction = _validate_extraction(path, data)
    log_level = _validate_logging(path, data)
    data_dir = _validate_paths(path, data)
    news = _require_table(path, data, _NEWS_SECTION)
    news_language = _validate_language(path, news)
    sessions = _require_table(path, data, _SESSIONS_SECTION)
    liveness_window_seconds = _validate_unit(
        path,
        _SESSIONS_SECTION,
        "liveness_window_seconds",
        sessions["liveness_window_seconds"],
        "time",
    )
    timeouts = _validate_timeouts(path, data)
    return ServerConfig(
        host=host,
        port=port,
        token=token,
        repos_base=repos_base,
        protected_patterns=protected_patterns,
        descendant_report_limit=descendant_report_limit,
        read_limits=read_limits,
        default_limit=default_limit,
        search=search,
        fetch=fetch,
        extraction=extraction,
        log_level=log_level,
        data_dir=data_dir,
        news_language=news_language,
        liveness_window_seconds=liveness_window_seconds,
        timeouts=timeouts,
    )


def _check_top_level(path: Path, data: Any) -> dict[str, Any]:
    """Reject a bare value and any section the loader does not support."""
    if not isinstance(data, dict):
        raise ConfigError(f"configuration file {path} must contain tables, got a bare value")
    unknown_sections = sorted(name for name in data if name not in _SUPPORTED_SECTIONS)
    if unknown_sections:
        supported = ", ".join(f"[{name}]" for name in _SUPPORTED_SECTIONS)
        raise ConfigError(
            f"configuration file {path} has unknown section(s): {', '.join(unknown_sections)}; "
            f"the supported sections are {supported}"
        )
    return data


def _require_table(path: Path, data: dict[str, Any], name: str) -> dict[str, Any]:
    """Return the ``[name]`` table, or refuse naming what is wrong with it.

    The section is required, must be a table, may carry none of the keys
    outside the supported set, and must carry every supported key — a
    missing section or key fails startup naming it (ADR 0033).
    """
    section = data.get(name)
    if section is None:
        raise ConfigError(f"configuration file {path} is missing [{name}] section")
    if not isinstance(section, dict):
        raise ConfigError(f"configuration file {path}: [{name}] must be a table")
    supported = _SUPPORTED_SECTION_KEYS[name]
    unknown_keys = sorted(key for key in section if key not in supported)
    if unknown_keys:
        raise ConfigError(
            f"configuration file {path} has unknown [{name}] key(s): {', '.join(unknown_keys)}; "
            f"the supported keys are {', '.join(sorted(supported))}"
        )
    missing_keys = sorted(supported - section.keys())
    if missing_keys:
        raise ConfigError(
            f"configuration file {path} is missing [{name}] key(s): {', '.join(missing_keys)}"
        )
    return section


def _validate_unit(path: Path, section: str, key: str, value: Any, family: str) -> int:
    """Normalize a byte-count or time value to a plain integer count.

    A plain integer is the key's canonical unit — bytes for byte counts,
    seconds for times. A string must carry one suffix from *family*'s
    table, case-sensitive. A wrong-family suffix, an unknown suffix, a
    wrong case, or a non-integer body fails startup naming the key; the
    result is at least 1.
    """
    where = f"configuration file {path}: [{section}].{key}"
    if isinstance(value, str):
        match = _SUFFIXED_COUNT_RE.fullmatch(value)
        if match is None:
            raise ConfigError(
                f"{where}: {value!r} is not a valid count — write a plain integer "
                "(the canonical unit: bytes or seconds) or a string carrying one "
                "unit suffix (bytes: k/M/G/T, time: s/m/h/d/w/y)"
            )
        body, suffix = match.groups()
        if not suffix:
            raise ConfigError(
                f"{where}: {value!r} is a quoted number — plain counts are written "
                "without quotes, or carry a unit suffix"
            )
        value = int(body) * _suffix_multiplier(where, suffix, family)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{where}: must be an integer count or a string carrying one unit suffix")
    if value < 1:
        raise ConfigError(f"{where}: {value} is out of range — at least 1")
    return value


def _suffix_multiplier(where: str, suffix: str, family: str) -> int:
    """The multiplier for *suffix* in *family*, or the refusal that names the problem."""
    own = _UNIT_FAMILIES[family]
    if suffix in own:
        return own[suffix]
    other_name = "time" if family == "bytes" else "bytes"
    other = _UNIT_FAMILIES[other_name]
    if suffix in other:
        raise ConfigError(
            f"{where}: '{suffix}' is a {other_name} suffix; {family} counts take {', '.join(own)}"
        )
    lowered = {letter.lower(): letter for letter in own}
    if suffix.lower() in lowered:
        raise ConfigError(
            f"{where}: unit suffixes are case-sensitive — use '{lowered[suffix.lower()]}' "
            f"for {family} counts, not '{suffix}'"
        )
    raise ConfigError(
        f"{where}: unknown unit suffix '{suffix}' — {family} counts take "
        f"{', '.join(own)}, not '{suffix}'"
    )


def _validate_count(path: Path, section: str, key: str, value: Any) -> int:
    """Normalize a counter value: a plain integer, at least 1.

    Counters accept plain integers only — a string, even a numeric one,
    fails startup naming the key.
    """
    where = f"configuration file {path}: [{section}].{key}"
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{where}: must be a plain integer count")
    if value < 1:
        raise ConfigError(f"{where}: {value} is out of range — at least 1")
    return value


def _validate_host(path: Path, section: dict[str, Any]) -> str:
    """Validate ``server.host``: a specific bind address only.

    Accepted: ``localhost`` and any specific IP address — IPv4 or IPv6,
    loopback or a non-loopback interface address (ADR 0037). Wildcard
    addresses are refused: the Host/Origin allowlist is derived from the
    configured address, and a wildcard has no derivable allowlist.
    Hostnames beyond ``localhost`` are refused — the key takes an address,
    not a name to resolve at bind time.
    """
    host = section["host"]
    if not isinstance(host, str):
        raise ConfigError(f"configuration file {path}: [{_SERVER_SECTION}].host must be a string")
    if "%" in host:
        # ipaddress parses scope ids, so "::1%lo" is a valid address with a
        # scope; the service binds plain address literals, and a scope id
        # makes the bind interface-specific for no benefit here.
        raise ConfigError(
            f"configuration file {path}: [{_SERVER_SECTION}].host {host!r} must not carry "
            "an IPv6 scope id; the service binds plain address literals only"
        )
    if host == "localhost":
        return host
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        raise ConfigError(
            f"configuration file {path}: [{_SERVER_SECTION}].host must be 'localhost' or a "
            f"specific IP address (loopback or an interface address); got {host!r}"
        ) from None
    if address.is_unspecified:
        raise ConfigError(
            f"configuration file {path}: [{_SERVER_SECTION}].host {host!r} is a wildcard address; "
            "the service binds a specific address only — configure 'localhost', a loopback "
            "address, or a specific interface address"
        )
    return host


def _validate_port(path: Path, section: dict[str, Any]) -> int:
    port = section["port"]
    if isinstance(port, bool) or not isinstance(port, int):
        raise ConfigError(f"configuration file {path}: [{_SERVER_SECTION}].port must be an integer")
    if not _MIN_PORT <= port <= _MAX_PORT:
        raise ConfigError(
            f"configuration file {path}: [{_SERVER_SECTION}].port {port} is out of range "
            f"({_MIN_PORT}-{_MAX_PORT})"
        )
    return port


def _validate_token(path: Path, section: dict[str, Any]) -> str:
    token = section["token"]
    if not isinstance(token, str):
        raise ConfigError(f"configuration file {path}: [{_SERVER_SECTION}].token must be a string")
    if not token.strip():
        raise ConfigError(
            f"configuration file {path}: [{_SERVER_SECTION}].token is empty; the server refuses to "
            "start without a configured credential — no default is substituted"
        )
    if token != token.strip():
        # HTTP header parsing strips surrounding whitespace, so such a
        # credential could never be presented; fail loudly instead of
        # serving an API every request is silently rejected from.
        raise ConfigError(
            f"configuration file {path}: [{_SERVER_SECTION}].token has leading or trailing "
            "whitespace; HTTP cannot carry a credential with surrounding whitespace"
        )
    # The value is used exactly as written; it is never stripped or normalised,
    # so the credential clients must present is unambiguous.
    return token


def _validate_repos_base(path: Path, section: dict[str, Any]) -> str:
    """Validate the required ``[repositories].location``.

    A non-empty string — a typo cannot silently redirect where new
    repositories land, and no default is substituted (ADR 0033).
    """
    location = section["location"]
    if not isinstance(location, str) or not location.strip():
        raise ConfigError(
            f"configuration file {path}: [{_REPOSITORIES_SECTION}].location must be a non-empty string"
        )
    return location


def _validate_protected_patterns(
    path: Path, section: dict[str, Any]
) -> tuple[re.Pattern[str], ...]:
    """Validate the required ``[protected_paths].patterns`` and compile them.

    Every entry is a case-sensitive regular expression within
    :data:`PATTERN_MAX_LENGTH`, compiled here so a pattern that cannot
    compile fails startup naming the entry, in the loader's strict style:
    a typo in a protection pattern must never silently disable the
    protection it was written for. The result is the built-in minimum
    unioned with the configured entries; configuration adds protections,
    it never removes them.
    """
    patterns: Any = section["patterns"]
    if not isinstance(patterns, list) or any(not isinstance(item, str) for item in patterns):
        raise ConfigError(
            f"configuration file {path}: [{_PROTECTED_PATHS_SECTION}].patterns "
            "must be an array of strings"
        )
    compiled: list[re.Pattern[str]] = []
    for entry in patterns:
        if not entry.strip():
            raise ConfigError(
                f"configuration file {path}: [{_PROTECTED_PATHS_SECTION}].patterns "
                "entries must be non-empty strings"
            )
        if len(entry) > PATTERN_MAX_LENGTH:
            raise ConfigError(
                f"configuration file {path}: [{_PROTECTED_PATHS_SECTION}].patterns entry "
                f"{entry!r} exceeds the {PATTERN_MAX_LENGTH}-character cap"
            )
        try:
            compiled.append(re.compile(entry))
        except re.error as exc:
            raise ConfigError(
                f"configuration file {path}: [{_PROTECTED_PATHS_SECTION}].patterns entry "
                f"{entry!r} is not a valid regular expression: {exc}"
            ) from exc
    return _BUILTIN_PROTECTED_PATTERNS + tuple(compiled)


def _validate_read_limits(path: Path, data: dict[str, Any]) -> ReadLimits:
    """Validate the required ``[read_limits]`` table.

    The four byte caps and the read timeout accept unit suffixes; the two
    line counts are plain integers. Every key is required.
    """
    section = _require_table(path, data, _READ_LIMITS_SECTION)

    def unit(key: str, family: str) -> int:
        return _validate_unit(path, _READ_LIMITS_SECTION, key, section[key], family)

    def count(key: str) -> int:
        return _validate_count(path, _READ_LIMITS_SECTION, key, section[key])

    return ReadLimits(
        range_scan_max_bytes=unit("range_scan_max_bytes", "bytes"),
        full_read_max_bytes=unit("full_read_max_bytes", "bytes"),
        line_max_bytes=unit("line_max_bytes", "bytes"),
        mountinfo_max_bytes=unit("mountinfo_max_bytes", "bytes"),
        diff_max_lines=count("diff_max_lines"),
        head_tail_lines=count("head_tail_lines"),
        read_timeout_seconds=unit("read_timeout_seconds", "time"),
    )


def _validate_search(path: Path, data: dict[str, Any]) -> SearchConfig:
    """Validate the required ``[search]`` table — four plain integer caps."""
    section = _require_table(path, data, _SEARCH_SECTION)
    return SearchConfig(
        max_stored_matches=_validate_count(
            path, _SEARCH_SECTION, "max_stored_matches", section["max_stored_matches"]
        ),
        max_stored_errors=_validate_count(
            path, _SEARCH_SECTION, "max_stored_errors", section["max_stored_errors"]
        ),
        max_match_lines_per_file=_validate_count(
            path, _SEARCH_SECTION, "max_match_lines_per_file", section["max_match_lines_per_file"]
        ),
        max_tracked_jobs=_validate_count(
            path, _SEARCH_SECTION, "max_tracked_jobs", section["max_tracked_jobs"]
        ),
    )


def _validate_fetch(path: Path, data: dict[str, Any]) -> FetchConfig:
    """Validate the required ``[fetch]`` table.

    The two byte caps accept unit suffixes; the timeout and TTL are time
    values; the redirect cap is a count. Every key is required.
    """
    section = _require_table(path, data, _FETCH_SECTION)
    return FetchConfig(
        max_bytes=_validate_unit(path, _FETCH_SECTION, "max_bytes", section["max_bytes"], "bytes"),
        timeout_seconds=_validate_unit(
            path, _FETCH_SECTION, "timeout_seconds", section["timeout_seconds"], "time"
        ),
        max_redirects=_validate_count(
            path, _FETCH_SECTION, "max_redirects", section["max_redirects"]
        ),
        cache_ttl_seconds=_validate_unit(
            path, _FETCH_SECTION, "cache_ttl_seconds", section["cache_ttl_seconds"], "time"
        ),
        cache_max_bytes=_validate_unit(
            path, _FETCH_SECTION, "cache_max_bytes", section["cache_max_bytes"], "bytes"
        ),
    )


def _validate_extraction(path: Path, data: dict[str, Any]) -> ExtractionConfig:
    """Validate the required ``[extraction]`` table.

    ``root`` is an absolute non-empty path; the byte cap accepts unit
    suffixes; the file count is a plain integer; the download timeout is
    a time value. Every key is required.
    """
    section = _require_table(path, data, _EXTRACTION_SECTION)
    root = section["root"]
    if not isinstance(root, str) or not root.strip():
        raise ConfigError(
            f"configuration file {path}: [{_EXTRACTION_SECTION}].root must be a non-empty string"
        )
    if not root.startswith("/"):
        raise ConfigError(
            f"configuration file {path}: [{_EXTRACTION_SECTION}].root {root!r} must be an "
            "absolute path — extractions are confined to one root, and a relative one "
            "depends on the daemon's working directory"
        )
    return ExtractionConfig(
        root=root,
        max_total_bytes=_validate_unit(
            path, _EXTRACTION_SECTION, "max_total_bytes", section["max_total_bytes"], "bytes"
        ),
        max_files=_validate_count(path, _EXTRACTION_SECTION, "max_files", section["max_files"]),
        download_timeout_seconds=_validate_unit(
            path,
            _EXTRACTION_SECTION,
            "download_timeout_seconds",
            section["download_timeout_seconds"],
            "time",
        ),
    )


def _validate_logging(path: Path, data: dict[str, Any]) -> str:
    """Validate the required ``[logging]`` table and return the level name.

    ``level`` is one of the five canonical names
    (:data:`mcp_gentoo.logging_setup.LOG_LEVEL_NAMES`), case-insensitive;
    the name is returned lower-cased. A mistyped level must never silently
    leave the service at the wrong verbosity.
    """
    section = _require_table(path, data, _LOGGING_SECTION)
    value: Any = section["level"]
    if not isinstance(value, str) or value.upper() not in LOG_LEVEL_NAMES:
        expected = ", ".join(sorted(name.lower() for name in LOG_LEVEL_NAMES))
        raise ConfigError(
            f"configuration file {path}: [{_LOGGING_SECTION}].level {value!r} is not a valid "
            f"log level; expected one of: {expected}"
        )
    return value.lower()


def _validate_paths(path: Path, data: dict[str, Any]) -> str:
    """Validate the required ``[paths].data`` and return the data directory.

    A non-empty absolute path — a mistyped path must never silently move
    the daemon's persistent state. The ``MCP_GENTOO_DATA_DIR`` environment
    variable is the override seam resolved at startup, not here — the file
    stays the single source of truth for the deployed value.
    """
    section = _require_table(path, data, _PATHS_SECTION)
    value: Any = section["data"]
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(
            f"configuration file {path}: [{_PATHS_SECTION}].data must be a non-empty string"
        )
    if not value.startswith("/"):
        raise ConfigError(
            f"configuration file {path}: [{_PATHS_SECTION}].data {value!r} must be an "
            "absolute path — the data directory holds persistent state, and a relative one "
            "depends on the daemon's working directory"
        )
    return value


def _validate_language(path: Path, section: dict[str, Any]) -> str:
    """Validate the required ``[news].language``.

    The same domain the news tool enforces at call time (the news spec):
    a single path component — non-empty, no ``/``, not beginning with
    ``.``. A configured language outside the domain would refuse every
    default ``read_news`` call, so the loader catches it at startup.
    """
    language: Any = section["language"]
    where = f"configuration file {path}: [{_NEWS_SECTION}].language"
    if not isinstance(language, str) or not language:
        raise ConfigError(f"{where} must be a non-empty string")
    if "/" in language:
        raise ConfigError(f"{where} {language!r} must not contain a path separator ('/')")
    if language.startswith("."):
        raise ConfigError(f"{where} {language!r} must not begin with '.'")
    return language


def _validate_timeouts(path: Path, data: dict[str, Any]) -> Timeouts:
    """Validate the required ``[timeouts]`` table — eight time values.

    Seconds, the section-level unit: plain integers or time-suffixed
    strings, all positive.
    """
    section = _require_table(path, data, _TIMEOUTS_SECTION)
    return Timeouts(
        host_info_command=_validate_unit(
            path, _TIMEOUTS_SECTION, "host_info_command", section["host_info_command"], "time"
        ),
        toolchain_activation=_validate_unit(
            path, _TIMEOUTS_SECTION, "toolchain_activation", section["toolchain_activation"], "time"
        ),
        profile_switch=_validate_unit(
            path, _TIMEOUTS_SECTION, "profile_switch", section["profile_switch"], "time"
        ),
        systemctl=_validate_unit(
            path, _TIMEOUTS_SECTION, "systemctl", section["systemctl"], "time"
        ),
        doc_convert=_validate_unit(
            path, _TIMEOUTS_SECTION, "doc_convert", section["doc_convert"], "time"
        ),
        netlink=_validate_unit(path, _TIMEOUTS_SECTION, "netlink", section["netlink"], "time"),
        vcs_probe=_validate_unit(
            path, _TIMEOUTS_SECTION, "vcs_probe", section["vcs_probe"], "time"
        ),
        catalog=_validate_unit(path, _TIMEOUTS_SECTION, "catalog", section["catalog"], "time"),
    )
