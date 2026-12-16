"""Unit tests for the config-updates adapter's pure core
(:mod:`mcp_gentoo.portage_config_updates`).

The ``CONTENTS`` grammar mirror (``obj``/``sym`` lines, paths with spaces,
the legacy stat-tuple symlink form) is exercised against synthetic bodies —
the real-Portage path (``config_protect_snapshot``, ``lookup_owned``) needs
the installed database and belongs to the integration suite. No Gentoo, no
Portage.
"""

from __future__ import annotations

from mcp_gentoo.portage_config_updates import OwnedRecord, owners_from_contents

CPV = "mcgtest/mcgtest-conf-1.1"

BODY = "\n".join(
    (
        "dir /etc",
        "obj /etc/mcgtest.conf 278ae74883f42820d89c65e36d814a89 1797376557",
        "obj /etc/my conf file 5d41402abc4b2a76b9719d911017c592 1797376557",
        "sym /etc/link.conf -> /etc/mcgtest.conf 1797376557",
        "sym /etc/legacy.conf -> /target (1000 1000 1000 1 2 3)",
        "malformed line",
        "obj /etc/truncated.conf 278ae74883f42820d89c65e36d814a89",
        "dir /etc/sub",
        "",
    )
)


def test_obj_record_found_with_its_md5() -> None:
    result = owners_from_contents({CPV: BODY}, frozenset({"/etc/mcgtest.conf"}))

    assert result["/etc/mcgtest.conf"] == (
        OwnedRecord(
            cpv=CPV,
            kind="obj",
            md5="278ae74883f42820d89c65e36d814a89",
            target=None,
        ),
    )


def test_path_with_spaces_is_kept_whole() -> None:
    result = owners_from_contents({CPV: BODY}, frozenset({"/etc/my conf file"}))

    assert result["/etc/my conf file"][0].md5 == "5d41402abc4b2a76b9719d911017c592"


def test_sym_records_carry_the_target() -> None:
    result = owners_from_contents({CPV: BODY}, frozenset({"/etc/link.conf", "/etc/legacy.conf"}))

    assert result["/etc/link.conf"] == (
        OwnedRecord(cpv=CPV, kind="sym", md5=None, target="/etc/mcgtest.conf"),
    )
    assert result["/etc/legacy.conf"] == (
        OwnedRecord(cpv=CPV, kind="sym", md5=None, target="/target"),
    )


def test_unknown_path_maps_to_empty() -> None:
    result = owners_from_contents({CPV: BODY}, frozenset({"/etc/nobody-owns.conf"}))

    assert result["/etc/nobody-owns.conf"] == ()


def test_malformed_lines_never_match() -> None:
    result = owners_from_contents({CPV: BODY}, frozenset({"/etc/truncated.conf", "/etc"}))

    # The truncated obj line (no mtime) does not parse; the dir record is
    # not a config claim.
    assert result["/etc/truncated.conf"] == ()
    assert result["/etc"] == ()


def test_two_packages_are_sorted_by_cpv() -> None:
    other = "net-misc/openssh-9.9"
    contents = {
        other: "obj /etc/shared.conf aaaa 1\nobj /etc/only-other.conf bbbb 1\n",
        CPV: "obj /etc/shared.conf cccc 1\n",
    }

    result = owners_from_contents(contents, frozenset({"/etc/shared.conf"}))

    assert [record.cpv for record in result["/etc/shared.conf"]] == [CPV, other]


def test_empty_body_records_nothing() -> None:
    result = owners_from_contents({CPV: ""}, frozenset({"/etc/mcgtest.conf"}))

    assert result["/etc/mcgtest.conf"] == ()
