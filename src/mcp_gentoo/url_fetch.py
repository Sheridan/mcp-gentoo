"""Remote documentation fetching over http, https, and ftp (add-url-fetch).

One tool, :func:`handle_fetch_url`: it retrieves a URL, converts HTML to
plain text through an explicitly reported external converter chain, and
delivers text in the same modes ``read_file`` defines. The tool never
writes to disk — the cache of converted text lives in process memory only,
bounded by a TTL and a byte cap with least-recently-used eviction (design
decisions 1–4 of ``add-url-fetch``).

The scheme allowlist is the project's only bound on what may be fetched:
which *targets* are reachable is an administration concern, stated in
``docs/deployment.md`` (design decision 1). Every hop of a redirect chain
re-checks the allowlist, so an http page cannot steer the daemon into
``file://`` or any other scheme.

HTML conversion runs external converters — ``app-text/html2text``,
``www-client/w3m``, ``net-misc/lynx`` — through stdin-fed subprocesses, in
that order, the first installed one that succeeds winning. When none is
installed the tool reports ``missing_html_converter`` naming the package
to install; it never falls back to raw HTML (design decision 2). The
converter that produced the text is named in the response.

No Portage import lives here: the tool talks to the network, not to the
package system.
"""

from __future__ import annotations

import asyncio
import codecs
import logging
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from mcp_types import ToolAnnotations

from mcp_gentoo import __version__, timestamps
from mcp_gentoo.config import FetchConfig
from mcp_gentoo.html_convert import convert_html
from mcp_gentoo.query_args import require_read_window
from mcp_gentoo.text_modes import resolve_head_tail_lines, slice_text

if TYPE_CHECKING:
    from mcp.server import MCPServer

logger = logging.getLogger(__name__)

TOOL_NAME = "fetch_url"

ALLOWED_SCHEMES = frozenset({"http", "https", "ftp"})
"""The scheme allowlist — the project's only bound on fetch targets.

Target-host policy (private ranges, allowlists) is an administration
concern, documented in ``docs/deployment.md``; the allowlist exists to
keep the daemon out of ``file://`` and other non-network schemes, at the
door and at every redirect hop (design decision 1).
"""

USER_AGENT = f"mcp-gentoo/{__version__}"
"""The User-Agent every request carries."""

FETCH_LIMITS: FetchConfig | None = None
"""The effective bounds — unset until the bridge runs.

The single source of the fetch bounds is the ``[fetch]`` table (ADR
0033): the bridge global starts unset, the entry point installs the
loader's validated values at startup (:func:`configure_fetch`), and
:func:`resolve_fetch_limits` fails loudly when unconfigured — a server
fault, never a caller refusal.
"""


def configure_fetch(config: FetchConfig) -> None:
    """Apply the loader's fetch bounds; called once at startup.

    The loader has already validated every bound (positive counts, byte
    and time values through the unit-suffix parser), so this only
    installs them (the ``configure_read_limits`` pattern).
    """
    global FETCH_LIMITS
    FETCH_LIMITS = config


def resolve_fetch_limits() -> FetchConfig:
    """The configured fetch bounds.

    Raises:
        RuntimeError: When unconfigured — a programming error surfacing as
            a server fault, never as a caller refusal.
    """
    if FETCH_LIMITS is None:
        raise RuntimeError(
            "the fetch bounds are not configured — the entry point must "
            "bridge [fetch] before serving"
        )
    return FETCH_LIMITS


READ_ONLY = ToolAnnotations(read_only_hint=True)
"""The annotation the tool is registered with: it writes nothing."""


class _SchemeNotAllowed(Exception):
    """A redirect left the scheme allowlist; never followed."""

    def __init__(self, url: str, scheme: str) -> None:
        super().__init__(url)
        self.url = url
        self.scheme = scheme


class _TooManyRedirects(Exception):
    """A redirect chain outgrew the configured hop cap."""

    def __init__(self, url: str, hops: int) -> None:
        super().__init__(url)
        self.url = url
        self.hops = hops


class _ResponseTooLarge(Exception):
    """The body outgrew the transfer cap mid-read; the read aborted."""

    def __init__(self, cap: int) -> None:
        super().__init__(f"cap {cap}")
        self.cap = cap


