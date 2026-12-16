"""Integration tests for the package-env read tools (add-package-env-read task 4.1).

Everything here runs against the real server subprocess and the real Portage
library: the tools' contract is what the loader's own atom grammar and the
config-root scan produce, and a mock would only reproduce assumptions. The
scenarios run against an **isolated config root** — every server these tests
start carries ``MCP_GENTOO_PORTAGE_CONFIG_ROOT`` pointed at a tmp directory,
the seam the keyword, mask, and set adapters share — so the real validator and
scan paths are exercised without touching the host's ``/etc/portage``. The read
tools never migrate or write, and a session fixture proves the real
configuration is byte-identical after the run.

The scenarios need no tree — the tools read configuration files only — so the
scratch atoms are uuid-unique ``mcp-gentoo-test-*`` categories and the suite is
deterministic anywhere it runs (host or the QEMU VM). ``portage`` is imported
lazily inside the tests that read the loader's view.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import call_payload


def _scratch_atom(prefix: str = "a") -> str:
    """A uuid-unique atom the loader grammar accepts; never a real package."""
    return f"mcp-gentoo-test-{prefix}/pkg-x{uuid.uuid4().hex[:8]}"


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


@pytest.fixture(scope="session", autouse=True)
def real_config_untouched() -> Iterator[None]:
    """The isolation seam holds: the host's real env configuration is
    byte-identical after the module's tests — the servers never see ``/``."""
    real_env = Path("/etc/portage/package.env")
    real_dir = Path("/etc/portage/env")

    def snapshot() -> dict[str, str]:
        out: dict[str, str] = {}
        for path in (real_env, real_dir):
            if path.is_dir():
                for entry in sorted(path.rglob("*")):
                    if entry.is_file():
                        out[str(entry)] = entry.read_bytes().hex()
            elif path.is_file():
                out[str(path)] = path.read_bytes().hex()
        return out

    before = snapshot()
    yield
    assert snapshot() == before, "the real /etc/portage env configuration changed"


def _seed(root: Path, package_env: dict[str, str], env_files: dict[str, str]) -> None:
    """Write a directory-form ``package.env`` and the env files under the root."""
    penv = root / "etc" / "portage" / "package.env"
    penv.mkdir(parents=True, exist_ok=True)
    for name, content in package_env.items():
        (penv / name).write_text(content, encoding="utf-8")
    env_dir = root / "etc" / "portage" / "env"
    env_dir.mkdir(parents=True, exist_ok=True)
    for name, content in env_files.items():
        (env_dir / name).write_text(content, encoding="utf-8")


def test_list_reports_both_sides(isolated_root: Path, start_server: Any) -> None:
    atom = _scratch_atom()
    _seed(isolated_root, {"numpy": f"{atom} lto.conf\n"}, {"lto.conf": 'CFLAGS="-O2"\n'})
    server = start_server()

    payload = call_payload(server, "list_configured_envs", {})
    assert payload["status"] == "ok"
    assert payload["reason"] is None

    (env_file,) = payload["env_files"]
    assert env_file["name"] == "lto.conf"
    assert env_file["path"] == str(isolated_root / "etc" / "portage" / "env" / "lto.conf")
    assert env_file["referenced_by"] == [atom]
    assert env_file["orphan"] is False

    (record,) = payload["records"]
    assert record["atom"] == atom
    assert record["envs"] == ["lto.conf"]
    assert record["dangling"] is False


def test_dangling_record_and_orphan_file_are_flagged(
    isolated_root: Path, start_server: Any
) -> None:
    atom = _scratch_atom()
    # the record names an env file that is not there (dangling); the one env
    # file that does exist is named by no record (orphan)
    _seed(
        isolated_root, {"numpy": f"{atom} missing.conf\n"}, {"orphan.conf": "FEATURES=-sandbox\n"}
    )
    server = start_server()

    payload = call_payload(server, "list_configured_envs", {})
    (record,) = payload["records"]
    assert record["dangling"] is True
    by_name = {entry["name"]: entry for entry in payload["env_files"]}
    assert by_name["orphan.conf"]["orphan"] is True
    assert by_name["orphan.conf"]["referenced_by"] == []


def test_list_atom_filter_narrows_records_only(isolated_root: Path, start_server: Any) -> None:
    atom_a, atom_b = _scratch_atom("a"), _scratch_atom("b")
    category_a = atom_a.split("/", 1)[0]
    _seed(
        isolated_root,
        {"f": f"{atom_a} lto.conf\n", "g": f"{atom_b} lto.conf\n"},
        {"lto.conf": 'CFLAGS="-O2"\n'},
    )
    server = start_server()

    payload = call_payload(server, "list_configured_envs", {"atom": f"{category_a}/*"})
    assert [record["atom"] for record in payload["records"]] == [atom_a]
    # the env-file side is always full — orphan status is a whole-config fact
    assert len(payload["env_files"]) == 1

    payload = call_payload(server, "list_configured_envs", {"atom": atom_b})
    assert [record["atom"] for record in payload["records"]] == [atom_b]

    payload = call_payload(server, "list_configured_envs", {"atom": "garbage"})
    assert payload["status"] == "invalid_atom"
    assert "cat/*" in payload["reason"]


