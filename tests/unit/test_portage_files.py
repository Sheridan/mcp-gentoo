"""Unit tests for the package-files adapter (:mod:`mcp_gentoo.portage_files`).

The adapter splits the way ``portage_read`` and ``portage_sets`` do: a pure,
injected core (``_collect`` and everything it calls) and thin wiring that
touches Portage (``list_package_files``'s locked phase). Every test here
exercises the pure core directly, or the wiring with the builders
monkeypatched — so the suite imports no Portage, needs no systemd, and runs
on any machine (the boundary audit in ``test_portage_boundary.py`` enforces
this). Real-Portage and real-filesystem behaviour lives in
``tests/integration``.

The ``tmp_path`` fixture plays the host filesystem: the runtime roots are
injected (design decision 5), unit files are real files under ``tmp_path``,
and the ownership tests use the invoking user's own name — every file the
tests create is owned by it, so no privileged setup is needed.
"""

from __future__ import annotations

import logging
import os
import pwd
import stat
import subprocess
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from mcp_gentoo import portage_files
from mcp_gentoo.portage_files import (
    ContentsEntry,
    EntryStatus,
    FilesStatus,
    PackageFilesResult,
    _acct_user_packages,
    _automatic_service_users,
    _collect,
    _discover_runtime_dirs,
    _expand_user_template,
    _Instance,
    _is_unit_file,
    _parse_instances,
    _query_systemctl,
    _read_unit_users,
    _resolve_template_users,
    _scan_runtime_dirs,
    _template_prefix,
    _VdbFacts,
    parse_contents,
    parse_contents_line,
)

CPV = "dev-libs/libev-4.33"
ATOM = "dev-libs/libev"

CURRENT_USER = pwd.getpwuid(os.getuid()).pw_name
"""The invoking user — every file the tests create is owned by it, which is
what makes the ownership discovery testable without privileges."""


# --- Helpers ---------------------------------------------------------------


def make_facts(
    *,
    cpvs: tuple[str, ...] = (CPV,),
    contents: dict[str, str] | None = None,
    deps: dict[str, tuple[str, str]] | None = None,
    pkg_name: str = "libev",
    acct_users: tuple[str, ...] = (),
) -> _VdbFacts:
    """A complete ``_VdbFacts`` with empty defaults; tests override."""
    return _VdbFacts(
        cpvs=cpvs,
        contents=contents if contents is not None else {cpv: "" for cpv in cpvs},
        deps=deps if deps is not None else {cpv: ("", "") for cpv in cpvs},
        pkg_name=pkg_name,
        acct_users=acct_users,
    )


def fake_dep_cp(token: str) -> str | None:
    """The injected dependency parser: clean ``acct-user/*`` tokens pass
    through, anything else is unparseable (the real one goes through
    ``portage.dep.Atom`` — integration territory)."""
    return token if token.startswith("acct-user/") else None


def run_collect(
    facts: _VdbFacts,
    *,
    roots: tuple[Path, ...] = (),
    runtime_paths: tuple[str, ...] = (),
    service_users: tuple[str, ...] | None = None,
    dep_cp: Any = fake_dep_cp,
    progress: Any = None,
    should_abort: Any = None,
) -> PackageFilesResult:
    """``_collect`` with the test's defaults."""
    return _collect(
        ATOM,
        runtime_paths,
        service_users,
        facts,
        dep_cp,
        roots=tuple(str(root) for root in roots),
        progress=progress,
        should_abort=should_abort,
    )


class FakePopen:
    """Stands in for ``subprocess.Popen``; the unit suite replaces
    ``_spawn`` with a factory of these (the ``repo_sync`` pattern)."""

    def __init__(
        self,
        stdout: bytes = b"",
        stderr: bytes = b"",
        returncode: int = 0,
        timeout_exc: BaseException | None = None,
    ) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self._timeout_exc = timeout_exc
        self.killed = False

    def communicate(self, timeout: float | None = None) -> tuple[bytes, bytes]:
        if self._timeout_exc is not None:
            exc, self._timeout_exc = self._timeout_exc, None
            raise exc
        return self.stdout, self.stderr

    def kill(self) -> None:
        self.killed = True


