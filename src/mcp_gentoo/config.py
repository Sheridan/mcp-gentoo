"""Configuration loading for mcp-gentoo.

One TOML file, two known locations (design decision 11 in
`openspec/changes/archive/2026-12-08-add-project-foundation/design.md`):

- production: ``/etc/portage/mcp-gentoo.toml``, created by the administrator;
- development: ``deployment/config.example.toml``, committed, read as-is.

The supported sections are ``[server]`` — ``host``, ``port`` and ``token``, all
required — and the optional ``[repositories]`` — ``location``, the base directory
new repositories are placed under, defaulting to the Portage standard
``/var/db/repos`` — plus the optional ``[protected_paths]`` — ``patterns``, an
array of case-sensitive regular expressions added to the always-active built-in
protection minimum — plus the optional ``[read_limits]`` — ``range_scan_max_bytes``,
the byte cap of ``read_file``'s range-mode scan, defaulting to 64 MiB — plus the
optional ``[fetch]`` (``add-url-fetch``) — the bounds of the ``fetch_url`` tool:
``max_bytes``, ``timeout_seconds``, ``max_redirects``, ``cache_ttl_seconds``,
and ``cache_max_bytes``, every one a positive integer count with a documented
default — plus the optional ``[extraction]`` (``add-source-extraction``) — the
bounds of the ``extract_package_source`` tool: ``root``, the absolute scratch
root extractions land under, plus ``max_total_bytes``, ``max_files``, and
``download_timeout_seconds`` — plus the optional ``[logging]`` — ``level``, one
of the five canonical names (``fatal``, ``error``, ``warning``, ``info``,
``debug``), defaulting to ``info`` — plus the optional ``[paths]``
(``add-session-history``) — ``data``, the absolute root the daemon keeps its
persistent state under (the session-history journal lives at ``<data>/history``),
defaulting to ``/var/lib/mcp-gentoo`` and overridable through the
``MCP_GENTOO_DATA_DIR`` environment variable. Nothing else is supported:
transport security is deliberately not configurable (design decision 3 in the
``mcp-server-base`` change), and unknown sections and keys are rejected so a
typo cannot silently disable a setting.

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

_SUPPORTED_SECTION = "server"
_SUPPORTED_SERVER_KEYS = frozenset({"host", "port", "token"})
_REPOS_SECTION = "repositories"
_SUPPORTED_REPOS_KEYS = frozenset({"location"})
_PROTECTED_PATHS_SECTION = "protected_paths"
_SUPPORTED_PROTECTED_PATHS_KEYS = frozenset({"patterns"})
_READ_LIMITS_SECTION = "read_limits"
_SUPPORTED_READ_LIMITS_KEYS = frozenset({"range_scan_max_bytes"})
_FETCH_SECTION = "fetch"
_SUPPORTED_FETCH_KEYS = frozenset(
    {
        "max_bytes",
        "timeout_seconds",
        "max_redirects",
        "cache_ttl_seconds",
        "cache_max_bytes",
    }
)
_EXTRACTION_SECTION = "extraction"
_SUPPORTED_EXTRACTION_KEYS = frozenset(
    {"root", "max_total_bytes", "max_files", "download_timeout_seconds"}
)
_LOGGING_SECTION = "logging"
_SUPPORTED_LOGGING_KEYS = frozenset({"level"})
_PATHS_SECTION = "paths"
_SUPPORTED_PATHS_KEYS = frozenset({"data"})
_SUPPORTED_SECTIONS = (
    _SUPPORTED_SECTION,
    _REPOS_SECTION,
    _PROTECTED_PATHS_SECTION,
    _READ_LIMITS_SECTION,
    _FETCH_SECTION,
    _EXTRACTION_SECTION,
    _LOGGING_SECTION,
    _PATHS_SECTION,
)
_MIN_PORT = 1
_MAX_PORT = 65535

DEFAULT_LOG_LEVEL = "info"
"""The log level when ``[logging]`` is absent or carries no ``level`` key.

