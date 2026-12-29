"""Server construction and serving over Streamable HTTP.

Everything the authorization design pins is pinned here rather than in
configuration (design decisions 3, 7 and 8 in the ``mcp-server-base``
change):

- transport security is derived from the validated configuration and
  splits by bind kind (ADR 0038): a specific-address bind keeps DNS-
  rebinding protection on with the Host/Origin allowlists of the loopback
  defaults plus the configured address (ADR 0037); wildcard and interface
  binds run without the Host/Origin filter and the bearer-token gate
  stands alone;
- the bind address is taken from the configuration as a bind plan —
  ``localhost``, a specific address, ``all``, ``0.0.0.0``, ``::``, or an
  interface name; scope ids and hostnames that name no interface are
  refused;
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
import socket
from dataclasses import dataclass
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
    shutdown_interrupt,
    toolchains,
    url_fetch,
    use_flags,
)
from mcp_gentoo.auth import AuthRejectionLogger, StaticTokenVerifier, build_auth_settings
from mcp_gentoo.bind_plan import BindPlan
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

    The posture splits by bind kind (design decision 4 of the
    ``wildcard-bind-addresses`` change, ADR 0038):

    - ``single`` — ADR 0037's mechanism, unchanged: DNS-rebinding
      protection on, the allowlists the loopback defaults plus the
      configured bind address. A loopback bind keeps the defaults
      unchanged, and a non-loopback bind additionally accepts requests
      whose ``Host``/``Origin`` addresses it. The loopback entries stay
      even for a non-loopback bind because the SSH-tunnel access pattern
      (client → ``localhost`` tunnel → the configured address) sends
      ``Host: 127.0.0.1:*``.
    - ``all``, ``0.0.0.0``, ``::``, and interface binds — no literal names
      the allowlist, so DNS-rebinding protection is off and the
      bearer-token gate stands alone as the sole access control. The
      switch disables exactly the Host/Origin checks: the SDK runs the
      POST Content-Type check before the gate, and the body-size limit
      and the token gate are separate layers (verified against the
      installed SDK).

    Transport security stays a code-level decision (design decision 3):
    the allowlist is derived from the bind address, never configured
    separately — a derived value cannot contradict the bind.
    """
    plan = config.bind_plan
    if plan.kind != "single":
        return TransportSecuritySettings(enable_dns_rebinding_protection=False)
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[*_LOOPBACK_ALLOWED_HOSTS, f"{_url_host(plan.host)}:*"],
        allowed_origins=[*_LOOPBACK_ALLOWED_ORIGINS, f"http://{_url_host(plan.host)}:*"],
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
        "Built server %s v%s on %s:%d (transport security: %s)",
        SERVER_NAME,
        __version__,
        config.host,
        config.port,
        "DNS-rebinding protection on"
        if config.bind_plan.kind == "single"
        else f"Host/Origin filtering off ({config.bind_plan.kind} bind)",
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


class BindError(Exception):
    """The bind plan could not be turned into listening sockets.

    Startup aborts with this error naming the configured value and the
    reason: a wildcard or interface bind that cannot be bound fails
    loudly, never falls back to a narrower family silently (design
    decision 2 of the ``wildcard-bind-addresses`` change).
    """


@dataclass(frozen=True, slots=True)
class SocketSpec:
    """One listening socket the bind plan names: family, address, V6ONLY.

    ``v6only`` is meaningful for ``AF_INET6`` only: it pins the socket to
    IPv6, so a ``::``-family bind never silently merges into the dual-stack
    posture (Linux defaults ``bindv6only`` to 0).
    """

    family: int
    address: str
    v6only: bool


def bind_socket_specs(plan: BindPlan) -> tuple[SocketSpec, ...]:
    """The listening sockets the bind plan names, as pure specs.

    ``single`` yields none — uvicorn binds that address itself from the
    host string, the unchanged path with zero behavioral delta. The
    wildcard kinds are fixed literals (``0.0.0.0`` / ``::``); the
    interface kind yields one socket per enumerated address, IPv4 and IPv6
    alike. Binding several sockets on the same port across different
    addresses needs no ``SO_REUSEPORT`` inside one process (design
    decision 2).
    """
    if plan.kind == "single":
        return ()
    if plan.kind == "v4-wildcard":
        return (SocketSpec(socket.AF_INET, "0.0.0.0", False),)
    if plan.kind == "v6-wildcard":
        return (SocketSpec(socket.AF_INET6, "::", True),)
    if plan.kind == "dual":
        return (
            SocketSpec(socket.AF_INET, "0.0.0.0", False),
            SocketSpec(socket.AF_INET6, "::", True),
        )
    return tuple(
        SocketSpec(
            socket.AF_INET if ":" not in address else socket.AF_INET6,
            address,
            ":" in address,
        )
        for address in plan.addresses
    )


