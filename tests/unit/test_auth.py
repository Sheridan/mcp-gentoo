"""Unit tests for ``mcp_gentoo.auth`` (mcp-server-base tasks 2.1, 2.2).

Two contracts:

1. The verifier accepts only the exact configured credential, compared in
   constant time, and never exposes the credential in a return value or a
   log record.
2. ``AuthRejectionLogger`` records every 401 with its cause — missing versus
   unrecognised — without ever logging the ``Authorization`` header value.

The end-to-end rejection paths (a real server answering 401/421/403) live in
the integration suite; design decision 9 of the change is explicit that the
gate is only verified against a real server. These tests pin the pieces.
"""

from __future__ import annotations

import asyncio
import logging
import warnings
from typing import Any

import pytest
from mcp.server.auth.middleware.bearer_auth import BearerAuthBackend

from mcp_gentoo.auth import AuthRejectionLogger, StaticTokenVerifier, build_auth_settings

CREDENTIAL = "unit-test-credential"
RESOURCE = "http://127.0.0.1:1337/mcp"


def make_verifier(token: str = CREDENTIAL) -> StaticTokenVerifier:
    return StaticTokenVerifier(expected_token=token, resource=RESOURCE)


# --- task 2.1: matching, non-matching, empty, missing -----------------------


def test_matching_token_returns_access_token() -> None:
    verifier = make_verifier()
    result = asyncio.run(verifier.verify_token(CREDENTIAL))
    assert result is not None
    assert result.resource == RESOURCE
    assert result.scopes == []
    assert result.expires_at is None  # static token: no expiry, by decision


def test_non_matching_token_rejected() -> None:
    verifier = make_verifier()
    for wrong in (
        "wrong",
        CREDENTIAL[:-1],
        CREDENTIAL + "x",
        CREDENTIAL.upper(),
        "Bearer " + CREDENTIAL,
    ):
        assert asyncio.run(verifier.verify_token(wrong)) is None, wrong


def test_empty_token_rejected() -> None:
    """The ``Bearer `` (empty) case: the middleware strips the prefix and calls with ""."""
    verifier = make_verifier()
    assert asyncio.run(verifier.verify_token("")) is None


def test_missing_header_never_reaches_the_verifier() -> None:
    """A request with no ``Authorization`` header is a 401 without any verification.

    The SDK's bearer backend classifies a missing (or non-bearer) header
    itself; the verifier is only ever called with a presented token string.
    An exploding verifier proves it: if the backend called it, the test fails.
    """

    class ExplodingVerifier:
        async def verify_token(self, token: str) -> Any:
            raise AssertionError("verifier called without a bearer header")

    class ConnectionWithoutAuth:
        headers = {"content-type": "application/json"}

    backend = BearerAuthBackend(ExplodingVerifier())
    assert asyncio.run(backend.authenticate(ConnectionWithoutAuth())) is None


def test_unicode_tokens_handled_without_encoding_errors() -> None:
    """Constant-time comparison runs on bytes, so any presented string is safe."""
    verifier = make_verifier("пароль-✓")
    assert asyncio.run(verifier.verify_token("пароль-✓")) is not None
    assert asyncio.run(verifier.verify_token("пароль")) is None


def test_verifier_rejects_empty_expected_token() -> None:
    """Defense in depth: the loader rejects empty credentials first, but the
    verifier refuses to be constructed with one anyway."""
    for empty in ("", "   ", "\t\n"):
        with pytest.raises(ValueError, match="must not be empty"):
            StaticTokenVerifier(expected_token=empty, resource=RESOURCE)


# --- task 2.2: the credential is never returned or logged -------------------


def test_return_value_never_contains_the_credential() -> None:
    verifier = make_verifier()
    result = asyncio.run(verifier.verify_token(CREDENTIAL))
    assert result is not None
    # The matched token equals the credential; nothing derived from the
    # verifier's return may carry it.
    assert CREDENTIAL not in result.model_dump_json()
    assert result.token != CREDENTIAL