Also the startup bootstrap level: ``setup_logging`` runs at this level before
the configuration is read, so a configuration error is still reported, then
runs again at the configured level.
"""

DEFAULT_REPOS_BASE = "/var/db/repos"
"""The Portage-standard base directory new repositories are placed under.

The ``[repositories]`` location override is optional; when absent this is the
base, and a new repository named ``x`` lands at ``<base>/x``.
"""

DEFAULT_RANGE_SCAN_MAX_BYTES = 64 * 1024 * 1024
"""The range-mode scan cap when ``[read_limits]`` is absent or partial.

The cap bounds how far ``read_file``'s range mode scans forward to locate
``start_line``; a range start beyond it refuses ``file_too_large``. Counting
newlines is C-speed, so the default is generous next to the full-read limit
(design decision 14 of ``add-filesystem-tools``).
"""

DEFAULT_FETCH_MAX_BYTES = 4 * 1024 * 1024
"""The ``fetch_url`` transfer cap when ``[fetch]`` is absent or partial.

Counted on decoded bytes as they are read, before any conversion: a response
past the cap aborts with ``too_large`` rather than growing memory or context
(design decision 6 of ``add-url-fetch``).
"""

DEFAULT_FETCH_TIMEOUT_SECONDS = 15
"""The per-operation socket timeout of ``fetch_url`` when ``[fetch]`` is absent."""

DEFAULT_FETCH_MAX_REDIRECTS = 10
"""The redirect hop cap of ``fetch_url`` when ``[fetch]`` is absent.

Every hop re-checks the scheme allowlist; a chain past the cap refuses
``too_many_redirects`` (design decision 1 of ``add-url-fetch``).
"""

DEFAULT_FETCH_CACHE_TTL_SECONDS = 300
"""The freshness bound of the ``fetch_url`` in-memory cache when ``[fetch]``
is absent. An entry older than this is refetched, never served stale."""

DEFAULT_FETCH_CACHE_MAX_BYTES = 32 * 1024 * 1024
"""The total-size bound of the ``fetch_url`` in-memory cache when ``[fetch]``
is absent; over it the least recently used entries are evicted."""

DEFAULT_EXTRACTION_ROOT = "/tmp/mcp-gentoo"
"""The scratch root ``extract_package_source`` unpacks under when ``[extraction]``
is absent. ``/tmp`` is cleared on reboot, so the cleanup policy is free —
the tool reports the obligation instead of tracking state (design decision 4
of ``add-source-extraction``)."""

DEFAULT_EXTRACTION_MAX_TOTAL_BYTES = 512 * 1024 * 1024
"""The per-call extracted-bytes cap default: 512 MiB."""

DEFAULT_EXTRACTION_MAX_FILES = 20000
"""The per-call extracted-file-count cap default."""

DEFAULT_EXTRACTION_DOWNLOAD_TIMEOUT_SECONDS = 300
"""The per-version ``emerge --fetchonly`` timeout default: 300 s."""

DEFAULT_DATA_DIR = "/var/lib/mcp-gentoo"
"""The data directory the daemon keeps its persistent state under.

The session-history journal lives at ``<data>/history``
(add-session-history); the directory is created at startup when absent.
``MCP_GENTOO_DATA_DIR`` overrides the configured value — the test-isolation
seam that mirrors ``MCP_GENTOO_SYNC_PID_FILE``.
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


class ConfigError(Exception):
    """The configuration file is missing, malformed, or unsafe to serve from."""


@dataclass(frozen=True, slots=True)
class FetchConfig:
    """The bounds of the ``fetch_url`` tool — the validated ``[fetch]`` table.

    Every field is a positive integer count with the documented default; the
    entry point bridges the whole object into :mod:`mcp_gentoo.url_fetch` at
    startup, the way ``range_scan_max_bytes`` is bridged into the file tools.
    """

    max_bytes: int = DEFAULT_FETCH_MAX_BYTES
    timeout_seconds: int = DEFAULT_FETCH_TIMEOUT_SECONDS
    max_redirects: int = DEFAULT_FETCH_MAX_REDIRECTS
    cache_ttl_seconds: int = DEFAULT_FETCH_CACHE_TTL_SECONDS
    cache_max_bytes: int = DEFAULT_FETCH_CACHE_MAX_BYTES


