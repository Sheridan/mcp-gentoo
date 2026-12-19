"""Server construction and serving over Streamable HTTP.

Everything the authorization design pins is pinned here rather than in
configuration (design decisions 3, 7 and 8 in the ``mcp-server-base``
change):

- transport security is derived from the validated configuration —
  DNS-rebinding protection on, the Host/Origin allowlists are the loopback
  defaults plus the configured bind address (ADR 0037);
- the bind address is taken from the configuration, which the loader
  accepts only as a specific address — wildcards, scope ids, and hostnames
  are refused;
- the ``/health`` route returns a bare success status and nothing else;
- serving runs exactly one uvicorn worker, in-process, with logging
  re-pointed at stderr (uvicorn's default configuration writes access
  logs to stdout, which the stderr-only rule forbids).

The SDK's own ``server.run("streamable-http")`` is deliberately not used:
it builds its uvicorn configuration internally, with the stdout access
handler. Constructing the app with :meth:`MCPServer.streamable_http_app`
and running uvicorn here keeps the single-worker shape the design calls
for while keeping every byte of output on stderr.
"""

from __future__ import annotations

import asyncio
import copy
import logging
from typing import Any

import uvicorn
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.types import ASGIApp

from mcp_gentoo import (
    __version__,
    config_updates,
    file_search,
    file_tools,
    host_info,
    news,
    package_build_diagnostics,
    package_depclean,
    package_dependencies,
    package_documentation,
    package_env,
    package_files,
    package_history,
    package_info,
    package_install,
    package_keywords,
    package_licenses,
    package_masks,
    package_search,
    package_sets,
    package_source_extraction,
    package_uninstall,
    package_use_flags,
    portage_environment,
    profiles,
    repositories,
    session_history,
    toolchains,
    url_fetch,
    use_flags,
)
from mcp_gentoo.auth import AuthRejectionLogger, StaticTokenVerifier, build_auth_settings
from mcp_gentoo.config import ServerConfig
from mcp_gentoo.message_log import log_inbound_messages
from mcp_gentoo.shutdown_drain import DrainController, DrainServer, ShutdownDrain

logger = logging.getLogger(__name__)

MCP_PATH = "/mcp"
"""The Streamable HTTP endpoint the SDK serves and the SDK guards."""

HEALTH_PATH = "/health"
"""The unauthenticated health route. It must stay dumb (design decision 8)."""

SERVER_NAME = "mcp-gentoo"

_LOOPBACK_ALLOWED_HOSTS: tuple[str, ...] = ("127.0.0.1:*", "localhost:*", "[::1]:*")
"""The Host allowlist's base entries — the SDK's own loopback defaults."""

_LOOPBACK_ALLOWED_ORIGINS: tuple[str, ...] = (
    "http://127.0.0.1:*",
    "http://localhost:*",
    "http://[::1]:*",
)
"""The Origin allowlist's base entries — the loopback defaults with scheme."""

# The configured level is one of the five canonical names (the config loader
# validates it). uvicorn spells the top level "critical"; the taxonomy calls it
# "fatal". The other four names are identical in both vocabularies. The root
# logger always keeps the exact configured value regardless.
_UVICORN_LOG_LEVELS = {
    "fatal": "critical",
    "error": "error",
    "warning": "warning",
    "info": "info",
    "debug": "debug",
}


def _url_host(host: str) -> str:
    """Bracket an IPv6 literal so it can appear in a URL authority.

    ``::1`` is a valid bind address but ``http://::1:1337`` is not a valid
    URL; the authority form is ``http://[::1]:1337``.
    """
    return f"[{host}]" if ":" in host else host


