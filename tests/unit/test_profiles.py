"""Unit tests for the profile management capability (add-profile-management
tasks 2.1, 2.2, 3.1, 4.1).

The parsers are pure text I/O, the directory scan pure fixture-tree I/O, and
the link-path resolution pure over its ``config_root`` argument, so the whole
read side is unit-tested without Gentoo or Portage (the ``toolchains``
precedent); the facade and repository reads are faked at the module seam where
the assembly is pinned.

What is pinned here is the spec's contract: the ``profiles.desc`` grammar is
eselect's (three tokens; comments, blank, and short lines skipped), the
family scan hides nothing (lines as written, comments included; read failures
reported; unknown entries named), and the link path mirrors eselect's
``get_symlink_location`` (canonical, legacy fallback, ``-e`` semantics).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import read_journal_entries

from mcp_gentoo import path_protection, portage_read, portage_repositories, profiles
from mcp_gentoo.portage_repositories import RepositoryEntry
from mcp_gentoo.profiles import (
    DescEntry,
    DescribeStatus,
    ListStatus,
    SetStatus,
    handle_describe_profile,
    handle_list_profiles,
    handle_set_profile,
    parse_profiles_desc,
    profile_link_path,
    scan_profile_directory,
)

# Every test in this module calls the gated mutation handlers: the shared
# journal_session fixture opens the session the gate admits, and the
# mutations land in the temporary journal (add-session-history).
pytestmark = pytest.mark.usefixtures("journal_session")

BENTOO_STYLE_DESC = """\
# Copyright 2022 Gentoo Authors
# Distributed under the terms of the GNU General Public License v2

#############################################
#layout:
#arch		profile_directory				status

# Alpha Profiles
# @MAINTAINER: alpha@gentoo.org
alpha		default/linux/alpha/17.0			stable
amd64		default/linux/amd64/23.0			stable
amd64		default/linux/amd64/23.0/desktop/systemd	stable
arm64	default/linux/arm64/23.0	stable
"""

SPIKYATLINUX_STYLE_DESC = """\
amd64 desktop-hardened-openrc stable
amd64 desktop-hardened-systemd stable
"""


# --- the profiles.desc grammar ---------------------------------------------------------


def test_parse_keeps_the_three_token_lines_in_file_order() -> None:
    """eselect's sed match: ``arch profile status``, anything after ignored,
    file order kept, duplicates kept."""
    text = BENTOO_STYLE_DESC + "amd64\ta/b/c\tstable\textra-tokens-ignored\n"
    text += "amd64\tdefault/linux/amd64/23.0\tstable\n"  # a duplicate line
    parsed = parse_profiles_desc(text)
    assert parsed == (
        DescEntry("alpha", "default/linux/alpha/17.0", "stable"),
        DescEntry("amd64", "default/linux/amd64/23.0", "stable"),
        DescEntry("amd64", "default/linux/amd64/23.0/desktop/systemd", "stable"),
        DescEntry("arm64", "default/linux/arm64/23.0", "stable"),
        DescEntry("amd64", "a/b/c", "stable"),
        DescEntry("amd64", "default/linux/amd64/23.0", "stable"),
    )


def test_parse_skips_comments_blank_and_short_lines() -> None:
    """Comment lines, blank lines, and lines with fewer than three tokens are
    skipped — eselect's pattern matches none of them."""
    text = (
        "# a comment\n"
        "   # an indented comment\n"
        "\n"
        "   \n"
        "amd64 only-two-tokens\n"
        "amd64\n"
        "amd64 desktop-hardened-systemd stable\n"
    )
    assert parse_profiles_desc(text) == (DescEntry("amd64", "desktop-hardened-systemd", "stable"),)


def test_parse_of_an_overlay_descriptor_yields_its_own_profiles() -> None:
    """The spikyatlinux shape: flat names, no gentoo-style paths — every
    declared line is a target the listing can carry."""
    parsed = parse_profiles_desc(SPIKYATLINUX_STYLE_DESC)
    assert [entry.profile for entry in parsed] == [
        "desktop-hardened-openrc",
        "desktop-hardened-systemd",
    ]
    assert {entry.status for entry in parsed} == {"stable"}


# --- the profile-directory scan --------------------------------------------------------