# --- Task 1.1: the CONTENTS parser -----------------------------------------


def test_parse_contents_covers_every_kind() -> None:
    raw = "\n".join(
        [
            "dir /usr",
            "dev /dev/null-ish",
            "fif /var/run/pipe",
            "obj /usr/lib/libev.so.4.0.0 eeb5df90970dfac9a0ad20827582a64a 1647765258",
            "sym /usr/lib/libev.so.4 -> libev.so.4.0.0 1647765257",
        ]
    )
    assert parse_contents(raw) == (
        ContentsEntry("dir", "/usr"),
        ContentsEntry("dev", "/dev/null-ish"),
        ContentsEntry("fif", "/var/run/pipe"),
        ContentsEntry("obj", "/usr/lib/libev.so.4.0.0", md5="eeb5df90970dfac9a0ad20827582a64a"),
        ContentsEntry("sym", "/usr/lib/libev.so.4", "libev.so.4.0.0"),
    )


def test_parse_contents_obj_path_may_contain_spaces() -> None:
    entries = parse_contents("obj /usr/share/doc/my pkg/README 8ec2ea181c 1647765257")
    assert entries == (ContentsEntry("obj", "/usr/share/doc/my pkg/README", md5="8ec2ea181c"),)


def test_parse_contents_legacy_sym_stat_tuple() -> None:
    # The legacy mtime is a stat tuple with spaces; the target split must
    # survive it (the tuple is detected by its parenthesis, not split).
    raw = "sym /usr/lib/old.so -> libold.so.1 (1, 2L, 3L, 4, 5, 6L, 7L, 8, 9L, 10)"
    assert parse_contents(raw) == (ContentsEntry("sym", "/usr/lib/old.so", "libold.so.1"),)


def test_parse_contents_skips_malformed_lines(caplog: pytest.LogCaptureFixture) -> None:
    raw = "\n".join(
        [
            "",
            "   ",
            "bogus /usr/lib/x",
            "obj /only-two-fields",
            "sym /no-arrow-field 123",
            "dir",
        ]
    )
    with caplog.at_level(logging.WARNING, logger="mcp_gentoo.portage_files"):
        assert parse_contents(raw) == ()
    assert caplog.text.count("skipping malformed CONTENTS line") == 4


def test_parse_contents_line_unit() -> None:
    assert parse_contents_line("dir /usr") == ContentsEntry("dir", "/usr")
    assert parse_contents_line("obj /a 5d41402abc4b2a76b9719d911017c592 1") == ContentsEntry(
        "obj", "/a", md5="5d41402abc4b2a76b9719d911017c592"
    )
    assert parse_contents_line("obj /a 5d41402abc4b2a76b9719d911017c592") is None
    assert parse_contents_line("sym /a -> /b 1") == ContentsEntry("sym", "/a", "/b")


# --- Task 1.2: the wiring's status shaping ---------------------------------