def build_transport_security(config: ServerConfig) -> TransportSecuritySettings:
    """Derive the transport-security settings from the validated configuration.

    DNS-rebinding protection is on for every accepted bind: the loader
    refuses wildcards, scope ids, and hostnames, so the configured address
    is always a specific literal the allowlist can name (ADR 0037). The
    allowlists are the loopback defaults plus the configured bind address:
    a loopback bind keeps them unchanged, and a non-loopback bind
    additionally accepts requests whose ``Host``/``Origin`` addresses it.
    The loopback entries stay even for a non-loopback bind because the
    SSH-tunnel access pattern (client → ``localhost`` tunnel → the
    configured address) sends ``Host: 127.0.0.1:*``.

    Transport security stays a code-level decision (design decision 3):
    the allowlist is derived from the bind address, never configured
    separately — a derived value cannot contradict the bind.
    """
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[*_LOOPBACK_ALLOWED_HOSTS, f"{_url_host(config.host)}:*"],
        allowed_origins=[*_LOOPBACK_ALLOWED_ORIGINS, f"http://{_url_host(config.host)}:*"],
    )


def build_server(config: ServerConfig) -> MCPServer[None]:
    """Construct the MCP server with the authorization gate wired in.

    The token verifier and the auth settings are passed together: the SDK
    raises ``ValueError`` when either is supplied without the other, so a
    server that exists at all is a server with a gate. The ``/health``
    route is registered before the app is assembled.

    Note:
        Callers must configure logging **before** calling this. The SDK's
        constructor calls ``logging.basicConfig``, which is a no-op only
        while the root logger already carries handlers; otherwise it
        installs the SDK's own handler and level, overriding the project's
        configuration-driven setup. (The SDK's fallback handler writes to
        stderr like ours — the ordering is about level and format control.)
        ``mcp_gentoo.__main__`` calls ``setup_logging`` first; anything
        embedding this function must do the same.

    The package information tool (``add-package-info``), the five
    dependency tools (``add-package-dependencies``), the four USE-flag
    tools (``add-use-flags``), the package search tool
    (``add-package-search``), the package files tool
    (``add-package-files-tool``), the package-set tools
    (``add-package-sets``), the three keyword-configuration tools
    (``add-package-keywords``), the three USE-flag configuration tools
    (``add-use-flag-write-tools``), the environment tool
    (``add-portage-environment``), the eight repository tools
    (``add-repositories``), the eleven filesystem tools, the two
    background-search tools (``add-filesystem-tools``), the five host
    information tools (``add-host-information``), the six news tools
    (``add-news-tools``), the two toolchain tools
    (``add-toolchain-management``), the three profile tools
    (``add-profile-management``), the URL fetch tool
    (``add-url-fetch``), the source extraction tool
    (``add-source-extraction``), the two package documentation
    tools (``add-package-documentation``), the seven session-history
    tools (``add-session-history``), and the two package-history tools
    (``add-package-history``) are registered
    here, on the same server that carries the gate: registration touches
    no Portage state and no filesystem state, so a server that exists is a
    server that serves the tools — reads happen only when a call arrives.

    Args:
        config: The validated server configuration.

    Returns:
        The constructed server, with auth settings and verifier attached.
    """
    auth = build_auth_settings(
        issuer_url=f"http://{_url_host(config.host)}:{config.port}",
        resource_server_url=f"http://{_url_host(config.host)}:{config.port}{MCP_PATH}",
    )
    verifier = StaticTokenVerifier(
        expected_token=config.token,
        resource=str(auth.resource_server_url),
    )
    server: MCPServer[None] = MCPServer(
        name=SERVER_NAME,
        version=__version__,
        token_verifier=verifier,
        auth=auth,
        middleware=[log_inbound_messages],
    )
    _register_health_route(server)
    package_info.register(server)
    package_dependencies.register(server)
    use_flags.register(server)
    package_search.register(server)
    package_files.register(server)
    package_sets.register(server)
    package_keywords.register(server)
    package_masks.register(server)
    package_use_flags.register(server)
    package_licenses.register(server)
    package_env.register(server)
    portage_environment.register(server)
    profiles.register(server)
    repositories.register(server)
    file_tools.register(server)
    file_search.register(server)
    host_info.register(server)
    news.register(server)
    toolchains.register(server)
    url_fetch.register(server)
    package_source_extraction.register(server)
    package_documentation.register(server)
    package_install.register(server)
    package_uninstall.register(server)
    package_depclean.register(server)
    package_build_diagnostics.register(server)
    config_updates.register(server)
    session_history.register(server)
    package_history.register(server)
    logger.info(
        "Built server %s v%s on %s:%d (transport security: DNS-rebinding protection on)",
        SERVER_NAME,
        __version__,
        config.host,
        config.port,
    )
    return server


