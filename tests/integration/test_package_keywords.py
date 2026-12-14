"""Integration tests for the keyword-configuration tools (add-package-keywords
task 6.1).

Everything here runs against the real server subprocess and the real Portage
library: the tools' contract is what the loader reads back, and a mock would
only reproduce assumptions. The mutation scenarios run against an **isolated
config root** — every server these tests start carries
``MCP_GENTOO_PORTAGE_CONFIG_ROOT`` pointed at a tmp directory, the seam the
keyword, set, and repository adapters share — so the real migration,
consolidation, and file-edit paths are exercised without touching the host's
``/etc/portage`` and without root. A session fixture proves the real
configuration is byte-identical after the run.

The scenarios need no tree — the tools never check the tree, by design — so
the scratch atoms are uuid-unique ``mcp-gentoo-test-*`` categories and the
suite is deterministic anywhere it runs (host or the QEMU VM, where the same
env seam redirects the server). The tree-facing coverage of the keyword
fields lives in ``test_package_inspection.py``.

The QEMU guest carries a functional ``dev-ruby/* ~amd64`` wildcard record
(``tests/qemu/install.sh`` — the ~60 component gems a per-package list
cannot enumerate). The fixture stays: the wildcard paths below are covered
deterministically against the isolated root instead of the live record, so
the suite never depends on — and never mutates — the guest's configuration.

``portage`` is imported lazily inside the tests that read the loader's view:
a machine without it can still collect the base server suite here.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from conftest import LiveServer
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

REAL_ACCEPT_KEYWORDS = Path("/etc/portage/package.accept_keywords")
REAL_LEGACY_KEYWORDS = Path("/etc/portage/package.keywords")
ORPHAN_NAME = ".package.accept_keywords.mcp-gentoo-migrating"


# --- harness ------------------------------------------------------------------


def _call(server: LiveServer, tool: str, arguments: dict[str, Any]) -> Any:
    """One authenticated tool call through a real session; the raw result."""

    async def run() -> Any:
        async with httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {server.token}"}, timeout=120
        ) as http:
            async with streamable_http_client(server.mcp_url, http_client=http) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return await session.call_tool(tool, arguments)

    return asyncio.run(run())


def _payload(result: Any) -> dict[str, Any]:
    """Parse a successful call's JSON payload."""
    assert not result.is_error
    return json.loads(result.content[0].text)


def _scratch_atom(prefix: str = "a") -> str:
    """A uuid-unique atom the loader grammar accepts; never a real package.

    The ``x`` before the hex is load-bearing: a digit-initial suffix can
    parse as a version, and a bare ``cat/pkg-<version>`` is not a valid
    dependency atom — Portage then rejects it (``invalid_atom``). A
    letter-initial suffix is always a plain package name (0 failures in
    5000 samples; ~3.7% of raw hex suffixes fail).
    """
    return f"mcp-gentoo-test-{prefix}/pkg-x{uuid.uuid4().hex[:8]}"


def _category(atom: str) -> str:
    return atom.split("/", 1)[0]


@pytest.fixture
def isolated_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The server's config root, isolated in a tmp directory.

    The variable is set before any server starts, so the subprocess inherits
    it and every path the tools resolve lands under *tmp_path*.
    """
    root = tmp_path / "portage-root"
    (root / "etc" / "portage").mkdir(parents=True)
    monkeypatch.setenv("MCP_GENTOO_PORTAGE_CONFIG_ROOT", str(root))
    return root


@pytest.fixture
def config_dir(isolated_root: Path) -> Path:
    """The keyword-configuration path under the isolated root (absent by default)."""
    return isolated_root / "etc" / "portage" / "package.accept_keywords"


@pytest.fixture
def legacy_file(isolated_root: Path) -> Path:
    """The legacy ``package.keywords`` path under the isolated root."""
    return isolated_root / "etc" / "portage" / "package.keywords"


@pytest.fixture(scope="session", autouse=True)
def real_config_untouched() -> Iterator[None]:
    """The isolation seam holds: the host's real keyword configuration is
    byte-identical after the module's tests — the servers never see ``/``."""

    def snapshot() -> dict[str, str]:
        out: dict[str, str] = {}
        for path in (REAL_ACCEPT_KEYWORDS, REAL_LEGACY_KEYWORDS):
            if path.is_dir():
                for entry in sorted(path.rglob("*")):
                    if entry.is_file():
                        out[str(entry)] = entry.read_bytes().hex()
            elif path.is_file():
                out[str(path)] = path.read_bytes().hex()
        return out

    before = snapshot()
    yield
    assert snapshot() == before, "the real /etc/portage keyword configuration changed"


def _loader_tokens(root: Path, atom: str) -> tuple[str, ...]:
    """What Portage's own loader sees for *atom* under the isolated root.

    The loader is the contract: a record the tools write is only real if
    ``portage.config``'s merged view carries it (traps 32–33).
    """
    from portage import config as portage_config

    settings = portage_config(config_root=str(root), env=dict(os.environ))
    tokens: list[str] = []
    for group in settings.pkeywordsdict.get(atom, {}).values():
        for token in group:
            if token not in tokens:
                tokens.append(token)
    return tuple(tokens)


