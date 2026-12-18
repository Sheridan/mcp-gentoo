"""Integration tests for the source-extraction facade pieces (add-source-extraction).

The extraction engine itself is unit-tested without Portage
(``tests/unit/test_source_extraction.py``); this file holds the real-Portage
coverage the project's test strategy assigns here: the DISTDIR accessor
against the host's actual Portage configuration, and the tool's session
gate and journal records against the real server (session-gate-boundary).
``portage`` is imported lazily inside the DISTDIR tests — a machine without
it must still be able to collect this directory (the
``test_portage_environment`` convention); the server tests talk through the
tool's own HTTP contract and plain filesystem facts.
"""

from __future__ import annotations

import json
import subprocess
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import call_payload

from mcp_gentoo import sync_state
from mcp_gentoo.source_extraction import DEFAULT_SCRATCH_ROOT

#: The curated test packages the extraction scenarios operate on
#: (tests/packages_for_tests). EXTRACT_ATOM carries clean single-tarball
#: versions — the seeded extraction lands on ``ok``; PARTIAL_ATOM's single
#: version carries the source tarball beside a plain-bz2 man page, which
#: is not a tar archive — the content-sniffed extraction reports
#: ``extract_failed`` for it and ``partial`` for the call, the natural
#: split the record test needs. Both atoms' ~amd64 keywords and the VM's
#: binhost break the tool's own download step on this environment (the
#: fetch hook's ``emerge --fetchonly`` refuses masked packages, and
#: returns the binary package instead of the distfile when one exists);
#: the seeding helper bridges either.
EXTRACT_ATOM = "app-text/html2text"
PARTIAL_ATOM = "net-misc/ipcalc-ng"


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


# --- the session gate and the journal (session-gate-boundary task 2.2) -----------


def test_operated_atoms_are_curated(package_list: tuple[str, ...]) -> None:
    """The atoms this file extracts are curated — the list is the
    sanctioned source, and curation drift fails loudly here instead of
    silently operating on unvetted packages (docs/test-packages.md)."""
    assert EXTRACT_ATOM in package_list, package_list
    assert PARTIAL_ATOM in package_list, package_list


def _journal_records(server: Any, tool: str) -> list[dict[str, Any]]:
    """The recorded calls of one tool in the server's active session."""
    calls_file = server.journal_root / str(server.session_id) / "tools_called.json"
    entries: dict[str, Any] = json.loads(calls_file.read_text(encoding="utf-8"))
    return [entry for entry in entries.values() if entry["tool"] == tool]


def _scratch_names() -> list[str]:
    """The default scratch root's entry names — ``[]`` when it does not exist."""
    root = Path(DEFAULT_SCRATCH_ROOT)
    return sorted(path.name for path in root.iterdir()) if root.exists() else []


def _extract_with_distfiles(server: Any, atom: str) -> dict[str, Any]:
    """One extraction whose distfiles are guaranteed present in DISTDIR.

    The tool's download step asks Portage (``emerge --fetchonly``), and on
    this environment that step cannot reliably produce distfiles: the VM's
    binhost makes the fetch return the binary package instead of the source
    archive, and keyword-masked versions are refused outright. Both are
    existing properties of the fetch hook against the host, not of what
    these tests exercise. The test bridges them the way a host that
    already built the package would have them: the first call reports every
    entry's status and URI, the test downloads each failed entry's URI into
    DISTDIR directly, and the second call finds its distfiles where the
    engine expects them. When nothing needed seeding — every distfile was
    already there — the first call's answer is returned as is.
    """
    payload = call_payload(server, "extract_package_source", {"package": atom})
    distdir = payload["distdir"]
    assert isinstance(distdir, str) and distdir, payload
    seeded = False
    for version in payload["versions"]:
        for entry in version["distfiles"]:
            uri = entry["uri"]
            if entry["status"] != "download_failed" or not uri:
                continue
            if not uri.startswith(("http://", "https://")):
                # A non-URI token (a rename quirk in the ebuild's SRC_URI)
                # is not seedable — the entry stays failed and the caller's
                # status assertion fails with the payload visible.
                continue
            target = Path(distdir) / entry["filename"]
            with urllib.request.urlopen(uri, timeout=120) as response:
                target.write_bytes(response.read())
            seeded = True
    if not seeded:
        return payload
    return call_payload(server, "extract_package_source", {"package": atom})


