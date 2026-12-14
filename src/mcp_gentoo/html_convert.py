"""The shared HTML-to-text converter chain (add-url-fetch task 1.1,
reused by the documentation reader of add-package-documentation).

One implementation, two consumers: ``fetch_url`` converts what the
network returned, ``read_package_documentation`` converts local HTML
documents. The chain runs external converters — ``app-text/html2text``,
``www-client/w3m``, ``net-misc/lynx`` — as stdin-fed subprocesses, in
that order; the first installed converter that succeeds wins, and the
conversion names which one ran (design decision 2 of add-url-fetch).

No temp files anywhere: the document goes in on stdin, the text comes
out on stdout. When no converter is installed the caller reports the
missing-converter refusal naming :data:`MISSING_CONVERTER_PACKAGE` —
raw HTML is never a silent fallback.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
from dataclasses import dataclass

logger = logging.getLogger(__name__)

MISSING_CONVERTER_PACKAGE = "app-text/html2text"
"""The package the missing-converter refusal names; the alternatives ride along."""


@dataclass(frozen=True, slots=True)
class Converter:
    """One link of the conversion chain: how to call it and what to install."""

    name: str
    package: str
    argv: tuple[str, ...]


CONVERTER_CHAIN: tuple[Converter, ...] = (
    Converter("html2text", "app-text/html2text", ("html2text",)),
    # w3m reads HTML from stdin only when told the content type: a bare
    # `-dump` on a pipe echoes the source (verified on the development
    # host, w3m/0.5.6). `-cols` fixes the wrap width deterministically.
    Converter("w3m", "www-client/w3m", ("w3m", "-dump", "-T", "text/html", "-cols", "120")),
    # lynx is not installed on the development host, so its stdin
    # invocation is best-effort: a converter that fails hands over to the
    # next, and a chain where every link fails reports `convert_failed`.
    Converter("lynx", "net-misc/lynx", ("lynx", "-dump", "-force_html", "/dev/stdin")),
)
"""The chain, in order: the first installed converter that succeeds wins.

All three read the document on stdin and write text on stdout — no temp
files, keeping the no-disk-writes promise.
"""


@dataclass(frozen=True, slots=True)
class Conversion:
    """The outcome of one HTML conversion: text, or the failures behind a refusal."""

    text: str | None
    converter: str | None
    failures: tuple[str, ...]


def convert_html(data: bytes, *, timeout_seconds: int, max_bytes: int) -> Conversion:
    """Run the chain over *data*; the first installed converter that succeeds wins.

    Each link runs as a subprocess with the document on stdin, bounded by
    *timeout_seconds* and by *max_bytes* on its output. A link that is
    missing, times out, exits non-zero, over-produces, or emits
    non-UTF-8 text hands over to the next; every failure is recorded for
    the caller's ``convert_failed`` reason. When no link is installed at
    all, the result carries no failures and no text — the caller reports
    ``missing_html_converter`` naming :data:`MISSING_CONVERTER_PACKAGE`.
    """
    failures: list[str] = []
    installed = False
    for conv in CONVERTER_CHAIN:
        if shutil.which(conv.argv[0]) is None:
            continue
        installed = True
        try:
            proc = subprocess.run(
                list(conv.argv),
                input=data,
                capture_output=True,
                timeout=timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired:
            failures.append(f"{conv.name}: timed out after {timeout_seconds}s")
            continue
        except OSError as exc:
            failures.append(f"{conv.name}: {exc}")
            continue
        if proc.returncode != 0:
            tail = proc.stderr.decode("utf-8", "replace").strip()[-200:]
            failures.append(f"{conv.name}: exit {proc.returncode}" + (f": {tail}" if tail else ""))
            continue
        if len(proc.stdout) > max_bytes:
            failures.append(f"{conv.name}: output exceeded the {max_bytes}-byte cap")
            continue
        try:
            return Conversion(text=proc.stdout.decode("utf-8"), converter=conv.name, failures=())
        except UnicodeDecodeError as exc:
            failures.append(f"{conv.name}: output is not valid UTF-8: {exc}")
            continue
    if not installed:
        return Conversion(text=None, converter=None, failures=())
    return Conversion(text=None, converter=None, failures=tuple(failures))