# --- the round-trip: write, read back through the loader -----------------------


def test_add_writes_the_canonical_record_and_the_loader_sees_it(
    isolated_root: Path, config_dir: Path, start_server: Any
) -> None:
    atom = _scratch_atom()
    server = start_server()
    payload = _payload(_call(server, "add_keywords", {"packages": [atom], "keywords": ["~amd64"]}))
    assert payload["status"] == "ok"
    (applied,) = payload["applied"]
    assert applied["added"] == ["~amd64"]
    assert applied["already_present"] == []
    record = config_dir / _category(atom)
    assert record.read_text() == f"{atom} ~amd64\n"
    assert _loader_tokens(isolated_root, atom) == ("~amd64",)


def test_remove_withdraws_tokens_and_the_loader_loses_them(
    isolated_root: Path, config_dir: Path, start_server: Any
) -> None:
    atom = _scratch_atom()
    category_file = config_dir / _category(atom)
    category_file.parent.mkdir(parents=True)
    category_file.write_text(f"{atom} ~amd64 ~x86\n", encoding="utf-8")
    server = start_server()

    payload = _payload(
        _call(server, "remove_keywords", {"packages": [atom], "keywords": ["~amd64"]})
    )
    (applied,) = payload["applied"]
    assert applied["removed"] == ["~amd64"]
    assert category_file.read_text() == f"{atom} ~x86\n"
    assert _loader_tokens(isolated_root, atom) == ("~x86",)

    payload = _payload(_call(server, "remove_keywords", {"packages": [atom], "keywords": ["~x86"]}))
    (applied,) = payload["applied"]
    assert applied["removed"] == ["~x86"]
    assert category_file.read_text() == ""  # the record is gone; the file stays
    assert _loader_tokens(isolated_root, atom) == ()


# --- the listing ----------------------------------------------------------------


def test_list_reports_records_and_honours_the_filters(
    isolated_root: Path, config_dir: Path, start_server: Any
) -> None:
    atom_a, atom_b = _scratch_atom("a"), _scratch_atom("b")
    config_dir.mkdir()
    (config_dir / _category(atom_a)).write_text(f"{atom_a} ~amd64\n", encoding="utf-8")
    (config_dir / _category(atom_b)).write_text(
        f"{atom_b} ~x86 ~arm64\n{atom_b} **\n", encoding="utf-8"
    )
    server = start_server()

    payload = _payload(_call(server, "list_configured_keywords", {}))
    assert payload["status"] == "ok"
    assert payload["entries"] == [
        {"atom": atom_a, "tokens": ["~amd64"]},
        {"atom": atom_b, "tokens": ["~x86", "~arm64"]},
        {"atom": atom_b, "tokens": ["**"]},
    ]

    payload = _payload(
        _call(server, "list_configured_keywords", {"atom": f"{_category(atom_a)}/*"})
    )
    assert payload["entries"] == [{"atom": atom_a, "tokens": ["~amd64"]}]

    payload = _payload(_call(server, "list_configured_keywords", {"atom": atom_b}))
    assert payload["entries"] == [
        {"atom": atom_b, "tokens": ["~x86", "~arm64"]},
        {"atom": atom_b, "tokens": ["**"]},
    ]

    payload = _payload(_call(server, "list_configured_keywords", {"atom": "garbage"}))
    assert payload["status"] == "invalid_atom"
    assert "cat/*" in payload["reason"]


# --- migration -------------------------------------------------------------------


def test_a_single_file_migrates_on_write_and_reads_never_migrate(
    isolated_root: Path, config_dir: Path, start_server: Any
) -> None:
    atom_a, atom_b = _scratch_atom("a"), _scratch_atom("b")
    config_dir.write_text(f"# note\n{atom_a} ~amd64\n{atom_b} ~x86\n\n# orphan\n", encoding="utf-8")
    server = start_server()

    # A read sees the file form and leaves it exactly as it is.
    payload = _payload(_call(server, "list_configured_keywords", {}))
    assert len(payload["entries"]) == 2
    assert config_dir.is_file()

    payload = _payload(_call(server, "add_keywords", {"packages": [atom_a], "keywords": ["~x86"]}))
    assert payload["status"] == "ok"
    assert config_dir.is_dir()
    assert (config_dir / _category(atom_a)).read_text() == (f"# note\n{atom_a} ~amd64 ~x86\n")
    assert (config_dir / _category(atom_b)).read_text() == f"{atom_b} ~x86\n"
    assert (config_dir / "_unclassified_").read_text() == "# orphan\n"
    assert not (config_dir.parent / ORPHAN_NAME).exists()
    assert _loader_tokens(isolated_root, atom_a) == ("~amd64", "~x86")


