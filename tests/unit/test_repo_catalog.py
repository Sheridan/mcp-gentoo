"""Unit tests for the remote catalog reader (:mod:`mcp_gentoo.repo_catalog`).

The download is the only network touchpoint; these tests monkeypatch
``_download`` and exercise the parser over a fixture document directly, so the
suite runs with no network and imports no Portage. The real catalog at
``api.gentoo.org`` is covered by ``tests/integration``.
"""

from __future__ import annotations

from typing import Any

import pytest

from mcp_gentoo import repo_catalog
from mcp_gentoo.repo_catalog import (
    CatalogEntry,
    CatalogStatus,
    _parse_catalog,
    fetch_catalog,
)

#: A fixture in the real catalog's shape: a DOCTYPE, an ``xmlns=""`` default
#: namespace, a full repo, a repo with no source, and a nameless repo that must
#: be skipped.
FIXTURE = b"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE repositories SYSTEM "https://www.gentoo.org/dtd/repositories.dtd">
<repositories xmlns="" version="1.0">
  <repo quality="experimental" status="unofficial">
    <name>guru</name>
    <description lang="en">Gentoo Guru overlay</description>
    <homepage>https://gentoo.github.io</homepage>
    <owner type="person"><email>x@example.invalid</email><name>X</name></owner>
    <source type="git">https://github.com/gentoo-mirror/guru.git</source>
    <feed>https://example.invalid/feed</feed>
  </repo>
  <repo>
    <name>no-source</name>
    <description>A repository that declares no source</description>
  </repo>
  <repo>
    <description>Nameless, so skipped</description>
    <source type="git">https://example.invalid/skipped.git</source>
  </repo>
</repositories>
"""


def test_parse_catalog_extracts_name_description_and_first_source() -> None:
    entries = _parse_catalog(FIXTURE)
    assert entries[0] == CatalogEntry(
        name="guru",
        description="Gentoo Guru overlay",
        source_type="git",
        source_uri="https://github.com/gentoo-mirror/guru.git",
    )


def test_parse_catalog_skips_nameless_and_handles_missing_source() -> None:
    entries = _parse_catalog(FIXTURE)
    assert [entry.name for entry in entries] == ["guru", "no-source"]
    assert entries[1].source_type is None
    assert entries[1].source_uri is None


def test_parse_catalog_raises_on_malformed_xml() -> None:
    with pytest.raises(Exception):
        _parse_catalog(b"<repositories><repo>")


def _mock_download(monkeypatch: pytest.MonkeyPatch, result: Any) -> None:
    def fake_download(url: str, timeout: float) -> bytes:
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(repo_catalog, "_download", fake_download)


def test_fetch_catalog_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_download(monkeypatch, FIXTURE)
    result = fetch_catalog()
    assert result.status is CatalogStatus.OK
    assert [entry.name for entry in result.entries] == ["guru", "no-source"]
    assert result.reason is None


def test_fetch_catalog_network_failure_advises_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_download(monkeypatch, TimeoutError("timed out"))
    result = fetch_catalog()
    assert result.status is CatalogStatus.FETCH_FAILED
    assert result.entries == ()
    assert result.reason is not None
    assert "try again later" in result.reason


def test_fetch_catalog_parse_failure_is_not_a_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_download(monkeypatch, b"<not valid xml")
    result = fetch_catalog()
    assert result.status is CatalogStatus.FETCH_FAILED
    assert result.entries == ()
    assert result.reason is not None
    assert "could not be parsed" in result.reason


def test_fetch_catalog_passes_timeout_and_url(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_download(url: str, timeout: float) -> bytes:
        seen["url"] = url
        seen["timeout"] = timeout
        return FIXTURE

    monkeypatch.setattr(repo_catalog, "_download", fake_download)
    fetch_catalog(timeout=3.5, url="https://example.invalid/catalog.xml")
    assert seen == {"url": "https://example.invalid/catalog.xml", "timeout": 3.5}
