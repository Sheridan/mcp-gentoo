"""Authorization: the static-token verifier and its supporting pieces.

The access model is binary (design decisions 1 and 2 in the
``mcp-server-base`` change): one static bearer credential, one trusted
client, full API. There are no scopes, no expiry, and no interlock on
destructive operations — a valid token grants everything, and that is an
accepted, documented risk.

Two rules govern this module:

1. The credential never appears in a log record or a return value. The
   verifier compares in constant time and hands back an
   :class:`~mcp.server.auth.provider.AccessToken` whose ``token`` field is a
   fixed marker, never the credential itself.
2. Rejections are logged with their cause. The SDK's bearer middleware stays
   silent on failure, so :class:`AuthRejectionLogger` records every ``401``
   the server emits, distinguishing a missing credential from an
   unrecognised one. It never logs the ``Authorization`` header value.
"""

from __future__ import annotations

import hmac
import logging

from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from pydantic import AnyHttpUrl
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)

#: Fixed marker stored in :attr:`AccessToken.token`. The field is required by
#: the SDK model but carries no secret: putting the presented (and therefore
#: matched) credential there would expose it in any value derived from the
#: verifier's return.
_ACCESS_TOKEN_MARKER = "static-token"

#: The principal a successful verification represents. One credential, one
#: trusted client, so the client identifier is fixed (design decision 2).
_CLIENT_ID = "mcp-gentoo"


def build_auth_settings(*, issuer_url: str, resource_server_url: str) -> AuthSettings:
    """Build the SDK's :class:`AuthSettings` for the resource-server role.

    Args:
        issuer_url: Nominally the authorization server's URL. This service
            embeds no authorization server — tokens are static and issued
            out of band — but the SDK requires the field; the server's own
            origin is the least-wrong value and is what the published
            protected-resource metadata points at.
        resource_server_url: The canonical URI of this MCP endpoint. Used for
            the protected-resource metadata and, with
            ``validate_token_resource`` enabled, as the audience every
            accepted token must declare.

    Returns:
        Auth settings with **no required scopes** (a valid token grants the
        full API) and token-resource validation set explicitly: leaving it
        unset while ``resource_server_url`` is set would emit an
        ``MCPDeprecationWarning`` on every startup.
    """
    return AuthSettings(
        issuer_url=AnyHttpUrl(issuer_url),
        resource_server_url=AnyHttpUrl(resource_server_url),
        required_scopes=None,
        validate_token_resource=True,
    )


class StaticTokenVerifier:
    """Verifies a request's bearer token against the configured credential.

    Comparison is constant-time (bytes, so any presented string is handled
    without encoding errors), so a partial match cannot be probed by timing.
    The verifier is pure: it logs nothing and its return value never contains
    the credential.

    Conforms to the SDK's
    :class:`~mcp.server.auth.provider.TokenVerifier` protocol.
    """

    def __init__(self, *, expected_token: str, resource: str) -> None:
        """
        Args:
            expected_token: The configured credential. Must not be empty or
                whitespace-only; the configuration loader rejects such values
                before the server is built, and this guard backs that up.
            resource: The RFC 8707 resource indicator reported for accepted
                tokens — the server's ``resource_server_url``, so the SDK's
                token-resource validation accepts them.

        Raises:
            ValueError: If *expected_token* is empty or whitespace-only.
        """
        if not expected_token.strip():
            raise ValueError("expected_token must not be empty")
        self._expected = expected_token.encode("utf-8")
        self._resource = resource

    async def verify_token(self, token: str) -> AccessToken | None:
        """Return access information for a matching token, else ``None``.

        Args:
            token: The bearer token from the request's ``Authorization``
                header, with the ``Bearer `` prefix already removed.

        Returns:
            An :class:`AccessToken` declaring the configured resource and no
            scopes, or ``None`` when the token does not match.
        """
        if not hmac.compare_digest(token.encode("utf-8"), self._expected):
            return None
        return AccessToken(
            token=_ACCESS_TOKEN_MARKER,
            client_id=_CLIENT_ID,
            scopes=[],
            resource=self._resource,
        )


class AuthRejectionLogger:
    """ASGI middleware that logs every ``401`` the server emits.

    The SDK's bearer middleware answers unauthenticated requests without
    logging, but the authorization spec requires rejections to be recorded
    with their cause. This wrapper watches the response status of every HTTP
    request and logs a warning for each ``401``, distinguishing:

    - *missing bearer credential*: the request carried no usable
      ``Authorization: Bearer`` header — the same classification the SDK's
      ``BearerAuthBackend`` makes;
    - *bearer credential not recognised*: a bearer token was presented and
      the verifier rejected it.

    The ``Authorization`` header value itself is never logged — only whether
    a bearer scheme was present. Transport-security rejections (``421``
    misdirected ``Host``, ``403`` foreign ``Origin``) are logged by the SDK
    and are not handled here.
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        bearer_present = _has_bearer_scheme(Headers(scope=scope))
        status: int | None = None

        async def send_and_watch(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
            await send(message)

        await self._app(scope, receive, send_and_watch)

        if status == 401:
            cause = (
                "missing bearer credential"
                if not bearer_present
                else "bearer credential not recognised"
            )
            client = scope.get("client")
            client_label = f"{client[0]}:{client[1]}" if client else "unknown"
            logger.warning(
                "Rejected unauthenticated request: %s (%s %s from %s)",
                cause,
                scope.get("method", "?"),
                scope.get("path", "?"),
                client_label,
            )


def _has_bearer_scheme(headers: Headers) -> bool:
    """Whether the request presents a usable ``Authorization: Bearer`` header.

    Mirrors the SDK's ``BearerAuthBackend`` classification, including the
    required space after the scheme, so the logged cause matches what the
    middleware actually did.
    """
    header = headers.get("authorization")
    return header is not None and header.lower().startswith("bearer ")