class _AllowlistRedirectHandler(urllib.request.HTTPRedirectHandler):
    """The redirect handler that re-checks the allowlist on every hop.

    ``urllib``'s default follows redirects blindly; this subclass counts
    hops against the configured cap and refuses any hop whose scheme
    leaves the allowlist — the check happens before the redirect is
    followed, never after (design decision 1). One instance serves one
    fetch, so the hop count is instance state.

    The scheme check runs ahead of CPython's own redirect guard, which
    rejects everything but http/https/ftp with an opaque ``HTTPError``:
    going first keeps the refusal a classified ``scheme_not_allowed``
    with our reason, and keeps working if the stdlib guard ever changes.
    """

    def __init__(self, max_redirects: int) -> None:
        super().__init__()
        self.max_redirects = max_redirects
        self.hops = 0

    def _check_location(self, headers: Any) -> None:
        """Refuse a Location whose absolute scheme left the allowlist.

        A relative Location carries no scheme — it resolves against the
        current URL and cannot leave the allowlist through this door.
        """
        location = headers.get("location") or headers.get("uri")
        if not location:
            return
        try:
            scheme = urllib.parse.urlsplit(location).scheme.lower()
        except ValueError:
            return
        if scheme and scheme not in ALLOWED_SCHEMES:
            raise _SchemeNotAllowed(location, scheme)

    def http_error_302(self, req: Any, fp: Any, code: int, msg: str, headers: Any) -> Any:
        self._check_location(headers)
        return super().http_error_302(req, fp, code, msg, headers)

    # The parent aliases 301/303/307/308 to its 302 implementation; routing
    # them through the guarded entry keeps the check ahead of every code.
    def http_error_301(self, req: Any, fp: Any, code: int, msg: str, headers: Any) -> Any:
        return self.http_error_302(req, fp, code, msg, headers)

    def http_error_303(self, req: Any, fp: Any, code: int, msg: str, headers: Any) -> Any:
        return self.http_error_302(req, fp, code, msg, headers)

    def http_error_307(self, req: Any, fp: Any, code: int, msg: str, headers: Any) -> Any:
        return self.http_error_302(req, fp, code, msg, headers)

    def http_error_308(self, req: Any, fp: Any, code: int, msg: str, headers: Any) -> Any:
        return self.http_error_302(req, fp, code, msg, headers)

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        self.hops += 1
        if self.hops > self.max_redirects:
            raise _TooManyRedirects(newurl, self.hops)
        scheme = urllib.parse.urlsplit(newurl).scheme.lower()
        if scheme not in ALLOWED_SCHEMES:
            raise _SchemeNotAllowed(newurl, scheme)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# --- URL validation -------------------------------------------------------------


def _split_url(url: object) -> urllib.parse.SplitResult | None:
    """Split *url* for the allowlist check; ``None`` when it is not a URL.

    A non-string, an empty string, a URL without a scheme or without a
    network location (for the schemes that require one) is not a fetchable
    URL; the caller reports ``invalid_url``.
    """
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    if not parsed.scheme:
        return None
    if parsed.scheme.lower() in ("http", "https", "ftp") and not parsed.netloc:
        return None
    return parsed


# --- content classification -------------------------------------------------------

_HTML_CONTENT_TYPES = frozenset({"text/html", "application/xhtml+xml"})
_TEXT_CONTENT_TYPES = frozenset(
    {
        "application/json",
        "application/javascript",
        "application/xml",
        "application/x-sh",
        "application/yaml",
    }
)
_BINARY_CONTENT_PREFIXES = ("image/", "audio/", "video/", "font/")
_BINARY_CONTENT_TYPES = frozenset(
    {
        "application/pdf",
        "application/zip",
        "application/gzip",
        "application/x-gzip",
        "application/x-bzip2",
        "application/x-xz",
        "application/zstd",
        "application/java-archive",
        "application/x-rar-compressed",
        "application/x-7z-compressed",
        "application/vnd.debian.binary-package",
    }
)

