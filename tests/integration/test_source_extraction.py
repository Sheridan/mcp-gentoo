"""Integration tests for the source-extraction facade pieces (add-source-extraction).

The extraction engine itself is unit-tested without Portage
(``tests/unit/test_source_extraction.py``); this file holds the real-Portage
coverage the project's test strategy assigns here: the DISTDIR accessor
against the host's actual Portage configuration. ``portage`` is imported
lazily inside the tests — a machine without it must still be able to
collect this directory (the ``test_portage_environment`` convention).
"""

from __future__ import annotations

import pytest


def test_get_distdir_matches_the_portage_settings() -> None:
    """The facade returns the host's effective DISTDIR — read through
    Portage directly as the oracle, never a hardcoded path (task 1.1; the
    development host itself runs a non-default DISTDIR)."""
    portage = pytest.importorskip("portage")  # noqa: F841 - import for the skip guard
    from mcp_gentoo import portage_read

    settings = portage.config()
    oracle = settings.get("DISTDIR")
    assert isinstance(oracle, str) and oracle.strip(), "the host configuration must define DISTDIR"
    assert portage_read.get_distdir() == oracle


def test_get_distdir_is_absolute() -> None:
    """A relative DISTDIR would make every join depend on the daemon's
    working directory; the facade's value is used in joins, so it is
    absolute on any well-formed host."""
    pytest.importorskip("portage")
    from mcp_gentoo import portage_read

    distdir = portage_read.get_distdir()
    assert distdir.startswith("/")
