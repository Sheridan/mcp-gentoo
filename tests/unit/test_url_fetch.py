"""Unit tests for ``mcp_gentoo.url_fetch`` (add-url-fetch tasks 2.1–5.1).

The contract under test: the response shapes and statuses of ``fetch_url``
over a local HTTP fixture — the tool talks to the network, so the network
under test is the host's own loopback. HTML conversion runs fake converter
executables on a controlled ``PATH``: no test depends on a real converter
being installed, and none depends on the real network. Async tests run
under ``anyio.run`` — the runtime the SDK hosts the handlers in (the
convention ``test_file_tools`` establishes).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import anyio
import pytest

from mcp_gentoo import url_fetch
from mcp_gentoo.config import FetchConfig


def fetch_config(**overrides: int) -> FetchConfig:
    """The shipped example's fetch bounds with *overrides* applied.

    ``FetchConfig``'s fields are all required (ADR 0033 — no code
    default is substituted), so a test exercising one bound starts from
    the complete shipped baseline and replaces only the one it cares
    about.
    """
    base = FetchConfig(
        max_bytes=4 * 1024 * 1024,
        timeout_seconds=15,
        max_redirects=10,
        cache_ttl_seconds=300,
        cache_max_bytes=32 * 1024 * 1024,
    )
    return replace(base, **overrides)


# --- the local HTTP fixture -------------------------------------------------------

Responder = Callable[[BaseHTTPRequestHandler, str], None]


@dataclass
class StubServer:
    """A loopback HTTP server that records every requested path."""

    origin: str
    requests: list[str]
    _httpd: ThreadingHTTPServer
    _thread: threading.Thread

    def stop(self) -> None:
        self._httpd.shutdown()
        self._thread.join(timeout=5)
        self._httpd.server_close()


def start_server(responder: Responder) -> StubServer:
    """Start a stub server on an ephemeral loopback port."""
    requests: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        daemon_threads = True  # a stalled responder must not hold up teardown

        def do_GET(self) -> None:  # noqa: N802 - http.server's own spelling
            requests.append(self.path)
            responder(self, self.path)

        def log_message(self, *args: Any) -> None:
            pass  # the suite stays quiet; the daemon's rule is stderr-only

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return StubServer(
        origin=f"http://127.0.0.1:{httpd.server_port}",
        requests=requests,
        _httpd=httpd,
        _thread=thread,
    )


def send_text(handler: BaseHTTPRequestHandler, body: str, content_type: str = "text/plain") -> None:
    data = body.encode("utf-8")
    handler.send_response(200)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


def send_bytes(handler: BaseHTTPRequestHandler, body: bytes, content_type: str) -> None:
    handler.send_response(200)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def send_redirect(handler: BaseHTTPRequestHandler, location: str) -> None:
    handler.send_response(302)
    handler.send_header("Location", location)
    handler.send_header("Content-Length", "0")
    handler.end_headers()


def fetch(url: str, **kwargs: Any) -> dict[str, Any]:
    return anyio.run(lambda: url_fetch.handle_fetch_url(url, **kwargs))


# --- fixtures ----------------------------------------------------------------------


@pytest.fixture(autouse=True)
def clean_state() -> Any:
    """A cold cache and the bridged fetch bounds around every test."""
    url_fetch._CACHE.clear()
    original = url_fetch.FETCH_LIMITS
    yield
    url_fetch.FETCH_LIMITS = original
    url_fetch._CACHE.clear()


def fake_converter(bindir: Path, name: str, script: str) -> None:
    """Write an executable fake converter into *bindir*."""
    path = bindir / name
    path.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def converters(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A controlled PATH holding only the fakes a test writes into it."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    monkeypatch.setenv("PATH", str(bindir))
    return bindir


# --- 2.1 URL validation and the scheme allowlist ------------------------------------


def test_file_scheme_is_refused_at_the_door() -> None:
    result = fetch("file:///etc/passwd")
    assert result["status"] == "scheme_not_allowed"
    assert "file" in result["reason"]
    assert result["content"] is None


def test_unparseable_url_is_refused_without_a_request() -> None:
    for bad in ("", "not a url", "http://"):
        result = fetch(bad)
        assert result["status"] == "invalid_url", bad
        assert result["content"] is None


def test_http_redirect_to_file_scheme_is_never_followed() -> None:
    def responder(handler: BaseHTTPRequestHandler, path: str) -> None:
        if path == "/start":
            send_redirect(handler, "file:///etc/passwd")
        else:
            send_text(handler, "SHOULD NEVER BE FETCHED")

    stub = start_server(responder)
    try:
        result = fetch(f"{stub.origin}/start")
    finally:
        stub.stop()
    assert result["status"] == "scheme_not_allowed"
    assert result["content"] is None
    assert "file" in result["reason"]


def test_every_response_carries_every_key() -> None:
    required = {
        "status",
        "reason",
        "url",
        "final_url",
        "mode",
        "content",
        "lines",
        "lines_returned",
        "more_exists",
        "line_truncated",
        "content_type",
        "size_bytes",
        "converter",
        "cached",
        "fetched_at",
        "may_require_js",
    }
    result = fetch("file:///x")
    assert required <= set(result)
    assert result["cached"] is False
    assert result["fetched_at"] is None


# --- 2.2 transport limits and failures -----------------------------------------------


def test_http_error_status_is_named_in_the_reason() -> None:
    def responder(handler: BaseHTTPRequestHandler, path: str) -> None:
        handler.send_response(404)
        handler.send_header("Content-Length", "0")
        handler.end_headers()

    stub = start_server(responder)
    try:
        result = fetch(f"{stub.origin}/missing")
    finally:
        stub.stop()
    assert result["status"] == "fetch_failed"
    assert "404" in result["reason"]


def test_redirect_loop_refuses_at_the_configured_cap() -> None:
    url_fetch.configure_fetch(fetch_config(max_redirects=3))

    def responder(handler: BaseHTTPRequestHandler, path: str) -> None:
        send_redirect(handler, "/loop")

    stub = start_server(responder)
    try:
        result = fetch(f"{stub.origin}/loop")
    finally:
        stub.stop()
    assert result["status"] == "too_many_redirects"
    assert "3" in result["reason"]


def test_stalled_response_reports_timeout() -> None:
    url_fetch.configure_fetch(fetch_config(timeout_seconds=1))

    def responder(handler: BaseHTTPRequestHandler, path: str) -> None:
        time.sleep(3)
        send_text(handler, "too late")

    stub = start_server(responder)
    try:
        result = fetch(f"{stub.origin}/slow")
    finally:
        stub.stop()
    assert result["status"] == "timeout"


def test_oversized_body_refuses_too_large_naming_the_cap(tmp_path: Path) -> None:
    url_fetch.configure_fetch(fetch_config(max_bytes=1024))

    def responder(handler: BaseHTTPRequestHandler, path: str) -> None:
        send_text(handler, "x" * 4096)

    stub = start_server(responder)
    try:
        result = fetch(f"{stub.origin}/big")
    finally:
        stub.stop()
    assert result["status"] == "too_large"
    assert "1024" in result["reason"]
    assert result["content"] is None


# --- 2.3 content-type classification --------------------------------------------------


def test_plain_text_is_returned_as_is() -> None:
    def responder(handler: BaseHTTPRequestHandler, path: str) -> None:
        send_text(handler, "just text\n", "text/plain")

    stub = start_server(responder)
    try:
        result = fetch(f"{stub.origin}/doc.txt")
    finally:
        stub.stop()
    assert result["status"] == "ok"
    assert result["content"] == "just text\n"
    assert result["converter"] is None


def test_pdf_is_refused_as_binary_with_its_facts() -> None:
    def responder(handler: BaseHTTPRequestHandler, path: str) -> None:
        send_bytes(handler, b"%PDF-1.4\n....", "application/pdf")

    stub = start_server(responder)
    try:
        result = fetch(f"{stub.origin}/doc.pdf")
    finally:
        stub.stop()
    assert result["status"] == "binary_content"
    assert result["content_type"] == "application/pdf"
    assert result["size_bytes"] == len(b"%PDF-1.4\n....")
    assert result["content"] is None


def test_undecodable_text_reports_invalid_encoding() -> None:
    def responder(handler: BaseHTTPRequestHandler, path: str) -> None:
        body = b"\xff\xfe\x00\x81garbage"
        handler.send_response(200)
        handler.send_header("Content-Type", "text/plain; charset=utf-8")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    stub = start_server(responder)
    try:
        result = fetch(f"{stub.origin}/broken")
    finally:
        stub.stop()
    assert result["status"] == "invalid_encoding"


def test_declared_charset_is_honoured() -> None:
    body = "Привет".encode("iso-8859-5")

    def responder(handler: BaseHTTPRequestHandler, path: str) -> None:
        send_bytes(handler, body, "text/plain; charset=iso-8859-5")

    stub = start_server(responder)
    try:
        result = fetch(f"{stub.origin}/koi8")
    finally:
        stub.stop()
    assert result["status"] == "ok"
    assert result["content"] == "Привет"


def test_ftp_classification_by_extension_and_magic() -> None:
    assert url_fetch._classify_ftp("ftp://h/pub/readme.txt", b"x").kind == "text"
    assert url_fetch._classify_ftp("ftp://h/pub/page.html", b"<html>").kind == "html"
    assert url_fetch._classify_ftp("ftp://h/pub/pkg.tar.gz", b"\x1f\x8b").kind == "binary"
    # Unknown extension falls through to magic bytes.
    assert url_fetch._classify_ftp("ftp://h/pub/blob", b"%PDF-1.4").kind == "binary"
    assert url_fetch._classify_ftp("ftp://h/pub/blob", b"plain words").kind == "text"


def test_html_sniffing_promotes_text_plain() -> None:
    assert (
        url_fetch._classify_http("text/plain", None, b"<!doctype html>\n<html><body>hi").kind
        == "html"
    )
    assert url_fetch._classify_http("text/plain", None, b"just words").kind == "text"


# --- 3.1/3.2 the converter chain -------------------------------------------------------


def test_html_is_converted_and_the_converter_is_named(converters: Path) -> None:
    fake_converter(converters, "html2text", "printf 'converted-by-fake-html2text\\n'")
    fake_converter(converters, "w3m", "printf 'converted-by-fake-w3m\\n'")

    def responder(handler: BaseHTTPRequestHandler, path: str) -> None:
        send_text(handler, "<html><body><p>Hello</p></body></html>", "text/html")

    stub = start_server(responder)
    try:
        result = fetch(f"{stub.origin}/page")
    finally:
        stub.stop()
    assert result["status"] == "ok"
    assert result["content"] == "converted-by-fake-html2text\n"
    assert result["converter"] == "html2text"


def test_chain_order_first_installed_wins(converters: Path) -> None:
    fake_converter(converters, "w3m", "printf 'w3m-output\\n'")
    fake_converter(converters, "html2text", "printf 'html2text-output\\n'")

    def responder(handler: BaseHTTPRequestHandler, path: str) -> None:
        send_text(handler, "<html><body>hi</body></html>", "text/html")

    stub = start_server(responder)
    try:
        result = fetch(f"{stub.origin}/page")
    finally:
        stub.stop()
    assert result["converter"] == "html2text"


def test_a_crashing_converter_hands_over_to_the_next(converters: Path) -> None:
    fake_converter(converters, "html2text", "exit 3")
    fake_converter(converters, "w3m", "printf 'w3m-salvaged\\n'")

    def responder(handler: BaseHTTPRequestHandler, path: str) -> None:
        send_text(handler, "<html><body>hi</body></html>", "text/html")

    stub = start_server(responder)
    try:
        result = fetch(f"{stub.origin}/page")
    finally:
        stub.stop()
    assert result["status"] == "ok"
    assert result["converter"] == "w3m"
    assert result["content"] == "w3m-salvaged\n"


def test_no_converter_asks_to_install(converters: Path) -> None:
    def responder(handler: BaseHTTPRequestHandler, path: str) -> None:
        send_text(handler, "<html><body>hi</body></html>", "text/html")

    stub = start_server(responder)
    try:
        result = fetch(f"{stub.origin}/page")
    finally:
        stub.stop()
    assert result["status"] == "missing_html_converter"
    assert "app-text/html2text" in result["reason"]
    assert result["content"] is None


def test_every_converter_failing_reports_convert_failed(converters: Path) -> None:
    url_fetch.configure_fetch(fetch_config(timeout_seconds=1))
    fake_converter(converters, "html2text", "sleep 5")
    fake_converter(converters, "w3m", "exit 1")
    fake_converter(converters, "lynx", "echo boom >&2; exit 2")

    def responder(handler: BaseHTTPRequestHandler, path: str) -> None:
        send_text(handler, "<html><body>hi</body></html>", "text/html")

    stub = start_server(responder)
    try:
        result = fetch(f"{stub.origin}/page")
    finally:
        stub.stop()
    assert result["status"] == "convert_failed"
    assert "html2text" in result["reason"]
    assert "w3m" in result["reason"]
    assert "lynx" in result["reason"]


# --- 4.1 the in-memory cache ------------------------------------------------------------


def test_second_fetch_within_ttl_serves_from_cache_without_a_request() -> None:
    def responder(handler: BaseHTTPRequestHandler, path: str) -> None:
        send_text(handler, "cached content\n")

    stub = start_server(responder)
    try:
        first = fetch(f"{stub.origin}/doc")
        second = fetch(f"{stub.origin}/doc")
    finally:
        stub.stop()
    assert first["status"] == "ok" and first["cached"] is False
    assert second["status"] == "ok" and second["cached"] is True
    assert second["content"] == "cached content\n"
    assert len(stub.requests) == 1
    assert second["fetched_at"] == first["fetched_at"]


def test_expired_entries_are_refetched() -> None:
    url = "http://127.0.0.1:1/expired"
    stale = url_fetch._CacheEntry(
        text="old",
        final_url=url,
        fetched_at=(datetime.now(UTC) - timedelta(hours=1)).isoformat(timespec="seconds"),
        content_type="text/plain",
        size_bytes=3,
        converter=None,
        may_require_js=False,
    )
    url_fetch._CACHE.put(url, stale)
    assert url_fetch._CACHE.get(url) is None


def test_byte_cap_evicts_least_recently_used() -> None:
    url_fetch.configure_fetch(fetch_config(cache_max_bytes=200))
    cache = url_fetch._TextCache()

    def entry(payload: str) -> url_fetch._CacheEntry:
        return url_fetch._CacheEntry(
            text=payload,
            final_url="http://x/",
            fetched_at=datetime.now(UTC).isoformat(timespec="seconds"),
            content_type="text/plain",
            size_bytes=len(payload),
            converter=None,
            may_require_js=False,
        )

    cache.put("http://a/", entry("a" * 150))
    cache.put("http://b/", entry("b" * 150))
    # 300 bytes over a 200-byte cap: the least recently used entry went.
    assert len(cache) == 1
    assert cache.get("http://a/") is None
    assert cache.get("http://b/") is not None
    cache.put("http://c/", entry("c" * 500))
    assert len(cache) == 1  # a single entry over the whole cap is never cached


def test_cold_cache_is_normal_not_an_error() -> None:
    # A fresh process (the fixture clears the cache) serves the first fetch
    # as a miss without any error state.
    assert len(url_fetch._CACHE) == 0
    result = url_fetch._cache_get("http://never-fetched.example/")
    assert result is None


# --- 5.1 delivery modes -----------------------------------------------------------------


def hundred_line_page() -> str:
    return "\n".join(f"line {i:03d}" for i in range(1, 101)) + "\n"


def page_server(body: str) -> StubServer:
    def responder(handler: BaseHTTPRequestHandler, path: str) -> None:
        send_text(handler, body)

    return start_server(responder)


def test_full_mode_returns_the_content() -> None:
    stub = page_server(hundred_line_page())
    try:
        result = fetch(f"{stub.origin}/page")
    finally:
        stub.stop()
    assert result["status"] == "ok"
    assert result["content"] == hundred_line_page()
    assert result["lines"] is None


def test_head_mode_reports_positions_and_more() -> None:
    stub = page_server(hundred_line_page())
    try:
        result = fetch(f"{stub.origin}/page", mode="head", lines=5)
    finally:
        stub.stop()
    assert result["lines"] == ["line 001", "line 002", "line 003", "line 004", "line 005"]
    assert result["lines_returned"] == 5
    assert result["more_exists"] is True


def test_tail_mode_reports_positions_and_more() -> None:
    stub = page_server(hundred_line_page())
    try:
        result = fetch(f"{stub.origin}/page", mode="tail", lines=3)
    finally:
        stub.stop()
    assert result["lines"] == ["line 098", "line 099", "line 100"]
    assert result["lines_returned"] == 3
    assert result["more_exists"] is True


def test_range_mode_reports_positions_and_beyond_flags() -> None:
    stub = page_server(hundred_line_page())
    try:
        result = fetch(f"{stub.origin}/page", mode="range", start_line=10, lines=10)
    finally:
        stub.stop()
    assert result["lines"] == [f"line {i:03d}" for i in range(10, 20)]
    assert result["first_line"] == 10
    assert result["last_line"] == 19
    assert result["more_before"] is True
    assert result["more_exists"] is True


def test_range_past_the_end_is_empty_with_a_note() -> None:
    stub = page_server(hundred_line_page())
    try:
        result = fetch(f"{stub.origin}/page", mode="range", start_line=999, lines=10)
    finally:
        stub.stop()
    assert result["status"] == "ok"
    assert result["lines"] == []
    assert "999" in result["reason"]
    assert "100" in result["reason"]


def test_over_long_lines_come_back_truncated() -> None:
    stub = page_server("x" * 5000 + "\nshort\n")
    try:
        result = fetch(f"{stub.origin}/page", mode="head", lines=5)
    finally:
        stub.stop()
    assert result["line_truncated"] is True
    assert result["lines"][0] == "x" * 4096


def test_bad_mode_parameters_refuse_with_invalid_chunk() -> None:
    mode = fetch("http://x/", mode="middle")
    assert mode["status"] == "invalid_chunk"
    assert "mode must be one of full, head, tail, range" in mode["reason"]
    lines = fetch("http://x/", lines=0)
    assert lines["status"] == "invalid_chunk"
    assert "lines must be at least 1, got 0" in lines["reason"]
    missing = fetch("http://x/", mode="range")
    assert missing["status"] == "invalid_chunk"
    assert "start_line" in missing["reason"]
    other = fetch("http://x/", mode="full", start_line=3)
    assert other["status"] == "invalid_chunk"
    assert "range mode only" in other["reason"]


def test_script_heavy_page_carries_the_js_hint(converters: Path) -> None:
    fake_converter(converters, "html2text", "printf 'x'")
    padding = "<script>" + ("var a = 1;" * 700) + "</script>"
    body = f"<html><head>{padding}</head><body><p>tiny</p></body></html>"

    def responder(handler: BaseHTTPRequestHandler, path: str) -> None:
        send_text(handler, body, "text/html")

    stub = start_server(responder)
    try:
        result = fetch(f"{stub.origin}/spa")
    finally:
        stub.stop()
    assert result["status"] == "ok"
    assert result["may_require_js"] is True


def test_a_normal_page_does_not_carry_the_js_hint() -> None:
    stub = page_server("y" * 5000 + "\n")
    try:
        result = fetch(f"{stub.origin}/page")
    finally:
        stub.stop()
    assert result["may_require_js"] is False


def test_redirect_final_url_is_reported() -> None:
    def responder(handler: BaseHTTPRequestHandler, path: str) -> None:
        if path == "/start":
            send_redirect(handler, "/end")
        else:
            send_text(handler, "arrived\n")

    stub = start_server(responder)
    try:
        result = fetch(f"{stub.origin}/start")
    finally:
        stub.stop()
    assert result["status"] == "ok"
    assert result["url"] == f"{stub.origin}/start"
    assert result["final_url"] == f"{stub.origin}/end"
    assert result["content"] == "arrived\n"


def test_fetched_at_is_iso8601_host_local() -> None:
    stub = page_server("ok\n")
    try:
        result = fetch(f"{stub.origin}/page")
    finally:
        stub.stop()
    assert not result["fetched_at"].endswith("Z")
    stamp = datetime.fromisoformat(result["fetched_at"])
    assert stamp.tzinfo is not None
    assert result["size_bytes"] > 0
