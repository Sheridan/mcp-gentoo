"""Unit tests for the keyword-configuration handler module (:mod:`mcp_gentoo.package_keywords`).

The handler is thin — shaping — so these tests drive the real write path end
to end: the two Portage touchpoints are monkeypatched (the host's
``ACCEPT_KEYWORDS`` provider and the loader-grammar validator), and the
config root points at a tmp directory, so the real engine, migration, and
file writes execute with no Portage import — the boundary audit in
``test_portage_boundary.py`` enforces the same rule for the whole unit
suite. Real-Portage behaviour — the loader's view of what was written —
lives in ``tests/integration``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from conftest import read_journal_entries

from mcp_gentoo import package_keywords

# Every test in this module calls the gated mutation handlers: the shared
# journal_session fixture opens the session the gate admits, and the
# mutations land in the temporary journal (add-session-history).
pytestmark = pytest.mark.usefixtures("journal_session")


def _accept_all(atom: str) -> bool:
    """A permissive stand-in for the loader-grammar validator."""
    return "/" in atom


@pytest.fixture()
def config_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Point the keyword tools at a tmp config root with faked Portage facts."""
    monkeypatch.setenv("MCP_GENTOO_PORTAGE_CONFIG_ROOT", str(tmp_path))
    monkeypatch.setattr(
        package_keywords.portage_keywords, "_host_accept_keywords", lambda: ("amd64",)
    )
    monkeypatch.setattr(
        package_keywords.portage_keywords,
        "build_config_atom_validator",
        lambda: _accept_all,
    )
    return tmp_path / "etc" / "portage" / "package.accept_keywords"


def _seed(config_path: Path, name: str, text: str) -> None:
    """Seed one file of the directory-form configuration."""
    config_path.mkdir(parents=True, exist_ok=True)
    (config_path / name).write_text(text, encoding="utf-8")


class TestListConfiguredKeywordsHandler:
    def test_every_record_is_listed_in_scan_order(self, config_path: Path) -> None:
        _seed(config_path, "sys-libs", "sys-libs/glibc ~amd64\n")
        _seed(config_path, "dev-libs", "dev-libs/openssl ~x86 ~amd64\n")
        payload = package_keywords.handle_list_configured_keywords()
        assert payload["status"] == "ok"
        assert payload["entries"] == [
            {"atom": "dev-libs/openssl", "tokens": ["~x86", "~amd64"]},
            {"atom": "sys-libs/glibc", "tokens": ["~amd64"]},
        ]

    def test_wildcard_records_are_listed(self, config_path: Path) -> None:
        _seed(config_path, "dev-ruby", "dev-ruby/* ~amd64\n")
        payload = package_keywords.handle_list_configured_keywords()
        assert payload["entries"] == [{"atom": "dev-ruby/*", "tokens": ["~amd64"]}]

    def test_invalid_atom_lines_are_not_records(self, config_path: Path) -> None:
        _seed(config_path, "dev-libs", "garbage-line\ndev-libs/openssl ~amd64\n")
        payload = package_keywords.handle_list_configured_keywords()
        assert payload["entries"] == [{"atom": "dev-libs/openssl", "tokens": ["~amd64"]}]

    def test_a_category_filter_narrows_the_list(self, config_path: Path) -> None:
        _seed(config_path, "dev-libs", "dev-libs/openssl ~amd64\n")
        _seed(config_path, "sys-libs", "sys-libs/glibc ~amd64\n")
        payload = package_keywords.handle_list_configured_keywords("dev-libs/*")
        assert payload["entries"] == [{"atom": "dev-libs/openssl", "tokens": ["~amd64"]}]

    def test_the_global_wildcard_lists_everything(self, config_path: Path) -> None:
        _seed(config_path, "dev-libs", "dev-libs/openssl ~amd64\n")
        _seed(config_path, "sys-libs", "sys-libs/glibc ~amd64\n")
        payload = package_keywords.handle_list_configured_keywords("*/*")
        assert len(payload["entries"]) == 2

    def test_an_exact_atom_filter_lists_its_records(self, config_path: Path) -> None:
        _seed(config_path, "dev-libs", "dev-libs/openssl ~amd64\n=dev-libs/openssl-3.0 **\n")
        payload = package_keywords.handle_list_configured_keywords("=dev-libs/openssl-3.0")
        assert payload["entries"] == [{"atom": "=dev-libs/openssl-3.0", "tokens": ["**"]}]

    def test_an_invalid_filter_is_refused(self, config_path: Path) -> None:
        payload = package_keywords.handle_list_configured_keywords("cat")
        assert payload["status"] == "invalid_atom"
        assert "cat/*" in payload["reason"]
        assert payload["entries"] == []

    def test_an_absent_configuration_is_an_empty_success(self, config_path: Path) -> None:
        payload = package_keywords.handle_list_configured_keywords()
        assert payload["status"] == "ok"
        assert payload["entries"] == []
        assert not config_path.exists()

    def test_the_single_file_form_is_listed_and_left_untouched(self, config_path: Path) -> None:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text("dev-libs/openssl ~amd64\n", encoding="utf-8")
        payload = package_keywords.handle_list_configured_keywords()
        assert payload["entries"] == [{"atom": "dev-libs/openssl", "tokens": ["~amd64"]}]
        assert config_path.is_file()  # not migrated by a read
        assert config_path.read_text() == "dev-libs/openssl ~amd64\n"

    def test_entries_carry_the_atom_and_tokens_only(self, config_path: Path) -> None:
        _seed(config_path, "dev-libs", "dev-libs/openssl ~amd64\n")
        payload = package_keywords.handle_list_configured_keywords()
        (entry,) = payload["entries"]
        assert set(entry) == {"atom", "tokens"}