def test_extraction_without_a_session_is_refused(start_server: Any) -> None:
    """The extraction is a host write: with no session active it refuses
    ``no_active_session`` before any resolution, and nothing lands under
    the scratch root (spec: package-source-extraction session gate)."""
    server = start_server(session=False)
    before = _scratch_names()

    refused = call_payload(server, "extract_package_source", {"package": EXTRACT_ATOM})

    assert refused["status"] == "no_active_session", refused
    assert refused["reason"], refused
    assert _scratch_names() == before


def test_extraction_is_journaled_with_its_accounting(start_server: Any) -> None:
    """An extraction inside a session records the call: the journal entry
    carries the per-distfile accounting the response returned — paths,
    sizes, and file counts (spec: package-source-extraction session gate)."""
    server = start_server()

    payload = _extract_with_distfiles(server, EXTRACT_ATOM)

    assert payload["status"] == "ok", payload
    # The helper may record more than one call (the first attempt can be a
    # partial before the distfiles are seeded); the record under test is
    # the last one — it matches the response the client got.
    records = _journal_records(server, "extract_package_source")
    assert records, "the extraction is journaled"
    record = records[-1]
    assert record["finished"] is True
    assert record["parameters"] == {"package": EXTRACT_ATOM, "version": None}
    # The record is the response: the accounting never diverges from what
    # the client saw — the journal is the cleanup breadcrumb for it.
    assert record["result"] == payload
    assert any(
        entry["status"] in ("extracted", "already_extracted")
        for version in payload["versions"]
        for entry in version["distfiles"]
    ), payload


def test_partial_extraction_is_recorded(start_server: Any) -> None:
    """A partial extraction wrote files that still need cleaning — it is
    recorded like any other success (design decision 3).

    The split is the atom's own: its version carries the source tarball
    beside a plain-bz2 man page — not a tar archive, though the content
    sniff reads its magic as one — so the man page entry reports
    ``extract_failed`` while the source extracts, and the call is
    ``partial``. The record rides the partial path of the recording.
    """
    server = start_server()

    payload = _extract_with_distfiles(server, PARTIAL_ATOM)

    assert payload["status"] == "partial", payload
    statuses = [
        entry["status"] for version in payload["versions"] for entry in version["distfiles"]
    ]
    assert any(status in ("extracted", "already_extracted") for status in statuses), payload
    assert "extract_failed" in statuses, payload

    records = _journal_records(server, "extract_package_source")
    assert records, "the partial extraction is journaled"
    record = records[-1]
    assert record["finished"] is True
    assert record["result"] == payload


@pytest.fixture
def fake_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A synchronization as far as the daemon is concerned.

    The ``test_sync_guard.py`` fixture, local to keep this file
    self-contained: a dummy process's pid goes into the PID file the
    liveness-probe seam names, so the server's ``is_syncing`` reports the
    sync running without a real ``emerge --sync``.
    """
    dummy = subprocess.Popen(["sleep", "120"])
    try:
        pid_file = tmp_path / "sync.pid"
        pid_file.write_text(f"{dummy.pid}\n", encoding="utf-8")
        monkeypatch.setenv(sync_state.PID_FILE_ENV_VAR, str(pid_file))
        yield
    finally:
        dummy.terminate()
        dummy.wait(timeout=10)


def test_sync_refusal_fires_inside_a_session(fake_sync: None, start_server: Any) -> None:
    """The sync guard keeps its reach after the decorator-to-body move:
    inside a session the extraction refuses ``sync_in_progress`` while a
    sync runs (spec: the sync-guard convention). The atom name is a
    placeholder — the guard fires at handler entry, before any resolution.
    """
    server = start_server()  # a session is open, so the session gate admits

    payload = call_payload(
        server, "extract_package_source", {"package": "app-misc/no-such-package"}
    )

    assert payload["status"] == "sync_in_progress", payload
    assert payload["reason"], payload
