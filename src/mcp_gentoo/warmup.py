"""Startup warm-up: pre-read the tree's metadata into the OS page cache.

The USE-flag tools scan the whole tree per call (design decision 1 of the
``add-use-flags`` change): the measured cost on the target host is ~157 s
cold versus ~8 s warm, because the scan is I/O-bound against the
network-backed tree and the page cache is what makes warm fast. A daemon
thread started with the server plain-reads every md5-cache entry and every
package ``metadata.xml`` at startup, so the first real request already
runs warm.

The warm-up is plain file I/O — it deliberately does not touch Portage's
database API, so it needs no Portage lock and cannot block a request; the
repository paths come from the typed facade (ADR 0003), everything else
is ``os`` and ``open``. It is best-effort: missing files are skipped
(most overlays carry no md5-cache at all), failures are logged to stderr
(ADR 0002) and never propagate — the server serves regardless, warm or
not.
"""

from __future__ import annotations

import logging
import os
import threading
import time

from mcp_gentoo import portage_read

logger = logging.getLogger(__name__)

WARMUP_THREAD_NAME = "mcp-gentoo-warmup"
"""The warm-up thread's name — it shows up in thread dumps and logs."""


def _read_file(path: str) -> bool:
    """Plain-read one file into the page cache; ``True`` when readable.

    The content is discarded — the point is the page cache, not the data.
    An unreadable file counts as skipped: a missing entry is normal here
    (most overlays carry no md5-cache), so nothing raises.
    """
    try:
        with open(path, "rb") as handle:
            handle.read()
        return True
    except OSError:
        return False


def _warm_repository(repo: str) -> tuple[int, int]:
    """Pre-read every md5-cache entry and ``metadata.xml`` under *repo*.

    One ``os.walk`` per repository routes each file: everything under
    ``metadata/md5-cache`` is read, and so is every file named
    ``metadata.xml``. Returns ``(read, skipped)``.
    """
    cache_root = os.path.join(repo, "metadata", "md5-cache")
    read = skipped = 0
    for root, _dirs, files in os.walk(repo):
        in_cache = root == cache_root or root.startswith(cache_root + os.sep)
        for name in files:
            if in_cache or name == "metadata.xml":
                if _read_file(os.path.join(root, name)):
                    read += 1
                else:
                    skipped += 1
    return read, skipped


def warm_page_cache(repos: list[str] | tuple[str, ...]) -> tuple[int, int]:
    """Pre-read the metadata files of every configured repository.

    The synchronous thread body: one line per repository at debug level,
    a summary at info level. A repository that raises is logged and
    skipped — warm-up never propagates a failure.
    """
    total_read = total_skipped = 0
    started = time.monotonic()
    for repo in repos:
        try:
            read, skipped = _warm_repository(repo)
        except Exception:
            logger.exception("warm-up failed for %s", repo)
            continue
        total_read += read
        total_skipped += skipped
        logger.debug("warm-up read %s files from %s", read, repo)
    logger.info(
        "warm-up complete: %s files pre-read, %s skipped, in %.1fs",
        total_read,
        total_skipped,
        time.monotonic() - started,
    )
    return total_read, total_skipped


def start_warmup() -> threading.Thread:
    """Start the warm-up daemon thread and return it.

    The thread resolves the repository paths through the typed facade
    (brief Portage access under the lock, before requests compete) and
    then plain-reads. Any failure — including a failure to resolve the
    paths — is logged and never propagates: warm-up is best-effort, and
    the server serves regardless.
    """

    def _run() -> None:
        try:
            repos = portage_read.repository_paths()
        except Exception:
            logger.exception("warm-up could not resolve repository paths; skipping")
            return
        try:
            warm_page_cache(repos)
        except Exception:
            logger.exception("warm-up failed")

    thread = threading.Thread(target=_run, name=WARMUP_THREAD_NAME, daemon=True)
    thread.start()
    logger.debug("started warm-up thread %s", WARMUP_THREAD_NAME)
    return thread