class TestRemoveKeywordsHandler:
    def test_partial_removal_preserves_the_remainder(self, config_path: Path) -> None:
        _seed(config_path, "dev-libs", "dev-libs/openssl ~amd64 ~x86\n")
        payload = package_keywords.handle_remove_keywords(["dev-libs/openssl"], ["~amd64"])
        assert payload["status"] == "ok"
        (applied,) = payload["applied"]
        assert applied["removed"] == ["~amd64"]
        assert (config_path / "dev-libs").read_text() == "dev-libs/openssl ~x86\n"

    def test_removing_the_last_token_removes_the_record(self, config_path: Path) -> None:
        _seed(config_path, "dev-libs", "# policy\ndev-libs/openssl ~amd64\n")
        payload = package_keywords.handle_remove_keywords(["dev-libs/openssl"], ["~amd64"])
        (applied,) = payload["applied"]
        assert applied["removed"] == ["~amd64"]
        assert (config_path / "dev-libs").read_text() == "# policy\n"

    def test_an_unconfigured_atom_reports_not_found(self, config_path: Path) -> None:
        _seed(config_path, "dev-libs", "dev-libs/openssl ~amd64\n")
        payload = package_keywords.handle_remove_keywords(["sys-apps/portage"], ["~amd64"])
        (rejected,) = payload["rejected"]
        assert rejected["reason"] == "not_found"
        assert "sys-apps/portage" in rejected["detail"]
        assert (config_path / "dev-libs").read_text() == "dev-libs/openssl ~amd64\n"

    def test_records_carrying_none_of_the_tokens_report_not_found(self, config_path: Path) -> None:
        _seed(config_path, "dev-libs", "dev-libs/openssl ~amd64\n")
        payload = package_keywords.handle_remove_keywords(["dev-libs/openssl"], ["~x86"])
        (rejected,) = payload["rejected"]
        assert rejected["reason"] == "not_found"
        assert "~amd64" in rejected["detail"]

    def test_a_covering_wildcard_gates_removal_too(self, config_path: Path) -> None:
        _seed(config_path, "dev-ruby", "dev-ruby/* ~amd64\ndev-ruby/foo ~x86\n")
        payload = package_keywords.handle_remove_keywords(["dev-ruby/foo"], ["~amd64"])
        (rejected,) = payload["rejected"]
        assert rejected["reason"] == "covered_by_wildcard"
        assert (config_path / "dev-ruby").read_text() == "dev-ruby/* ~amd64\ndev-ruby/foo ~x86\n"

    def test_a_surviving_remainder_consolidates_to_the_category_file(
        self, config_path: Path
    ) -> None:
        _seed(config_path, "misc", "dev-libs/openssl ~amd64 ~x86\n")
        payload = package_keywords.handle_remove_keywords(["dev-libs/openssl"], ["~x86"])
        (applied,) = payload["applied"]
        assert applied["removed"] == ["~x86"]
        assert [(r["file"], r["line_number"]) for r in applied["consolidated_from"]] == [
            (str(config_path / "misc"), 1)
        ]
        assert (config_path / "misc").read_text() == ""
        assert (config_path / "dev-libs").read_text() == "dev-libs/openssl ~amd64\n"

    def test_removal_from_a_tokenless_record_uses_the_materialized_default(
        self, config_path: Path
    ) -> None:
        _seed(config_path, "dev-libs", "dev-libs/openssl\n")
        payload = package_keywords.handle_remove_keywords(["dev-libs/openssl"], ["~amd64"])
        (applied,) = payload["applied"]
        assert applied["removed"] == ["~amd64"]
        assert (config_path / "dev-libs").read_text() == ""

    def test_empty_keywords_list_is_a_call_level_refusal(self, config_path: Path) -> None:
        payload = package_keywords.handle_remove_keywords(["dev-libs/openssl"], [])
        assert payload["status"] == "empty_parameter"
        assert "keywords" in payload["reason"]

    def test_an_invalid_keyword_is_call_level(self, config_path: Path) -> None:
        payload = package_keywords.handle_remove_keywords(["dev-libs/openssl"], ["-x86"])
        assert payload["status"] == "invalid_keyword"
        assert "-x86" in payload["reason"]