@pytest.fixture
def profile_dir(tmp_path: Path) -> Path:
    """A profile directory carrying every classification case."""
    directory = tmp_path / "profiles" / "some/profile"
    directory.mkdir(parents=True)
    (directory / "make.defaults").write_text('USE="cet"\n')
    (directory / "parent").write_text("..\n")
    (directory / "eapi").write_text("5\n")
    (directory / "deprecated").write_text("some/replacement\n")
    (directory / "package.mask").write_text("  # a comment\n\n=cat/pkg-1.0\n")
    (directory / "README").write_text("prose\n")
    (directory / "use.local.desc").write_text("flag: description\n")
    os.symlink(str(tmp_path / "nowhere"), str(directory / "use.mask"))
    package_use = directory / "package.use"
    package_use.mkdir()
    (package_use / "b-file").write_text("second\n")
    (package_use / "a-file").write_text("first\n")
    return directory


def test_scan_excludes_the_fact_files_and_names_everything_unknown(
    profile_dir: Path,
) -> None:
    """The fact files carry their own sections; every other non-family entry
    is named — the report hides nothing."""
    scan = scan_profile_directory(str(profile_dir))
    assert scan.other == ("README", "use.local.desc")


def test_scan_reports_family_lines_as_written_with_comments(profile_dir: Path) -> None:
    """Non-blank lines verbatim — the comment keeps its indentation, the
    blank line drops out."""
    scan = scan_profile_directory(str(profile_dir))
    by_name = {report.name: report for report in scan.family}
    assert by_name["package.mask"].lines == ("  # a comment", "=cat/pkg-1.0")
    assert by_name["package.mask"].error is None


def test_scan_reports_an_unreadable_family_file_instead_of_dropping_it(
    profile_dir: Path,
) -> None:
    """A broken symlink is a read failure: reported with its reason, ``lines``
    ``None`` — never a silent absence."""
    scan = scan_profile_directory(str(profile_dir))
    by_name = {report.name: report for report in scan.family}
    assert by_name["use.mask"].lines is None
    assert by_name["use.mask"].error is not None
    assert "use.mask" in by_name["use.mask"].error


def test_scan_reads_a_directory_family_entry_in_sorted_file_order(profile_dir: Path) -> None:
    """The portage-1 layout: a family directory contributes the sorted
    regular files beneath it, deterministically."""
    scan = scan_profile_directory(str(profile_dir))
    by_name = {report.name: report for report in scan.family}
    assert by_name["package.use"].lines == ("first", "second")
    assert [report.name for report in scan.family] == sorted(by_name)


# --- the profile-link path -------------------------------------------------------------


def test_link_path_is_the_canonical_one_by_default(tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root / "etc" / "portage").mkdir(parents=True)
    assert profile_link_path(str(root)) == str(root / "etc" / "portage" / "make.profile")


def test_link_path_falls_back_to_the_legacy_only_when_the_canonical_is_absent(
    tmp_path: Path,
) -> None:
    """eselect's ``-e`` semantics: the legacy link wins only when the
    canonical path does not exist at all. ``-e`` follows symlinks, so the
    links here point at existing targets."""
    root = tmp_path / "root"
    (root / "etc").mkdir(parents=True)
    (root / "etc" / "make.profile").symlink_to(str(root / "etc"))
    assert profile_link_path(str(root)) == str(root / "etc" / "make.profile")

    (root / "etc" / "portage").mkdir()
    (root / "etc" / "portage" / "make.profile").symlink_to(str(root / "etc"))
    assert profile_link_path(str(root)) == str(root / "etc" / "portage" / "make.profile")


def test_link_path_treats_a_broken_canonical_link_as_absent(tmp_path: Path) -> None:
    """``-e`` follows symlinks: a valid legacy link with a broken canonical
    one selects the legacy path — eselect warns and does the same."""
    root = tmp_path / "root"
    (root / "etc" / "portage").mkdir(parents=True)
    (root / "etc" / "make.profile").symlink_to(str(root / "etc"))
    os.symlink(str(tmp_path / "nowhere"), str(root / "etc" / "portage" / "make.profile"))
    assert profile_link_path(str(root)) == str(root / "etc" / "make.profile")