def test_verifier_emits_no_log_record_containing_the_credential(
    caplog: pytest.LogCaptureFixture,
) -> None:
    verifier = make_verifier()
    with caplog.at_level(logging.DEBUG):
        asyncio.run(verifier.verify_token(CREDENTIAL))  # match
        asyncio.run(verifier.verify_token("wrong"))  # mismatch
        asyncio.run(verifier.verify_token(""))  # empty
    for record in caplog.records:
        assert CREDENTIAL not in record.getMessage()
        assert all(CREDENTIAL not in repr(arg) for arg in record.args)


# --- AuthSettings construction (the settings half of task 2.3) --------------


def test_auth_settings_have_no_scopes_and_validate_resource() -> None:
    settings = build_auth_settings(issuer_url="http://127.0.0.1:1337", resource_server_url=RESOURCE)
    assert settings.required_scopes is None  # design decision 2: no scopes
    assert settings.validate_token_resource is True  # task 3.3: explicit, no deprecation warning
    assert str(settings.resource_server_url) == RESOURCE


def test_auth_settings_construction_emits_no_warning() -> None:
    """Leaving ``validate_token_resource`` unset with a resource URL set warns;
    building the settings must stay silent (task 3.3)."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        build_auth_settings(issuer_url="http://127.0.0.1:1337", resource_server_url=RESOURCE)
    assert [str(w.message) for w in caught] == []


# --- AuthRejectionLogger: every 401 logged with its cause -------------------


def make_scope(headers: list[tuple[bytes, bytes]], path: str = "/mcp") -> dict[str, Any]:
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "POST",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "scheme": "http",
        "query_string": b"",
        "headers": headers,
        "client": ("10.0.0.1", 54321),
        "server": ("127.0.0.1", 1337),
    }


def run_middleware(scope: dict[str, Any], status: int) -> None:
    """Drive ``AuthRejectionLogger`` over a fake app that answers *status*."""

    async def fake_app(_scope: dict[str, Any], receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": status, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    middleware = AuthRejectionLogger(fake_app)

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(_message: dict[str, Any]) -> None:
        pass

    asyncio.run(middleware(scope, receive, send))


def test_missing_credential_401_is_logged_with_cause(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="mcp_gentoo.auth"):
        run_middleware(make_scope(headers=[]), status=401)
    messages = [r.getMessage() for r in caplog.records]
    assert any(
        "missing bearer credential" in m and "Rejected unauthenticated request" in m
        for m in messages
    )


def test_unrecognised_credential_401_is_logged_with_cause(caplog: pytest.LogCaptureFixture) -> None:
    headers = [(b"authorization", b"Bearer super-secret-credential")]
    with caplog.at_level(logging.WARNING, logger="mcp_gentoo.auth"):
        run_middleware(make_scope(headers=headers), status=401)
    messages = [r.getMessage() for r in caplog.records]
    assert any("bearer credential not recognised" in m for m in messages)
    # The header value itself never reaches the log.
    for record in caplog.records:
        assert "super-secret-credential" not in record.getMessage()
        assert all("super-secret-credential" not in repr(arg) for arg in record.args)


def test_bare_authorization_without_scheme_counts_as_missing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Mirrors the SDK's BearerAuthBackend classification ('Bearer ' required)."""
    headers = [(b"authorization", b"Bearer")]
    with caplog.at_level(logging.WARNING, logger="mcp_gentoo.auth"):
        run_middleware(make_scope(headers=headers), status=401)
    messages = [r.getMessage() for r in caplog.records]
    assert any("missing bearer credential" in m for m in messages)


def test_success_and_other_statuses_are_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    headers = [(b"authorization", b"Bearer super-secret-credential")]
    with caplog.at_level(logging.WARNING, logger="mcp_gentoo.auth"):
        run_middleware(make_scope(headers=headers), status=200)
        run_middleware(make_scope(headers=headers), status=421)
    assert caplog.records == []


def test_non_http_scopes_pass_through(caplog: pytest.LogCaptureFixture) -> None:
    called = False

    async def fake_app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        nonlocal called
        called = True

    middleware = AuthRejectionLogger(fake_app)

    async def noop() -> None:
        await middleware({"type": "lifespan"}, None, None)

    asyncio.run(noop())
    assert called
    assert caplog.records == []
