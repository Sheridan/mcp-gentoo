"""Integration tests for the package-masking tools (add-package-masking task 5.1).

Everything here runs against the real server subprocess and the real Portage
library: the tools' contract is what the loader reads back, and a mock would
only reproduce assumptions. The mutation scenarios run against an **isolated
config root** — every server these tests start carries
``MCP_GENTOO_PORTAGE_CONFIG_ROOT`` pointed at a tmp directory, the seam the
set, repository, keyword, and masking adapters share — so the real migration,
consolidation, and file-edit paths are exercised without touching the host's
``/etc/portage`` and without root. A session fixture proves the real
configuration is byte-identical after the run.

The scenarios need no tree — the tools never check the tree, by design — so
the scratch atoms are uuid-unique ``mcp-gentoo-test-*`` categories and the
suite is deterministic anywhere it runs (host or the QEMU VM, where the same
env seam redirects the server). The loader read-back goes through
``MaskManager``'s merged view, the same stance the keyword integration takes
with ``pkeywordsdict``.

The QEMU guest carries both mask families as build-time fixtures
(``tests/qemu/install.sh`` — directory form, scratch records only). The
fixture stays for realism: every mutation scenario runs against the per-test
isolated root, and the profile-override scenario builds its own scratch
repository rather than leaning on tree state — the suite never depends on,
and never mutates, the guest's real configuration.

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

REAL_MASK = Path("/etc/portage/package.mask")
REAL_UNMASK = Path("/etc/portage/package.unmask")
MASK_ORPHAN_NAME = ".package.mask.mcp-gentoo-migrating"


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
def mask_dir(isolated_root: Path) -> Path:
    """The ``package.mask`` path under the isolated root (absent by default)."""
    return isolated_root / "etc" / "portage" / "package.mask"


@pytest.fixture
def unmask_dir(isolated_root: Path) -> Path:
    """The ``package.unmask`` path under the isolated root (absent by default)."""
    return isolated_root / "etc" / "portage" / "package.unmask"


@pytest.fixture(scope="session", autouse=True)
def real_config_untouched() -> Iterator[None]:
    """The isolation seam holds: the host's real mask configuration is
    byte-identical after the module's tests — the servers never see ``/``."""

    def snapshot() -> dict[str, str]:
        out: dict[str, str] = {}
        for path in (REAL_MASK, REAL_UNMASK):
            if path.is_dir():
                for entry in sorted(path.rglob("*")):
                    if entry.is_file():
                        out[str(entry)] = entry.read_bytes().hex()
            elif path.is_file():
                out[str(path)] = path.read_bytes().hex()
        return out

    before = snapshot()
    yield
    assert snapshot() == before, "the real /etc/portage mask configuration changed"


def _loader_records(root: Path, atom: str) -> tuple[frozenset[str], frozenset[str]]:
    """What Portage's own ``MaskManager`` sees for *atom* under the isolated root.

    The loader is the contract: a record the tools write is only real if the
    merged mask view carries it — the same stance the keyword integration
    takes with ``pkeywordsdict``.
    """
    from portage import config as portage_config

    settings = portage_config(config_root=str(root), env=dict(os.environ))
    manager = settings._mask_manager
    masks = frozenset(str(entry) for entry in manager._pmaskdict.get(atom, ()))
    unmasks = frozenset(str(entry) for entry in manager._punmaskdict.get(atom, ()))
    return masks, unmasks


def _profile_mask_verdict(root: Path, cpv: str, repo: str) -> Any:
    """MaskManager's own verdict for *cpv* under the isolated root.

    ``getMaskAtom`` returns the matching profile mask atom while the package
    is masked, and ``None`` once a user unmask entry cancels it — the exact
    rule ``unmask_package`` promises, read through Portage itself rather
    than a reimplementation.
    """
    from portage import config as portage_config

    settings = portage_config(config_root=str(root), env=dict(os.environ))
    manager = settings._mask_manager
    return manager.getMaskAtom(cpv, "0", repo)


# --- the round-trip: write, read back through the loader -----------------------


