"""Integration tests for the USE-flag write tools (add-use-flag-write-tools
task 2.4).

Everything here runs against the real server subprocess and the real Portage
library: the tools' contract is what the loader reads back, and a mock would
only reproduce assumptions. The mutation scenarios run against an **isolated
config root** — every server these tests start carries
``MCP_GENTOO_PORTAGE_CONFIG_ROOT`` pointed at a tmp directory, the seam the
keyword, masking, set, and repository adapters share — so the real migration,
consolidation, and file-edit paths are exercised without touching the host's
``/etc/portage`` and without root. A session fixture proves the real
configuration is byte-identical after the run.

The make.conf scenarios prove the spike-pinned mechanics through the real
settings snapshot (trap 39): the consolidated single-assignment form resolves
to the same effective USE as the multi-assignment form it replaced, plus the
requested token — and the ``${USE}`` append and the negation guarantee are
read back through a fresh snapshot, not through the file alone.

The scenarios need no tree — the tools never check the tree, by design — so
the scratch atoms are uuid-unique ``mcp-gentoo-test-*`` categories and the
suite is deterministic anywhere it runs (host or the QEMU VM, where the same
env seam redirects the server).

``portage`` is imported lazily inside the helpers that read the loader's
view: a machine without it can still collect the base server suite here.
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

REAL_PACKAGE_USE = Path("/etc/portage/package.use")
REAL_MAKE_CONF = Path("/etc/portage/make.conf")

#: The host's shape, self-contained: an external reference assigned before
#: the first USE line, section comments between the accumulation lines.
_HOST_SHAPED_MAKE_CONF = (
    'SPIKE_CPU_FLAGS="aes avx"\n'
    "\n"
    'USE="rsync-verify ${SPIKE_CPU_FLAGS}"\n'
    "# archivators\n"
    'USE="${USE} bzip2 gzip"\n'
    "# common\n"
    'USE="${USE} ssl"\n'
)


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


# --- fixtures -----------------------------------------------------------------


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
def package_use(isolated_root: Path) -> Path:
    """The ``package.use`` path under the isolated root (absent by default)."""
    return isolated_root / "etc" / "portage" / "package.use"


@pytest.fixture
def make_conf(isolated_root: Path) -> Path:
    """The canonical ``make.conf`` under the isolated root (absent by default)."""
    return isolated_root / "etc" / "portage" / "make.conf"


@pytest.fixture(scope="session", autouse=True)
def real_config_untouched() -> Iterator[None]:
    """The isolation seam holds: the host's real USE configuration is
    byte-identical after the module's tests — the servers never see ``/``."""

    def snapshot() -> dict[str, str]:
        out: dict[str, str] = {}
        path = REAL_PACKAGE_USE
        if path.is_dir():
            for entry in sorted(path.rglob("*")):
                if entry.is_file():
                    out[str(entry)] = entry.read_bytes().hex()
        elif path.is_file():
            out[str(path)] = path.read_bytes().hex()
        if REAL_MAKE_CONF.is_file():
            out[str(REAL_MAKE_CONF)] = REAL_MAKE_CONF.read_bytes().hex()
        return out

    before = snapshot()
    yield
    assert snapshot() == before, "the real /etc/portage USE configuration changed"


def _loader_view(root: Path) -> dict[str, tuple[str, ...]]:
    """What Portage's own package.use parser sees under the isolated root.

    The real loader path: ``UseManager``'s user-config parse — called
    unbound, the method touches no instance state — which applies the
    loader's atom grammar and the colon-prefix logic to the directory
    (traps 36–37). A record the tools write is only real if the loader
    reads it back.
    """
    from portage.package.ebuild._config.UseManager import UseManager

    portage_dir = root / "etc" / "portage"
    if not (portage_dir / "package.use").exists():
        return {}
    parsed = UseManager._parse_user_files_to_extatomdict(
        None, "package.use", str(portage_dir), True
    )
    view: dict[str, tuple[str, ...]] = {}
    for per_atom in parsed.values():
        for atom, tokens in per_atom.items():
            view[str(atom)] = tuple(tokens)
    return view


def _settings_use(root: Path) -> set[str]:
    """The effective USE from a fresh settings snapshot under the isolated root."""
    from portage import config as portage_config

    settings = portage_config(config_root=str(root), env=dict(os.environ))
    return set(str(settings.get("USE", "")).split())


# --- the per-package round-trip: write, read back through the loader ----------


def test_flag_on_writes_the_record_and_the_loader_sees_it(
    isolated_root: Path, package_use: Path, start_server: Any
) -> None:
    atom = _scratch_atom()
    server = start_server()
    payload = _payload(_call(server, "flag_on", {"flags": ["ssl"], "packages": [atom]}))
    assert payload["status"] == "ok"
    (applied,) = payload["applied"]
    assert applied["added"] == ["ssl"]
    assert payload["rejected"] == []
    record = package_use / _category(atom)
    assert record.read_text() == f"{atom} ssl\n"
    assert _loader_view(isolated_root)[atom] == ("ssl",)