def create_bind_sockets(plan: BindPlan, port: int) -> list[socket.socket]:
    """Create and bind the listening sockets the bind plan names.

    The sockets are bound but not listening — uvicorn's startup calls
    ``listen`` on each with its own backlog. ``SO_REUSEADDR`` matches what
    uvicorn sets on the sockets it binds itself. On any failure the
    already-created sockets are closed and :class:`BindError` names the
    configured value and the reason — no silent family fallback.

    Args:
        plan: The validated bind plan from the configuration.
        port: The TCP port every socket binds.

    Returns:
        The bound sockets, in plan order, ready for
        ``Server.serve(sockets=[...])``.

    Raises:
        BindError: A socket could not be created or bound.
    """
    sockets: list[socket.socket] = []
    for spec in bind_socket_specs(plan):
        try:
            sock = socket.socket(spec.family, socket.SOCK_STREAM)
            sockets.append(sock)
            if spec.v6only:
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((spec.address, port))
        except OSError as exc:
            for created in sockets:
                created.close()
            raise BindError(
                f"cannot bind [server].host = {plan.host!r} at {spec.address}:{port}: {exc}"
            ) from exc
    return sockets


async def serve(server: MCPServer[None], config: ServerConfig) -> None:
    """Run the server until interrupted, on exactly one worker (design decision 7).

    The bind plan drives socket creation (design decision 2 of the
    ``wildcard-bind-addresses`` change):

    - ``single`` — unchanged: the host string goes to ``uvicorn.Config``
      and uvicorn binds it; zero behavioral delta for existing deployments.
    - wildcard and interface kinds — the process creates the sockets
      itself (:func:`create_bind_sockets`) and hands them to uvicorn via
      ``Server.serve(sockets=[...])``, the blessed multi-socket path. A
      socket-creation failure aborts startup with :class:`BindError` —
      no silent family fallback.

    uvicorn's ``serve()`` captures SIGTERM/SIGINT and shuts down
    gracefully, which is what the systemd service expects. The
    :class:`~mcp_gentoo.shutdown_drain.DrainServer` subclass hooks those
    signals to start the shutdown drain (ADR 0029): the open GET SSE streams
    end at once, new ``/mcp`` work is rejected with ``503``, and uvicorn's
    graceful connection wait then covers exactly the in-flight tool calls —
    an idle server exits immediately, a busy one when its last call has
    delivered.

    The same server carries the shutdown interrupt (ADR 0039): its
    ``shutdown()`` awaits :func:`~mcp_gentoo.shutdown_interrupt.interrupt_active_runs`
    before delegating to uvicorn — a tracked run is finalized with the
    ``interrupted`` result, its pointer written, and its process group killed
    (bounded, off the loop) before the connection wait runs.

    Args:
        server: The server from :func:`build_server`.
        config: The validated server configuration; the bind plan and
            *config.port* are the listening selection — a specific address
            (loopback by default, ADR 0037) or a wildcard/interface bind
            (ADR 0038).
    """
    drain = DrainController()
    app = build_http_app(server, config, drain)
    plan = config.bind_plan
    sockets: list[socket.socket] | None = None
    if plan.kind != "single":
        sockets = create_bind_sockets(plan, config.port)
        # uvicorn skips its own "running on" message when it is handed
        # sockets, so the serve path states what it bound.
        logger.info(
            "Listening on %s (bind %r, port %d)",
            ", ".join(
                f"[{spec.address}]" if ":" in spec.address else spec.address
                for spec in bind_socket_specs(plan)
            ),
            plan.host,
            config.port,
        )
    uvicorn_config = uvicorn.Config(
        app,
        host=config.host,
        port=config.port,
        log_level=_uvicorn_log_level(config.log_level),
        log_config=_uvicorn_log_config(),
    )
    uvicorn_server = DrainServer(
        uvicorn_config,
        drain=drain,
        loop=asyncio.get_running_loop(),
        interrupt=shutdown_interrupt.interrupt_active_runs,
    )
    await uvicorn_server.serve(sockets=sockets)