def test_inspect_env_reports_the_referencing_atoms(isolated_root: Path, start_server: Any) -> None:
    atom = _scratch_atom()
    _seed(
        isolated_root,
        {"numpy": f"{atom} lto.conf no-march.conf\n"},
        {"lto.conf": 'CFLAGS="-O2"\n', "no-march.conf": 'CFLAGS="-march=native"\n'},
    )
    server = start_server()

    payload = call_payload(server, "inspect_env", {"env": "lto.conf"})
    assert payload["status"] == "ok"
    assert payload["env_name"] == "lto.conf"
    assert payload["file_exists"] is True
    assert payload["file_path"] == str(isolated_root / "etc" / "portage" / "env" / "lto.conf")
    assert len(payload["referencing"]) == 1
    (ref,) = payload["referencing"]
    assert ref["atom"] == atom
    # the atom's whole env list — the application-order context
    assert ref["envs"] == ["lto.conf", "no-march.conf"]


def test_inspect_env_dangling_and_unknown(isolated_root: Path, start_server: Any) -> None:
    atom = _scratch_atom()
    # a record names an env file that is absent — dangling, reported ok
    _seed(isolated_root, {"numpy": f"{atom} missing.conf\n"}, {})
    server = start_server()

    dangling = call_payload(server, "inspect_env", {"env": "missing.conf"})
    assert dangling["status"] == "ok"
    assert dangling["file_exists"] is False
    assert [ref["atom"] for ref in dangling["referencing"]] == [atom]

    # an env with no file and no record is a successful not_found
    unknown = call_payload(server, "inspect_env", {"env": "nosuch.conf"})
    assert unknown["status"] == "not_found"
    assert unknown["referencing"] == []
    assert unknown["reason"]


# --- the write tools: real server, real validator, isolated root ------------------


def test_add_assigns_the_env_and_creates_the_missing_file(
    isolated_root: Path, start_server: Any
) -> None:
    atom = _scratch_atom()
    category = atom.split("/", 1)[0]
    _seed(isolated_root, {}, {})
    server = start_server()

    payload = call_payload(server, "add_package_env", {"packages": [atom], "envs": ["lto.conf"]})
    assert payload["status"] == "ok"
    (applied,) = payload["applied"]
    assert applied["added"] is True
    assert payload["created_env_files"] == ["lto.conf"]

    env_dir = isolated_root / "etc" / "portage" / "env"
    assert (env_dir / "lto.conf").exists()
    assert (env_dir / "lto.conf").read_text() == ""  # created empty
    record = isolated_root / "etc" / "portage" / "package.env" / category
    assert record.read_text() == f"{atom} lto.conf\n"


def test_remove_detaches_the_env_and_deletes_the_orphan(
    isolated_root: Path, start_server: Any
) -> None:
    atom = _scratch_atom()
    _seed(
        isolated_root,
        {"f": f"{atom} lto.conf no-march.conf\n"},
        {"lto.conf": "C\n", "no-march.conf": "C\n"},
    )
    server = start_server()

    payload = call_payload(server, "remove_package_env", {"packages": [atom], "envs": ["lto.conf"]})
    assert payload["status"] == "ok"
    (applied,) = payload["applied"]
    assert applied["removed_envs"] == ["lto.conf"]
    assert applied["record_removed"] is False

    env_dir = isolated_root / "etc" / "portage" / "env"
    category = atom.split("/", 1)[0]
    record = isolated_root / "etc" / "portage" / "package.env" / category
    assert record.read_text() == f"{atom} no-march.conf\n"
    # lto.conf was orphaned by this removal — deleted; no-march.conf still referenced
    assert payload["deleted_env_files"] == [str(env_dir / "lto.conf")]
    assert not (env_dir / "lto.conf").exists()
    assert (env_dir / "no-march.conf").exists()


def test_a_single_file_package_env_migrates_on_write(
    isolated_root: Path, start_server: Any
) -> None:
    atom = _scratch_atom()
    other = _scratch_atom("b")
    category = atom.split("/", 1)[0]
    penv = isolated_root / "etc" / "portage" / "package.env"
    penv.write_text(f"# note\n{atom} lto.conf\n", encoding="utf-8")
    env_dir = isolated_root / "etc" / "portage" / "env"
    env_dir.mkdir(parents=True, exist_ok=True)
    (env_dir / "lto.conf").write_text("C\n", encoding="utf-8")
    server = start_server()

    payload = call_payload(server, "add_package_env", {"packages": [other], "envs": ["new.conf"]})
    assert payload["status"] == "ok"
    assert penv.is_dir()  # migrated out of the single-file form
    migrated = (penv / category).read_text()
    assert f"{atom} lto.conf" in migrated  # the original line survived verbatim
    assert "# note" in migrated