async def _health(_request: Request) -> Response:
    """Answer the health probe with a bare success status.

    The route is not authenticated — the SDK never guards custom routes —
    so it discloses nothing: no version, no paths, no package data
    (design decision 8). Keep the body exactly this small.
    """
    return PlainTextResponse("ok")


def _register_health_route(server: MCPServer[None]) -> None:
    """Attach the bare health route to *server*.

    The SDK's ``custom_route`` carries no return annotation, so it is
    applied imperatively rather than as a decorator: under strict mypy an
    untyped decorator would make the handler untyped.
    """
    server.custom_route(HEALTH_PATH, methods=["GET"])(_health)


def build_http_app(
    server: MCPServer[None], config: ServerConfig, drain: DrainController
) -> ASGIApp:
    """Assemble the ASGI application: MCP endpoint, health route, rejection logging, drain.

    The SDK consults its ``host`` parameter only when transport security is
    not configured; the settings derived from the validated configuration
    (:func:`build_transport_security`) are always passed here, so the bind
    address comes solely from the uvicorn configuration in :func:`serve`,
    which takes it from the same validated configuration.

    The drain middleware (ADR 0029) sits outermost, above the rejection
    logging and the SDK's auth layer: a draining server answers new ``/mcp``
    work with ``503`` without spending an auth check on it, and every other
    path — ``/health`` included — passes through untouched.

    Args:
        server: The server from :func:`build_server`.
        config: The validated server configuration; the transport-security
            allowlists are derived from it.
        drain: The controller for this serving run; :func:`serve` creates it
            and wires it into the uvicorn signal hook.

    Returns:
        The application to hand to uvicorn.
    """
    app: ASGIApp = server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        transport_security=build_transport_security(config),
    )
    return ShutdownDrain(AuthRejectionLogger(app), drain, MCP_PATH)


def _uvicorn_log_config() -> dict[str, Any]:
    """uvicorn's default logging configuration with access logs moved to stderr.

    uvicorn's default sends the ``uvicorn.access`` logger to stdout, which
    the stderr-only rule (ADR 0002) forbids. Everything else — formatters,
    logger levels, propagation — is left exactly as uvicorn ships it; only
    the access handler's stream changes. The configuration is deep-copied
    so uvicorn's module-level constant is never mutated.
    """
    log_config = copy.deepcopy(uvicorn.config.LOGGING_CONFIG)
    log_config["handlers"]["access"]["stream"] = "ext://sys.stderr"
    return log_config


def _uvicorn_log_level(log_level: str) -> str:
    """Map the configured level name onto the name uvicorn accepts.

    The configured level is already validated against the five canonical names
    by the config loader, so the lookup cannot miss in normal operation.
    """
    return _UVICORN_LOG_LEVELS[log_level.lower()]


async def serve(server: MCPServer[None], config: ServerConfig) -> None:
    """Run the server until interrupted, on exactly one worker (design decision 7).

    uvicorn's ``serve()`` captures SIGTERM/SIGINT and shuts down
    gracefully, which is what the systemd service expects. The
    :class:`~mcp_gentoo.shutdown_drain.DrainServer` subclass hooks those
    signals to start the shutdown drain (ADR 0029): the open GET SSE streams
    end at once, new ``/mcp`` work is rejected with ``503``, and uvicorn's
    graceful connection wait then covers exactly the in-flight tool calls —
    an idle server exits immediately, a busy one when its last call has
    delivered.

    Args:
        server: The server from :func:`build_server`.
        config: The validated server configuration; *config.host* and
            *config.port* are the bind address — the specific address the
            loader accepts (loopback by default, ADR 0037).
    """
    drain = DrainController()
    app = build_http_app(server, config, drain)
    uvicorn_config = uvicorn.Config(
        app,
        host=config.host,
        port=config.port,
        log_level=_uvicorn_log_level(config.log_level),
        log_config=_uvicorn_log_config(),
    )
    uvicorn_server = DrainServer(uvicorn_config, drain=drain, loop=asyncio.get_running_loop())
    await uvicorn_server.serve()
