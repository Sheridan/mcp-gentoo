"""Configuration loading for mcp-gentoo.

One TOML file, two known locations (design decision 11 in
`openspec/changes/archive/2026-12-08-add-project-foundation/design.md`):

- production: ``/etc/portage/mcp-gentoo.toml``, created by the administrator;
- development: ``deployment/config.example.toml``, committed, read as-is.

The supported keys are exactly ``server.host``, ``server.port`` and
``server.token`` — and nothing else. Transport security is deliberately not
configurable (design decision 3 in the ``mcp-server-base`` change); unknown
keys are rejected so a typo cannot silently disable a setting.

Startup fails loudly when the file or its credential is missing or empty.
There is no default credential and no environment-variable channel.
"""

from __future__ import annotations

import ipaddress
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PRODUCTION_CONFIG_PATH = Path("/etc/portage/mcp-gentoo.toml")
"""The configuration file the deployed service reads. Created by the administrator."""

DEVELOPMENT_CONFIG_PATH = Path("deployment/config.example.toml")
"""The committed development configuration, read as-is by ``make run``."""

_SUPPORTED_SECTION = "server"
_SUPPORTED_SERVER_KEYS = frozenset({"host", "port", "token"})
_MIN_PORT = 1
_MAX_PORT = 65535


class ConfigError(Exception):
    """The configuration file is missing, malformed, or unsafe to serve from."""


@dataclass(frozen=True, slots=True)
class ServerConfig:
    """The fully validated contents of a configuration file.

    The token is excluded from the generated ``repr`` so that no log record or
    error message that prints a config object can leak the credential.
    """

    host: str
    port: int
    token: str = field(repr=False)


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
            non-loopback bind address, or an out-of-range port.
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
    return ServerConfig(host=host, port=port, token=token)


def _extract_section(path: Path, data: Any) -> dict[str, Any]:
    """Return the ``[server]`` table, rejecting anything the loader does not know."""
    if not isinstance(data, dict):
        raise ConfigError(f"configuration file {path} must contain tables, got a bare value")
    unknown_sections = sorted(name for name in data if name != _SUPPORTED_SECTION)
    if unknown_sections:
        raise ConfigError(
            f"configuration file {path} has unknown section(s): {', '.join(unknown_sections)}; "
            f"the only supported section is [{_SUPPORTED_SECTION}]"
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
