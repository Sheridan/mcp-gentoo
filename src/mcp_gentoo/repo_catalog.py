"""The remote repository catalog: fetch and parse ``repositories.xml``.

This module is the source of the ``list_available_repositories`` tool — the
catalog of overlays a host could add, published by Gentoo at
:data:`CATALOG_URL`. It fetches the catalog directly with the standard library
rather than shelling out to ``eselect``, whose ``wget`` carries no timeout and
hung for minutes on the target host during exploration (design decision 1 of
``add-repositories``); the fetch here is bounded by the configured
``[timeouts].catalog`` budget and never cached, so a slow or unreachable
catalog becomes a fast
:attr:`CatalogStatus.FETCH_FAILED` instead of a stalled call (design decision
4).

The download and the parse are split so the unit suite exercises the parser
over a fixture document and the failure path over a mocked download, with no
network and no Portage. The XML is the simple Gentoo overlay catalog
(``<repositories>`` of ``<repo>`` elements carrying ``<name>``,
``<description>``, and one or more ``<source type="…">`` elements); the first
source of each repository is the one reported, matching what a sync would use.

Nothing here imports Portage, so this module sits outside the typed-adapter
boundary (ADR 0003) — it is a plain network-and-XML reader.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum

logger = logging.getLogger(__name__)

CATALOG_URL = "https://api.gentoo.org/overlays/repositories.xml"
"""The remote catalog's canonical location (eselect's ``REMOTE_LIST_URI``)."""

CATALOG_TIMEOUT_SECONDS: int | None = None
"""The hard timeout, in seconds, on the catalog download.

The catalog is a few hundred kilabytes; a well-behaved fetch finishes in well
under a second, so this bounds a stalled connection (the failure mode that made
``eselect`` hang) without ever truncating a healthy one.

Unset until the entry point bridges ``[timeouts].catalog`` at startup
(ADR 0033); :func:`resolve_catalog_timeout` fails loudly when unconfigured.
The name carries no ``DEFAULT_`` prefix because nothing is defaulted in
code any more: ``fetch_catalog``'s ``timeout`` parameter is a sentinel
resolved from the configuration.
"""


def configure_catalog_timeout(seconds: int) -> None:
    """Bridge the configured catalog-fetch timeout; called once at startup.

    The loader has already validated the value (positive — the same domain
    call-time enforcement uses), so this only installs it.
    """
    global CATALOG_TIMEOUT_SECONDS
    CATALOG_TIMEOUT_SECONDS = seconds


def resolve_catalog_timeout() -> int:
    """The configured catalog-fetch timeout.

    Raises:
        RuntimeError: When unconfigured — a programming error surfacing as
            a server fault, never as a caller refusal.
    """
    if CATALOG_TIMEOUT_SECONDS is None:
        raise RuntimeError(
            "the catalog timeout is not configured — the entry point must "
            "bridge [timeouts].catalog before serving"
        )
    return CATALOG_TIMEOUT_SECONDS


class CatalogStatus(StrEnum):
    """The outcome of one catalog fetch.

    ``ok`` carries the parsed repositories. ``fetch_failed`` means no usable
    catalog arrived — a network error, a timeout, or a document that would not
    parse — and carries ``reason``; the entries are empty, never partial
    (query-conventions: a failure surfaces whole, not truncated).
    """

    OK = "ok"
    FETCH_FAILED = "fetch_failed"


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    """One repository the catalog offers.

    Attributes:
        name: The repository name, exactly as the catalog keys it.
        description: The catalog's description, empty when it carries none.
        source_type: The syncer of the reported source (``git``, ``rsync``, …)
            or ``None`` when the repository declares no source.
        source_uri: The reported source's URI, or ``None``.
    """

    name: str
    description: str
    source_type: str | None
    source_uri: str | None


@dataclass(frozen=True, slots=True)
class CatalogResult:
    """The outcome of one :func:`fetch_catalog` call.

    Attributes:
        status: What happened.
        entries: The catalog's repositories, in catalog order, empty unless
            ``status`` is :attr:`CatalogStatus.OK`.
        reason: The explanation for a fetch failure — phrased for an LLM
            client, advising a retry when the cause is transient — or ``None``
            when the fetch succeeded.
    """

    status: CatalogStatus
    entries: tuple[CatalogEntry, ...]
    reason: str | None


def _download(url: str, timeout: float) -> bytes:
    """Fetch *url* as bytes under *timeout*; the unit suite mocks this.

    A plain ``urllib`` GET bounded by *timeout* — the hard bound the design
    requires. Any transport failure raises; :func:`fetch_catalog` turns it into
    a fetch-failed result.
    """
    import urllib.request

    with urllib.request.urlopen(url, timeout=timeout) as response:
        data: bytes = response.read()
    return data


def _parse_catalog(document: bytes) -> tuple[CatalogEntry, ...]:
    """Parse the catalog XML into entries — pure, no network.

    Each ``<repo>`` contributes one entry: its ``<name>``, its first
    ``<description>``'s text, and its first ``<source>``'s type and URI. A
    repository with no name is skipped (it carries nothing to add); a missing
    description or source yields empty/``None`` rather than failing the whole
    catalog. The parser raises on a document that is not well-formed XML, which
    :func:`fetch_catalog` reports as a fetch failure.
    """
    import xml.etree.ElementTree as element_tree

    root = element_tree.fromstring(document)
    entries: list[CatalogEntry] = []
    for repo in root.findall("repo"):
        name = (repo.findtext("name") or "").strip()
        if not name:
            continue
        description_element = repo.find("description")
        description = (
            (description_element.text or "").strip() if description_element is not None else ""
        )
        source_element = repo.find("source")
        source_type = source_element.get("type") if source_element is not None else None
        source_uri = (source_element.text or "").strip() if source_element is not None else None
        entries.append(
            CatalogEntry(
                name=name,
                description=description,
                source_type=source_type,
                source_uri=source_uri,
            )
        )
    return tuple(entries)


def fetch_catalog(*, timeout: float | None = None, url: str = CATALOG_URL) -> CatalogResult:
    """Fetch and parse the remote repository catalog.

    The download is bounded by *timeout* and never cached (design decision 4):
    every call reaches the network, so the result reflects the catalog as of
    this call. A transport failure or an unparseable document yields
    :attr:`CatalogStatus.FETCH_FAILED` with a reason — advising a retry for a
    transient cause — and empty entries, never a partial list.

    Args:
        timeout: The hard timeout on the download, in seconds; the
            configured ``[timeouts].catalog`` budget when omitted.
        url: The catalog location; overridable for tests and mirrors.

    Returns:
        The :class:`CatalogResult`.
    """
    if timeout is None:
        timeout = resolve_catalog_timeout()
    try:
        document = _download(url, timeout)
    except Exception as exc:  # any transport failure is a fetch failure, not a crash
        logger.error("repository catalog fetch failed: %s", exc)
        return CatalogResult(
            status=CatalogStatus.FETCH_FAILED,
            entries=(),
            reason=(
                "the remote repository catalog could not be downloaded "
                f"(network error or timeout): {exc}; try again later"
            ),
        )
    try:
        entries = _parse_catalog(document)
    except Exception as exc:  # a malformed document is a fetch failure, not a crash
        logger.error("repository catalog could not be parsed: %s", exc)
        return CatalogResult(
            status=CatalogStatus.FETCH_FAILED,
            entries=(),
            reason=f"the remote repository catalog could not be parsed: {exc}",
        )
    logger.debug("fetched %s catalog repositories", len(entries))
    return CatalogResult(status=CatalogStatus.OK, entries=entries, reason=None)