_MAGIC_BINARY: tuple[tuple[bytes, str], ...] = (
    (b"%PDF", "a PDF document"),
    (b"\x1f\x8b", "gzip data"),
    (b"BZh", "bzip2 data"),
    (b"\xfd7zXZ\x00", "xz data"),
    (b"\x28\xb5\x2f\xfd", "zstd data"),
    (b"PK\x03\x04", "a zip archive"),
    (b"\x7fELF", "an ELF binary"),
    (b"\x89PNG", "a PNG image"),
    (b"\xff\xd8\xff", "a JPEG image"),
    (b"GIF8", "a GIF image"),
    (b"Rar!", "a RAR archive"),
    (b"7z\xbc\xaf\x27\x1c", "a 7z archive"),
    (b"\xca\xfe\xba\xbe", "a Java class file"),
)
"""Magic-byte signatures marking data as binary, whatever the declared type."""

_FTP_HTML_EXTS = frozenset({".html", ".htm", ".xhtml"})
_FTP_TEXT_EXTS = frozenset(
    {
        ".txt",
        ".md",
        ".rst",
        ".csv",
        ".tsv",
        ".json",
        ".xml",
        ".yaml",
        ".yml",
        ".log",
        ".cfg",
        ".conf",
        ".ini",
        ".toml",
        ".py",
        ".sh",
        ".bash",
        ".zsh",
        ".c",
        ".h",
        ".cc",
        ".cpp",
        ".hpp",
        ".pl",
        ".rb",
        ".js",
        ".css",
        ".sql",
        ".patch",
        ".diff",
        ".el",
        ".awk",
    }
)
_FTP_BINARY_EXTS = frozenset(
    {
        ".gz",
        ".bz2",
        ".xz",
        ".zst",
        ".zip",
        ".tar",
        ".tgz",
        ".tbz2",
        ".txz",
        ".pdf",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".bmp",
        ".ico",
        ".webp",
        ".svgz",
        ".deb",
        ".rpm",
        ".bin",
        ".so",
        ".o",
        ".a",
        ".7z",
        ".rar",
        ".whl",
        ".epub",
        ".doc",
        ".docx",
        ".xls",
        ".xlsx",
        ".ppt",
        ".pptx",
        ".odt",
        ".ods",
        ".odp",
        ".mp3",
        ".mp4",
        ".avi",
        ".mkv",
        ".webm",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".iso",
        ".img",
        ".dmg",
        ".pcap",
    }
)
"""The ftp extension maps: ftp carries no Content-Type, so the URL's
extension decides text versus HTML, and an unknown extension falls
through to magic bytes (design decision 3)."""


@dataclass(frozen=True, slots=True)
class _Classification:
    """What the fetched bytes are: ``html``, ``text``, or ``binary``."""

    kind: str
    detail: str
    charset: str | None = None


def _sniff_magic(data: bytes) -> str | None:
    """The binary signature *data* starts with, when it starts with one."""
    for magic, description in _MAGIC_BINARY:
        if data.startswith(magic):
            return description
    return None


def _sniff_html(data: bytes) -> bool:
    """Whether *data* opens as an HTML document, extension or header aside."""
    head = data[:512].lstrip(b"\xef\xbb\xbf").lstrip()
    lowered = head.lower()
    return lowered.startswith(b"<!doctype html") or lowered.startswith(b"<html")


def _classify_http(content_type: str | None, charset: str | None, data: bytes) -> _Classification:
    """Classify an http response by declared type, sniffing the ambiguous."""
    base = content_type.split(";")[0].strip().lower() if content_type else None
    if base in _HTML_CONTENT_TYPES:
        return _Classification("html", f"declared {base}", charset)
    if base and base.startswith("text/"):
        if _sniff_html(data):
            return _Classification("html", "text/* content that opens as HTML", charset)
        return _Classification("text", f"declared {base}", charset)
    if base in _BINARY_CONTENT_TYPES or (base and base.startswith(_BINARY_CONTENT_PREFIXES)):
        return _Classification("binary", f"declared {base}", charset)
    magic = _sniff_magic(data)
    if magic is not None:
        return _Classification("binary", f"magic bytes: {magic}", charset)
    if _sniff_html(data):
        return _Classification("html", "sniffed: opens as HTML", charset)
    return _Classification("text", "no declared type; not a known binary", charset)