def test_flag_off_and_rm_round_trip_through_the_loader(
    isolated_root: Path, package_use: Path, start_server: Any
) -> None:
    atom = _scratch_atom()
    package_use.mkdir()
    category_file = package_use / _category(atom)
    category_file.write_text(f"{atom} ssl\n", encoding="utf-8")
    server = start_server()

    payload = _payload(_call(server, "flag_off", {"flags": ["ssl"], "packages": [atom]}))
    (applied,) = payload["applied"]
    assert applied["replaced"] == ["ssl"]
    assert category_file.read_text() == f"{atom} -ssl\n"
    assert _loader_view(isolated_root)[atom] == ("-ssl",)

    payload = _payload(_call(server, "flag_rm", {"flags": ["ssl"], "packages": [atom]}))
    (applied,) = payload["applied"]
    assert applied["removed"] == ["ssl"]
    assert category_file.read_text() == ""  # the record is gone; the file stays
    assert atom not in _loader_view(isolated_root)


def test_scattered_records_consolidate_with_provenance(
    isolated_root: Path, package_use: Path, start_server: Any
) -> None:
    atom_a, atom_b = _scratch_atom("a"), _scratch_atom("b")
    package_use.mkdir()
    (package_use / "misc").write_text(
        f"# keep me\n{atom_a} ssl\n{atom_b} widgets\n", encoding="utf-8"
    )
    server = start_server()
    payload = _payload(_call(server, "flag_on", {"flags": ["lzma"], "packages": [atom_a]}))
    (applied,) = payload["applied"]
    assert applied["added"] == ["lzma"]
    assert [(Path(r["file"]).name, r["line_number"]) for r in applied["consolidated_from"]] == [
        ("misc", 2),
    ]
    # The canonical category file carries the consolidated record; the misc
    # file keeps everything the call does not own.
    assert (package_use / _category(atom_a)).read_text() == f"{atom_a} ssl lzma\n"
    assert (package_use / "misc").read_text() == f"# keep me\n{atom_b} widgets\n"
    view = _loader_view(isolated_root)
    assert view[atom_a] == ("ssl", "lzma")
    assert view[atom_b] == ("widgets",)


def test_the_wildcard_gate_holds_and_the_record_stays(
    isolated_root: Path, package_use: Path, start_server: Any
) -> None:
    atom = _scratch_atom()
    category = _category(atom)
    package_use.mkdir()
    category_file = package_use / category
    category_file.write_text(f"{category}/* ssl\n", encoding="utf-8")
    server = start_server()
    payload = _payload(_call(server, "flag_on", {"flags": ["ssl"], "packages": [atom]}))
    assert payload["applied"] == []
    (rejected,) = payload["rejected"]
    assert rejected["reason"] == "covered_by_wildcard"
    assert rejected["covering"][0]["atom"] == f"{category}/*"
    assert category_file.read_text() == f"{category}/* ssl\n"


def test_a_single_file_configuration_migrates_on_write(
    isolated_root: Path, package_use: Path, start_server: Any
) -> None:
    atom_a, atom_b = _scratch_atom("a"), _scratch_atom("b")
    package_use.write_text(f"# note\n{atom_a} ssl\n{atom_b} widgets\n", encoding="utf-8")
    server = start_server()
    payload = _payload(_call(server, "flag_on", {"flags": ["lzma"], "packages": [atom_a]}))
    assert payload["status"] == "ok"
    assert package_use.is_dir()
    # The comment attached to the category of the atom line that follows it.
    assert (package_use / _category(atom_a)).read_text() == f"# note\n{atom_a} ssl lzma\n"
    assert (package_use / _category(atom_b)).read_text() == f"{atom_b} widgets\n"
    assert not (package_use.parent / ".package.use.mcp-gentoo-migrating").exists()
    view = _loader_view(isolated_root)
    assert view[atom_a] == ("ssl", "lzma")
    assert view[atom_b] == ("widgets",)


def test_a_value_flag_record_matches_the_colon_form(
    isolated_root: Path, package_use: Path, start_server: Any
) -> None:
    # The bare form the tools write and the parser's standalone colon-prefix
    # form yield identical tokens (trap 37) — proven through the real parser.
    bare, colon = _scratch_atom("a"), _scratch_atom("b")
    server = start_server()
    payload = _payload(
        _call(
            server,
            "flag_on",
            {"flags": ["python_targets_python3_12"], "packages": [bare]},
        )
    )
    assert payload["status"] == "ok"
    (package_use / _category(colon)).parent.mkdir(parents=True, exist_ok=True)
    (package_use / _category(colon)).write_text(
        f"{colon} PYTHON_TARGETS: python3_12\n", encoding="utf-8"
    )
    view = _loader_view(isolated_root)
    assert view[bare] == ("python_targets_python3_12",)
    assert view[colon] == view[bare]