DEFAULT_FETCH_CONFIG = FetchConfig()
"""The configuration a server runs with when ``[fetch]`` is absent or partial."""


@dataclass(frozen=True, slots=True)
class ExtractionConfig:
    """The bounds of the ``extract_package_source`` tool — the validated
    ``[extraction]`` table.

    ``root`` is the absolute scratch root extractions land under; the
    three numeric bounds are positive integer counts. The entry point
    bridges the object into the tool at startup, the way ``FetchConfig``
    is bridged into the fetch tool.
    """

    root: str = DEFAULT_EXTRACTION_ROOT
    max_total_bytes: int = DEFAULT_EXTRACTION_MAX_TOTAL_BYTES
    max_files: int = DEFAULT_EXTRACTION_MAX_FILES
    download_timeout_seconds: int = DEFAULT_EXTRACTION_DOWNLOAD_TIMEOUT_SECONDS


DEFAULT_EXTRACTION_CONFIG = ExtractionConfig()
"""The configuration a server runs with when ``[extraction]`` is absent or partial."""


@dataclass(frozen=True, slots=True)
class ServerConfig:
    """The fully validated contents of a configuration file.

    The token is excluded from the generated ``repr`` so that no log record or
    error message that prints a config object can leak the credential.
    ``repos_base`` is the base directory new repositories are placed under; the
    entry point bridges it to the environment so the repository tools read it
    the same way they read their other settings. ``protected_patterns`` is the
    compiled protected-path set: the built-in minimum unioned with the
    ``[protected_paths]`` entries, in that order. ``range_scan_max_bytes`` is
    the byte cap of ``read_file``'s range-mode scan — the ``[read_limits]``
    value or :data:`DEFAULT_RANGE_SCAN_MAX_BYTES`; the entry point bridges it
    into the file tools at startup. ``fetch`` carries the ``fetch_url``
    bounds — the ``[fetch]`` table or :data:`DEFAULT_FETCH_CONFIG`, and
    ``extraction`` carries the ``extract_package_source`` bounds — the
    ``[extraction]`` table or :data:`DEFAULT_EXTRACTION_CONFIG`. ``log_level``
    is the ``[logging]`` level name (one of the five canonical names, lower-
    cased), defaulting to :data:`DEFAULT_LOG_LEVEL`. ``data_dir`` is the
    ``[paths]`` root the daemon keeps its persistent state under — the
    ``[paths]`` value or :data:`DEFAULT_DATA_DIR`; the entry point resolves it
    (with the ``MCP_GENTOO_DATA_DIR`` override) and bridges it into the
    session journal at startup.
    """

    host: str
    port: int
    token: str = field(repr=False)
    repos_base: str = DEFAULT_REPOS_BASE
    protected_patterns: tuple[re.Pattern[str], ...] = _BUILTIN_PROTECTED_PATTERNS
    range_scan_max_bytes: int = DEFAULT_RANGE_SCAN_MAX_BYTES
    fetch: FetchConfig = DEFAULT_FETCH_CONFIG
    extraction: ExtractionConfig = DEFAULT_EXTRACTION_CONFIG
    log_level: str = DEFAULT_LOG_LEVEL
    data_dir: str = DEFAULT_DATA_DIR