def test_mask_writes_the_record_and_the_loader_sees_it(
    isolated_root: Path, mask_dir: Path, start_server: Any
) -> None:
    atom = _scratch_atom()
    server = start_server()
    payload = _payload(
        _call(server, "mask_package", {"packages": [atom], "reason": "broken build"})
    )
    assert payload["status"] == "ok"
    (applied,) = payload["applied"]
    assert applied["added"] is True
    assert applied["already_masked"] is False
    assert (mask_dir / _category(atom)).read_text() == f"{atom} # broken build\n"
    masks, unmasks = _loader_records(isolated_root, atom)
    assert atom in masks
    assert unmasks == frozenset()


def test_unmask_removes_the_record_and_the_loader_sees_the_entry(
    isolated_root: Path, mask_dir: Path, unmask_dir: Path, start_server: Any
) -> None:
    atom = _scratch_atom()
    mask_dir.mkdir()
    (mask_dir / _category(atom)).write_text(f"{atom} # broken build\n", encoding="utf-8")
    server = start_server()

    payload = _payload(_call(server, "unmask_package", {"packages": [atom]}))
    assert payload["status"] == "ok"
    (applied,) = payload["applied"]
    assert applied["added"] is True
    assert [(r["file"], r["line_number"], r["reason"]) for r in applied["removed_mask"]] == [
        (str(mask_dir / _category(atom)), 1, "broken build")
    ]
    assert (mask_dir / _category(atom)).read_text() == ""  # the record is gone; the file stays
    assert (unmask_dir / _category(atom)).read_text() == f"{atom}\n"
    masks, unmasks = _loader_records(isolated_root, atom)
    assert masks == frozenset()
    assert atom in unmasks


def test_mask_package_clears_the_unmask_record_that_would_cancel(
    isolated_root: Path, unmask_dir: Path, start_server: Any
) -> None:
    atom = _scratch_atom()
    unmask_dir.mkdir()
    (unmask_dir / _category(atom)).write_text(f"{atom}\n", encoding="utf-8")
    server = start_server()

    payload = _payload(_call(server, "mask_package", {"packages": [atom], "reason": "regression"}))
    assert payload["status"] == "ok"
    (applied,) = payload["applied"]
    assert applied["added"] is True
    assert [(r["file"], r["line_number"], r["atom"]) for r in applied["removed_unmask"]] == [
        (str(unmask_dir / _category(atom)), 1, atom)
    ]
    assert (unmask_dir / _category(atom)).read_text() == ""
    masks, unmasks = _loader_records(isolated_root, atom)
    assert atom in masks
    assert unmasks == frozenset()


# --- the listing ----------------------------------------------------------------


def test_list_reports_both_families_and_honours_the_filters(
    mask_dir: Path, unmask_dir: Path, start_server: Any
) -> None:
    atom_a, atom_b = _scratch_atom("a"), _scratch_atom("b")
    mask_dir.mkdir()
    (mask_dir / _category(atom_a)).write_text(f"{atom_a} # reason a\n", encoding="utf-8")
    unmask_dir.mkdir()
    (unmask_dir / _category(atom_b)).write_text(f"{atom_b}\n", encoding="utf-8")
    server = start_server()

    payload = _payload(_call(server, "list_configured_masks", {}))
    assert payload["status"] == "ok"
    assert payload["reason"] is None
    assert payload["masks"] == [{"atom": atom_a, "reason": "reason a"}]
    assert payload["unmasks"] == [{"atom": atom_b}]

    payload = _payload(_call(server, "list_configured_masks", {"atom": f"{_category(atom_a)}/*"}))
    assert payload["masks"] == [{"atom": atom_a, "reason": "reason a"}]
    assert payload["unmasks"] == []

    payload = _payload(_call(server, "list_configured_masks", {"atom": atom_b}))
    assert payload["masks"] == []
    assert payload["unmasks"] == [{"atom": atom_b}]

    payload = _payload(_call(server, "list_configured_masks", {"atom": "garbage"}))
    assert payload["status"] == "invalid_atom"
    assert "cat/*" in payload["reason"]


# --- migration -------------------------------------------------------------------


