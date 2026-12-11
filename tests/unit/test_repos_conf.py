"""Unit tests for the repos.conf writer (:mod:`mcp_gentoo.repos_conf`).

The module is plain file surgery — no Portage — so these tests drive it over
``tmp_path`` fixture trees and exercise the pure text helpers directly. The
real ``/etc/portage/repos.conf`` and Portage's reading of a written section are
covered by ``tests/integration``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mcp_gentoo import repos_conf
from mcp_gentoo.config import DEFAULT_REPOS_BASE
from mcp_gentoo.repos_conf import (
    REPOS_CONF_SUBFILE,
    _config_files,
    add_section,
    append_section,
    format_section,
    new_repo_location,
    remove_section,
    repos_base,
    strip_section,
)

GENTOO_CONF = """\
# created by the administrator
[DEFAULT]
main-repo = gentoo

[gentoo]
location = /storage/ceph/gentoo/portage
sync-type = rsync
sync-uri = rsync://rsync.gentoo.org/gentoo-portage
"""

ESELECT_CONF = """\
# created by eselect-repo

[guru]
location = /var/db/repos/guru
sync-type = git
sync-uri = https://github.com/gentoo-mirror/guru.git


[yandex]
location = /var/db/repos/yandex
sync-type = git
sync-uri = https://github.com/yandex-gentoo/overlay.git
"""


def test_format_section_renders_header_and_ordered_fields() -> None:
    text = format_section("guru", {"location": "/var/db/repos/guru", "sync-type": "git"})
    assert text == "[guru]\nlocation = /var/db/repos/guru\nsync-type = git\n"


def test_append_section_to_empty_is_just_the_section() -> None:
    assert append_section("", "[guru]\nlocation = /x\n") == "[guru]\nlocation = /x\n"
    assert append_section("   \n", "[guru]\n") == "[guru]\n"


def test_append_section_separates_with_one_blank_line() -> None:
    result = append_section("[a]\nk = v\n", "[b]\nk = v\n")
    assert result == "[a]\nk = v\n\n[b]\nk = v\n"


def test_strip_section_removes_header_and_body_only() -> None:
    result, removed = strip_section(ESELECT_CONF, "guru")
    assert removed is True
    assert "[guru]" not in result
    assert "gentoo-mirror/guru.git" not in result
    # The other section, its lines, and the file's leading comment survive.
    assert "[yandex]" in result
    assert "yandex-gentoo/overlay.git" in result
    assert "# created by eselect-repo" in result


def test_strip_section_leaves_text_unchanged_when_absent() -> None:
    result, removed = strip_section(GENTOO_CONF, "guru")
    assert removed is False
    assert result == GENTOO_CONF


def test_strip_section_removes_the_last_section_to_end() -> None:
    text = "[a]\nk = 1\n\n[b]\nk = 2\n# trailing comment\n"
    result, removed = strip_section(text, "b")
    assert removed is True
    assert "[b]" not in result and "trailing comment" not in result
    assert "[a]" in result


def test_add_section_to_directory_writes_subfile_and_preserves_admin_file(
    tmp_path: Path,
) -> None:
    conf_dir = tmp_path / "repos.conf"
    conf_dir.mkdir()
    admin = conf_dir / "gentoo.conf"
    admin.write_text(GENTOO_CONF, encoding="utf-8")

    target = add_section(
        str(conf_dir),
        "guru",
        {"location": "/var/db/repos/guru", "sync-type": "git", "sync-uri": "https://x/guru.git"},
    )

    assert Path(target).name == REPOS_CONF_SUBFILE
    written = Path(target).read_text(encoding="utf-8")
    assert "[guru]" in written
    assert "sync-type = git" in written
    # The administrator's file is untouched.
    assert admin.read_text(encoding="utf-8") == GENTOO_CONF


def test_add_section_to_a_single_file_appends_preserving_content(tmp_path: Path) -> None:
    conf_file = tmp_path / "repos.conf"
    conf_file.write_text(GENTOO_CONF, encoding="utf-8")

    target = add_section(str(conf_file), "guru", {"location": "/var/db/repos/guru"})

    assert target == str(conf_file)
    result = conf_file.read_text(encoding="utf-8")
    assert "[gentoo]" in result  # preserved
    assert "[guru]" in result  # appended


def test_remove_section_across_directory_leaves_other_files_alone(tmp_path: Path) -> None:
    conf_dir = tmp_path / "repos.conf"
    conf_dir.mkdir()
    eselect = conf_dir / "eselect-repo.conf"
    eselect.write_text(ESELECT_CONF, encoding="utf-8")
    admin = conf_dir / "gentoo.conf"
    admin.write_text(GENTOO_CONF, encoding="utf-8")

    assert remove_section(str(conf_dir), "guru") is True

    after = eselect.read_text(encoding="utf-8")
    assert "[guru]" not in after
    assert "[yandex]" in after  # the sibling section survives
    assert admin.read_text(encoding="utf-8") == GENTOO_CONF  # untouched


def test_remove_section_reports_absent_and_changes_nothing(tmp_path: Path) -> None:
    conf_dir = tmp_path / "repos.conf"
    conf_dir.mkdir()
    admin = conf_dir / "gentoo.conf"
    admin.write_text(GENTOO_CONF, encoding="utf-8")

    assert remove_section(str(conf_dir), "guru") is False
    assert admin.read_text(encoding="utf-8") == GENTOO_CONF


def test_config_files_skips_backups_hidden_and_directories(tmp_path: Path) -> None:
    conf_dir = tmp_path / "repos.conf"
    conf_dir.mkdir()
    (conf_dir / "a.conf").write_text("[a]\n", encoding="utf-8")
    (conf_dir / "b.conf~").write_text("[b]\n", encoding="utf-8")  # backup
    (conf_dir / ".hidden.conf").write_text("[h]\n", encoding="utf-8")  # hidden
    (conf_dir / "subdir").mkdir()

    names = sorted(Path(p).name for p in _config_files(str(conf_dir)))
    assert names == ["a.conf"]


def test_repos_base_reads_the_env_var(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(repos_conf.REPOS_BASE_ENV_VAR, "/custom/repos")
    assert repos_base() == "/custom/repos"
    assert new_repo_location("guru") == "/custom/repos/guru"


def test_repos_base_falls_back_to_the_portage_standard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(repos_conf.REPOS_BASE_ENV_VAR, raising=False)
    assert repos_base() == DEFAULT_REPOS_BASE
    assert new_repo_location("x") == f"{DEFAULT_REPOS_BASE}/x"