def load_config(path: Path) -> ServerConfig:
    """Read and validate the configuration file at *path*.

    Args:
        path: File to read. The caller decides which location applies; this
            function substitutes nothing.

    Returns:
        The validated :class:`ServerConfig`.

    Raises:
        ConfigError: If the file is missing or unreadable, is not valid TOML,
            carries keys outside the supported set, or holds a value the
            server must not start with — including an empty credential, a
            non-loopback bind address, an out-of-range port, or a protected-path
            pattern that cannot compile.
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

    section = _extract_section(path, data)
    host = _validate_host(path, section)
    port = _validate_port(path, section)
    token = _validate_token(path, section)
    repos_base = _validate_repos_base(path, data.get(_REPOS_SECTION))
    protected_patterns = _validate_protected_patterns(path, data.get(_PROTECTED_PATHS_SECTION))
    range_scan_max_bytes = _validate_read_limits(path, data.get(_READ_LIMITS_SECTION))
    fetch = _validate_fetch(path, data.get(_FETCH_SECTION))
    extraction = _validate_extraction(path, data.get(_EXTRACTION_SECTION))
    log_level = _validate_logging(path, data.get(_LOGGING_SECTION))
    data_dir = _validate_paths(path, data.get(_PATHS_SECTION))
    return ServerConfig(
        host=host,
        port=port,
        token=token,
        repos_base=repos_base,
        protected_patterns=protected_patterns,
        range_scan_max_bytes=range_scan_max_bytes,
        fetch=fetch,
        extraction=extraction,
        log_level=log_level,
        data_dir=data_dir,
    )


def _extract_section(path: Path, data: Any) -> dict[str, Any]:
    """Return the ``[server]`` table, rejecting anything the loader does not know."""
    if not isinstance(data, dict):
        raise ConfigError(f"configuration file {path} must contain tables, got a bare value")
    unknown_sections = sorted(name for name in data if name not in _SUPPORTED_SECTIONS)
    if unknown_sections:
        raise ConfigError(
            f"configuration file {path} has unknown section(s): {', '.join(unknown_sections)}; "
            f"the supported sections are [{_SUPPORTED_SECTION}], [{_REPOS_SECTION}], "
            f"[{_PROTECTED_PATHS_SECTION}], [{_READ_LIMITS_SECTION}], [{_FETCH_SECTION}], "
            f"[{_EXTRACTION_SECTION}], [{_LOGGING_SECTION}] and [{_PATHS_SECTION}]"
        )
    section = data.get(_SUPPORTED_SECTION)
    if section is None:
        raise ConfigError(f"configuration file {path} has no [{_SUPPORTED_SECTION}] section")
    if not isinstance(section, dict):
        raise ConfigError(f"configuration file {path}: [{_SUPPORTED_SECTION}] must be a table")
    return section


def _require_key(path: Path, section: dict[str, Any], key: str) -> Any:
    unknown_keys = sorted(name for name in section if name not in _SUPPORTED_SERVER_KEYS)
    if unknown_keys:
        raise ConfigError(
            f"configuration file {path} has unknown [{_SUPPORTED_SECTION}] key(s): {', '.join(unknown_keys)}; "
            f"the supported keys are {', '.join(sorted(_SUPPORTED_SERVER_KEYS))}"
        )
    if key not in section:
        raise ConfigError(f"configuration file {path} is missing {_SUPPORTED_SECTION}.{key}")
    return section[key]


def _validate_host(path: Path, section: dict[str, Any]) -> str:
    """Validate ``server.host``: the service listens on loopback addresses only.

    Wildcard addresses are rejected outright: binding to one would silently
    expose the API to the network, which the authorization spec forbids
    (design decision 3 in the ``mcp-server-base`` change).
    """
    host = _require_key(path, section, "host")
    if not isinstance(host, str):
        raise ConfigError(f"configuration file {path}: {_SUPPORTED_SECTION}.host must be a string")
    if "%" in host:
        # ipaddress parses scope ids, so "::1%lo" passes is_loopback; the
        # service binds plain loopback addresses, and a scope id makes the
        # bind interface-specific for no benefit here.
        raise ConfigError(
            f"configuration file {path}: {_SUPPORTED_SECTION}.host {host!r} must not carry "
            "an IPv6 scope id; the service binds plain loopback addresses only"
        )
    if host == "localhost":
        return host
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        raise ConfigError(
            f"configuration file {path}: {_SUPPORTED_SECTION}.host must address the local machine "
            f"(a loopback address); got {host!r}"
        ) from None
    if not address.is_loopback:
        raise ConfigError(
            f"configuration file {path}: {_SUPPORTED_SECTION}.host {host!r} is not a loopback address; "
            "the service listens on loopback only — wildcard addresses such as 0.0.0.0 are rejected"
        )
    return host


def _validate_port(path: Path, section: dict[str, Any]) -> int:
    port = _require_key(path, section, "port")
    if isinstance(port, bool) or not isinstance(port, int):
        raise ConfigError(
            f"configuration file {path}: {_SUPPORTED_SECTION}.port must be an integer"
        )
    if not _MIN_PORT <= port <= _MAX_PORT:
        raise ConfigError(
            f"configuration file {path}: {_SUPPORTED_SECTION}.port {port} is out of range "
            f"({_MIN_PORT}-{_MAX_PORT})"
        )
    return port


def _validate_token(path: Path, section: dict[str, Any]) -> str:
    token = _require_key(path, section, "token")
    if not isinstance(token, str):
        raise ConfigError(f"configuration file {path}: {_SUPPORTED_SECTION}.token must be a string")
    if not token.strip():
        raise ConfigError(
            f"configuration file {path}: {_SUPPORTED_SECTION}.token is empty; the server refuses to "
            "start without a configured credential — no default is substituted"
        )
    if token != token.strip():
        # HTTP header parsing strips surrounding whitespace, so such a
        # credential could never be presented; fail loudly instead of
        # serving an API every request is silently rejected from.
        raise ConfigError(
            f"configuration file {path}: {_SUPPORTED_SECTION}.token has leading or trailing "
            "whitespace; HTTP cannot carry a credential with surrounding whitespace"
        )
    # The value is used exactly as written; it is never stripped or normalised,
    # so the credential clients must present is unambiguous.
    return token


def _validate_repos_base(path: Path, section: Any) -> str:
    """Validate the optional ``[repositories]`` table and return the base directory.

    An absent section yields :data:`DEFAULT_REPOS_BASE`. A present section may
    carry only ``location`` — a non-empty string — and an unknown key or a bad
    type is a startup failure, so a typo cannot silently redirect where new
    repositories land.
    """
    if section is None:
        return DEFAULT_REPOS_BASE
    if not isinstance(section, dict):
        raise ConfigError(f"configuration file {path}: [{_REPOS_SECTION}] must be a table")
    unknown_keys = sorted(name for name in section if name not in _SUPPORTED_REPOS_KEYS)
    if unknown_keys:
        raise ConfigError(
            f"configuration file {path} has unknown [{_REPOS_SECTION}] key(s): "
            f"{', '.join(unknown_keys)}; the supported keys are {sorted(_SUPPORTED_REPOS_KEYS)}"
        )
    location = section.get("location", DEFAULT_REPOS_BASE)
    if not isinstance(location, str) or not location.strip():
        raise ConfigError(
            f"configuration file {path}: [{_REPOS_SECTION}].location must be a non-empty string"
        )
    return location


def _validate_protected_patterns(path: Path, section: Any) -> tuple[re.Pattern[str], ...]:
    """Validate the optional ``[protected_paths]`` table and return the compiled set.

    An absent section yields the built-in minimum, compiled once as
    :data:`_BUILTIN_PROTECTED_PATTERNS`. A present section may carry only
    ``patterns`` — an array of non-empty strings within
    :data:`PATTERN_MAX_LENGTH`, each a case-sensitive regular expression.
    Every entry is compiled here so a pattern that cannot compile fails
    startup naming the entry, in the loader's strict style: a typo in a
    protection pattern must never silently disable the protection it was
    written for. The result is the built-in minimum unioned with the
    configured entries; configuration adds protections, it never removes them.
    """
    if section is None:
        return _BUILTIN_PROTECTED_PATTERNS
    if not isinstance(section, dict):
        raise ConfigError(
            f"configuration file {path}: [{_PROTECTED_PATHS_SECTION}] must be a table"
        )
    unknown_keys = sorted(name for name in section if name not in _SUPPORTED_PROTECTED_PATHS_KEYS)
    if unknown_keys:
        raise ConfigError(
            f"configuration file {path} has unknown [{_PROTECTED_PATHS_SECTION}] key(s): "
            f"{', '.join(unknown_keys)}; the supported keys are {sorted(_SUPPORTED_PROTECTED_PATHS_KEYS)}"
        )
    patterns: Any = section.get("patterns", [])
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


def _validate_read_limits(path: Path, section: Any) -> int:
    """Validate the optional ``[read_limits]`` table and return the scan cap.

    An absent section yields :data:`DEFAULT_RANGE_SCAN_MAX_BYTES`. A present
    section may carry only ``range_scan_max_bytes`` — an integer count of
    bytes, at least 1 — and an unknown key, a wrong type, or a non-positive
    value is a startup failure, in the loader's strict style: a mistyped cap
    must never silently change how far a range scan reaches.
    """
    if section is None:
        return DEFAULT_RANGE_SCAN_MAX_BYTES
    if not isinstance(section, dict):
        raise ConfigError(f"configuration file {path}: [{_READ_LIMITS_SECTION}] must be a table")
    unknown_keys = sorted(name for name in section if name not in _SUPPORTED_READ_LIMITS_KEYS)
    if unknown_keys:
        raise ConfigError(
            f"configuration file {path} has unknown [{_READ_LIMITS_SECTION}] key(s): "
            f"{', '.join(unknown_keys)}; the supported keys are "
            f"{sorted(_SUPPORTED_READ_LIMITS_KEYS)}"
        )
    value: Any = section.get("range_scan_max_bytes", DEFAULT_RANGE_SCAN_MAX_BYTES)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(
            f"configuration file {path}: [{_READ_LIMITS_SECTION}].range_scan_max_bytes "
            "must be an integer count of bytes"
        )
    if value < 1:
        raise ConfigError(
            f"configuration file {path}: [{_READ_LIMITS_SECTION}].range_scan_max_bytes "
            f"{value} is out of range — at least 1 byte"
        )
    return value


def _validate_fetch(path: Path, section: Any) -> FetchConfig:
    """Validate the optional ``[fetch]`` table and return the tool bounds.

    An absent section yields :data:`DEFAULT_FETCH_CONFIG`. A present section
    may carry only the five documented keys — each an integer count of bytes,
    seconds, or hops, at least 1 — and an unknown key, a wrong type, or a
    non-positive value is a startup failure, in the loader's strict style: a
    mistyped bound must never silently change how far a fetch reaches or how
    much the cache holds.
    """
    if section is None:
        return DEFAULT_FETCH_CONFIG
    if not isinstance(section, dict):
        raise ConfigError(f"configuration file {path}: [{_FETCH_SECTION}] must be a table")
    unknown_keys = sorted(name for name in section if name not in _SUPPORTED_FETCH_KEYS)
    if unknown_keys:
        raise ConfigError(
            f"configuration file {path} has unknown [{_FETCH_SECTION}] key(s): "
            f"{', '.join(unknown_keys)}; the supported keys are "
            f"{sorted(_SUPPORTED_FETCH_KEYS)}"
        )
    defaults = DEFAULT_FETCH_CONFIG
    values = {
        "max_bytes": section.get("max_bytes", defaults.max_bytes),
        "timeout_seconds": section.get("timeout_seconds", defaults.timeout_seconds),
        "max_redirects": section.get("max_redirects", defaults.max_redirects),
        "cache_ttl_seconds": section.get("cache_ttl_seconds", defaults.cache_ttl_seconds),
        "cache_max_bytes": section.get("cache_max_bytes", defaults.cache_max_bytes),
    }
    for key, value in values.items():
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(
                f"configuration file {path}: [{_FETCH_SECTION}].{key} must be an integer count"
            )
        if value < 1:
            raise ConfigError(
                f"configuration file {path}: [{_FETCH_SECTION}].{key} {value} is out of range "
                "— at least 1"
            )
    return FetchConfig(**values)


def _validate_extraction(path: Path, section: Any) -> ExtractionConfig:
    """Validate the optional ``[extraction]`` table and return the tool bounds.

    An absent section yields :data:`DEFAULT_EXTRACTION_CONFIG`. A present
    section may carry only the four documented keys — ``root``, an
    absolute non-empty path, and three positive integer counts — and an
    unknown key, a wrong type, or an out-of-range value is a startup
    failure, in the loader's strict style: a mistyped bound must never
    silently change where extractions land or how far they reach.
    """
    if section is None:
        return DEFAULT_EXTRACTION_CONFIG
    if not isinstance(section, dict):
        raise ConfigError(f"configuration file {path}: [{_EXTRACTION_SECTION}] must be a table")
    unknown_keys = sorted(name for name in section if name not in _SUPPORTED_EXTRACTION_KEYS)
    if unknown_keys:
        raise ConfigError(
            f"configuration file {path} has unknown [{_EXTRACTION_SECTION}] key(s): "
            f"{', '.join(unknown_keys)}; the supported keys are "
            f"{sorted(_SUPPORTED_EXTRACTION_KEYS)}"
        )
    defaults = DEFAULT_EXTRACTION_CONFIG
    root = section.get("root", defaults.root)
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
    values = {
        "max_total_bytes": section.get("max_total_bytes", defaults.max_total_bytes),
        "max_files": section.get("max_files", defaults.max_files),
        "download_timeout_seconds": section.get(
            "download_timeout_seconds", defaults.download_timeout_seconds
        ),
    }
    for key, value in values.items():
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(
                f"configuration file {path}: [{_EXTRACTION_SECTION}].{key} must be an integer count"
            )
        if value < 1:
            raise ConfigError(
                f"configuration file {path}: [{_EXTRACTION_SECTION}].{key} {value} is out of "
                "range — at least 1"
            )
    return ExtractionConfig(root=root, **values)


def _validate_logging(path: Path, section: Any) -> str:
    """Validate the optional ``[logging]`` table and return the level name.

    An absent section yields :data:`DEFAULT_LOG_LEVEL`. A present section may
    carry only ``level`` — one of the five canonical names
    (:data:`mcp_gentoo.logging_setup.LOG_LEVEL_NAMES`), case-insensitive — and
    an unknown key, a wrong type, or a name outside the five is a startup
    failure, in the loader's strict style: a mistyped level must never silently
    leave the service at the wrong verbosity. The name is returned lower-cased.
    """
    if section is None:
        return DEFAULT_LOG_LEVEL
    if not isinstance(section, dict):
        raise ConfigError(f"configuration file {path}: [{_LOGGING_SECTION}] must be a table")
    unknown_keys = sorted(name for name in section if name not in _SUPPORTED_LOGGING_KEYS)
    if unknown_keys:
        raise ConfigError(
            f"configuration file {path} has unknown [{_LOGGING_SECTION}] key(s): "
            f"{', '.join(unknown_keys)}; the supported keys are "
            f"{sorted(_SUPPORTED_LOGGING_KEYS)}"
        )
    value: Any = section.get("level", DEFAULT_LOG_LEVEL)
    if not isinstance(value, str) or value.upper() not in LOG_LEVEL_NAMES:
        expected = ", ".join(sorted(name.lower() for name in LOG_LEVEL_NAMES))
        raise ConfigError(
            f"configuration file {path}: [{_LOGGING_SECTION}].level {value!r} is not a valid "
            f"log level; expected one of: {expected}"
        )
    return value.lower()


def _validate_paths(path: Path, section: Any) -> str:
    """Validate the optional ``[paths]`` table and return the data directory.

    An absent section yields :data:`DEFAULT_DATA_DIR`. A present section may
    carry only ``data`` — a non-empty absolute path — and an unknown key, a
    wrong type, or a relative value is a startup failure, in the loader's
    strict style: a mistyped path must never silently move the daemon's
    persistent state. The ``MCP_GENTOO_DATA_DIR`` environment variable is the
    override seam resolved at startup, not here — the file stays the single
    source of truth for the deployed value.
    """
    if section is None:
        return DEFAULT_DATA_DIR
    if not isinstance(section, dict):
        raise ConfigError(f"configuration file {path}: [{_PATHS_SECTION}] must be a table")
    unknown_keys = sorted(name for name in section if name not in _SUPPORTED_PATHS_KEYS)
    if unknown_keys:
        raise ConfigError(
            f"configuration file {path} has unknown [{_PATHS_SECTION}] key(s): "
            f"{', '.join(unknown_keys)}; the supported keys are {sorted(_SUPPORTED_PATHS_KEYS)}"
        )
    value: Any = section.get("data", DEFAULT_DATA_DIR)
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