def _classify_ftp(url: str, data: bytes) -> _Classification:
    """Classify an ftp response by URL extension, then magic bytes."""
    path = urllib.parse.urlsplit(url).path.lower()
    for exts, kind in (
        (_FTP_HTML_EXTS, "html"),
        (_FTP_TEXT_EXTS, "text"),
        (_FTP_BINARY_EXTS, "binary"),
    ):
        if any(path.endswith(ext) for ext in exts):
            return _Classification(kind, f"ftp extension {path[path.rfind('.') :]}")
    magic = _sniff_magic(data)
    if magic is not None:
        return _Classification("binary", f"magic bytes: {magic}")
    if _sniff_html(data):
        return _Classification("html", "sniffed: opens as HTML")
    return _Classification("text", "unknown ftp extension; not a known binary")


# --- decoding ---------------------------------------------------------------------


def _decode_text(data: bytes, charset: str | None) -> tuple[str | None, str | None]:
    """Decode with the declared charset when there is one, else UTF-8.

    Returns ``(text, error)`` — exactly one is ``None``. A declared charset
    that codecs does not know falls back to UTF-8; content that cannot be
    decoded in its charset is an ``invalid_encoding`` refusal, never a
    silent replacement (design decision: the spec's charset handling).
    """
    if charset:
        try:
            codecs.lookup(charset)
        except LookupError:
            charset = None
    encoding = charset or "utf-8"
    try:
        return data.decode(encoding), None
    except (UnicodeDecodeError, LookupError) as exc:
        return None, f"content is not valid {encoding}: {exc}"


# --- the in-memory cache ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _CacheEntry:
    """One cached document: the converted-or-decoded text and its facts."""

    text: str
    final_url: str
    fetched_at: str
    content_type: str | None
    size_bytes: int
    converter: str | None
    may_require_js: bool


class _TextCache:
    """The bounded, in-memory cache of fetched text (design decision 4).

    Keyed by the exact URL string — no normalization, so the key is
    predictable and the map-and-fetch contract in the later documentation
    change can pass URLs through verbatim. Bounded by a TTL (an older
    entry is refetched, never served stale) and a total byte cap (over it
    the least recently used entries go). Memory only: a cold cache after
    a restart is the normal state, never an error.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, _CacheEntry] = OrderedDict()
        self._total = 0

    def get(self, url: str) -> _CacheEntry | None:
        """The live entry for *url*, or ``None``; a hit marks it most-recent."""
        limits = resolve_fetch_limits()
        with self._lock:
            entry = self._entries.get(url)
            if entry is None:
                return None
            if _age_seconds(entry) > limits.cache_ttl_seconds:
                self._discard(url, entry)
                return None
            self._entries.move_to_end(url)
            return entry

    def _discard(self, url: str, entry: _CacheEntry) -> None:
        """Remove an expired entry and give its bytes back to the budget."""
        self._entries.pop(url, None)
        self._total -= len(entry.text.encode("utf-8"))

    def put(self, url: str, entry: _CacheEntry) -> None:
        """Store *entry*, evicting least-recently-used entries past the cap.

        An entry larger than the whole cap is not cached at all — there
        would be no room for it and nothing to evict in its favour.
        """
        limits = resolve_fetch_limits()
        size = len(entry.text.encode("utf-8"))
        if size > limits.cache_max_bytes:
            return
        with self._lock:
            old = self._entries.pop(url, None)
            if old is not None:
                self._total -= len(old.text.encode("utf-8"))
            self._entries[url] = entry
            self._total += size
            self._entries.move_to_end(url)
            while self._total > limits.cache_max_bytes and self._entries:
                _, victim = self._entries.popitem(last=False)
                self._total -= len(victim.text.encode("utf-8"))

    def clear(self) -> None:
        """Empty the cache — the unit suite's reset between tests."""
        with self._lock:
            self._entries.clear()
            self._total = 0

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


def _age_seconds(entry: _CacheEntry) -> float:
    fetched = datetime.fromisoformat(entry.fetched_at)
    return (datetime.now(UTC) - fetched).total_seconds()


_CACHE = _TextCache()
"""The process-wide cache; one daemon, one cache."""


# --- fetching ------------------------------------------------------------------------

_READ_CHUNK = 65536
"""The read granularity of the capped body read."""