def test_a_single_file_migrates_on_write_and_reads_never_migrate(
    isolated_root: Path, mask_dir: Path, start_server: Any
) -> None:
    atom_a, atom_b, atom_c = _scratch_atom("a"), _scratch_atom("b"), _scratch_atom("c")
    mask_dir.write_text(
        f"# note\n{atom_a} # old reason\n{atom_b} # other reason\n\n# orphan\n", encoding="utf-8"
    )
    server = start_server()

    # A read sees the file form and leaves it exactly as it is.
    payload = _payload(_call(server, "list_configured_masks", {}))
    assert len(payload["masks"]) == 2
    assert mask_dir.is_file()

    payload = _payload(
        _call(server, "mask_package", {"packages": [atom_c], "reason": "new record"})
    )
    assert payload["status"] == "ok"
    assert mask_dir.is_dir()
    assert (mask_dir / _category(atom_a)).read_text() == f"# note\n{atom_a} # old reason\n"
    assert (mask_dir / _category(atom_b)).read_text() == f"{atom_b} # other reason\n"
    assert (mask_dir / "_unclassified_").read_text() == "# orphan\n"
    assert (mask_dir / _category(atom_c)).read_text() == f"{atom_c} # new record\n"
    assert not (mask_dir.parent / MASK_ORPHAN_NAME).exists()
    masks, _ = _loader_records(isolated_root, atom_a)
    assert atom_a in masks


def test_migration_blocked_by_wildcards_touches_nothing(mask_dir: Path, start_server: Any) -> None:
    atom = _scratch_atom()
    original = f"# keep\nmcp-gentoo-test-w/* whole category\n{atom} old\n"
    mask_dir.write_text(original, encoding="utf-8")
    server = start_server()

    payload = _payload(_call(server, "mask_package", {"packages": [atom], "reason": "r"}))
    assert payload["status"] == "migration_blocked_by_wildcards"
    assert "line 2" in payload["reason"]
    assert "mcp-gentoo-test-w/* whole category" in payload["reason"]
    assert mask_dir.is_file()
    assert mask_dir.read_text() == original
    assert not (mask_dir.parent / MASK_ORPHAN_NAME).exists()


# --- consolidation ---------------------------------------------------------------


def test_a_scattered_record_consolidates_into_the_category_file(
    mask_dir: Path, start_server: Any
) -> None:
    atom, other = _scratch_atom("a"), _scratch_atom("b")
    mask_dir.mkdir()
    (mask_dir / "misc").write_text(
        f"# keep me\n{other} keep\n{atom} # first reason\n", encoding="utf-8"
    )
    server = start_server()

    payload = _payload(_call(server, "mask_package", {"packages": [atom], "reason": "second"}))
    assert payload["status"] == "ok"
    (applied,) = payload["applied"]
    # The first record in scan order survives — verbatim, reason preserved.
    assert applied["already_masked"] is True
    assert applied["existing_reason"] == "first reason"
    assert [(r["file"], r["line_number"], r["tokens"]) for r in applied["consolidated_from"]] == [
        (str(mask_dir / "misc"), 3, [])
    ]
    assert (mask_dir / _category(atom)).read_text() == f"{atom} # first reason\n"
    assert (mask_dir / "misc").read_text() == f"# keep me\n{other} keep\n"


# --- the wildcard gates -------------------------------------------------------------


def test_a_wildcard_mask_gates_masking_and_not_unmasking(mask_dir: Path, start_server: Any) -> None:
    target, wildcard = _scratch_atom("a"), "mcp-gentoo-test-a/*"
    mask_dir.mkdir()
    (mask_dir / _category(target)).write_text(f"{wildcard} # whole category\n", encoding="utf-8")
    server = start_server()

    payload = _payload(_call(server, "mask_package", {"packages": [target], "reason": "r"}))
    assert payload["applied"] == []
    (rejected,) = payload["rejected"]
    assert rejected["reason"] == "covered_by_wildcard"
    assert rejected["covering"][0]["atom"] == wildcard
    assert rejected["covering"][0]["file"] == str(mask_dir / _category(target))

    # The unmask entry legitimately overrides the wildcard for the package —
    # the wildcard itself stays verbatim beside it.
    payload = _payload(_call(server, "unmask_package", {"packages": [target]}))
    (applied,) = payload["applied"]
    assert applied["added"] is True
    assert [w["atom"] for w in applied["overridden_wildcards"]] == [wildcard]
    assert (mask_dir / _category(target)).read_text() == f"{wildcard} # whole category\n"