# --- add-package-env-inspection task 2.1: inspect_package envs parity ----------------


def test_inspect_package_envs_match_what_portage_applies(
    isolated_root: Path, start_server: Any, package_list: tuple[str, ...]
) -> None:
    """Spec: every version's ``envs`` equals the env files Portage's own
    settings apply. The host carries a version-pinned, a bare, a ``category/*``,
    and a ``*/*`` record; the reported ``envs`` are compared against Portage's
    loader view — ``_penvdict`` + ``ordered_by_atom_specificity``, the very call
    ``setcpv`` makes — not against this test's assumptions (the design's drift
    safety net). ``*/*`` is the one record Portage folds into the global conf
    instead of ``_penvdict`` (trap 62), so the oracle prepends it from the seed.
    """
    import os

    from portage import config as portage_config
    from portage.dbapi.porttree import portdbapi
    from portage.package.ebuild._config.helper import ordered_by_atom_specificity
    from portage.versions import _pkg_str

    root = str(isolated_root)
    # The isolated root carries no profile of its own; give it the host's so the
    # server's settings resolve ARCH/CHOST exactly as on a real host — the
    # masking lookup reads ``settings["ARCH"]``. Resolved dynamically, so the
    # same test works on the dev host and inside the QEMU VM.
    real_make_profile = Path("/etc/portage/make.profile")
    if real_make_profile.is_symlink() or real_make_profile.exists():
        (isolated_root / "etc" / "portage" / "make.profile").symlink_to(real_make_profile.resolve())

    # The tree read before the seed: pick the target package and remember each
    # version's slot and repository — the seed only touches configuration, never
    # the tree, so these stay valid after it.
    pre_settings = portage_config(config_root=root, env=dict(os.environ))
    pre_portdb = portdbapi(pre_settings)
    atom = max(package_list, key=lambda candidate: len(pre_portdb.cp_list(candidate)))
    cpvs = sorted(str(cpv) for cpv in pre_portdb.cp_list(atom))
    assert cpvs, f"the tree carries no version of {atom}"
    slot_repo = {cpv: pre_portdb.aux_get(cpv, ("SLOT", "repository")) for cpv in cpvs}
    category = atom.split("/", 1)[0]
    newest = cpvs[-1]

    _seed(
        isolated_root,
        {
            "records": (
                f"={newest} mcp-env-pinned.conf\n"
                f"{atom} mcp-env-bare.conf\n"
                f"{category}/* mcp-env-catwild.conf\n"
                f"*/* mcp-env-global.conf\n"
            )
        },
        {
            "mcp-env-pinned.conf": 'MCP_ENV_PINNED="1"\n',
            "mcp-env-bare.conf": 'MCP_ENV_BARE="1"\n',
            "mcp-env-catwild.conf": 'MCP_ENV_CATWILD="1"\n',
            "mcp-env-global.conf": 'MCP_ENV_GLOBAL="1"\n',
        },
    )

    # The oracle: a fresh config built after the seed, so ``_penvdict`` carries
    # the records Portage's loader merged across the seeded files.
    oracle_settings = portage_config(config_root=root, env=dict(os.environ))

    server = start_server()
    payload = call_payload(server, "inspect_package", {"package": atom})
    assert payload["status"] == "found"

    for entry in payload["versions"]:
        cpv = entry["cpv"]
        slot, repository = slot_repo[cpv]
        pkg = _pkg_str(cpv, slot=slot, repo=repository or None)
        cpdict = oracle_settings._penvdict.get(pkg.cp) or {}
        # Portage's own per-package match (least-to-most specific), then the
        # global ``*/*`` record it folded out of ``_penvdict`` — prepended.
        expected = ["mcp-env-global.conf"]
        for group in ordered_by_atom_specificity(cpdict, pkg) if cpdict else ():
            expected.extend(group)
        deduped: list[str] = []
        for env in expected:
            if env not in deduped:
                deduped.append(env)
        assert entry["envs"] == deduped, cpv

    # The version-pinned record applies to its version only (the spec's pin
    # scoping): the pinned version carries it, every other version does not.
    by_cpv = {entry["cpv"]: entry["envs"] for entry in payload["versions"]}
    assert "mcp-env-pinned.conf" in by_cpv[newest]
    for cpv, envs in by_cpv.items():
        if cpv != newest:
            assert "mcp-env-pinned.conf" not in envs, cpv