@dataclass(frozen=True, slots=True)
class _Fetched:
    """A successful fetch: the text and every fact the response reports."""

    text: str
    final_url: str
    content_type: str | None
    size_bytes: int
    converter: str | None
    fetched_at: str
    may_require_js: bool


class _FetchRefusal(Exception):
    """A classified refusal raised inside the blocking fetch, with its payload."""

    def __init__(self, status: str, reason: str, **payload: Any) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason
        self.payload = payload


def _read_capped(resp: Any, cap: int) -> bytes:
    """Read the body in chunks, aborting past *cap* decoded bytes.

    The request asks for no content codings, so wire bytes are decoded
    bytes and the cap bounds both memory and the decompression-bomb
    surface (design decision 6).
    """
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = resp.read(_READ_CHUNK)
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
        if total > cap:
            raise _ResponseTooLarge(cap)
    return b"".join(chunks)


def _fetch_sync(url: str) -> _Fetched:
    """The blocking fetch core; raises :class:`_FetchRefusal` on refusal."""
    limits = resolve_fetch_limits()
    handler = _AllowlistRedirectHandler(limits.max_redirects)
    opener = urllib.request.build_opener(handler, urllib.request.FTPHandler())
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"},
    )
    try:
        resp = opener.open(req, timeout=limits.timeout_seconds)
    except _TooManyRedirects as exc:
        raise _FetchRefusal(
            "too_many_redirects",
            f"the redirect chain from {url!r} exceeded the configured cap of "
            f"{limits.max_redirects} hops (last target {exc.url!r})",
        ) from exc
    except _SchemeNotAllowed as exc:
        raise _FetchRefusal(
            "scheme_not_allowed",
            f"the fetch of {url!r} redirected to {exc.url!r}, whose scheme "
            f"{exc.scheme!r} is not allowed — the allowlist is "
            f"{sorted(ALLOWED_SCHEMES)}",
        ) from exc
    except urllib.error.HTTPError as exc:
        raise _FetchRefusal(
            "fetch_failed", f"the server responded {exc.code} {exc.reason} for {url!r}"
        ) from exc
    except urllib.error.URLError as exc:
        raise _FetchRefusal("fetch_failed", _url_error_reason(url, exc)) from exc
    except TimeoutError as exc:
        raise _FetchRefusal(
            "timeout", f"the fetch of {url!r} timed out within the configured bound"
        ) from exc
    except OSError as exc:
        raise _FetchRefusal("fetch_failed", f"the fetch of {url!r} failed: {exc}") from exc

    with resp:
        try:
            data = _read_capped(resp, limits.max_bytes)
        except _ResponseTooLarge as exc:
            raise _FetchRefusal(
                "too_large",
                f"the response from {url!r} exceeded the {exc.cap}-byte transfer cap; "
                "the transfer stopped and no content is returned",
            ) from exc
        except TimeoutError as exc:
            raise _FetchRefusal(
                "timeout", f"reading the body of {url!r} timed out within the configured bound"
            ) from exc
        except OSError as exc:
            raise _FetchRefusal(
                "fetch_failed", f"reading the body of {url!r} failed: {exc}"
            ) from exc
        headers = resp.headers
        content_type = headers.get("Content-Type")
        charset = headers.get_content_charset()
        final_url = resp.geturl()

    original_scheme = urllib.parse.urlsplit(url).scheme.lower()
    if original_scheme == "ftp":
        classification = _classify_ftp(final_url, data)
    else:
        classification = _classify_http(content_type, charset, data)

    if classification.kind == "binary":
        raise _FetchRefusal(
            "binary_content",
            f"the content at {url!r} is binary — {classification.detail}; no text is returned",
            content_type=content_type,
            size_bytes=len(data),
        )

    fetched_at = timestamps.format_local(datetime.now(UTC).timestamp())
    if classification.kind == "html":
        html_text, error = _decode_text(data, classification.charset)
        if html_text is None or error is not None:
            raise _FetchRefusal(
                "invalid_encoding", f"the HTML at {url!r} could not be decoded — {error}"
            )
        conversion = convert_html(
            data,
            timeout_seconds=limits.timeout_seconds,
            max_bytes=limits.max_bytes,
        )
        if conversion.text is None:
            if not conversion.failures:
                raise _FetchRefusal(
                    "missing_html_converter",
                    "the content at "
                    f"{url!r} is HTML, but no converter is installed to turn it "
                    "into text; install app-text/html2text (www-client/w3m or "
                    "net-misc/lynx also work). Raw HTML is never returned as a "
                    "fallback",
                    content_type=content_type,
                    size_bytes=len(data),
                )
            raise _FetchRefusal(
                "convert_failed",
                f"every installed HTML converter failed on {url!r}: "
                + "; ".join(conversion.failures),
                content_type=content_type,
                size_bytes=len(data),
            )
        may_require_js = _may_require_js(html_text, conversion.text)
        return _Fetched(
            text=conversion.text,
            final_url=final_url,
            content_type=content_type,
            size_bytes=len(data),
            converter=conversion.converter,
            fetched_at=fetched_at,
            may_require_js=may_require_js,
        )

    text, error = _decode_text(data, classification.charset)
    if text is None or error is not None:
        raise _FetchRefusal(
            "invalid_encoding", f"the content at {url!r} could not be decoded — {error}"
        )
    return _Fetched(
        text=text,
        final_url=final_url,
        content_type=content_type,
        size_bytes=len(data),
        converter=None,
        fetched_at=fetched_at,
        may_require_js=False,
    )