def test_migration_blocked_by_wildcards_touches_nothing(
    isolated_root: Path, config_dir: Path, start_server: Any
) -> None:
    atom = _scratch_atom()
    original = f"# keep\nmcp-gentoo-test-w/* ~amd64\n{atom} ~x86\n"
    config_dir.write_text(original, encoding="utf-8")
    server = start_server()

    payload = _payload(_call(server, "add_keywords", {"packages": [atom], "keywords": ["~arm64"]}))
    assert payload["status"] == "migration_blocked_by_wildcards"
    assert "line 2" in payload["reason"]
    assert "mcp-gentoo-test-w/* ~amd64" in payload["reason"]
    assert config_dir.is_file()
    assert config_dir.read_text() == original
    assert not (config_dir.parent / ORPHAN_NAME).exists()


# --- consolidation and the legacy drain ------------------------------------------


def test_scattered_records_consolidate_and_the_legacy_file_drains(
    isolated_root: Path, config_dir: Path, legacy_file: Path, start_server: Any
) -> None:
    atom, other = _scratch_atom("a"), _scratch_atom("b")
    config_dir.mkdir()
    (config_dir / "misc").write_text(f"# keep me\n{other} ~ppc\n{atom} ~amd64\n", encoding="utf-8")
    legacy_file.write_text(f"{atom} ~arm64\n{other} ~sparc\n", encoding="utf-8")
    server = start_server()

    payload = _payload(_call(server, "add_keywords", {"packages": [atom], "keywords": ["~x86"]}))
    assert payload["status"] == "ok"
    (applied,) = payload["applied"]
    assert applied["added"] == ["~x86"]
    # Scan order: the directory's records first, then the legacy file's.
    assert [
        (rec["file"], rec["line_number"], rec["tokens"]) for rec in applied["consolidated_from"]
    ] == [
        (str(config_dir / "misc"), 3, ["~amd64"]),
        (str(legacy_file), 1, ["~arm64"]),
    ]
    canonical = config_dir / _category(atom)
    assert canonical.read_text() == f"{atom} ~amd64 ~arm64 ~x86\n"
    assert (config_dir / "misc").read_text() == f"# keep me\n{other} ~ppc\n"
    assert legacy_file.read_text() == f"{other} ~sparc\n"  # never deleted, never restructured
    assert _loader_tokens(isolated_root, atom) == ("~amd64", "~arm64", "~x86")


# --- the wildcard gates ------------------------------------------------------------


def test_a_covering_wildcard_gates_add_and_remove_but_not_a_disjoint_token(
    config_dir: Path, start_server: Any
) -> None:
    target, wildcard = _scratch_atom("a"), "mcp-gentoo-test-a/*"
    config_dir.mkdir()
    (config_dir / _category(target)).write_text(f"{wildcard} ~amd64\n", encoding="utf-8")
    server = start_server()

    payload = _payload(
        _call(server, "add_keywords", {"packages": [target], "keywords": ["~amd64"]})
    )
    (rejected,) = payload["rejected"]
    assert rejected["reason"] == "covered_by_wildcard"
    assert rejected["covering"][0]["atom"] == wildcard
    assert rejected["covering"][0]["line_number"] == 1
    assert rejected["covering"][0]["file"] == str(config_dir / _category(target))

    payload = _payload(
        _call(server, "remove_keywords", {"packages": [target], "keywords": ["~amd64"]})
    )
    (rejected,) = payload["rejected"]
    assert rejected["reason"] == "covered_by_wildcard"

    # A disjoint token is not this call's business: the add proceeds, the
    # wildcard record stays verbatim beside it.
    payload = _payload(_call(server, "add_keywords", {"packages": [target], "keywords": ["~x86"]}))
    assert payload["status"] == "ok"
    assert (config_dir / _category(target)).read_text() == (f"{wildcard} ~amd64\n{target} ~x86\n")


# --- the guaranteed refusals ---------------------------------------------------------


def test_the_error_statuses_read_as_instructions(config_dir: Path, start_server: Any) -> None:
    server = start_server()

    payload = _payload(_call(server, "add_keywords", {"packages": [], "keywords": ["~amd64"]}))
    assert payload["status"] == "empty_parameter"
    assert "packages" in payload["reason"]

    payload = _payload(
        _call(server, "add_keywords", {"packages": [_scratch_atom()], "keywords": ["-x86"]})
    )
    assert payload["status"] == "invalid_keyword"
    assert "-x86" in payload["reason"]

    payload = _payload(
        _call(
            server,
            "add_keywords",
            {"packages": ["mcp-gentoo-test-a/pkg-1.2.3"], "keywords": ["~amd64"]},
        )
    )
    (rejected,) = payload["rejected"]
    assert rejected["reason"] == "invalid_atom"

    payload = _payload(
        _call(server, "remove_keywords", {"packages": [_scratch_atom()], "keywords": ["~amd64"]})
    )
    (rejected,) = payload["rejected"]
    assert rejected["reason"] == "not_found"

    payload = _payload(
        _call(server, "add_keywords", {"packages": ["mcp-gentoo-test-a/*"], "keywords": ["~amd64"]})
    )
    (rejected,) = payload["rejected"]
    assert rejected["reason"] == "category_wildcard_unsupported"
    assert "once per package" in rejected["detail"]

    # Every refusal was guaranteed: not one file was created.
    assert not config_dir.exists()