def test_link_path_normalizes_the_root(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    assert profile_link_path(str(root) + os.sep) == str(root / "etc" / "portage" / "make.profile")
    assert profile_link_path("/") == os.path.join("/", "etc", "portage", "make.profile")


# --- the listing assembly: list_profiles ---------------------------------------------------


def _repo(name: str, location: str, *, main: bool = False) -> RepositoryEntry:
    """One fake configured repository — every field the facade copies."""
    return RepositoryEntry(
        name=name,
        location=location,
        sync_type=None,
        sync_uri=None,
        auto_sync=None,
        priority=None,
        is_main=main,
        masters=(),
        aliases=(),
        volatile=None,
    )


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Two configured repositories — one declaring profiles for amd64 and
    arm64, one without a ``profiles.desc`` — under an isolated config root,
    with the facade seams faked."""
    declaring = tmp_path / "declaring"
    profiles = declaring / "profiles"
    profiles.mkdir(parents=True)
    (profiles / "profiles.desc").write_text(
        "amd64 base stable\namd64 desktop exp\narm64 base stable\n"
    )
    (profiles / "base").mkdir()
    (profiles / "desktop").mkdir()
    (profiles / "undeclared").mkdir()
    silent = tmp_path / "silent"
    (silent / "profiles").mkdir(parents=True)
    root = tmp_path / "config-root"
    (root / "etc" / "portage").mkdir(parents=True)
    monkeypatch.setattr(portage_read, "get_architecture", lambda: "amd64")
    monkeypatch.setattr(
        portage_repositories,
        "list_repositories",
        lambda: (_repo("declaring", str(declaring), main=True), _repo("silent", str(silent))),
    )
    monkeypatch.setenv("MCP_GENTOO_PORTAGE_CONFIG_ROOT", str(root))
    return SimpleNamespace(
        declaring=declaring,
        silent=silent,
        profiles=profiles,
        root=root,
        link=root / "etc" / "portage" / "make.profile",
    )


def _select(world: SimpleNamespace, target: Path) -> None:
    """Point the isolated config root's profile link at *target*."""
    world.link.symlink_to(str(target))


def test_listing_carries_repository_attribution_and_status(world: SimpleNamespace) -> None:
    """Every entry names its declaring repository and its recorded status;
    the repository without a ``profiles.desc`` contributes nothing."""
    payload = handle_list_profiles()
    assert payload["status"] == str(ListStatus.OK)
    assert payload["profiles"] == [
        {
            "profile": "base",
            "repository": "declaring",
            "status": "stable",
            "selected": False,
        },
        {
            "profile": "desktop",
            "repository": "declaring",
            "status": "exp",
            "selected": False,
        },
    ]
    assert payload["total"] == 2
    assert payload["active"] is None
    assert payload["reason"] is None


def test_listing_excludes_foreign_architecture_entries(world: SimpleNamespace) -> None:
    """The arm64 declaration of ``base`` never reaches an amd64 host —
    and the amd64 entry is not duplicated by it."""
    payload = handle_list_profiles()
    bases = [entry for entry in payload["profiles"] if entry["profile"] == "base"]
    assert len(bases) == 1


def test_listing_marks_the_selected_entry_and_attributes_active(world: SimpleNamespace) -> None:
    """The link's resolution marks exactly one entry, and the ``active``
    report carries the name relative to the owning repository."""
    _select(world, world.profiles / "desktop")
    payload = handle_list_profiles()
    selected = [entry for entry in payload["profiles"] if entry["selected"]]
    assert [entry["profile"] for entry in selected] == ["desktop"]
    assert payload["active"] == {
        "path": str((world.declaring / "profiles" / "desktop").resolve()),
        "profile": "desktop",
        "repository": "declaring",
    }


def test_listing_reports_an_unlisted_selected_profile(world: SimpleNamespace) -> None:
    """A selection that is no declared entry is still reported — with its
    repository attribution — instead of disappearing."""
    _select(world, world.profiles / "undeclared")
    payload = handle_list_profiles()
    assert all(not entry["selected"] for entry in payload["profiles"])
    assert payload["active"] == {
        "path": str((world.declaring / "profiles" / "undeclared").resolve()),
        "profile": "undeclared",
        "repository": "declaring",
    }


def test_listing_attributes_a_selection_outside_every_repository(world: SimpleNamespace) -> None:
    """A link resolving outside any configured repository is still reported,
    with the attribution fields ``None`` — the path is the fact."""
    loose = world.root.parent / "loose"
    loose.mkdir()
    _select(world, loose)
    payload = handle_list_profiles()
    assert payload["active"] == {"path": str(loose), "profile": None, "repository": None}


def test_listing_paginates_deterministically(world: SimpleNamespace) -> None:
    """``total`` counts every entry; pages slice in the deterministic order
    and echo their arguments."""
    first = handle_list_profiles(offset=0, limit=1)
    assert first["total"] == 2
    assert [entry["profile"] for entry in first["profiles"]] == ["base"]
    second = handle_list_profiles(offset=1, limit=1)
    assert [entry["profile"] for entry in second["profiles"]] == ["desktop"]
    assert (second["offset"], second["limit"]) == (1, 1)


def test_listing_rejects_misused_pagination(world: SimpleNamespace) -> None:
    """Caller misuse refuses with a status, never a silent correction."""
    negative = handle_list_profiles(offset=-1)
    assert negative["status"] == "invalid_page"
    assert "offset must be at least 0, got -1" in negative["reason"]
    zero = handle_list_profiles(limit=0)
    assert zero["status"] == "invalid_page"
    assert "limit must be at least 1, got 0" in zero["reason"]


def test_listing_reports_an_undetermined_architecture(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No usable ``ARCH`` means no architecture-filtered target set — the
    call reports the failure with a reason and lists nothing."""

    def fail() -> str:
        raise ValueError("the host's Portage configuration defines no ARCH")

    monkeypatch.setattr(portage_read, "get_architecture", fail)
    payload = handle_list_profiles()
    assert payload["status"] == str(ListStatus.ARCHITECTURE_UNDETERMINED)
    assert "no ARCH" in payload["reason"]
    assert payload["profiles"] == []
    assert payload["total"] == 0
    assert payload["active"] is None


# --- the description assembly: describe_profile --------------------------------------------


@pytest.fixture
def describe_world(world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The listing world plus the description seams: fact files in the
    scratch profiles, a recording fake for the ``make.defaults`` parser, and
    a scratch directory whose parse always fails."""
    base, desktop = world.profiles / "base", world.profiles / "desktop"
    (base / "eapi").write_text("5\n")
    (base / "make.defaults").write_text('USE="base"\n')
    (desktop / "eapi").write_text("6\n")
    (desktop / "make.defaults").write_text('USE="${USE} desktop"\n')
    (desktop / "deprecated").write_text("some/replacement\n")
    (desktop / "package.mask").write_text("=cat/pkg-1.0\n")
    (desktop / "README").write_text("prose\n")
    broken = world.profiles / "broken"
    broken.mkdir()
    (broken / "make.defaults").write_text("!!! not a variable assignment\n")

    calls: list[tuple[str, bool]] = []

    def fake_parse(path: str, *, recursive: bool) -> dict[str, str]:
        calls.append((path, recursive))
        if str(broken) in path:
            raise portage_read.MakeDefaultsParseError(f"Portage cannot parse {path!r}")
        return {"USE": "cet", "BOOTSTRAP_USE": "${BOOTSTRAP_USE} cet"}

    monkeypatch.setattr(portage_read, "parse_make_defaults", fake_parse)
    return SimpleNamespace(**vars(world), parse_calls=calls)


def _nodes(*paths: Path) -> tuple[portage_read.ProfileNode, ...]:
    """Fake resolved hierarchy nodes over the scratch profile directories."""
    return tuple(
        portage_read.ProfileNode(location=str(path), eapi="5", portage1_directories=True)
        for path in paths
    )


def _select_seams(
    monkeypatch: pytest.MonkeyPatch, selected: tuple[Any, ...], arbitrary: tuple[Any, ...]
) -> None:
    monkeypatch.setattr(portage_read, "get_selected_profile_hierarchy", lambda: selected)
    monkeypatch.setattr(portage_read, "resolve_profile_hierarchy", lambda directory: arbitrary)


def test_describe_defaults_to_the_selected_profile(
    describe_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default target is the selection; the report carries the declared
    facts, the resolved hierarchy with repository attribution, and the
    variables as written with the node's recursive flag."""
    world = describe_world
    desktop = world.profiles / "desktop"
    world.link.symlink_to(str(desktop))
    _select_seams(monkeypatch, _nodes(world.profiles / "base", desktop), ())

    payload = handle_describe_profile()

    assert payload["status"] == str(DescribeStatus.OK)
    assert (payload["profile"], payload["repository"]) == ("desktop", "declaring")
    assert payload["selected"] is True
    assert payload["declared_status"] == "exp"
    assert payload["eapi"] == "6"
    assert payload["deprecated"] == {"recommended_upgrade": "some/replacement"}
    assert payload["hierarchy"] == [
        {"path": str(world.profiles / "base"), "repository": "declaring", "eapi": "5"},
        {"path": str(desktop), "repository": "declaring", "eapi": "5"},
    ]
    assert payload["hierarchy_error"] is None
    assert payload["variables"] == [
        {
            "path": str(world.profiles / "base" / "make.defaults"),
            "repository": "declaring",
            "status": "ok",
            "variables": {"USE": "cet", "BOOTSTRAP_USE": "${BOOTSTRAP_USE} cet"},
            "reason": None,
        },
        {
            "path": str(desktop / "make.defaults"),
            "repository": "declaring",
            "status": "ok",
            "variables": {"USE": "cet", "BOOTSTRAP_USE": "${BOOTSTRAP_USE} cet"},
            "reason": None,
        },
    ]
    assert world.parse_calls == [
        (str(world.profiles / "base" / "make.defaults"), True),
        (str(desktop / "make.defaults"), True),
    ]


def test_describe_reports_the_family_scan_and_unknown_files(
    describe_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The profile's family files carry their lines; every other file is
    named; the fact files appear nowhere."""
    world = describe_world
    world.link.symlink_to(str(world.profiles / "desktop"))
    _select_seams(monkeypatch, _nodes(world.profiles / "desktop"), ())

    payload = handle_describe_profile()

    assert payload["masks"] == [
        {
            "name": "package.mask",
            "path": str(world.profiles / "desktop" / "package.mask"),
            "lines": ["=cat/pkg-1.0"],
            "error": None,
        }
    ]
    assert payload["other_files"] == ["README"]


def test_describe_resolves_an_explicit_target_through_the_arbitrary_resolver(
    describe_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A non-selected target resolves through the arbitrary-profile seam and
    is not marked selected."""
    world = describe_world
    desktop = world.profiles / "desktop"
    _select_seams(monkeypatch, (), _nodes(world.profiles / "base", desktop))

    payload = handle_describe_profile(profile="desktop")

    assert payload["status"] == str(DescribeStatus.OK)
    assert payload["selected"] is False
    assert [entry["path"] for entry in payload["hierarchy"]] == [
        str(world.profiles / "base"),
        str(desktop),
    ]


def test_describe_resolves_a_bare_name_against_the_main_repository(
    describe_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = describe_world
    _select_seams(monkeypatch, (), _nodes(world.profiles / "base"))

    bare = handle_describe_profile(profile="base")
    inline = handle_describe_profile(profile="declaring:base")
    qualified = handle_describe_profile(profile="base", repository="declaring")

    for payload in (bare, inline, qualified):
        assert payload["status"] == str(DescribeStatus.OK)
        assert (payload["profile"], payload["repository"]) == ("base", "declaring")


def test_describe_reports_an_undeclared_target_without_a_status(
    describe_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = describe_world
    world.link.symlink_to(str(world.profiles / "undeclared"))
    _select_seams(monkeypatch, _nodes(world.profiles / "undeclared"), ())

    payload = handle_describe_profile()

    assert payload["status"] == str(DescribeStatus.OK)
    assert payload["declared_status"] is None
    assert payload["deprecated"] is None
    assert payload["eapi"] is None


def test_describe_degrades_a_broken_hierarchy_with_a_reason(
    describe_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The swallowed-failure trap surfaces as a section failure while the
    rest of the report stands."""

    def fail(directory: str) -> tuple[Any, ...]:
        raise portage_read.ProfileResolutionError(
            f"the profile hierarchy at {directory!r} could not be resolved"
        )

    monkeypatch.setattr(portage_read, "get_selected_profile_hierarchy", lambda: ())
    monkeypatch.setattr(portage_read, "resolve_profile_hierarchy", fail)

    payload = handle_describe_profile(profile="base")

    assert payload["status"] == str(DescribeStatus.OK)
    assert payload["hierarchy"] == []
    assert "could not be resolved" in payload["hierarchy_error"]
    # the rest of the report stands: the base directory carries no family files
    assert payload["masks"] == []
    assert payload["other_files"] == []


def test_describe_reports_an_unparseable_make_defaults_per_file(
    describe_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = describe_world
    _select_seams(
        monkeypatch,
        (),
        _nodes(world.profiles / "base", world.profiles / "broken"),
    )

    payload = handle_describe_profile(profile="broken")

    entries = {entry["path"]: entry for entry in payload["variables"]}
    broken = entries[str(world.profiles / "broken" / "make.defaults")]
    assert broken["status"] == "unparseable"
    assert broken["variables"] is None
    assert "cannot parse" in broken["reason"]
    ok = entries[str(world.profiles / "base" / "make.defaults")]
    assert ok["status"] == "ok"


def test_describe_attributes_a_node_outside_every_repository(
    describe_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A resolved node no configured repository owns is reported with a
    ``None`` attribution — the path is the fact."""
    world = describe_world
    loose = tmp_path / "loose-profile"
    loose.mkdir()
    (loose / "make.defaults").write_text('FEATURES="sandbox"\n')
    world.link.symlink_to(str(world.profiles / "base"))
    _select_seams(monkeypatch, _nodes(loose, world.profiles / "base"), ())

    payload = handle_describe_profile()

    by_path = {entry["path"]: entry for entry in payload["variables"]}
    assert by_path[str(loose / "make.defaults")]["repository"] is None
    assert payload["hierarchy"][0]["repository"] is None
    assert payload["hierarchy"][1]["repository"] == "declaring"


def test_describe_rejects_a_profile_name_that_escapes_its_repository(
    describe_world: SimpleNamespace,
) -> None:
    """Profile names are repository-relative: an absolute name or a ``..``
    component is caller misuse, refused with ``invalid_profile`` before any
    path is joined — ``os.path.join`` would drop the repository prefix on
    an absolute name."""
    absolute = handle_describe_profile(profile="/etc")
    assert absolute["status"] == str(DescribeStatus.INVALID_PROFILE)
    assert "repository-relative" in absolute["reason"]
    traversing = handle_describe_profile(profile="base/../../etc")
    assert traversing["status"] == str(DescribeStatus.INVALID_PROFILE)
    assert "repository-relative" in traversing["reason"]


def test_describe_refuses_an_unknown_profile_with_its_path(
    describe_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _select_seams(monkeypatch, (), ())
    payload = handle_describe_profile(profile="nope")
    assert payload["status"] == str(DescribeStatus.PROFILE_NOT_FOUND)
    assert "nope" in payload["reason"]
    assert payload["hierarchy"] == []
    assert payload["variables"] == []


def test_describe_refuses_an_unknown_repository_and_names_the_configured(
    describe_world: SimpleNamespace,
) -> None:
    payload = handle_describe_profile(profile="base", repository="cobol")
    assert payload["status"] == str(DescribeStatus.REPOSITORY_NOT_FOUND)
    assert "declaring" in payload["reason"] and "silent" in payload["reason"]


def test_describe_refuses_without_a_selection(
    describe_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _select_seams(monkeypatch, (), ())
    payload = handle_describe_profile()
    assert payload["status"] == str(DescribeStatus.PROFILE_NOT_FOUND)
    assert "no profile is selected" in payload["reason"]


def test_describe_refuses_a_selection_outside_every_repository(
    describe_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = describe_world
    loose = tmp_path / "loose"
    loose.mkdir()
    world.link.symlink_to(str(loose))
    _select_seams(monkeypatch, (), ())

    payload = handle_describe_profile()

    assert payload["status"] == str(DescribeStatus.PROFILE_NOT_FOUND)
    assert "not under any configured repository" in payload["reason"]


def test_describe_rejects_misused_qualification(describe_world: SimpleNamespace) -> None:
    doubled = handle_describe_profile(profile="declaring:base", repository="declaring")
    assert doubled["status"] == str(DescribeStatus.INVALID_PROFILE)
    assert "one way or the other" in doubled["reason"]
    empty = handle_describe_profile(profile="")
    assert empty["status"] == str(DescribeStatus.INVALID_PROFILE)
    assert "must not be empty" in empty["reason"]
    malformed = handle_describe_profile(profile=":base")
    assert malformed["status"] == str(DescribeStatus.INVALID_PROFILE)
    assert "malformed" in malformed["reason"]


# --- the switch assembly: set_profile --------------------------------------------------------


class FakeProcess:
    """The ``_spawn`` seam's return: a completed process with a canned status."""

    def __init__(self, returncode: int = 0, stderr: bytes = b"") -> None:
        self.returncode = returncode
        self._stderr = stderr
        self.kills = 0

    def communicate(self, timeout: float | None = None) -> tuple[bytes, bytes]:
        return b"", self._stderr

    def kill(self) -> None:
        self.kills += 1


class TimeoutOnceProcess(FakeProcess):
    """The timeout shape: the first ``communicate`` expires, the post-kill
    drain succeeds."""

    def __init__(self) -> None:
        super().__init__()
        self._first = True

    def communicate(self, timeout: float | None = None) -> tuple[bytes, bytes]:
        if self._first and timeout is not None:
            self._first = False
            raise subprocess.TimeoutExpired("eselect", timeout)
        return b"", b""


@pytest.fixture
def switch_world(world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The listing world plus the switch seams: a recording fake spawn and
    ``eselect`` present on the PATH."""
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_spawn(command: list[str], env: dict[str, str]) -> FakeProcess:
        calls.append((command, env))
        return FakeProcess()

    monkeypatch.setattr(profiles, "_spawn", fake_spawn)
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    return SimpleNamespace(**vars(world), spawn_calls=calls)


def _retarget_spawn(
    world: SimpleNamespace,
    calls: list[tuple[list[str], dict[str, str]]],
    target: Path | None = None,
    *,
    process: FakeProcess | None = None,
    error: BaseException | None = None,
) -> Callable[[list[str], dict[str, str]], FakeProcess]:
    """A spawn that records, optionally rewrites the link like eselect does,
    and answers with the canned process — or raises."""

    def spawn(command: list[str], env: dict[str, str]) -> FakeProcess:
        calls.append((command, env))
        if error is not None:
            raise error
        if target is not None:
            world.link.unlink(missing_ok=True)
            world.link.symlink_to(str(target))
        return process if process is not None else FakeProcess()

    return spawn


def test_switch_runs_the_fixed_command_form_and_confirms_by_reread(
    switch_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bare name resolves against the main repository; the command carries
    the explicit ``repo:profile`` form; the subprocess receives the config
    root; the outcome is the re-read selection; the experimental status
    warns from the server's own data."""
    world = switch_world
    world.link.symlink_to(str(world.profiles / "base"))
    desktop = world.profiles / "desktop"
    monkeypatch.setattr(
        profiles,
        "_spawn",
        _retarget_spawn(world, world.spawn_calls, desktop),
    )

    payload = handle_set_profile(profile="desktop")

    assert payload["status"] == str(SetStatus.SWITCHED)
    assert payload["reason"] is None
    assert (payload["profile"], payload["repository"]) == ("desktop", "declaring")
    assert payload["selected"] == str(desktop)
    assert payload["warnings"] == [
        "the target 'desktop' is recorded as experimental in declaring's profiles.desc"
    ]
    assert payload["suggested_package"] is None
    ((command, env),) = world.spawn_calls
    assert command == ["eselect", "profile", "set", "declaring:desktop"]
    assert env["PORTAGE_CONFIGROOT"] == str(world.root)


def test_switch_accepts_the_inline_qualification(
    switch_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The inline ``repo:profile`` form reaches the command unchanged."""
    world = switch_world
    monkeypatch.setattr(
        profiles, "_spawn", _retarget_spawn(world, world.spawn_calls, world.profiles / "base")
    )
    payload = handle_set_profile(profile="declaring:base")
    assert payload["status"] == str(SetStatus.SWITCHED)
    ((command, _),) = world.spawn_calls
    assert command == ["eselect", "profile", "set", "declaring:base"]


def test_switch_warns_about_a_deprecated_target_with_the_upgrade(
    switch_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The deprecated warning names the first line of the profile's
    ``deprecated`` file — server data, never parsed output."""
    world = switch_world
    (world.profiles / "desktop" / "deprecated").write_text("some/replacement\n")
    monkeypatch.setattr(
        profiles, "_spawn", _retarget_spawn(world, world.spawn_calls, world.profiles / "desktop")
    )

    payload = handle_set_profile(profile="desktop")

    assert payload["status"] == str(SetStatus.SWITCHED)
    assert len(payload["warnings"]) == 2
    assert payload["warnings"][1] == (
        "the target profile 'desktop' is deprecated; "
        "the profiles tree recommends upgrading to 'some/replacement'"
    )


def test_switch_refuses_an_undeclared_target(switch_world: SimpleNamespace) -> None:
    """A directory no descriptor declares for the host architecture is
    refused before the run — there is no force override."""
    world = switch_world
    payload = handle_set_profile(profile="undeclared")
    assert payload["status"] == str(SetStatus.INVALID_TARGET)
    assert "profiles.desc" in payload["reason"]
    assert "no force" in payload["reason"]
    assert world.spawn_calls == []


def test_switch_refuses_when_the_link_is_not_a_symlink(switch_world: SimpleNamespace) -> None:
    """The shape eselect refuses before touching anything."""
    world = switch_world
    world.link.write_text("not a symlink\n")
    payload = handle_set_profile(profile="base")
    assert payload["status"] == str(SetStatus.LINK_NOT_A_SYMLINK)
    assert "not a symlink" in payload["reason"]
    assert world.spawn_calls == []


def test_switch_refuses_a_protected_link_path(switch_world: SimpleNamespace) -> None:
    """The protection rules run before the management tool."""
    world = switch_world
    link = str(world.link)
    path_protection.configure(path_protection.builtin_patterns() + (re.compile(re.escape(link)),))
    try:
        payload = handle_set_profile(profile="base")
    finally:
        path_protection.configure(path_protection.builtin_patterns())
    assert payload["status"] == str(SetStatus.PROTECTED_PATH)
    assert "protected path" in payload["reason"]
    assert world.spawn_calls == []


def test_switch_refuses_an_undetermined_architecture(
    switch_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the host architecture the target cannot be validated — the
    call refuses rather than guessing."""

    def fail() -> str:
        raise ValueError("the host's Portage configuration defines no ARCH")

    monkeypatch.setattr(portage_read, "get_architecture", fail)
    payload = handle_set_profile(profile="base")
    assert payload["status"] == str(SetStatus.ARCHITECTURE_UNDETERMINED)
    assert "no ARCH" in payload["reason"]
    assert switch_world.spawn_calls == []


def test_switch_reports_a_nonzero_exit_status(
    switch_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The exit status is the verdict; the captured stderr is logged, never
    parsed into the reason."""
    world = switch_world
    world.link.symlink_to(str(world.profiles / "base"))
    monkeypatch.setattr(
        profiles,
        "_spawn",
        _retarget_spawn(
            world,
            world.spawn_calls,
            None,
            process=FakeProcess(1, b"No profile directory for target"),
        ),
    )
    payload = handle_set_profile(profile="base")
    assert payload["status"] == str(SetStatus.SWITCH_FAILED)
    assert "exited with code 1" in payload["reason"]
    assert "No profile directory" not in payload["reason"]
    assert payload["selected"] == str(world.profiles / "base")


def test_switch_reports_a_confirmation_failure(
    switch_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exit status zero but the selection did not move: a failure, not a
    success (the ADR 0016 confirmation rule)."""
    world = switch_world
    world.link.symlink_to(str(world.profiles / "base"))
    # The spawn succeeds but never moves the link — the re-read catches it.
    monkeypatch.setattr(profiles, "_spawn", _retarget_spawn(world, world.spawn_calls, None))
    payload = handle_set_profile(profile="desktop")
    assert payload["status"] == str(SetStatus.CONFIRMATION_FAILED)
    assert str(world.profiles / "base") in payload["reason"]
    assert str(world.profiles / "desktop") in payload["reason"]
    assert payload["selected"] == str(world.profiles / "base")


def test_switch_reports_unavailable_without_eselect(
    switch_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing management tool is unavailable with the providing package —
    never a failure."""
    monkeypatch.setattr(shutil, "which", lambda name: None)
    payload = handle_set_profile(profile="base")
    assert payload["status"] == str(SetStatus.UNAVAILABLE)
    assert payload["suggested_package"] == "app-admin/eselect"
    assert switch_world.spawn_calls == []


def test_switch_reports_a_spawn_failure(
    switch_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The race guard: ``eselect`` vanished between the probe and the run."""
    world = switch_world
    monkeypatch.setattr(
        profiles,
        "_spawn",
        _retarget_spawn(world, world.spawn_calls, None, error=FileNotFoundError()),
    )
    payload = handle_set_profile(profile="base")
    assert payload["status"] == str(SetStatus.SWITCH_FAILED)
    assert "not installed" in payload["reason"]


def test_switch_reports_a_timeout(
    switch_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run is bounded; the timed-out process is killed."""
    world = switch_world
    process = TimeoutOnceProcess()
    monkeypatch.setattr(
        profiles, "_spawn", _retarget_spawn(world, world.spawn_calls, None, process=process)
    )
    payload = handle_set_profile(profile="base")
    assert payload["status"] == str(SetStatus.SWITCH_FAILED)
    assert "did not finish" in payload["reason"]
    assert process.kills == 1


def test_switch_refuses_unknown_targets_with_the_full_shape(
    switch_world: SimpleNamespace,
) -> None:
    """Resolution refusals carry the set's single response shape — every
    field present — and run nothing."""
    world = switch_world
    payload = handle_set_profile(profile="nope")
    assert payload["status"] == str(DescribeStatus.PROFILE_NOT_FOUND)
    assert set(payload) == {
        "status",
        "reason",
        "profile",
        "repository",
        "selected",
        "warnings",
        "suggested_package",
    }
    repository_payload = handle_set_profile(profile="base", repository="cobol")
    assert repository_payload["status"] == str(DescribeStatus.REPOSITORY_NOT_FOUND)
    assert world.spawn_calls == []


def test_switch_refuses_misuse(switch_world: SimpleNamespace) -> None:
    """Caller misuse refuses with ``invalid_profile``, never a silent correction."""
    empty = handle_set_profile(profile="")
    assert empty["status"] == str(DescribeStatus.INVALID_PROFILE)
    assert "must not be empty" in empty["reason"]
    absolute = handle_set_profile(profile="/etc")
    assert absolute["status"] == str(DescribeStatus.INVALID_PROFILE)
    assert "repository-relative" in absolute["reason"]
    doubled = handle_set_profile(profile="declaring:base", repository="declaring")
    assert doubled["status"] == str(DescribeStatus.INVALID_PROFILE)
    assert "one way or the other" in doubled["reason"]


def test_set_profile_records_the_switch_in_the_journal(
    switch_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The successful switch lands in the session journal (add-session-history)."""
    world = switch_world
    world.link.symlink_to(str(world.profiles / "base"))
    desktop = world.profiles / "desktop"
    monkeypatch.setattr(profiles, "_spawn", _retarget_spawn(world, world.spawn_calls, desktop))
    payload = handle_set_profile(profile="desktop")
    assert payload["status"] == str(SetStatus.SWITCHED)
    (entry,) = read_journal_entries().values()
    assert entry["tool"] == "set_profile"
    assert entry["parameters"] == {"profile": "desktop", "repository": None}
    assert entry["finished"] is True