def test_a_wildcard_unmask_gates_both_tools(unmask_dir: Path, start_server: Any) -> None:
    target, wildcard = _scratch_atom("a"), "mcp-gentoo-test-a/*"
    unmask_dir.mkdir()
    (unmask_dir / _category(target)).write_text(f"{wildcard}\n", encoding="utf-8")
    server = start_server()

    payload = _payload(_call(server, "mask_package", {"packages": [target], "reason": "r"}))
    (rejected,) = payload["rejected"]
    assert rejected["reason"] == "covered_by_wildcard"
    assert "would cancel" in rejected["detail"]

    payload = _payload(_call(server, "unmask_package", {"packages": [target]}))
    (rejected,) = payload["rejected"]
    assert rejected["reason"] == "covered_by_wildcard"
    assert "already unmasked" in rejected["detail"]


# --- the override rule against a real repository profile ---------------------------


def test_unmask_package_overrides_a_repository_profile_mask(
    isolated_root: Path, tmp_path: Path, start_server: Any
) -> None:
    """The hyprland case end to end: a repository profile masks the atom,
    ``unmask_package`` records the override entry, and MaskManager's own
    verdict flips from masked to ``None`` — through the real loader.

    The scratch repository keeps the scenario deterministic on any host or
    guest: the mask comes from a repo profile this test creates, never from
    tree state that drifts between syncs.
    """
    repo = tmp_path / "mcp-scratch-repo"
    (repo / "profiles").mkdir(parents=True)
    (repo / "profiles" / "repo_name").write_text("mcp-scratch\n")
    (repo / "profiles" / "package.mask").write_text("mcp-gentoo-test-a/pkg\n")
    (repo / "metadata").mkdir()
    (repo / "metadata" / "layout.conf").write_text("masters = gentoo\n")
    (isolated_root / "etc" / "portage" / "repos.conf").write_text(
        f"[mcp-scratch]\nlocation = {repo}\n"
    )

    cpv = "mcp-gentoo-test-a/pkg-1.0"
    # Masked by the scratch repository's profile before the tool runs.
    assert _profile_mask_verdict(isolated_root, cpv, "mcp-scratch")

    server = start_server()
    payload = _payload(_call(server, "unmask_package", {"packages": [f"={cpv}"]}))
    assert payload["status"] == "ok"
    (applied,) = payload["applied"]
    assert applied["added"] is True

    # The recorded entry cancels the profile mask — the override rule.
    assert _profile_mask_verdict(isolated_root, cpv, "mcp-scratch") is None


# --- the guaranteed refusals ---------------------------------------------------------


def test_the_error_statuses_read_as_instructions(
    mask_dir: Path, unmask_dir: Path, start_server: Any
) -> None:
    server = start_server()

    payload = _payload(_call(server, "mask_package", {"packages": [], "reason": "r"}))
    assert payload["status"] == "empty_parameter"
    assert "packages" in payload["reason"]

    payload = _payload(
        _call(server, "mask_package", {"packages": [_scratch_atom()], "reason": "  "})
    )
    assert payload["status"] == "empty_parameter"
    assert "reason" in payload["reason"]

    payload = _payload(_call(server, "unmask_package", {"packages": []}))
    assert payload["status"] == "empty_parameter"
    assert "packages" in payload["reason"]

    payload = _payload(_call(server, "unmask_package", {"packages": ["-mcp-gentoo-test-a/pkg-1"]}))
    (rejected,) = payload["rejected"]
    assert rejected["reason"] == "negative_atom_unsupported"
    assert "mask_package" in rejected["detail"]
    assert "unmask_package" in rejected["detail"]

    payload = _payload(
        _call(server, "mask_package", {"packages": ["mcp-gentoo-test-a/*"], "reason": "r"})
    )
    (rejected,) = payload["rejected"]
    assert rejected["reason"] == "category_wildcard_unsupported"
    assert "once per package" in rejected["detail"]

    payload = _payload(
        _call(server, "unmask_package", {"packages": ["mcp-gentoo-test-a/pkg-1.2.3"]})
    )
    (rejected,) = payload["rejected"]
    assert rejected["reason"] == "invalid_atom"

    # Every refusal was guaranteed: not one file was created.
    assert not mask_dir.exists()
    assert not unmask_dir.exists()