# --- the global mode: make.conf through the real settings snapshot -------------


def test_global_append_on_the_absent_file(
    isolated_root: Path, make_conf: Path, start_server: Any
) -> None:
    server = start_server()
    payload = _payload(_call(server, "flag_on", {"flags": ["ssl"]}))
    assert payload["status"] == "ok"
    assert payload["file"] == str(make_conf)
    assert payload["outcomes"][0]["outcome"] == "added"
    assert payload["use_lines"] == ['USE="${USE} ssl"']
    assert make_conf.read_text() == 'USE="${USE} ssl"\n'
    # The settings snapshot resolves the snapshot: the flag is effective.
    assert "ssl" in _settings_use(isolated_root)


def test_global_consolidation_equivalence(
    isolated_root: Path, make_conf: Path, start_server: Any
) -> None:
    make_conf.write_text(_HOST_SHAPED_MAKE_CONF, encoding="utf-8")
    before = _settings_use(isolated_root)
    assert {"rsync-verify", "aes", "avx", "bzip2", "gzip", "ssl"} <= before

    server = start_server()
    payload = _payload(_call(server, "flag_on", {"flags": ["lzma"]}))
    assert payload["status"] == "ok"
    assert payload["outcomes"][0]["outcome"] == "added"

    text = make_conf.read_text()
    assert text.count("USE=") == 1  # the canonical form: one assignment
    assert 'USE="rsync-verify ${SPIKE_CPU_FLAGS} bzip2 gzip ssl lzma"' in text
    assert "# archivators" in text and "# common" in text  # comments survive
    assert 'SPIKE_CPU_FLAGS="aes avx"' in text  # the external variable stays

    after = _settings_use(isolated_root)
    # The consolidation lost nothing: the effective USE equals the
    # pre-consolidation form plus exactly the requested token (trap 39).
    assert after == before | {"lzma"}


def test_global_no_op_does_not_consolidate(
    isolated_root: Path, make_conf: Path, start_server: Any
) -> None:
    make_conf.write_text(_HOST_SHAPED_MAKE_CONF, encoding="utf-8")
    server = start_server()
    payload = _payload(_call(server, "flag_on", {"flags": ["ssl"]}))
    assert payload["status"] == "ok"
    assert payload["outcomes"][0]["outcome"] == "already_present"
    # A no-op call changes nothing — and so does not consolidate.
    assert make_conf.read_text() == _HOST_SHAPED_MAKE_CONF


def test_global_refusals_leave_the_file_untouched(
    isolated_root: Path, make_conf: Path, start_server: Any
) -> None:
    original = "source /etc/portage/make.local\nUSE=ssl\n"
    make_conf.write_text(original, encoding="utf-8")
    server = start_server()
    payload = _payload(_call(server, "flag_on", {"flags": ["lzma"]}))
    assert payload["status"] == "make_conf_ambiguous"
    assert "source statement" in payload["reason"]
    assert make_conf.read_text() == original


def test_global_value_flag_refusal_reads_the_real_setting(
    isolated_root: Path, make_conf: Path, start_server: Any
) -> None:
    original = 'USE_EXPAND="PYTHON_TARGETS"\nUSE="ssl"\n'
    make_conf.write_text(original, encoding="utf-8")
    server = start_server()
    payload = _payload(_call(server, "flag_on", {"flags": ["python_targets_python3_12"]}))
    assert payload["status"] == "use_expand_unsupported"
    assert make_conf.read_text() == original


def test_global_rm_not_found_names_the_other_layer(
    isolated_root: Path, make_conf: Path, start_server: Any
) -> None:
    original = 'USE="ssl"\n'
    make_conf.write_text(original, encoding="utf-8")
    server = start_server()
    payload = _payload(_call(server, "flag_rm", {"flags": ["gzip"]}))
    assert payload["status"] == "ok"
    (outcome,) = payload["outcomes"]
    assert outcome["outcome"] == "not_found"
    assert "profile" in outcome["detail"]
    assert make_conf.read_text() == original  # nothing to remove, nothing written


def test_global_off_guarantee_resolves_in_the_settings(
    isolated_root: Path, make_conf: Path, start_server: Any
) -> None:
    make_conf.write_text('USE="ssl"\n', encoding="utf-8")
    assert "ssl" in _settings_use(isolated_root)
    server = start_server()
    payload = _payload(_call(server, "flag_off", {"flags": ["ssl"]}))
    assert payload["status"] == "ok"
    assert make_conf.read_text() == 'USE="-ssl"\n'
    # The negated token is the guarantee: a fresh snapshot no longer enables it.
    assert "ssl" not in _settings_use(isolated_root)
