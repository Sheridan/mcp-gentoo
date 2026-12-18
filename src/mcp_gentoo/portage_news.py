"""The news adapter: GLEP 42 news discovery, parsing, and read state.

This is the fifth sanctioned Portage-access module beside
:mod:`mcp_gentoo.portage_read`, :mod:`mcp_gentoo.portage_sets`,
:mod:`mcp_gentoo.portage_repositories`, and :mod:`mcp_gentoo.portage_files`
(ADR 0003); the boundary audit in ``tests/unit/test_portage_boundary.py``
sanctions exactly these files, and a sixth importer fails the suite. The
news surface keeps its own adapter because its write side is a different
boundary: marking an item read or unread is a move of its name between the
two GLEP 42 state lists under ``/var/lib/gentoo/news`` — direct, atomic
file edits under Portage's own locking, never an eselect or emerge
subprocess (ADR 0015).

The read side encodes what was verified against Portage 3.x and the
eselect news module on the target host: items live in each repository's
``metadata/news`` directory (GLEP 42 format 1.x/2.0, one
``<item>.<lang>.txt`` file per language); the read state lives outside the
repositories in ``news-<repo>.read`` / ``news-<repo>.unread``; relevance
comes from ``portage.news.NewsItem.isRelevant`` — the same
``Display-If-*`` semantics emerge applies — with the ``NewsManager``
profile-path normalization. The traps that shape this module — the
sidecar lock, ``NewsItem.parse``'s stderr reporting, the profile
normalization, and the ``.skip`` bookkeeping — are recorded in
``docs/portage-api-traps.md`` and marked at their call sites.

Reads never mutate state: the scan that fills ``.unread`` (emerge's
``NewsManager.updateItems``) is never called from here, and the ``.skip``
file is never touched (ADR 0015). Only the mark entry points write, and
only the two state lists.

The ``portage`` imports are deliberately lazy — inside the builder and
evaluation functions below — so this module imports cleanly on a machine
without Portage and the unit suite stays independent of Gentoo
(real-Portage coverage lives in ``tests/integration``).
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from mcp_gentoo.portage_read import (
    _PORTAGE_LOCK,
    _build_portdb,
    _build_settings,
    _build_vardb,
)
from mcp_gentoo.query_args import resolve_default_limit

logger = logging.getLogger(__name__)

NEWS_PATH = os.path.join("metadata", "news")
"""The per-repository subdirectory that carries the GLEP 42 news items.

The same construction ``portage.news.count_unread_news`` uses
(``os.path.join("metadata", "news")``) joined onto the repository location.
"""

DEFAULT_LANGUAGE = "en"
"""The canonical English language of a GLEP 42 item.

GLEP 42 items ship one ``<item>.<lang>.txt`` file per language; the
eselect module always ends its language list with ``en``, and this adapter
mirrors that: an explicitly requested language falls back to English when
the item does not ship it. The served default lives in ``[news].language``
(ADR 0033) — this constant is the canonical English fallback the news spec
pins, never a code default for the tool argument.
"""

CONFIGURED_LANGUAGE: str | None = None
"""The configured default item language — unset until the bridge runs.