class TestAddKeywordsHandler:
    def test_a_new_record_is_created(self, config_path: Path) -> None:
        payload = package_keywords.handle_add_keywords(["dev-libs/openssl"], ["~amd64"])
        assert payload["status"] == "ok"
        assert payload["reason"] is None
        (applied,) = payload["applied"]
        assert applied == {
            "atom": "dev-libs/openssl",
            "added": ["~amd64"],
            "already_present": [],
            "removed": [],
            "consolidated_from": [],
        }
        assert (config_path / "dev-libs").read_text() == "dev-libs/openssl ~amd64\n"

    def test_tokens_append_to_an_existing_record(self, config_path: Path) -> None:
        _seed(config_path, "dev-libs", "dev-libs/openssl ~x86\n")
        payload = package_keywords.handle_add_keywords(["dev-libs/openssl"], ["~amd64"])
        (applied,) = payload["applied"]
        assert applied["added"] == ["~amd64"]
        assert (config_path / "dev-libs").read_text() == "dev-libs/openssl ~x86 ~amd64\n"

    def test_already_present_tokens_are_reported_not_duplicated(self, config_path: Path) -> None:
        _seed(config_path, "dev-libs", "dev-libs/openssl ~amd64\n")
        payload = package_keywords.handle_add_keywords(["dev-libs/openssl"], ["~amd64"])
        (applied,) = payload["applied"]
        assert applied["added"] == []
        assert applied["already_present"] == ["~amd64"]
        assert (config_path / "dev-libs").read_text() == "dev-libs/openssl ~amd64\n"

    def test_consolidation_provenance_is_shaped(self, config_path: Path) -> None:
        _seed(config_path, "misc", "dev-libs/openssl ~amd64\n")
        payload = package_keywords.handle_add_keywords(["dev-libs/openssl"], ["~x86"])
        (applied,) = payload["applied"]
        (source,) = applied["consolidated_from"]
        assert source["atom"] == "dev-libs/openssl"
        assert source["tokens"] == ["~amd64"]
        assert source["line_number"] == 1
        assert source["file"].endswith("misc")
        assert (config_path / "dev-libs").read_text() == "dev-libs/openssl ~amd64 ~x86\n"
        assert (config_path / "misc").read_text() == ""

    def test_an_invalid_atom_is_refused_per_package(self, config_path: Path) -> None:
        payload = package_keywords.handle_add_keywords(["cat", "dev-libs/openssl"], ["~amd64"])
        (rejected,) = payload["rejected"]
        assert rejected["reason"] == "invalid_atom"
        assert rejected["atom"] == "cat"
        assert len(payload["applied"]) == 1
        assert (config_path / "dev-libs").read_text() == "dev-libs/openssl ~amd64\n"

    def test_a_category_wildcard_is_refused_with_guidance(self, config_path: Path) -> None:
        payload = package_keywords.handle_add_keywords(["dev-libs/*"], ["~amd64"])
        (rejected,) = payload["rejected"]
        assert rejected["reason"] == "category_wildcard_unsupported"
        assert "once per package" in rejected["detail"]
        assert not config_path.exists()

    def test_a_covering_wildcard_gates_with_provenance(self, config_path: Path) -> None:
        _seed(config_path, "dev-ruby", "dev-ruby/* ~amd64\n")
        payload = package_keywords.handle_add_keywords(["dev-ruby/foo"], ["~amd64"])
        assert payload["applied"] == []
        (rejected,) = payload["rejected"]
        assert rejected["reason"] == "covered_by_wildcard"
        (covering,) = rejected["covering"]
        assert covering["atom"] == "dev-ruby/*"
        assert covering["tokens"] == ["~amd64"]
        assert covering["line_number"] == 1
        assert covering["file"].endswith("dev-ruby")
        assert (config_path / "dev-ruby").read_text() == "dev-ruby/* ~amd64\n"

    def test_an_empty_packages_list_is_a_call_level_refusal(self, config_path: Path) -> None:
        payload = package_keywords.handle_add_keywords([], ["~amd64"])
        assert payload["status"] == "empty_parameter"
        assert "packages" in payload["reason"]
        assert payload["applied"] == [] and payload["rejected"] == []
        assert not config_path.exists()

    def test_an_invalid_keyword_is_call_level(self, config_path: Path) -> None:
        payload = package_keywords.handle_add_keywords(["dev-libs/openssl"], ["~amd64", "no~pe"])
        assert payload["status"] == "invalid_keyword"
        assert "no~pe" in payload["reason"]
        assert not config_path.exists()

    def test_a_single_file_configuration_is_migrated_first(self, config_path: Path) -> None:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text("# note\ndev-libs/openssl ~x86\n", encoding="utf-8")
        payload = package_keywords.handle_add_keywords(["dev-libs/openssl"], ["~amd64"])
        assert payload["status"] == "ok"
        assert config_path.is_dir()
        assert (config_path / "dev-libs").read_text() == ("# note\ndev-libs/openssl ~x86 ~amd64\n")
        assert not (config_path.parent / ".package.accept_keywords.mcp-gentoo-migrating").exists()

    def test_wildcards_in_the_file_block_the_migration(self, config_path: Path) -> None:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text("dev-ruby/* ~amd64\n", encoding="utf-8")
        payload = package_keywords.handle_add_keywords(["dev-ruby/foo"], ["~amd64"])
        assert payload["status"] == "migration_blocked_by_wildcards"
        assert "dev-ruby/* ~amd64" in payload["reason"]
        assert config_path.is_file()  # untouched, still a file
        assert config_path.read_text() == "dev-ruby/* ~amd64\n"

    def test_the_payload_shape_is_uniform_on_call_level_failures(self, config_path: Path) -> None:
        payload: dict[str, Any] = package_keywords.handle_add_keywords([], [])
        assert set(payload) == {"status", "reason", "applied", "rejected"}


def test_add_keywords_records_the_mutation_in_the_journal(config_path: Path) -> None:
    """The successful write lands in the session journal (add-session-history)."""
    payload = package_keywords.handle_add_keywords(["dev-libs/openssl"], ["amd64"])
    assert payload["status"] == "ok"
    (entry,) = read_journal_entries().values()
    assert entry["tool"] == "add_keywords"
    assert entry["parameters"] == {"packages": ["dev-libs/openssl"], "keywords": ["amd64"]}
    assert entry["finished"] is True