def _url_error_reason(url: str, exc: urllib.error.URLError) -> str:
    """The reason a URLError carries, with timeouts named as timeouts."""
    cause = exc.reason
    if isinstance(cause, (socket.timeout, TimeoutError)):
        return f"the fetch of {url!r} timed out within the configured bound"
    return f"the fetch of {url!r} failed: {cause}"


def _may_require_js(html_text: str, converted: str) -> bool:
    """The JavaScript-hint heuristic: a big shell, a near-empty text (design 8).

    Flags when the HTML exceeds a 4 KiB floor and the converted text is
    under 2% of it — a page whose substance lives in scripts the daemon
    never runs. The hint is phrased as a possibility, never a certainty.
    """
    return len(html_text) > 4096 and len(converted) * 50 < len(html_text)


def _base_shape(url: str, mode: str) -> dict[str, Any]:
    """Every key every response carries — present for every status."""
    shape: dict[str, Any] = {
        "url": url,
        "final_url": None,
        "mode": mode,
        "content": None,
        "lines": None,
        "lines_returned": 0,
        "more_exists": False,
        "line_truncated": False,
        "content_type": None,
        "size_bytes": None,
        "converter": None,
        "cached": False,
        "fetched_at": None,
        "may_require_js": False,
        "reason": None,
    }
    if mode == "range":
        shape["first_line"] = None
        shape["last_line"] = None
        shape["more_before"] = False
    return shape


# --- the handler ----------------------------------------------------------------------