The single source of the ``read_news`` default is ``[news].language``
(ADR 0033): the bridge global starts unset and :func:`resolve_news_language`
fails loudly when unconfigured. ``DEFAULT_LANGUAGE`` stays the canonical
English fallback; this is the served default.
"""


def configure_news_language(language: str) -> None:
    """Bridge the configured default item language; called once at startup.

    The loader has already validated the grammar (a single path component —
    the same domain the tool enforces at call time), so this only installs
    it.
    """
    global CONFIGURED_LANGUAGE
    CONFIGURED_LANGUAGE = language


def resolve_news_language() -> str:
    """The configured default item language.

    Raises:
        RuntimeError: When unconfigured — a programming error surfacing as
            a server fault, never as a caller refusal.
    """
    if CONFIGURED_LANGUAGE is None:
        raise RuntimeError(
            "the news language is not configured — the entry point must "
            "bridge [news].language before serving"
        )
    return CONFIGURED_LANGUAGE


_DATE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")
"""The GLEP 42 item-name date prefix — the fallback posted date."""


class NewsListStatus(StrEnum):
    """The outcome of one ``list_news`` call.

    ``ok`` carries the page; ``repository_not_found`` means the named
    repository is not configured on the host.
    """

    OK = "ok"
    REPOSITORY_NOT_FOUND = "repository_not_found"


class NewsReadStatus(StrEnum):
    """The outcome of one ``read_news`` call.

    ``ok`` carries the header and body. The failure statuses are the
    distinct outcomes the spec separates: an item name the grammar rejects
    (``invalid_item_name``), a language tag the grammar rejects
    (``invalid_language``), an item the repository does not carry on disk
    (``item_not_found``), and a repository that is not configured
    (``repository_not_found``).
    """

    OK = "ok"
    INVALID_ITEM_NAME = "invalid_item_name"
    INVALID_LANGUAGE = "invalid_language"
    ITEM_NOT_FOUND = "item_not_found"
    REPOSITORY_NOT_FOUND = "repository_not_found"


class NewsCountStatus(StrEnum):
    """The outcome of one ``count_news`` call.

    ``ok`` carries the per-repository counts; ``repository_not_found``
    means the named repository is not configured on the host.
    """

    OK = "ok"
    REPOSITORY_NOT_FOUND = "repository_not_found"


@dataclass(frozen=True, slots=True)
class NewsEntry:
    """One news item in the listing.

    Attributes:
        repository: The repository whose ``metadata/news`` carries the item.
        name: The item name — its directory name under ``metadata/news``.
        posted: The posted date: the header's ``Posted`` field when the item
            parses, else the ``YYYY-MM-DD`` prefix of the item name, else
            ``None``.
        title: The header's ``Title`` field when it parses, else the item
            name.
        read: Whether the item's name sits in the repository's read-state
            list (spec: read state derives from the shared state lists).
        relevant: Whether the item's GLEP 42 display restrictions match the
            host. ``False`` when the item cannot be evaluated — an item with
            no readable text or an invalid one is never relevant.
        reason: Why the item could not be read or parsed, or why relevance
            could not be evaluated; ``None`` for an item that is fine.
    """

    repository: str
    name: str
    posted: str | None
    title: str
    read: bool
    relevant: bool
    reason: str | None


@dataclass(frozen=True, slots=True)
class NewsListResult:
    """The outcome of one ``list_news`` call.

    ``entries`` is one page of the listing, newest first; ``total`` counts
    every entry matching the filters so a client can page. ``reason``
    explains an empty-but-successful result (a named repository that
    carries no news) or a failure status.

    Attributes:
        status: What happened.
        entries: One page of entries.
        total: Every matching entry, across all pages.
        offset: The page's starting offset.
        limit: The page size the caller asked for.
        reason: The explanation for a failure status or an informational
            empty result; ``None`` otherwise.
    """

    status: NewsListStatus
    entries: tuple[NewsEntry, ...] = ()
    total: int = 0
    offset: int = 0
    limit: int = 0
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class NewsReadResult:
    """The outcome of one ``read_news`` call.

    ``header`` carries the parsed GLEP 42 header fields (``Title``,
    ``Author``, ``Posted``, ``Revision``, ``News-Item-Format`` — and any
    other ``Key: value`` line above the blank line), ``body`` the text
    after it. ``language`` is the language actually served; ``fallback``
    notes when it differs from the requested one. ``reason`` explains a
    validity problem or a missing text file.

    Attributes:
        status: What happened.
        repository: The requested repository, echoed.
        item: The requested item name, echoed.
        header: The parsed header fields; empty when no text was served.
        body: The item body; empty when no text was served.
        language: The language actually served (the requested one, or the
            English fallback).
        fallback: The note when the served language differs from the
            requested one; ``None`` otherwise.
        reason: The validity problem or missing-text explanation; ``None``
            when the item reads cleanly.
    """

    status: NewsReadStatus
    repository: str
    item: str
    header: dict[str, str] | None = None
    body: str = ""
    language: str = DEFAULT_LANGUAGE
    fallback: str | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class NewsCountEntry:
    """One repository's row in the count report.

    Attributes:
        repository: The repository name.
        unread: On-disk items whose name is not in the read-state list.
        read: On-disk items whose name is in the read-state list.
    """

    repository: str
    unread: int
    read: int


@dataclass(frozen=True, slots=True)
class NewsCountsResult:
    """The outcome of one ``count_news`` call.

    ``counts`` carries one row per repository that has a ``metadata/news``
    directory — a repository without one is omitted (spec: the count tools
    report per-repository and total counts). Per repository, ``unread`` and
    ``read`` sum to the number of items on disk.

    Attributes:
        status: What happened.
        counts: The per-repository rows, sorted by repository name.
        total_unread: The sum of the unread counts.
        total_read: The sum of the read counts.
        reason: The explanation for a failure status; ``None`` otherwise.
    """

    status: NewsCountStatus
    counts: tuple[NewsCountEntry, ...] = ()
    total_unread: int = 0
    total_read: int = 0
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class _NewsContext:
    """One call's Portage snapshot and the derived news paths.

    Attributes:
        portdb: The package-tree database API (untyped).
        vardb: The installed-database API (untyped).
        settings: The Portage settings snapshot (untyped).
        profile: The ``NewsManager``-style profile path — the active
            profile relative to the main repository's ``profiles``
            directory — or ``None`` when it cannot be determined.
        state_dir: The directory holding the ``news-<repo>.*`` state lists.
    """

    portdb: Any
    vardb: Any
    settings: Any
    profile: str | None
    state_dir: str


@dataclass(frozen=True, slots=True)
class _Row:
    """One discovered item before assembly — the wiring's output, the pure
    assembly's input.

    Attributes:
        repository: The repository carrying the item.
        name: The item name.
        posted: The header ``Posted`` field or the name's date prefix.
        title: The header ``Title`` field, when present.
        read: Whether the name sits in the repository's read-state list.
        reason: The read/validity problem, when any.
        text_path: The item's English text file when it exists — the file
            validity and relevance are judged from.
        item: The parsed ``NewsItem`` for ``text_path``, or ``None`` when
            there is no text file (untyped: Portage ships no types).
    """

    repository: str
    name: str
    posted: str | None
    title: str | None
    read: bool
    reason: str | None
    text_path: str | None
    item: Any


# --- The pure core: no Portage, no I/O beyond the state lists ----------------


def _name_date(name: str) -> str | None:
    """The ``YYYY-MM-DD`` prefix of an item name; ``None`` when absent.

    GLEP 42 names items ``YYYY-MM-DD-title``; the prefix is the posted
    date's fallback when the header does not parse (spec: unreadable items
    fall back to the item directory's date).
    """
    match = _DATE_PREFIX_RE.match(name)
    return match.group(0) if match is not None else None


def _split_item_text(text: str) -> tuple[dict[str, str], str]:
    """Split GLEP 42 item text into ``(header, body)`` — pure.

    The header is the ``Key: value`` lines above the first blank line; the
    body is everything after it. A file with no blank line is all header
    (the eselect module's ``sed`` behaviour: the header runs to EOF and the
    body is empty). Lines without a colon are ignored; a repeated key takes
    the later value.
    """
    header: dict[str, str] = {}
    body_lines: list[str] = []
    in_body = False
    for line in text.splitlines():
        if not in_body and line.strip() == "":
            in_body = True
            continue
        if in_body:
            body_lines.append(line)
            continue
        key, sep, value = line.partition(":")
        if sep and key.strip():
            header[key.strip()] = value.strip()
    return header, "\n".join(body_lines)


def _item_name_error(name: str) -> str | None:
    """Why *name* is not a usable item name; ``None`` when it is — pure.

    An item name is one path component under ``metadata/news``. The rules
    reject every form that could escape the directory or name something
    the discovery never lists (the ``_set_name_error`` precedent):

    - empty;
    - contains a path separator (``/``);
    - begins with ``.`` — hidden entries are repository infrastructure,
      never news items, and the discovery skips them.
    """
    if not name:
        return "the item name is empty"
    if "/" in name:
        return "the item name contains a path separator ('/')"
    if name.startswith("."):
        return "the item name begins with '.' — hidden entries are not news items"
    return None


def _language_error(language: str) -> str | None:
    """Why *language* is not a usable language tag; ``None`` when it is — pure.

    The language selects one ``<item>.<lang>.txt`` file inside the item
    directory, so it obeys the same single-path-component rules as an item
    name: a traversal-shaped tag is rejected before it reaches the
    filesystem (query-conventions: invalid input is reported, never
    silently widened).
    """
    if not language:
        return "the language parameter is empty"
    if "/" in language:
        return "the language parameter contains a path separator ('/')"
    if language.startswith("."):
        return "the language parameter begins with '.'"
    return None


def _read_names(path: str) -> frozenset[str]:
    """The item names in a state list file; a missing file reads as empty.

    Plain I/O — no Portage. The files are one item name per line
    (GLEP 42); blank lines are skipped. ``errors="replace"`` so a stray
    byte cannot fail a read of the state.
    """
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return frozenset(line.strip() for line in handle if line.strip())
    except FileNotFoundError:
        return frozenset()


def _read_text(path: str) -> str | None:
    """Read an item's text file; ``None`` when it vanished mid-call.

    ``errors="replace"`` mirrors ``NewsItem.parse``, so an undecodable byte
    survives as replacement text rather than failing the read.
    """
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return None


def _item_dirs(news_dir: str) -> tuple[str, ...]:
    """The sorted item-directory names under *news_dir* — the discovery.

    Only subdirectories are items: ``metadata/news`` also carries sync
    artifacts (``Manifest``, ``README``, timestamp files — spec: they are
    not listed). Hidden entries are infrastructure and skipped. The order
    is deterministic so pages are stable for an unchanged tree.
    """
    try:
        names = os.listdir(news_dir)
    except OSError:
        return ()
    items = [
        name
        for name in names
        if not name.startswith(".") and os.path.isdir(os.path.join(news_dir, name))
    ]
    return tuple(sorted(items))


def _order_rows(rows: tuple[_Row, ...]) -> tuple[_Row, ...]:
    """Sort rows newest first — pure (design decision: posted date, then name).

    Two stable passes: name ascending first, then posted date descending,
    so equal dates keep the deterministic name order and undated items
    (no header, no name prefix) sort last.
    """
    by_name = sorted(rows, key=lambda row: row.name)
    return tuple(sorted(by_name, key=lambda row: row.posted or "", reverse=True))


def _page(rows: tuple[_Row, ...], offset: int, limit: int) -> tuple[tuple[_Row, ...], int]:
    """Slice the ordered rows into one page; return ``(page, total)`` — pure.

    Python slicing already handles ``offset >= total`` as an empty page with
    the same total (the ``_paginate`` precedent in ``portage_sets``).
    """
    return rows[offset : offset + limit], len(rows)


def _assemble_entries(page: tuple[_Row, ...], relevance: dict[str, bool]) -> tuple[NewsEntry, ...]:
    """Assemble the listing page from ordered rows — pure.

    ``posted`` and ``title`` fall back to the name's date prefix and the
    name itself when the header is unavailable (spec: unreadable items are
    listed with a reason). ``relevance`` maps the row key ``repository/``
    ``name`` to the evaluated flag for every row on the page.
    """
    return tuple(
        NewsEntry(
            repository=row.repository,
            name=row.name,
            posted=row.posted,
            title=row.title or row.name,
            read=row.read,
            relevant=relevance[f"{row.repository}/{row.name}"],
            reason=row.reason,
        )
        for row in page
    )


def _assemble_counts(
    items_by_repo: dict[str, frozenset[str]], read_by_repo: dict[str, frozenset[str]]
) -> NewsCountsResult:
    """Assemble the count report — pure (spec: the count tools report
    per-repository and total counts).

    Counts are disk-based: an item is read when its name sits in the
    repository's read-state list, unread otherwise; names in a state list
    whose item is gone from disk are ignored, and unparseable items count
    (they are on disk). A repository with no items is omitted — it has no
    ``metadata/news`` directory worth reporting.
    """
    counts = tuple(
        NewsCountEntry(
            repository=repo,
            unread=len(items - read_by_repo.get(repo, frozenset())),
            read=len(items & read_by_repo.get(repo, frozenset())),
        )
        for repo, items in sorted(items_by_repo.items())
        if items
    )
    return NewsCountsResult(
        status=NewsCountStatus.OK,
        counts=counts,
        total_unread=sum(entry.unread for entry in counts),
        total_read=sum(entry.read for entry in counts),
    )


# --- The Portage wiring: lazy imports, one lock hold --------------------------


def _build_news_context() -> _NewsContext:
    """Build the one snapshot every news read in a call uses.

    The caller holds :data:`_PORTAGE_LOCK`. The trees come from the read
    adapter's builders (traps 1 and 7 live there); the profile path and the
    state directory are derived from them the way ``portage.news`` does.
    """
    settings = _build_settings()
    portdb = _build_portdb(settings)
    vardb = _build_vardb(settings)
    return _NewsContext(
        portdb=portdb,
        vardb=vardb,
        settings=settings,
        profile=_profile_relative(portdb, settings),
        state_dir=_state_dir(settings),
    )


def _profile_relative(portdb: Any, settings: Any) -> str | None:
    """The active profile relative to the main repository's ``profiles``.

    The ``NewsManager.__init__`` construction, reproduced so relevance is
    judged on exactly the profile string emerge uses: the realpath of the
    settings' ``profile_path`` with the main repository's ``profiles/``
    prefix removed. ``None`` when no profile can be determined — the
    caller then evaluates profile-restricted items against no profile,
    which matches none (design decision 4).
    """
    from portage.util import normalize_path

    main = portdb.repositories.mainRepoLocation()
    if main is None:
        return None
    profiles_base = os.path.join(str(main), "profiles" + os.sep)
    raw = getattr(settings, "profile_path", None)
    if not raw:
        return None
    # normalize_path is untyped (no stubs by design); coerce so the declared
    # return type holds.
    normalized = normalize_path(os.path.realpath(str(raw)))
    return str(normalized).removeprefix(profiles_base)


def _state_dir(settings: Any) -> str:
    """The directory holding the ``news-<repo>.*`` state lists.

    ``<EROOT>/var/lib/gentoo/news`` — the same construction
    ``portage.news.count_unread_news`` uses (``NEWS_LIB_PATH`` joined onto
    the settings' ``EROOT``), and where the eselect module writes.
    """
    from portage.const import NEWS_LIB_PATH

    return os.path.join(str(settings["EROOT"]), NEWS_LIB_PATH, "news")


def _state_path(context: _NewsContext, repo: str, kind: str) -> str:
    """One state list's path: ``<state_dir>/news-<repo>.<kind>``.

    ``kind`` is ``read`` or ``unread`` — the eselect module's file naming.
    """
    return os.path.join(context.state_dir, f"news-{repo}.{kind}")


def _select_repositories(
    context: _NewsContext, repository: str | None
) -> tuple[tuple[str, ...], str | None]:
    """The repositories a call covers, or the not-found reason — wiring.

    A named repository must be configured on the host; an unnamed call
    covers every configured repository, sorted for determinism.
    """
    configured = tuple(sorted(str(name) for name in context.portdb.getRepositories()))
    if repository is None:
        return configured, None
    if repository not in configured:
        return (), f"no repository named {repository!r} is configured on this host"
    return (repository,), None


def _repo_news_dir(context: _NewsContext, repo: str) -> str | None:
    """The repository's ``metadata/news`` directory path, or ``None``.

    ``None`` also means "no news to read": a repository whose location is
    unresolved (logged) or whose tree carries no ``metadata/news``
    directory contributes no items — most overlays carry none.
    """
    location = context.portdb.getRepositoryPath(repo)
    if location is None:
        logger.warning("news: repository %r has no resolved location", repo)
        return None
    news_dir = os.path.join(str(location), NEWS_PATH)
    return news_dir if os.path.isdir(news_dir) else None


def _english_text(news_dir: str, item: str) -> str | None:
    """The item's English text file path, or ``None`` when absent.

    GLEP 42 names the file ``<item>.en.txt`` inside the item directory;
    English is the canonical language both eselect and this adapter fall
    back to (spec: read_news serves the English file when the requested
    language is absent).
    """
    path = os.path.join(news_dir, item, f"{item}.{DEFAULT_LANGUAGE}.txt")
    return path if os.path.isfile(path) else None


def _build_news_item(text_path: str, item: str) -> Any:
    """Parse one item's text with Portage's own GLEP 42 parser.

    Trap (``docs/portage-api-traps.md``): ``NewsItem.parse`` reports an
    invalid item through ``writemsg_level`` — stderr in the daemon (ADR
    0002) — so a host carrying an invalid item logs a line per call; the
    tool result carries the reason anyway, so no client depends on the log
    (design decision 7). The caller holds :data:`_PORTAGE_LOCK`.
    """
    from portage.news import NewsItem

    return NewsItem(text_path, item)


def _item_is_relevant(context: _NewsContext, row: _Row) -> bool:
    """Whether *row*'s item matches the host — the relevance evaluation.

    An item with no readable text, an invalid one, or one whose
    profile restriction could not be evaluated (the row carries the
    reason) is never relevant — mirroring ``NewsManager.updateItems``,
    which skips invalid items. A valid item is judged by
    ``NewsItem.isRelevant`` — the same ``Display-If-*`` semantics emerge
    applies — against this call's snapshot.
    """
    if row.reason is not None or row.item is None:
        return False
    return bool(
        row.item.isRelevant(
            vardb=context.vardb,
            config=context.settings,
            profile=context.profile,
        )
    )


def _has_profile_restriction(item: Any) -> bool:
    """Whether *item* declares a ``Display-If-Profile`` restriction.

    Reads the parsed restrictions off ``NewsItem``; the restriction classes
    are public (``portage.news.__all__``), so the check is isinstance, not
    string sniffing.
    """
    from portage.news import DisplayProfileRestriction

    restrictions: Any = getattr(item, "restrictions", None) or {}
    return any(
        isinstance(restriction, DisplayProfileRestriction)
        for group in restrictions.values()
        for restriction in group
    )


def _invalid_reason(header: dict[str, str]) -> str:
    """The reason an item fails GLEP 42 validation — pure.

    ``NewsItem.isValid`` is the single judgment (Portage's own parser), so
    the reason stays honest about what is known: the observed
    ``News-Item-Format`` declaration when the header carries one, else the
    generic failure. Portage's detailed line went to the stderr log.
    """
    fmt = header.get("News-Item-Format")
    if fmt:
        return (
            "the item fails GLEP 42 validation; News-Item-Format "
            f"{fmt!r} is not a supported 1.x/2.0 declaration"
        )
    return (
        "the item fails GLEP 42 validation "
        "(News-Item-Format missing or a display restriction is invalid)"
    )


def _row_for(
    context: _NewsContext, repo: str, item: str, news_dir: str, read_names: frozenset[str]
) -> _Row:
    """Discover and parse one item into a row — the wiring half of a list.

    Resolves the English text file, splits its header, judges validity with
    Portage's parser, records the read state, and — when no profile could
    be determined — explains why a profile-restricted item cannot be
    evaluated (design decision 4). The caller holds :data:`_PORTAGE_LOCK`.
    """
    text_path = _english_text(news_dir, item)
    posted = _name_date(item)
    title: str | None = None
    reason: str | None = None
    news_item: Any = None
    if text_path is None:
        reason = (
            f"the item directory carries no {DEFAULT_LANGUAGE!r} text "
            f"file ({item}.{DEFAULT_LANGUAGE}.txt)"
        )
    else:
        text = _read_text(text_path)
        if text is None:
            reason = f"the item's text file {item}.{DEFAULT_LANGUAGE}.txt could not be read"
            text_path = None
        else:
            header, _ = _split_item_text(text)
            posted = header.get("Posted") or posted
            title = header.get("Title")
            news_item = _build_news_item(text_path, item)
            if not news_item.isValid():
                reason = _invalid_reason(header)
            elif context.profile is None and _has_profile_restriction(news_item):
                reason = (
                    "the active profile path is unset; the item's "
                    "Display-If-Profile restriction cannot be evaluated"
                )
    return _Row(
        repository=repo,
        name=item,
        posted=posted,
        title=title,
        read=item in read_names,
        reason=reason,
        text_path=text_path,
        item=news_item,
    )


def _collect_rows(context: _NewsContext, repos: tuple[str, ...]) -> tuple[_Row, ...]:
    """Every discovered row across *repos* — relevance not yet evaluated.

    The caller holds :data:`_PORTAGE_LOCK`.
    """
    rows: list[_Row] = []
    for repo in repos:
        news_dir = _repo_news_dir(context, repo)
        if news_dir is None:
            continue
        read_names = _read_names(_state_path(context, repo, "read"))
        for item in _item_dirs(news_dir):
            rows.append(_row_for(context, repo, item, news_dir, read_names))
    return tuple(rows)


# --- The public read entry points ----------------------------------------------


def list_news(
    repository: str | None = None,
    *,
    relevant_only: bool = False,
    offset: int = 0,
    limit: int | None = None,
) -> NewsListResult:
    """List every GLEP 42 news item on disk (spec: list_news enumerates
    every news item on disk).

    Read only: nothing is created, modified, or deleted — in particular the
    read state is never written here, and emerge's ``updateItems`` scan is
    never called (ADR 0015). The listing covers the named repository or
    every configured repository; each entry carries its read state and its
    relevance to the host.

    Relevance is computed only for the entries a call returns — the whole
    set only when ``relevant_only`` narrows it (design decision 4). The
    result paginates with ``offset``/``limit`` and reports the ``total``;
    the caller validates the pagination domain (query-conventions).

    Args:
        repository: The repository name, or ``None`` for every configured
            repository.
        relevant_only: When true, keep only the entries relevant to the
            host; when false (the default), keep every entry.
        offset: How many entries to skip (at least 0; caller-validated).
        limit: The page size (at least 1; the server-configured default —
            64 in the shipped configuration — when omitted;
            caller-validated).

    Returns:
        The :class:`NewsListResult` — ``ok`` with one page and the total,
        or ``repository_not_found`` with a reason.

    Raises:
        Exception: A failure inside Portage itself propagates unchanged.

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK` (trap 7).
    """
    if limit is None:
        limit = resolve_default_limit()
    with _PORTAGE_LOCK:
        context = _build_news_context()
        if context.profile is None:
            logger.warning(
                "news: no active profile path; profile-restricted items "
                "will be reported not relevant"
            )
        repos, repo_error = _select_repositories(context, repository)
        if repo_error is not None:
            return NewsListResult(
                status=NewsListStatus.REPOSITORY_NOT_FOUND,
                offset=offset,
                limit=limit,
                reason=repo_error,
            )
        rows = _collect_rows(context, repos)
        ordered = _order_rows(rows)
        relevance: dict[str, bool] = {}
        if relevant_only:
            relevance = {
                f"{row.repository}/{row.name}": _item_is_relevant(context, row) for row in ordered
            }
            ordered = tuple(row for row in ordered if relevance[f"{row.repository}/{row.name}"])
        page, total = _page(ordered, offset, limit)
        for row in page:
            key = f"{row.repository}/{row.name}"
            if key not in relevance:
                relevance[key] = _item_is_relevant(context, row)
        entries = _assemble_entries(page, relevance)
        reason = None
        if repository is not None and not rows:
            reason = f"repository {repository!r} carries no news items in {NEWS_PATH}"
    logger.debug(
        "listed %s news entries (page of %s, total %s, repository %s)",
        len(entries),
        limit,
        total,
        repository or "all",
    )
    return NewsListResult(
        status=NewsListStatus.OK,
        entries=entries,
        total=total,
        offset=offset,
        limit=limit,
        reason=reason,
    )


def read_news(repository: str, item: str, language: str | None = None) -> NewsReadResult:
    """Read one news item's header and body (spec: read_news returns an
    item's header and body).

    Read only: reading never changes the read state — marking is the mark
    tools' job (design decision 5). The language parameter selects the
    item's language file and falls back to English when the item does not
    ship the requested one, reporting the fallback (spec: read_news
    selects the item's language). An invalid item still reads: its text is
    served with the validity problem as the reason.

    Args:
        repository: The repository carrying the item.
        item: The item name — one path component under ``metadata/news``.
        language: The requested item language; the server-configured
            default (``[news].language`` — ``en`` in the shipped
            configuration) when omitted.

    Returns:
        The :class:`NewsReadResult` — ``ok`` with the header and body, or
        ``invalid_item_name`` / ``invalid_language`` / ``item_not_found`` /
        ``repository_not_found`` with a reason.

    Raises:
        Exception: A failure inside Portage itself propagates unchanged.

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK` (trap 7).
    """
    if language is None:
        language = resolve_news_language()
    name_error = _item_name_error(item)
    if name_error is not None:
        return NewsReadResult(
            status=NewsReadStatus.INVALID_ITEM_NAME,
            repository=repository,
            item=item,
            reason=name_error,
        )
    language_error = _language_error(language)
    if language_error is not None:
        return NewsReadResult(
            status=NewsReadStatus.INVALID_LANGUAGE,
            repository=repository,
            item=item,
            reason=language_error,
        )
    with _PORTAGE_LOCK:
        context = _build_news_context()
        repos, repo_error = _select_repositories(context, repository)
        if repo_error is not None:
            return NewsReadResult(
                status=NewsReadStatus.REPOSITORY_NOT_FOUND,
                repository=repository,
                item=item,
                reason=repo_error,
            )
        news_dir = _repo_news_dir(context, repository)
        item_dir = os.path.join(news_dir, item) if news_dir is not None else None
        if item_dir is None or not os.path.isdir(item_dir):
            return NewsReadResult(
                status=NewsReadStatus.ITEM_NOT_FOUND,
                repository=repository,
                item=item,
                reason=f"the repository {repository!r} carries no news item named {item!r}",
            )
        served, text, fallback, reason = _resolve_item_text(item_dir, item, language)
        if text is None:
            return NewsReadResult(
                status=NewsReadStatus.OK,
                repository=repository,
                item=item,
                header={},
                body="",
                language=served,
                reason=reason,
            )
        header, body = _split_item_text(text)
        if reason is None:
            news_item = _build_news_item(os.path.join(item_dir, f"{item}.{served}.txt"), item)
            if not news_item.isValid():
                reason = _invalid_reason(header)
    logger.debug("read news item %s/%s in %s", repository, item, served)
    return NewsReadResult(
        status=NewsReadStatus.OK,
        repository=repository,
        item=item,
        header=header,
        body=body,
        language=served,
        fallback=fallback,
        reason=reason,
    )


def _resolve_item_text(
    item_dir: str, item: str, language: str
) -> tuple[str, str | None, str | None, str | None]:
    """Resolve the text file to serve — ``(language, text, fallback, reason)``.

    The requested language's file when it exists; else the English file,
    with a fallback note when the two differ (spec: read_news selects the
    item's language). When neither exists the text is ``None`` and the
    reason says so — the item still exists, so the caller reports an empty
    successful read, not ``item_not_found``.
    """
    requested = os.path.join(item_dir, f"{item}.{language}.txt")
    if os.path.isfile(requested):
        text = _read_text(requested)
        if text is not None:
            return language, text, None, None
        return (
            language,
            None,
            None,
            f"the item's {language!r} text file could not be read",
        )
    english = os.path.join(item_dir, f"{item}.{DEFAULT_LANGUAGE}.txt")
    if os.path.isfile(english):
        text = _read_text(english)
        if text is not None:
            fallback = (
                f"the item ships no {language!r} text file; serving {DEFAULT_LANGUAGE}"
                if language != DEFAULT_LANGUAGE
                else None
            )
            return DEFAULT_LANGUAGE, text, fallback, None
        return (
            DEFAULT_LANGUAGE,
            None,
            None,
            f"the item's {DEFAULT_LANGUAGE!r} text file could not be read",
        )
    return (
        language,
        None,
        None,
        (
            f"the item directory carries no {DEFAULT_LANGUAGE!r} text file"
            if language == DEFAULT_LANGUAGE
            else f"the item directory carries no {language!r} or {DEFAULT_LANGUAGE!r} text file"
        ),
    )


def count_news(repository: str | None = None) -> NewsCountsResult:
    """Count the on-disk news items per repository (spec: the count tools
    report per-repository and total counts).

    Read only. The counts are disk-based and match the states ``list_news``
    reports: an item is read when its name sits in the repository's
    read-state list, unread otherwise; unparseable items count; names whose
    items are gone from disk are ignored. Parsing and relevance are never
    evaluated here — a count is a directory listing plus two state reads.

    Args:
        repository: The repository name, or ``None`` for every configured
            repository with a ``metadata/news`` directory.

    Returns:
        The :class:`NewsCountsResult` — ``ok`` with the per-repository rows
        and the totals, or ``repository_not_found`` with a reason.

    Raises:
        Exception: A failure inside Portage itself propagates unchanged.

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK` (trap 7).
    """
    with _PORTAGE_LOCK:
        context = _build_news_context()
        repos, repo_error = _select_repositories(context, repository)
        if repo_error is not None:
            return NewsCountsResult(status=NewsCountStatus.REPOSITORY_NOT_FOUND, reason=repo_error)
        items_by_repo: dict[str, frozenset[str]] = {}
        read_by_repo: dict[str, frozenset[str]] = {}
        for repo in repos:
            news_dir = _repo_news_dir(context, repo)
            if news_dir is None:
                continue
            items_by_repo[repo] = frozenset(_item_dirs(news_dir))
            read_by_repo[repo] = _read_names(_state_path(context, repo, "read"))
        result = _assemble_counts(items_by_repo, read_by_repo)
    logger.debug(
        "counted news (repository %s): %s unread, %s read",
        repository or "all",
        result.total_unread,
        result.total_read,
    )
    return result


# --- The mutation core: pure list logic, no Portage ----------------------------


class NewsRejection(StrEnum):
    """Why one item of a mark call was not applied.

    ``invalid_item_name`` is the item-name grammar rejecting the string;
    ``item_not_found`` is the item's absence from the repository's
    ``metadata/news`` directory (spec: an item not present on disk is
    reported as a failure with a reason without preventing the others).
    """

    INVALID_ITEM_NAME = "invalid_item_name"
    ITEM_NOT_FOUND = "item_not_found"


class NewsMarkStatus(StrEnum):
    """The outcome of one mark call.

    ``ok`` carries the per-item outcomes; ``repository_not_found`` means
    the named repository is not configured on the host.
    """

    OK = "ok"
    REPOSITORY_NOT_FOUND = "repository_not_found"


@dataclass(frozen=True, slots=True)
class RejectedItem:
    """One item of a mark call that was not applied, with the reason why.

    Attributes:
        item: The item name as the caller passed it.
        rejection: Why the item was not applied.
        reason: The human- and LLM-readable explanation.
    """

    item: str
    rejection: NewsRejection
    reason: str


@dataclass(frozen=True, slots=True)
class NewsMarkResult:
    """The outcome of one mark call.

    ``applied`` and ``rejected`` are in input order; an applied item is in
    the target state afterwards — including items that were already in it
    (marking is idempotent: an already-read item marked read succeeds
    without further change). ``reason`` explains a call-level failure
    (``repository_not_found``); it is ``None`` when the call is ``ok``.

    Attributes:
        status: What happened at the call level.
        reason: The explanation for a failure status; ``None`` otherwise.
        applied: The items now in the target state, in input order.
        rejected: The items not applied, each with its rejection and reason.
    """

    status: NewsMarkStatus
    reason: str | None = None
    applied: tuple[str, ...] = ()
    rejected: tuple[RejectedItem, ...] = ()


@dataclass(frozen=True, slots=True)
class _MarkApplication:
    """The pure core's output: the new list contents plus the outcomes.

    Attributes:
        new_unread: The unread list after the move — untouched names keep
            their order, appended names follow in input order.
        new_read: The read list after the move, same order rules.
        applied: The items in the target state, in input order.
        rejected: The items not applied, in input order.
    """

    new_unread: tuple[str, ...]
    new_read: tuple[str, ...]
    applied: tuple[str, ...]
    rejected: tuple[RejectedItem, ...]


STATE_DIR_MODE = 0o775
"""The mode the news state directory carries when this adapter creates it.

GLEP 42 asks for root-owned, portage-grouped, group-writable state with the
directory execute bit — ``0775`` is what the target host already carries and
what keeps eselect and emerge working alongside our writes (ADR 0015).
"""

STATE_FILE_MODE = 0o664
"""The mode the state list files carry (GLEP 42, ADR 0015).

The eselect module writes ``664`` and the existing host files are ``664``;
Portage's own ``NewsManager`` uses ``644`` for the files it rewrites — a
flap between the two is harmless, and ``664`` is the GLEP 42 contract.
"""


def _read_name_list(path: str) -> tuple[str, ...]:
    """The state list's names in file order; a missing file reads as empty.

    The ordered counterpart of :func:`_read_names`: the write path must
    preserve the order of the names it does not touch (the set form loses
    it). Plain I/O — no Portage.
    """
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return tuple(line.strip() for line in handle if line.strip())
    except FileNotFoundError:
        return ()


def _apply_marks(
    unread: Sequence[str],
    read: Sequence[str],
    items: Sequence[str],
    *,
    repository: str,
    marking_read: bool,
    present: Callable[[str], bool],
) -> _MarkApplication:
    """Move item names between the two state lists — pure (design decision 6).

    Every item is judged against the name grammar and then *present* (the
    injected disk oracle — the wiring's ``isdir`` check); a rejected item
    never blocks the others. An accepted item lands in the target list —
    appended when it is not there yet — and is removed from the other list,
    so a name the two lists disagree about (a crash between eselect's two
    rewrites can leave one in both) is repaired by any mark touching it.

    Marking an item already in the target state and absent from the other
    list changes nothing — the wiring skips the write on an unchanged
    result (the ``_apply_atoms`` precedent; spec: marking is idempotent).
    Input duplicates are deduped keeping first occurrence.
    """
    target = list(read if marking_read else unread)
    other = list(unread if marking_read else read)
    target_set = set(target)
    applied: list[str] = []
    rejected: list[RejectedItem] = []
    for item in dict.fromkeys(items):
        error = _item_name_error(item)
        if error is not None:
            rejected.append(RejectedItem(item, NewsRejection.INVALID_ITEM_NAME, error))
        elif not present(item):
            rejected.append(
                RejectedItem(
                    item,
                    NewsRejection.ITEM_NOT_FOUND,
                    f"the repository {repository!r} carries no news item named {item!r}",
                )
            )
        else:
            applied.append(item)
    accepted = set(applied)
    new_target = target + [item for item in applied if item not in target_set]
    new_other = [name for name in other if name not in accepted]
    if marking_read:
        return _MarkApplication(
            tuple(new_other), tuple(new_target), tuple(applied), tuple(rejected)
        )
    return _MarkApplication(tuple(new_target), tuple(new_other), tuple(applied), tuple(rejected))


# --- The mutation entry points: wiring -----------------------------------------


def _mark_news(repository: str, items: Sequence[str], *, marking_read: bool) -> NewsMarkResult:
    """The shared mark wiring (design decision 2, ADR 0015).

    The lists are read, the pure core moves the names, and the write runs
    only when the lists actually changed — under ``ensure_dirs`` for the
    state directory, the unread file's ``portage.locks`` sidecar lock (the
    ``NewsManager`` convention, so this serializes against emerge's scan),
    atomic writes, and secpass permissions (root, ``portage_gid``,
    ``STATE_FILE_MODE``). The read list is written first so a crash between
    the two rewrites leaves the mark in effect (our model reads the item as
    read); eselect's own window has the mirror-image shape. The ``.skip``
    file is never touched and ``NewsManager.updateItems`` is never called —
    reads and marks are the only writers of the two lists, and marks only
    ever move names between them.

    Args:
        repository: The repository whose state lists are edited.
        items: The item names to move (grammar-checked per item).
        marking_read: ``True`` for read, ``False`` for unread.

    Returns:
        The :class:`NewsMarkResult` — ``ok`` with the per-item outcomes, or
        ``repository_not_found`` with a reason.

    Raises:
        Exception: A failure inside Portage itself propagates unchanged.

    Note:
        Concurrent calls are serialized on :data:`_PORTAGE_LOCK` (trap 7);
        the sidecar lock serializes against emerge's news scan.
    """
    from portage.data import portage_gid
    from portage.locks import lockfile, unlockfile
    from portage.util import apply_secpass_permissions, ensure_dirs, write_atomic

    with _PORTAGE_LOCK:
        context = _build_news_context()
        _, repo_error = _select_repositories(context, repository)
        if repo_error is not None:
            return NewsMarkResult(NewsMarkStatus.REPOSITORY_NOT_FOUND, reason=repo_error)
        news_dir = _repo_news_dir(context, repository)
        unread_path = _state_path(context, repository, "unread")
        read_path = _state_path(context, repository, "read")
        current_unread = _read_name_list(unread_path)
        current_read = _read_name_list(read_path)
        application = _apply_marks(
            current_unread,
            current_read,
            items,
            repository=repository,
            marking_read=marking_read,
            present=lambda item: (
                news_dir is not None and os.path.isdir(os.path.join(news_dir, item))
            ),
        )
        if application.new_unread != current_unread or application.new_read != current_read:
            uid = int(context.settings["PORTAGE_INST_UID"])
            ensure_dirs(
                context.state_dir, uid=uid, gid=portage_gid, mode=STATE_DIR_MODE, mask=0o000
            )
            lock = lockfile(unread_path, wantnewlockfile=1)
            try:
                write_atomic(read_path, "".join(f"{name}\n" for name in application.new_read))
                write_atomic(unread_path, "".join(f"{name}\n" for name in application.new_unread))
            finally:
                unlockfile(lock)
            for path in (read_path, unread_path):
                if not apply_secpass_permissions(
                    path, uid=uid, gid=portage_gid, mode=STATE_FILE_MODE, mask=0o000
                ):
                    logger.warning("news: could not fully apply GLEP 42 permissions to %s", path)
    verb = "marked read" if marking_read else "marked unread"
    logger.debug(
        "%s %s news in %r: %s applied, %s rejected",
        verb,
        len(application.applied),
        repository,
        len(application.applied),
        len(application.rejected),
    )
    return NewsMarkResult(
        NewsMarkStatus.OK,
        applied=application.applied,
        rejected=application.rejected,
    )


def mark_news_read(repository: str, items: Sequence[str]) -> NewsMarkResult:
    """Move the items into the repository's read-state list.

    Partial application (spec: mark_news_read marks items read): every item
    present on disk lands in ``news-<repo>.read`` and leaves the unread
    list; each item not applied is reported with its rejection and reason —
    ``invalid_item_name`` (the grammar) or ``item_not_found`` (absent from
    the repository's ``metadata/news``). One bad name never blocks the
    others. An already-read item succeeds without the lists changing.

    Args:
        repository: The repository whose state lists are edited.
        items: The item names to mark read.

    Returns:
        The :class:`NewsMarkResult` carrying ``applied`` and ``rejected``.
    """
    return _mark_news(repository, items, marking_read=True)


def mark_news_unread(repository: str, items: Sequence[str]) -> NewsMarkResult:
    """Move the items into the repository's unread-state list.

    Symmetric to :func:`mark_news_read` (spec: mark_news_unread marks items
    unread): every item present on disk lands in ``news-<repo>.unread`` and
    leaves the read list; rejections are reported per item; an
    already-unread item succeeds without the lists changing.

    Args:
        repository: The repository whose state lists are edited.
        items: The item names to mark unread.

    Returns:
        The :class:`NewsMarkResult` carrying ``applied`` and ``rejected``.
    """
    return _mark_news(repository, items, marking_read=False)