def test_invalid_atom_is_rejected_before_any_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An atom Portage refuses is reported ``invalid_atom`` with a reason;
    the vdb phase never runs (spec: rejected per the query conventions)."""

    def no_scan(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the vdb phase must not run for an invalid atom")

    monkeypatch.setattr(portage_files, "_build_atom_validator", lambda: lambda atom: False)
    monkeypatch.setattr(portage_files, "_read_vdb", no_scan)
    result = portage_files.list_package_files("dev-libs")
    assert result.status is FilesStatus.INVALID_ATOM
    assert result.package == "dev-libs"
    assert "not a valid package atom" in (result.reason or "")
    assert result.entries == ()


def test_uninstalled_atom_is_reported_not_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(portage_files, "_build_atom_validator", lambda: lambda atom: True)
    monkeypatch.setattr(portage_files, "_read_vdb", lambda atom: None)
    result = portage_files.list_package_files("app-editors/mg")
    assert result.status is FilesStatus.NOT_INSTALLED
    assert "no installed version matches" in (result.reason or "")
    assert result.entries == ()


def test_relative_runtime_path_is_rejected_without_any_portage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A relative runtime path is structured-rejected before any work —
    not even the locked vdb phase runs (spec: no scan)."""

    def no_portage(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("no Portage access may happen for a rejected runtime path")

    monkeypatch.setattr(portage_files, "_build_atom_validator", no_portage)
    result = portage_files.list_package_files(ATOM, runtime_paths=("relative/here",))
    assert result.status is FilesStatus.INVALID_RUNTIME_PATH
    assert "not absolute" in (result.reason or "")
    assert "relative/here" in (result.reason or "")


def test_found_flows_through_the_wiring(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The happy path of the wiring: valid atom, matched CPV, the real core
    over a ``tmp_path`` filesystem."""
    owned = tmp_path / "usr" / "lib" / "libev.so.4.0.0"
    owned.parent.mkdir(parents=True)
    owned.write_bytes(b"binary")
    facts = make_facts(
        contents={CPV: f"dir /usr\ndir /usr/lib\nobj {owned} 5d41402abc4b2a76b9719d911017c592 1"}
    )
    monkeypatch.setattr(portage_files, "_build_atom_validator", lambda: lambda atom: True)
    monkeypatch.setattr(portage_files, "_read_vdb", lambda atom: facts)
    monkeypatch.setattr(portage_files, "_build_dep_cp", lambda: fake_dep_cp)
    result = portage_files.list_package_files(ATOM, roots=(str(tmp_path / "roots"),))
    assert result.status is FilesStatus.FOUND
    assert result.cpvs == (CPV,)
    assert {entry.path for entry in result.entries} == {"/usr", "/usr/lib", str(owned)}


# --- Task 1.3: entry assembly ----------------------------------------------


def test_installed_entries_carry_their_facts(tmp_path: Path) -> None:
    owned = tmp_path / "file"
    owned.write_bytes(b"12345")
    facts = make_facts(contents={CPV: f"obj {owned} 5d41402abc4b2a76b9719d911017c592 1"})
    result = run_collect(facts, roots=(tmp_path,))
    (entry,) = result.entries
    assert entry.status is EntryStatus.INSTALLED
    assert entry.type == "file"
    assert entry.size == 5
    # The mode is what the disk says, not a constant: umask decides the
    # exact bits, so the expectation comes from the same lstat the code uses.
    assert entry.mode == stat.filemode(os.lstat(owned).st_mode)
    assert entry.owner == CURRENT_USER
    assert entry.cpv == CPV


def test_a_recorded_file_gone_from_disk_is_missing(tmp_path: Path) -> None:
    gone = tmp_path / "deleted-file"
    facts = make_facts(contents={CPV: f"obj {gone} 5d41402abc4b2a76b9719d911017c592 1"})
    result = run_collect(facts, roots=(tmp_path,))
    (entry,) = result.entries
    assert entry.status is EntryStatus.MISSING
    assert (entry.mode, entry.size, entry.owner, entry.group) == (None, None, None, None)


def test_symlink_target_comes_from_the_disk(tmp_path: Path) -> None:
    target = tmp_path / "real"
    target.write_bytes(b"x")
    link = tmp_path / "link"
    link.symlink_to("real")
    facts = make_facts(contents={CPV: f"sym {link} -> real 1"})
    result = run_collect(facts, roots=(tmp_path,))
    (entry,) = result.entries
    assert entry.status is EntryStatus.INSTALLED
    assert entry.type == "symlink"
    assert entry.target == "real"


def test_a_recorded_dir_that_is_now_a_symlink_reports_the_disk_type(
    tmp_path: Path,
) -> None:
    """The usr-merge case the integration suite caught: the record says
    ``dir`` (what the package installed), the disk says symlink (what the
    path is today) — the entry reports the disk, with the record's kind
    kept only for entries missing from disk entirely."""
    real = tmp_path / "usr-bin"
    real.mkdir()
    link = tmp_path / "bin"
    link.symlink_to("usr-bin")
    facts = make_facts(contents={CPV: f"dir {link}"})
    result = run_collect(facts, roots=(tmp_path,))
    (entry,) = result.entries
    assert entry.status is EntryStatus.INSTALLED
    assert entry.type == "symlink"
    assert entry.target == "usr-bin"


def test_a_missing_dir_record_keeps_the_recorded_kind(tmp_path: Path) -> None:
    """A recorded directory gone from disk has no disk truth to report:
    the type falls back to the record's kind."""
    gone = tmp_path / "vanished-dir"
    facts = make_facts(contents={CPV: f"dir {gone}"})
    result = run_collect(facts, roots=(tmp_path,))
    (entry,) = result.entries
    assert entry.status is EntryStatus.MISSING
    assert entry.type == "dir"


def test_entries_sort_by_cpv_then_path_and_totals_skip_dirs(tmp_path: Path) -> None:
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.write_bytes(b"123")
    b.write_bytes(b"12")
    other_cpv = "dev-libs/libev-4.33-r1"
    facts = make_facts(
        cpvs=(other_cpv, CPV),
        contents={
            CPV: f"dir {tmp_path}\nobj {b} x 1\nobj {a} x 1",
            other_cpv: "",
        },
    )
    result = run_collect(facts, roots=(tmp_path,))
    paths = [entry.path for entry in result.entries]
    # Deterministic order: by CPV, then by path (design decision 9).
    assert paths == sorted(paths)
    assert [entry.cpv for entry in result.entries] == [CPV, CPV, CPV]
    # total_size counts the two files (3 + 2), not the directory.
    assert result.total_size == 5


def test_each_installed_version_tags_its_entries(tmp_path: Path) -> None:
    shared = tmp_path / "bin" / "tool"
    shared.parent.mkdir(parents=True)
    shared.write_bytes(b"x")
    slot_a, slot_b = "dev-libs/libev-4.33", "dev-libs/libev-4.33-r1"
    line = f"obj {shared} x 1"
    facts = make_facts(
        cpvs=(slot_a, slot_b),
        contents={slot_a: line, slot_b: line},
    )
    result = run_collect(facts, roots=(tmp_path,))
    tagged = {(entry.cpv, entry.path) for entry in result.entries}
    assert tagged == {(slot_a, str(shared)), (slot_b, str(shared))}


# --- Task 2.1: the unit scan -----------------------------------------------


def test_is_unit_file() -> None:
    assert _is_unit_file(ContentsEntry("obj", "/usr/lib/systemd/system/ly@.service"))
    assert not _is_unit_file(ContentsEntry("obj", "/usr/lib/systemd/system/ly.timer"))
    assert not _is_unit_file(ContentsEntry("obj", "/etc/conf.d/ly.service"))
    assert not _is_unit_file(ContentsEntry("dir", "/usr/lib/systemd/system"))


def test_read_unit_users_splits_plain_root_and_templated(tmp_path: Path) -> None:
    unit = tmp_path / "svc.service"
    unit.write_text(
        "[Unit]\nDescription=x\n[Service]\nUser=ollama\nUser=root\nUser=\nExecStart=/bin/x\n"
    )
    plain, templated = _read_unit_users(str(unit))
    assert plain == ["ollama"]
    assert templated == []


def test_read_unit_users_keeps_specifier_values_for_resolution(tmp_path: Path) -> None:
    unit = tmp_path / "capsule@.service"
    unit.write_text("[Service]\nUser=c-%i\n")
    plain, templated = _read_unit_users(str(unit))
    assert plain == []
    assert templated == ["c-%i"]


def test_read_unit_users_unreadable_is_none(tmp_path: Path) -> None:
    assert _read_unit_users(str(tmp_path / "nope.service")) is None


def test_template_prefix() -> None:
    assert _template_prefix("/usr/lib/systemd/system/ly@.service") == "ly"
    assert _template_prefix("/usr/lib/systemd/system/ly.service") is None


# --- Task 2.2: the systemctl query -----------------------------------------


def test_parse_instances_reads_blocks_and_ignores_unknown_keys() -> None:
    output = (
        "Id=ly@tty11.service\nActiveState=active\nUnitFileState=enabled\n"
        "Description=TUI display manager\nLoadState=loaded\n"
        "\n"
        "Id=ly@tty12.service\nActiveState=inactive\nUnitFileState=disabled\n"
    )
    assert _parse_instances(output) == [
        _Instance("ly@tty11.service", "active", "enabled"),
        _Instance("ly@tty12.service", "inactive", "disabled"),
    ]


def test_expand_user_template() -> None:
    assert _expand_user_template("c-%i", "capsule", "capsule@project.service") == "c-project"
    assert _expand_user_template("%n", "ly", "ly@tty11.service") == "ly@tty11.service"
    assert _expand_user_template("%p-runner", "ly", "ly@tty11.service") == "ly-runner"
    assert _expand_user_template("100%%", "ly", "ly@tty11.service") == "100%"
    # An unknown specifier is discarded, never guessed.
    assert _expand_user_template("%s-user", "ly", "ly@tty11.service") is None
    # A unit name that is not the template's instance yields nothing.
    assert _expand_user_template("%i", "ly", "other@x.service") is None


def test_query_systemctl_returns_stdout(monkeypatch: pytest.MonkeyPatch) -> None:
    spawned: list[list[str]] = []

    def fake_spawn(command: list[str]) -> FakePopen:
        spawned.append(command)
        return FakePopen(stdout=b"Id=ly@tty11.service\n")

    monkeypatch.setattr(portage_files, "_spawn", fake_spawn)
    assert _query_systemctl("ly@*") == "Id=ly@tty11.service\n"
    # Fixed argv, no shell: the pattern is one element, read-only query.
    assert spawned == [
        [
            "systemctl",
            "show",
            "ly@*",
            "--property=Id",
            "--property=ActiveState",
            "--property=UnitFileState",
        ]
    ]


def test_query_systemctl_degrades_on_missing_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(command: list[str]) -> FakePopen:
        raise FileNotFoundError(command[0])

    monkeypatch.setattr(portage_files, "_spawn", missing)
    assert _query_systemctl("ly@*") is None


def test_query_systemctl_degrades_on_failure_and_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        portage_files, "_spawn", lambda command: FakePopen(returncode=1, stderr=b"nope")
    )
    assert _query_systemctl("ly@*") is None

    timed_out = FakePopen(timeout_exc=subprocess.TimeoutExpired(cmd="systemctl", timeout=10))
    monkeypatch.setattr(portage_files, "_spawn", lambda command: timed_out)
    assert _query_systemctl("ly@*") is None
    assert timed_out.killed


def test_resolve_template_users_filters_and_warns(monkeypatch: pytest.MonkeyPatch) -> None:
    output = (
        "Id=capsule@project.service\nActiveState=active\nUnitFileState=enabled\n"
        "Id=capsule@old.service\nActiveState=inactive\nUnitFileState=disabled\n"
        "Id=capsule@masked.service\nActiveState=inactive\nUnitFileState=masked\n"
    )
    queries: list[str] = []

    def fake_query(pattern: str) -> str | None:
        queries.append(pattern)
        return output

    monkeypatch.setattr(portage_files, "_query_systemctl", fake_query)
    users, warnings = _resolve_template_users({"capsule": ["c-%i"]})
    # Only the active/enabled instance contributes; masked and disabled do not.
    assert users == ["c-project"]
    assert warnings == []
    assert queries == ["capsule@*"]

    monkeypatch.setattr(portage_files, "_query_systemctl", lambda pattern: None)
    users, warnings = _resolve_template_users({"capsule": ["c-%i"]})
    assert users == []
    assert len(warnings) == 1
    assert "systemctl query for capsule@* failed" in warnings[0]

    # A query that succeeds but finds no instances is not a degradation.
    monkeypatch.setattr(portage_files, "_query_systemctl", lambda pattern: "")
    users, warnings = _resolve_template_users({"capsule": ["c-%i"]})
    assert users == []
    assert warnings == []


# --- Task 2.3: acct-user sources, the union, the override ------------------


def test_acct_user_packages_extracts_acct_user_refs() -> None:
    raw = f"acct-user/{CURRENT_USER} >=dev-libs/openssl-3 rc? ( acct-user/{CURRENT_USER} )"
    assert _acct_user_packages(raw, fake_dep_cp) == [CURRENT_USER, CURRENT_USER]
    assert _acct_user_packages("dev-libs/libbsd sys-libs/glibc", fake_dep_cp) == []


def test_automatic_service_users_is_a_validated_union(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Unit users, dependency users, and convention users union; resolved
    users that do not exist on the host are discarded; an unreadable unit
    file becomes a warning (spec)."""
    unit = tmp_path / "systemd" / "svc.service"
    unit.parent.mkdir(parents=True)
    unit.write_text(f"[Service]\nUser={CURRENT_USER}\n")
    facts = make_facts(
        contents={CPV: f"obj {unit} x 1"},
        deps={CPV: (f"acct-user/{CURRENT_USER}", "")},
        acct_users=(CURRENT_USER, "no-such-user-xyz"),
    )
    parsed = {CPV: parse_contents(facts.contents[CPV])}
    monkeypatch.setattr(portage_files, "_query_systemctl", lambda pattern: "")
    users, warnings = _automatic_service_users(facts, parsed, fake_dep_cp)
    # The union of the three sources; `no-such-user-xyz` fails validation.
    assert users == frozenset({CURRENT_USER})
    assert warnings == []

    # A templated user resolves through the instances the query reports.
    templated_unit = tmp_path / "systemd" / "ly@.service"
    templated_unit.write_text("[Service]\nUser=%i\n")
    facts2 = make_facts(contents={CPV: f"obj {templated_unit} x 1"})
    parsed2 = {CPV: parse_contents(facts2.contents[CPV])}
    monkeypatch.setattr(
        portage_files,
        "_query_systemctl",
        lambda pattern: (
            f"Id=ly@{CURRENT_USER}.service\nActiveState=active\nUnitFileState=enabled\n"
        ),
    )
    users2, _ = _automatic_service_users(facts2, parsed2, fake_dep_cp)
    assert users2 == frozenset({CURRENT_USER})


def test_unreadable_unit_file_warns(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A CONTENTS-recorded unit file that cannot be read is reported in the
    warnings, never silently dropped (nothing hidden)."""
    missing_unit = tmp_path / "systemd" / "gone.service"
    facts = make_facts(contents={CPV: f"obj {missing_unit} x 1"})
    parsed = {CPV: parse_contents(facts.contents[CPV])}
    monkeypatch.setattr(portage_files, "_query_systemctl", lambda pattern: "")
    _, warnings = _automatic_service_users(facts, parsed, fake_dep_cp)
    assert any("cannot read the unit file" in warning for warning in warnings)


def test_service_users_parameter_overrides_resolution(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The parameter is used exactly as given; automatic resolution does
    not run at all (spec: the override)."""
    unit = tmp_path / "system" / "svc.service"
    unit.parent.mkdir(parents=True)
    unit.write_text(f"[Service]\nUser={CURRENT_USER}\n")
    facts = make_facts(contents={CPV: f"obj {unit} x 1"})

    def no_query(pattern: str) -> str | None:
        raise AssertionError("automatic resolution must not run with the parameter set")

    monkeypatch.setattr(portage_files, "_query_systemctl", no_query)
    result = run_collect(facts, roots=(tmp_path,), service_users=("ghost-user",))
    assert result.service_users == ("ghost-user",)


# --- Task 3.1: runtime discovery -------------------------------------------


def test_convention_directories_are_discovered(tmp_path: Path) -> None:
    roots = (tmp_path / "lib", tmp_path / "log")
    for root in roots:
        root.mkdir()
    (tmp_path / "lib" / "libev").mkdir()
    (tmp_path / "log" / "libev").mkdir()
    found = _discover_runtime_dirs("libev", [str(r) for r in roots], frozenset(), ())
    assert found == [str(tmp_path / "lib" / "libev"), str(tmp_path / "log" / "libev")]


def test_a_missing_convention_directory_contributes_nothing(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    root.mkdir()
    assert _discover_runtime_dirs("libev", [str(root)], frozenset(), ()) == []


def test_owned_top_level_entries_are_discovered(tmp_path: Path) -> None:
    """The ownership source: top-level entries of the roots owned by a
    service user count as runtime directories — the polkit-1 case, where
    the directory name matches no package name (spec)."""
    root = tmp_path / "lib"
    root.mkdir()
    polkit_like = root / "polkit-1"
    polkit_like.mkdir()
    other = root / "unrelated"
    other.mkdir()
    # With the invoking user as the service user, every top-level entry is
    # "owned" by it — the discovery takes all of them.
    found = _discover_runtime_dirs("libev", [str(root)], frozenset({CURRENT_USER}), ())
    assert str(polkit_like) in found
    assert str(other) in found
    # Without any service user, only the name conventions remain.
    assert _discover_runtime_dirs("libev", [str(root)], frozenset(), ()) == []


def test_explicit_paths_join_the_discovery(tmp_path: Path) -> None:
    root = tmp_path / "lib"
    root.mkdir()
    explicit = tmp_path / "elsewhere" / "state"
    found = _discover_runtime_dirs("libev", [str(root)], frozenset(), (str(explicit),))
    assert found == [str(explicit)]


# --- Task 3.2: the runtime walk --------------------------------------------


def test_walk_records_the_root_and_nested_entries(tmp_path: Path) -> None:
    state = tmp_path / "state"
    (state / "sub").mkdir(parents=True)
    (state / "data.db").write_bytes(b"db")
    (state / "sub" / "inner.log").write_bytes(b"log")
    scan = _scan_runtime_dirs([str(state)], progress=None, should_abort=None)
    paths = {path for path, _ in scan.candidates}
    # The runtime root itself, its files, and its subdirectories — the
    # output lists directories too (spec).
    assert paths == {
        str(state),
        str(state / "data.db"),
        str(state / "sub"),
        str(state / "sub" / "inner.log"),
    }


def test_walk_records_a_symlink_without_following_it(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "inside").write_bytes(b"x")
    link = state / "link"
    link.symlink_to(outside)
    scan = _scan_runtime_dirs([str(state)], progress=None, should_abort=None)
    by_path = dict(scan.candidates)
    assert by_path[str(link)].type == "symlink"
    # The link's target is never walked through, even though it is a
    # directory (followlinks=False).
    assert str(outside / "inside") not in by_path


def test_a_recorded_path_inside_a_runtime_directory_stays_installed(
    tmp_path: Path,
) -> None:
    """Precedence (spec): a path the queried version records keeps
    ``installed`` — the runtime walk skips it, no duplicate entry."""
    state = tmp_path / "lib" / "libev"
    state.mkdir(parents=True)
    recorded = state / "keepdir-marker"
    recorded.write_bytes(b"k")
    fresh = state / "runtime-created"
    fresh.write_bytes(b"r")
    facts = make_facts(contents={CPV: f"dir {state}\nobj {recorded} x 1"})
    result = run_collect(facts, roots=(tmp_path / "lib",))
    status_by_path = {entry.path: entry.status for entry in result.entries}
    assert status_by_path[str(recorded)] is EntryStatus.INSTALLED
    runtime_paths = {entry.path for entry in result.entries if entry.status is EntryStatus.RUNTIME}
    assert str(fresh) in runtime_paths
    assert str(recorded) not in runtime_paths


def test_abort_stops_the_walk_cooperatively(tmp_path: Path) -> None:
    """Cancellation is a request: the walk stops at its next poll with
    what it has (the scan-runner convention)."""
    first = tmp_path / "first"
    second = tmp_path / "second"
    for directory in (first, second):
        directory.mkdir()
        (directory / "file").write_bytes(b"x")
    polls = 0

    def abort_after_first() -> bool:
        nonlocal polls
        polls += 1
        return polls > 1

    scan = _scan_runtime_dirs(
        [str(first), str(second)], progress=None, should_abort=abort_after_first
    )
    # The poll fires before each pop: the first directory (LIFO: `second`)
    # is walked, the second poll stops the walk before `first`.
    assert {path for path, _ in scan.candidates} == {str(second), str(second / "file")}


def test_progress_reports_during_the_walk(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(portage_files, "PROGRESS_EVERY", 2)
    state = tmp_path / "state"
    state.mkdir()
    for index in range(5):
        (state / f"file{index}").write_bytes(b"x")
    reports: list[tuple[int, int]] = []
    _scan_runtime_dirs(
        [str(state)],
        progress=lambda done, total: reports.append((done, total)),
        should_abort=None,
    )
    assert reports, "the walk must report progress when entries accumulate"
    assert all(total == 0 for _done, total in reports)


# --- Runtime entries reach the result --------------------------------------


def test_runtime_entries_carry_facts_and_are_listed_per_cpv(tmp_path: Path) -> None:
    state = tmp_path / "lib" / "libev"
    state.mkdir(parents=True)
    created = state / "created-at-runtime"
    created.write_bytes(b"run")
    slot_b = "dev-libs/libev-4.33-r1"
    facts = make_facts(cpvs=(CPV, slot_b), contents={CPV: "", slot_b: ""})
    result = run_collect(facts, roots=(tmp_path / "lib",))
    runtime = [entry for entry in result.entries if entry.status is EntryStatus.RUNTIME]
    # The runtime root itself is an entry like any other, and design
    # decision 8 lists every runtime entry under each matched version,
    # tagged with the CPV of that view.
    assert {(entry.cpv, entry.path) for entry in runtime} == {
        (CPV, str(state)),
        (slot_b, str(state)),
        (CPV, str(created)),
        (slot_b, str(created)),
    }
    by_path = {entry.path: entry for entry in runtime}
    assert by_path[str(created)].size == 3
    assert by_path[str(created)].owner == CURRENT_USER
    assert by_path[str(created)].type == "file"
    assert by_path[str(state)].type == "dir"
    # The runtime directories walked are echoed for the client.
    assert str(state) in result.runtime_directories


# --- layer 2: API-drift visibility at the swallowing sites ----------------------
# (add-portage-compat-gate, design decision 5)


def _install_fake_atom(monkeypatch: pytest.MonkeyPatch, atom: object) -> None:
    """Point ``portage.dep.Atom`` at *atom* through a minimal fake tree."""
    portage_pkg = types.ModuleType("portage")
    dep = types.ModuleType("portage.dep")
    dep.Atom = atom
    portage_pkg.dep = dep
    monkeypatch.setitem(sys.modules, "portage", portage_pkg)
    monkeypatch.setitem(sys.modules, "portage.dep", dep)


@pytest.mark.parametrize(
    "exc", [NameError("x"), AttributeError("x"), TypeError("x"), ImportError("x")]
)
def test_atom_validator_warns_on_drift_and_stays_invalid(
    exc: BaseException, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _atom(that: str) -> None:
        raise exc

    _install_fake_atom(monkeypatch, _atom)
    validate = portage_files._build_atom_validator()

    with caplog.at_level("WARNING", logger="mcp_gentoo.portage_files"):
        assert validate("dev-libs/libbsd") is False

    assert "portage API drift suspected" in caplog.text
    assert type(exc).__name__ in caplog.text
    assert "portage_files._build_atom_validator/Atom" in caplog.text


def test_atom_validator_stays_quiet_on_invalid_atoms(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _atom(that: str) -> None:
        raise ValueError("invalid atom")

    _install_fake_atom(monkeypatch, _atom)
    validate = portage_files._build_atom_validator()

    with caplog.at_level("WARNING", logger="mcp_gentoo.portage_files"):
        assert validate("dev-libs/*") is False

    assert caplog.text == ""


@pytest.mark.parametrize(
    "exc", [NameError("x"), AttributeError("x"), TypeError("x"), ImportError("x")]
)
def test_dep_cp_warns_on_drift_and_degrades(
    exc: BaseException, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _atom(that: str) -> None:
        raise exc

    _install_fake_atom(monkeypatch, _atom)
    dep_cp = portage_files._build_dep_cp()

    with caplog.at_level("WARNING", logger="mcp_gentoo.portage_files"):
        assert dep_cp("acct-user/foo") is None

    assert "portage API drift suspected" in caplog.text
    assert "portage_files._build_dep_cp/Atom" in caplog.text


def test_dep_cp_stays_quiet_on_unparseable_tokens(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _atom(that: str) -> None:
        raise ValueError("not a token")

    _install_fake_atom(monkeypatch, _atom)
    dep_cp = portage_files._build_dep_cp()

    with caplog.at_level("WARNING", logger="mcp_gentoo.portage_files"):
        assert dep_cp("garbage") is None

    assert caplog.text == ""