async def handle_fetch_url(
    url: str,
    mode: str = "full",
    lines: int | None = None,
    start_line: int | None = None,
) -> dict[str, Any]:
    """Fetch a documentation URL and return its text, in chunks when asked.

    ``http``, ``https``, and ``ftp`` URLs are fetched; every other scheme
    is refused. HTML content is converted to plain text through an
    installed converter (``html2text``, then ``w3m``, then ``lynx``) and
    the response names which one ran; when none is installed the response
    asks to install ``app-text/html2text`` and returns no content. Plain
    text and markup are returned as-is; binary content (PDF, images,
    archives) is refused with its content type and size.

    ``mode`` selects ``full``, ``head``, ``tail``, or ``range`` — the same
    contract as ``read_file``: head and tail count lines (the
    server-configured default — 20 in the shipped configuration — when
    ``lines`` is omitted); range reads the ``lines`` lines starting at the
    1-based ``start_line``,
    reported with ``first_line``/``last_line`` and ``more_before``/
    ``more_exists``. Over-long lines come back truncated with an explicit
    ``line_truncated`` flag. A response past the configured transfer cap
    refuses ``too_large`` with the cap named.

    Converted text is cached in memory under a TTL and a byte cap: a
    repeat fetch within the TTL is served from cache with ``cached=true``
    and no network request. The cache lives in process memory only;
    ``fetched_at`` (host-local ISO-8601 with offset) always names when the content was
    really fetched. A page whose converted text is suspiciously small
    relative to its HTML carries ``may_require_js=true`` — a hint that
    the page's substance lives in scripts the server never runs.

    Statuses: ``ok``; ``invalid_url``; ``scheme_not_allowed``;
    ``fetch_failed``; ``timeout``; ``too_many_redirects``; ``too_large``;
    ``binary_content``; ``missing_html_converter``; ``convert_failed``;
    ``invalid_encoding``; ``invalid_chunk`` (the read-window arguments are
    outside the query-conventions domain).

    Args:
        url: The URL to fetch — ``http``, ``https``, or ``ftp``.
        mode: ``full``, ``head``, ``tail``, or ``range``.
        lines: The line count for head, tail, and range (at least 1; the
            server-configured default — 20 in the shipped configuration —
            when omitted).
        start_line: The 1-based line the range chunk starts at — required
            in range mode, at least 1; rejected in every other mode.

    Returns:
        A JSON-compatible dict with ``status``, ``reason``, ``url``,
        ``final_url``, ``mode``, ``content`` (full mode, else ``null``),
        ``lines`` (head/tail/range, else ``null``), ``lines_returned``,
        ``more_exists``, ``line_truncated``, ``content_type``,
        ``size_bytes``, ``converter``, ``cached``, ``fetched_at``,
        ``may_require_js``, and — in range mode — ``first_line``,
        ``last_line``, ``more_before``. Every key is present for every
        status.
    """
    shape: dict[str, Any] = _base_shape(url if isinstance(url, str) else "", mode)
    if lines is None:
        lines = resolve_head_tail_lines()
    chunk_refusal = require_read_window(mode, lines, start_line)
    if chunk_refusal is not None:
        return {"status": chunk_refusal[0], "reason": chunk_refusal[1]}

    parsed = _split_url(url)
    if parsed is None:
        shape["url"] = url if isinstance(url, str) else repr(url)
        return {
            **shape,
            "status": "invalid_url",
            "reason": (
                f"{url!r} is not a valid URL — expected an absolute http, https, or ftp URL"
            ),
        }
    shape["url"] = url
    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        return {
            **shape,
            "status": "scheme_not_allowed",
            "reason": (
                f"the scheme {scheme!r} of {url!r} is not allowed — the tool fetches "
                f"{sorted(ALLOWED_SCHEMES)} only"
            ),
        }

    cached = _cache_get(url)
    if cached is not None:
        return _respond(cached.text, cached, True, mode, lines, start_line, shape)

    try:
        fetched = await asyncio.to_thread(_fetch_sync, url)
    except _FetchRefusal as refusal:
        return {
            **shape,
            **refusal.payload,
            "status": refusal.status,
            "reason": refusal.reason,
        }

    entry = _CacheEntry(
        text=fetched.text,
        final_url=fetched.final_url,
        fetched_at=fetched.fetched_at,
        content_type=fetched.content_type,
        size_bytes=fetched.size_bytes,
        converter=fetched.converter,
        may_require_js=fetched.may_require_js,
    )
    _CACHE.put(url, entry)
    return _respond(fetched.text, entry, False, mode, lines, start_line, shape)


def _cache_get(url: str) -> _CacheEntry | None:
    """The live cache entry for *url*, or ``None`` — the single lookup seam."""
    return _CACHE.get(url)


def _respond(
    text: str,
    entry: _CacheEntry,
    cached: bool,
    mode: str,
    lines: int,
    start_line: int | None,
    shape: dict[str, Any],
) -> dict[str, Any]:
    """Assemble a success response: the entry's facts plus the mode slice."""
    return {
        "status": "ok",
        **shape,
        "final_url": entry.final_url,
        "content_type": entry.content_type,
        "size_bytes": entry.size_bytes,
        "converter": entry.converter,
        "cached": cached,
        "fetched_at": entry.fetched_at,
        "may_require_js": entry.may_require_js,
        **slice_text(text, mode, lines, start_line),
    }


def register(server: MCPServer[None]) -> None:
    """Register ``fetch_url`` on *server*."""
    server.add_tool(handle_fetch_url, name=TOOL_NAME, annotations=READ_ONLY)
