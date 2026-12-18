"""Unit tests for the config-updates core (:mod:`mcp_gentoo.config_updates`).

The scanner mirrors ``portage.util.find_updated_config_files`` — the scan
emerge's own end-of-run notice runs (traps 58–60) — so the tests pin the
mirrored semantics on synthetic trees under ``tmp_path``: the ``._cfg????_*``
pattern, the live-path mapping, the ``.*~``/``.*.bak`` exclusions, hidden
directory pruning, the mask boundary rule, the single-file entry branch, and
the honest problem reporting. The guidance constant is asserted where the
spec requires it. No Gentoo, no Portage.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import read_journal_entries

from mcp_gentoo import config_updates, portage_config_updates, session_journal
from mcp_gentoo.config_updates import (
    CONFIG_UPDATE_GUIDANCE,
    ConfigUpdateSnapshotStatus,
    PendingConflict,
    scan_pending,
)
from mcp_gentoo.portage_config_updates import ConfigProtectSnapshot, OwnedRecord


def _touch(path: Path, content: str = "x\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _scan(root: Path, protect: list[str], mask: list[str]):
    return scan_pending(protect, mask, root=str(root))


# --- discovery and live-path mapping -----------------------------------------


def test_finds_pending_and_maps_live_paths(tmp_path: Path) -> None:
    etc = tmp_path / "etc"
    _touch(etc / "sshd_config")
    _touch(etc / "._cfg0000_sshd_config")
    _touch(etc / "sub" / "other.conf")
    _touch(etc / "sub" / "._cfg0001_other.conf")

    result = _scan(tmp_path, ["/etc"], [])

    assert result.conflicts == (
        PendingConflict(
            live_path=str(etc / "sshd_config"),
            pending_path=str(etc / "._cfg0000_sshd_config"),
            pending_number=0,
        ),
        PendingConflict(
            live_path=str(etc / "sub" / "other.conf"),
            pending_path=str(etc / "sub" / "._cfg0001_other.conf"),
            pending_number=1,
        ),
    )
    assert result.problems == ()


def test_versions_sort_by_number(tmp_path: Path) -> None:
    etc = tmp_path / "etc"
    for name in ("._cfg0002_x.conf", "._cfg0000_x.conf", "._cfg0001_x.conf"):
        _touch(etc / name)
    _touch(etc / "x.conf")

    result = _scan(tmp_path, ["/etc"], [])

    assert [c.pending_number for c in result.conflicts] == [0, 1, 2]


def test_off_digits_number_is_none(tmp_path: Path) -> None:
    etc = tmp_path / "etc"
    _touch(etc / "._cfg00ab_x.conf")  # the pattern allows any four characters
    _touch(etc / "x.conf")

    result = _scan(tmp_path, ["/etc"], [])

    assert len(result.conflicts) == 1
    assert result.conflicts[0].pending_number is None


def test_empty_basename_is_skipped(tmp_path: Path) -> None:
    etc = tmp_path / "etc"
    _touch(etc / "._cfg0000_")  # not a portage artifact

    result = _scan(tmp_path, ["/etc"], [])

    assert result.conflicts == ()


# --- the exclusions and the pruning -------------------------------------------


def test_tilde_and_bak_exclusions(tmp_path: Path) -> None:
    etc = tmp_path / "etc"
    _touch(etc / "._cfg0000_a.conf~")
    _touch(etc / "._cfg0000_b.conf.bak")
    _touch(etc / "._cfg0000_c.conf.BAK")  # -iname: case-insensitive
    _touch(etc / "._cfg0000_d.conf")

    result = _scan(tmp_path, ["/etc"], [])

    assert [c.pending_path for c in result.conflicts] == [str(etc / "._cfg0000_d.conf")]


def test_hidden_directories_are_pruned(tmp_path: Path) -> None:
    etc = tmp_path / "etc"
    _touch(etc / ".hidden" / "._cfg0000_x.conf")
    _touch(etc / "visible" / "._cfg0000_y.conf")

    result = _scan(tmp_path, ["/etc"], [])

    assert [c.pending_path for c in result.conflicts] == [str(etc / "visible" / "._cfg0000_y.conf")]


# --- the mask ------------------------------------------------------------------


def test_directory_mask_covers_subtree(tmp_path: Path) -> None:
    etc = tmp_path / "etc"
    _touch(etc / "env.d" / "._cfg0000_x.conf")
    _touch(etc / "conf.d" / "._cfg0000_y.conf")

    result = _scan(tmp_path, ["/etc"], ["/etc/env.d"])

    assert [c.pending_path for c in result.conflicts] == [str(etc / "conf.d" / "._cfg0000_y.conf")]


def test_mask_boundary_is_path_aware(tmp_path: Path) -> None:
    etc = tmp_path / "etc"
    _touch(etc / "env.d" / "._cfg0000_x.conf")

    # /etc/env does not mask /etc/env.d — the isprotected boundary rule.
    result = _scan(tmp_path, ["/etc"], ["/etc/env"])

    assert len(result.conflicts) == 1


def test_masked_live_path_is_not_reported(tmp_path: Path) -> None:
    etc = tmp_path / "etc"
    _touch(etc / "masked.conf")
    _touch(etc / "._cfg0000_masked.conf")

    result = _scan(tmp_path, ["/etc"], ["/etc/masked.conf"])

    # The mask names the live file: portage never produces its ._cfg, so a
    # match would be a stray file, not an update.
    assert result.conflicts == ()


def test_missing_mask_entry_is_dropped(tmp_path: Path) -> None:
    etc = tmp_path / "etc"
    _touch(etc / "._cfg0000_x.conf")

    result = _scan(tmp_path, ["/etc"], ["/etc/never-existed"])

    assert len(result.conflicts) == 1


# --- single-file protect entries ------------------------------------------------


def test_single_file_entry_matches_its_basename(tmp_path: Path) -> None:
    etc = tmp_path / "etc"
    _touch(etc / "gentoo-release")
    _touch(etc / "._cfg0000_gentoo-release")
    _touch(etc / "._cfg0000_other")
    _touch(etc / "sub" / "._cfg0000_gentoo-release")

    result = _scan(tmp_path, ["/etc/gentoo-release"], [])

    assert result.conflicts == (
        PendingConflict(
            live_path=str(etc / "gentoo-release"),
            pending_path=str(etc / "._cfg0000_gentoo-release"),
            pending_number=0,
        ),
    )


def test_masked_single_file_entry(tmp_path: Path) -> None:
    etc = tmp_path / "etc"
    _touch(etc / "masked-release")
    _touch(etc / "._cfg0000_masked-release")

    result = _scan(tmp_path, ["/etc/masked-release"], ["/etc/masked-release"])

    assert result.conflicts == ()


# --- problems and missing entries -----------------------------------------------


def test_missing_entry_is_skipped_silently(tmp_path: Path) -> None:
    result = _scan(tmp_path, ["/etc/nonexistent"], [])

    assert result.conflicts == ()
    assert result.problems == ()


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every directory")
def test_unreadable_entry_surfaces_a_problem(tmp_path: Path) -> None:
    etc = tmp_path / "etc"
    etc.mkdir()
    os.chmod(etc, 0o000)
    try:
        result = _scan(tmp_path, ["/etc"], [])
    finally:
        os.chmod(etc, 0o755)

    assert len(result.problems) == 1
    assert result.problems[0].path == str(etc)
    assert result.problems[0].reason


# --- root joining -----------------------------------------------------------------


def test_entries_join_under_the_root(tmp_path: Path) -> None:
    root = tmp_path / "mnt" / "gentoo"
    _touch(root / "etc" / "._cfg0000_x.conf")

    result = scan_pending(["etc"], [], root=str(root))

    assert result.conflicts[0].pending_path == str(root / "etc" / "._cfg0000_x.conf")


# --- the guidance constant ----------------------------------------------------------


def test_guidance_states_the_rule_and_points_at_the_tools() -> None:
    assert "before the update" in CONFIG_UPDATE_GUIDANCE
    assert "format is always the new one" in CONFIG_UPDATE_GUIDANCE
    assert "get_package_documentation" in CONFIG_UPDATE_GUIDANCE
    assert "read_package_documentation" in CONFIG_UPDATE_GUIDANCE
    assert "list_news" in CONFIG_UPDATE_GUIDANCE


# --- list_config_files_updates -------------------------------------------------------


def _snapshot(root: Path) -> ConfigProtectSnapshot:
    return ConfigProtectSnapshot(protect=("/etc",), mask=(), root=str(root))


def _patch_host(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    owners: dict[str, tuple[OwnedRecord, ...]],
) -> None:
    """Point the handler at a synthetic host: the tmp tree and fake records."""
    monkeypatch.setattr(
        portage_config_updates, "config_protect_snapshot", lambda: _snapshot(tmp_path)
    )
    monkeypatch.setattr(
        portage_config_updates,
        "lookup_owned",
        lambda paths: {path: owners.get(path, ()) for path in paths},
    )


def test_list_reports_a_conflict_row(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    etc = tmp_path / "etc"
    _touch(etc / "sshd_config", "live values\n")
    _touch(etc / "._cfg0000_sshd_config", "new default\n")
    new_md5 = hashlib.md5(b"new default\n").hexdigest()
    _patch_host(
        monkeypatch,
        tmp_path,
        {
            str(etc / "sshd_config"): (
                OwnedRecord(cpv="net-misc/openssh-9.9", kind="obj", md5=new_md5, target=None),
            )
        },
    )

    result = config_updates.handle_list_config_files_updates()

    assert result["status"] == "ok"
    assert result["total"] == 1
    assert result["reason"] is None
    assert result["problems"] == []
    assert result["guidance"] == CONFIG_UPDATE_GUIDANCE
    entry = result["entries"][0]
    assert entry["path"] == str(etc / "sshd_config")
    assert entry["pending"] == [str(etc / "._cfg0000_sshd_config")]
    assert entry["owner"] == "net-misc/openssh-9.9"
    # Trap 59: the record carries the new default's md5 — False means the
    # conflict is unresolved.
    assert entry["live_matches_record"] is False
    assert entry["reason"] is None


def test_list_reports_a_resolved_live_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    etc = tmp_path / "etc"
    _touch(etc / "x.conf", "same values\n")
    _touch(etc / "._cfg0000_x.conf", "same values\n")
    same_md5 = hashlib.md5(b"same values\n").hexdigest()
    _patch_host(
        monkeypatch,
        tmp_path,
        {
            str(etc / "x.conf"): (
                OwnedRecord(cpv="cat/pkg-1", kind="obj", md5=same_md5, target=None),
            )
        },
    )

    result = config_updates.handle_list_config_files_updates()

    assert result["entries"][0]["live_matches_record"] is True


def test_list_reports_unknown_owner(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    etc = tmp_path / "etc"
    _touch(etc / "orphan.conf")
    _touch(etc / "._cfg0000_orphan.conf")
    _patch_host(monkeypatch, tmp_path, {})

    result = config_updates.handle_list_config_files_updates()

    entry = result["entries"][0]
    assert entry["owner"] is None
    assert entry["live_matches_record"] is None
    assert "names no owner" in entry["reason"]


def test_list_empty_host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "etc").mkdir()
    _patch_host(monkeypatch, tmp_path, {})

    result = config_updates.handle_list_config_files_updates()

    assert result["status"] == "ok"
    assert result["entries"] == []
    assert result["total"] == 0
    assert result["guidance"] == CONFIG_UPDATE_GUIDANCE


def test_list_paginates(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    etc = tmp_path / "etc"
    for name in ("a.conf", "b.conf", "c.conf"):
        _touch(etc / name)
        _touch(etc / f"._cfg0000_{name}")
    _patch_host(monkeypatch, tmp_path, {})

    result = config_updates.handle_list_config_files_updates(offset=1, limit=2)

    assert result["total"] == 3
    assert [entry["path"] for entry in result["entries"]] == [
        str(etc / "b.conf"),
        str(etc / "c.conf"),
    ]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every directory")
def test_list_surfaces_scan_problems(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    etc = tmp_path / "etc"
    etc.mkdir()
    os.chmod(etc, 0o000)
    try:
        _patch_host(monkeypatch, tmp_path, {})
        result = config_updates.handle_list_config_files_updates()
    finally:
        os.chmod(etc, 0o755)

    assert result["status"] == "ok"
    assert len(result["problems"]) == 1
    assert result["problems"][0]["path"] == str(etc)
    assert result["problems"][0]["reason"]


def test_list_unavailable_when_the_snapshot_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def _boom() -> ConfigProtectSnapshot:
        raise OSError("settings unavailable")

    monkeypatch.setattr(portage_config_updates, "config_protect_snapshot", _boom)

    result = config_updates.handle_list_config_files_updates()

    assert result["status"] == "unavailable"
    assert "settings unavailable" in result["reason"]
    assert result["entries"] == []
    assert result["guidance"] == CONFIG_UPDATE_GUIDANCE


def test_list_rejects_bad_pagination(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch_host(monkeypatch, tmp_path, {})
    negative = config_updates.handle_list_config_files_updates(offset=-1)
    assert negative["status"] == "invalid_page"
    assert "offset must be at least 0, got -1" in negative["reason"]
    zero = config_updates.handle_list_config_files_updates(limit=0)
    assert zero["status"] == "invalid_page"
    assert "limit must be at least 1, got 0" in zero["reason"]


# --- get_config_update_diff -------------------------------------------------------


def _conflict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, live: str, pendings: dict[str, str]
) -> Path:
    """Lay out one conflict under ``tmp_path/etc`` and return the live path."""
    etc = tmp_path / "etc"
    live_path = etc / "x.conf"
    _touch(live_path, live)
    for name, content in pendings.items():
        _touch(etc / name, content)
    _patch_host(monkeypatch, tmp_path, {})
    return live_path


def test_diff_reports_content_and_stats(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    live_path = _conflict(
        monkeypatch,
        tmp_path,
        "key = old\ncommon = 1\n",
        {"._cfg0000_x.conf": "key = new\ncommon = 1\nextra = 2\n"},
    )

    result = config_updates.handle_get_config_update_diff(str(live_path))

    assert result["status"] == "ok"
    assert result["diff"] is not None
    assert "-key = old" in result["diff"]
    assert "+key = new" in result["diff"]
    assert "+extra = 2" in result["diff"]
    assert " common = 1" in result["diff"]  # the unchanged context line
    # The documented convention: a replace region counts as *changed*
    # (the pending side), not as removed.
    assert (result["added"], result["removed"], result["changed"]) == (1, 0, 1)
    assert 0.0 < result["similarity"] < 1.0
    assert result["truncated"] is False
    assert result["pending_number"] == 0
    assert result["guidance"] == CONFIG_UPDATE_GUIDANCE
    assert result["reason"] is None


def test_diff_defaults_to_the_latest_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    live_path = _conflict(
        monkeypatch,
        tmp_path,
        "v = base\n",
        {
            "._cfg0000_x.conf": "v = first\n",
            "._cfg0001_x.conf": "v = second\n",
        },
    )

    result = config_updates.handle_get_config_update_diff(str(live_path))

    assert result["pending"] == str(tmp_path / "etc" / "._cfg0001_x.conf")
    assert result["pending_number"] == 1


def test_diff_honours_an_explicit_selection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    live_path = _conflict(
        monkeypatch,
        tmp_path,
        "v = base\n",
        {"._cfg0000_x.conf": "v = first\n", "._cfg0001_x.conf": "v = second\n"},
    )
    older = str(tmp_path / "etc" / "._cfg0000_x.conf")

    result = config_updates.handle_get_config_update_diff(str(live_path), pending=older)

    assert result["pending"] == older
    assert result["pending_number"] == 0
    assert "+v = first" in result["diff"]


def test_diff_refuses_a_foreign_pending(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    live_path = _conflict(monkeypatch, tmp_path, "v = 1\n", {"._cfg0000_x.conf": "v = 2\n"})

    result = config_updates.handle_get_config_update_diff(str(live_path), pending="/etc/other")

    assert result["status"] == "no_pending_update"
    assert "does not belong" in result["reason"]
    assert str(tmp_path / "etc" / "._cfg0000_x.conf") in result["reason"]


def test_diff_refuses_without_pending(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "etc").mkdir()
    _patch_host(monkeypatch, tmp_path, {})

    result = config_updates.handle_get_config_update_diff(str(tmp_path / "etc" / "none.conf"))

    assert result["status"] == "no_pending_update"
    assert result["guidance"] == CONFIG_UPDATE_GUIDANCE


def test_diff_refuses_a_relative_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch_host(monkeypatch, tmp_path, {})

    result = config_updates.handle_get_config_update_diff("etc/x.conf")

    assert result["status"] == "invalid_path"


def test_diff_unavailable_when_the_snapshot_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def _boom() -> ConfigProtectSnapshot:
        raise OSError("settings unavailable")

    monkeypatch.setattr(portage_config_updates, "config_protect_snapshot", _boom)

    result = config_updates.handle_get_config_update_diff("/etc/x.conf")

    assert result["status"] == "unavailable"
    assert "settings unavailable" in result["reason"]


# --- the draft builder and the marker validation (pure) --------------------------


def test_build_merge_draft_passes_identical_regions_through() -> None:
    text, blocks = config_updates.build_merge_draft(
        "head\nsame = 1\ntail\n", "head\nsame = 1\ntail\n", "/etc/a", "/etc/._cfg0000_a"
    )

    assert blocks == 0
    assert text == "head\nsame = 1\ntail\n"


def test_build_merge_draft_marks_diverging_regions() -> None:
    text, blocks = config_updates.build_merge_draft(
        "head\nkey = old\ntail\n",
        "head\nkey = new\nextra = 1\ntail\n",
        "/etc/a",
        "/etc/._cfg0000_a",
    )

    assert blocks == 1
    assert text == (
        "head\n"
        "<<<<<<< /etc/a (current)\n"
        "key = old\n"
        "=======\n"
        "key = new\n"
        "extra = 1\n"
        ">>>>>>> /etc/._cfg0000_a (update)\n"
        "tail\n"
    )


def test_unresolved_marker_count() -> None:
    assert config_updates.unresolved_marker_count("clean content\n") == 0
    # A stray bare separator in legitimate content is not a marker.
    assert config_updates.unresolved_marker_count("# =======\n") == 0
    # A balanced block is still present markers — unresolved until edited.
    assert config_updates.unresolved_marker_count("<<<<<<< a\nx\n=======\ny\n>>>>>>> b\n") == 1
    # A half-resolved block: opener without its closer.
    assert config_updates.unresolved_marker_count("<<<<<<< a\nx\n") == 1
    # An orphan closer without its opener also counts.
    assert config_updates.unresolved_marker_count(">>>>>>> b\n") == 1


# --- get_config_update_draft -------------------------------------------------------


@pytest.fixture
def scratch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Point the draft scratch at the tmp tree — never the real /tmp root."""
    root = tmp_path / "scratch"
    monkeypatch.setattr(config_updates, "DEFAULT_SCRATCH_ROOT", str(root))
    return root


def test_draft_writes_a_0600_file_with_markers(
    journal_session: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, scratch: Path
) -> None:
    live_path = _conflict(monkeypatch, tmp_path, "key = old\n", {"._cfg0000_x.conf": "key = new\n"})

    result = config_updates.handle_get_config_update_draft(str(live_path))

    assert result["status"] == "ok"
    draft = Path(result["draft_path"])
    assert result["blocks"] == 1
    assert draft.read_text(encoding="utf-8") == (
        "<<<<<<< " + str(live_path) + " (current)\n"
        "key = old\n"
        "=======\n"
        "key = new\n"
        ">>>>>>> " + str(tmp_path / "etc" / "._cfg0000_x.conf") + " (update)\n"
    )
    assert draft.stat().st_mode & 0o777 == 0o600
    assert "temporary" in result["cleanup_hint"]
    assert result["guidance"] == CONFIG_UPDATE_GUIDANCE


def test_draft_regeneration_replaces_edits(
    journal_session: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, scratch: Path
) -> None:
    live_path = _conflict(monkeypatch, tmp_path, "key = old\n", {"._cfg0000_x.conf": "key = new\n"})

    first = config_updates.handle_get_config_update_draft(str(live_path))
    draft = Path(first["draft_path"])
    draft.write_text("in-progress edit\n", encoding="utf-8")
    second = config_updates.handle_get_config_update_draft(str(live_path))

    assert second["draft_path"] == first["draft_path"]
    assert "in-progress edit" not in draft.read_text(encoding="utf-8")
    assert "key = old" in draft.read_text(encoding="utf-8")


def test_draft_refuses_a_protected_scratch(
    journal_session: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, scratch: Path
) -> None:
    live_path = _conflict(monkeypatch, tmp_path, "v = 1\n", {"._cfg0000_x.conf": "v = 2\n"})
    violation = SimpleNamespace(status="protected_path", reason="the operator protects it")
    monkeypatch.setattr(config_updates, "check_mutation", lambda request: violation)

    result = config_updates.handle_get_config_update_draft(str(live_path))

    assert result["status"] == "protected_path"
    assert "the operator protects it" in result["reason"]
    assert result["draft_path"] is None


def test_draft_refuses_without_pending(
    journal_session: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, scratch: Path
) -> None:
    (tmp_path / "etc").mkdir()
    _patch_host(monkeypatch, tmp_path, {})

    result = config_updates.handle_get_config_update_draft(str(tmp_path / "etc" / "none.conf"))

    assert result["status"] == "no_pending_update"
    assert result["cleanup_hint"] is None


def test_draft_refuses_without_a_session(
    no_journal: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, scratch: Path
) -> None:
    """The draft is a host write: with no session active the call refuses
    ``no_active_session`` and no draft file lands under the scratch root
    (spec: config-file-updates session gate)."""
    live_path = _conflict(monkeypatch, tmp_path, "key = old\n", {"._cfg0000_x.conf": "key = new\n"})

    result = config_updates.handle_get_config_update_draft(str(live_path))

    assert result["status"] == "no_active_session"
    assert result["reason"]
    assert not any(scratch.rglob("*"))


def test_draft_is_journaled(
    journal_session: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, scratch: Path
) -> None:
    """A successful draft is recorded in the session journal and the record
    names the draft path — the durable cleanup breadcrumb (spec:
    config-file-updates session gate)."""
    live_path = _conflict(monkeypatch, tmp_path, "key = old\n", {"._cfg0000_x.conf": "key = new\n"})

    result = config_updates.handle_get_config_update_draft(str(live_path))

    assert result["status"] == "ok"
    (entry,) = read_journal_entries().values()
    assert entry["tool"] == "get_config_update_draft"
    assert entry["parameters"] == {"path": str(live_path), "pending": None}
    assert entry["finished"] is True
    assert entry["result"]["status"] == "ok"
    assert entry["result"]["draft_path"] == result["draft_path"]
    assert entry["result"]["draft_path"] is not None


# --- update_package_configuration -------------------------------------------------


@pytest.fixture
def no_journal(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A fresh journal directory with no session open — the gate's stage."""
    data = tmp_path / "journal-data"
    monkeypatch.setenv(session_journal.DATA_DIR_ENV_VAR, str(data))
    session_journal.configure(str(data))


def _resolver_conflict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, live: str = "v = old\n"
) -> Path:
    """One conflict under ``tmp_path/etc`` with the host patched in."""
    return _conflict(monkeypatch, tmp_path, live, {"._cfg0000_x.conf": "v = new\n"})


def test_resolver_refuses_without_a_session(no_journal: None, tmp_path: Path) -> None:
    result = config_updates.handle_update_package_configuration(
        str(tmp_path / "etc" / "x.conf"), action="keep_existing"
    )

    assert result["status"] == "no_active_session"


def test_resolver_rejects_an_unknown_action(
    journal_session: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = config_updates.handle_update_package_configuration(
        str(tmp_path / "etc" / "x.conf"), action="destroy"
    )

    assert result["status"] == "invalid_action"
    assert "keep_existing" in result["reason"]


def test_resolver_rejects_a_relative_path(
    journal_session: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = config_updates.handle_update_package_configuration(
        "etc/x.conf", action="keep_existing"
    )

    assert result["status"] == "invalid_path"


def test_resolver_refuses_a_protected_path(
    journal_session: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    live_path = _resolver_conflict(monkeypatch, tmp_path)
    violation = SimpleNamespace(
        status="protected_path", reason="the pattern /etc/x.conf protects it"
    )
    monkeypatch.setattr(config_updates, "check_mutation", lambda request: violation)

    result = config_updates.handle_update_package_configuration(
        str(live_path), action="keep_existing"
    )

    assert result["status"] == "protected_path"
    assert "protects it" in result["reason"]
    assert (tmp_path / "etc" / "._cfg0000_x.conf").exists()


def test_resolver_refuses_a_symlinked_live_file(
    journal_session: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    etc = tmp_path / "etc"
    etc.mkdir()
    (etc / "real.conf").write_text("v = 1\n", encoding="utf-8")
    (etc / "x.conf").symlink_to(etc / "real.conf")
    (etc / "._cfg0000_x.conf").write_text("v = 2\n", encoding="utf-8")
    _patch_host(monkeypatch, tmp_path, {})

    result = config_updates.handle_update_package_configuration(
        str(etc / "x.conf"), action="accept_new"
    )

    assert result["status"] == "unsupported_file_type"
    assert "symlink" in result["reason"]
    assert (etc / "._cfg0000_x.conf").exists()


def test_resolver_refuses_without_pending(
    journal_session: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "etc").mkdir()
    _patch_host(monkeypatch, tmp_path, {})

    result = config_updates.handle_update_package_configuration(
        str(tmp_path / "etc" / "none.conf"), action="keep_existing"
    )

    assert result["status"] == "no_pending_update"


def test_resolver_keep_existing_keeps_the_live_file(
    journal_session: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    live_path = _resolver_conflict(monkeypatch, tmp_path, "key = keepme\n")
    os.chmod(live_path, 0o640)
    _patch_host(monkeypatch, tmp_path, {})

    result = config_updates.handle_update_package_configuration(
        str(live_path), action="keep_existing"
    )

    assert result["status"] == "ok"
    assert result["live_updated"] is False
    assert result["removed_pending"] == [str(tmp_path / "etc" / "._cfg0000_x.conf")]
    assert live_path.read_text(encoding="utf-8") == "key = keepme\n"
    assert live_path.stat().st_mode & 0o777 == 0o640
    assert not (tmp_path / "etc" / "._cfg0000_x.conf").exists()


def test_resolver_accept_new_preserves_owner_and_mode(
    journal_session: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    live_path = _resolver_conflict(monkeypatch, tmp_path, "key = old\n")
    os.chmod(live_path, 0o640)
    _patch_host(monkeypatch, tmp_path, {})

    result = config_updates.handle_update_package_configuration(str(live_path), action="accept_new")

    assert result["status"] == "ok"
    assert result["live_updated"] is True
    assert live_path.read_text(encoding="utf-8") == "v = new\n"
    assert live_path.stat().st_mode & 0o777 == 0o640
    assert not (tmp_path / "etc" / "._cfg0000_x.conf").exists()


def test_resolver_merge_installs_a_resolved_draft(
    journal_session: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    scratch: Path,
) -> None:
    live_path = _resolver_conflict(monkeypatch, tmp_path, "key = old\nkeep = mine\n")
    os.chmod(live_path, 0o640)
    _patch_host(monkeypatch, tmp_path, {})
    drafted = config_updates.handle_get_config_update_draft(str(live_path))
    assert drafted["status"] == "ok"
    draft = Path(drafted["draft_path"])
    draft.write_text("key = renamed\nkeep = mine\n", encoding="utf-8")

    result = config_updates.handle_update_package_configuration(
        str(live_path), action="merge", draft_path=str(draft), notes="renamed the key"
    )

    assert result["status"] == "ok"
    assert result["live_updated"] is True
    assert live_path.read_text(encoding="utf-8") == "key = renamed\nkeep = mine\n"
    assert live_path.stat().st_mode & 0o777 == 0o640
    assert not (tmp_path / "etc" / "._cfg0000_x.conf").exists()


def test_resolver_merge_refuses_unresolved_markers(
    journal_session: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    scratch: Path,
) -> None:
    live_path = _resolver_conflict(monkeypatch, tmp_path)
    _patch_host(monkeypatch, tmp_path, {})
    drafted = config_updates.handle_get_config_update_draft(str(live_path))
    draft = Path(drafted["draft_path"])  # still carries the markers

    result = config_updates.handle_update_package_configuration(
        str(live_path), action="merge", draft_path=str(draft)
    )

    assert result["status"] == "unresolved_markers"
    assert "edit_file" in result["reason"]
    assert live_path.read_text(encoding="utf-8") == "v = old\n"
    assert (tmp_path / "etc" / "._cfg0000_x.conf").exists()


def test_resolver_merge_refuses_a_foreign_draft(
    journal_session: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    scratch: Path,
) -> None:
    live_path = _resolver_conflict(monkeypatch, tmp_path)
    _patch_host(monkeypatch, tmp_path, {})
    foreign = tmp_path / "elsewhere.conf"
    foreign.write_text("v = resolved\n", encoding="utf-8")

    result = config_updates.handle_update_package_configuration(
        str(live_path), action="merge", draft_path=str(foreign)
    )

    assert result["status"] == "invalid_draft_path"
    assert "scratch root" in result["reason"]
    assert live_path.read_text(encoding="utf-8") == "v = old\n"


def test_resolver_merge_refuses_a_missing_draft(
    journal_session: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    scratch: Path,
) -> None:
    live_path = _resolver_conflict(monkeypatch, tmp_path)
    _patch_host(monkeypatch, tmp_path, {})

    result = config_updates.handle_update_package_configuration(
        str(live_path),
        action="merge",
        draft_path=str(scratch / "config-updates" / "etc_x.conf"),
    )

    assert result["status"] == "invalid_draft_path"
    assert "does not exist" in result["reason"]


def test_resolver_merge_without_a_draft_acknowledges_manual(
    journal_session: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    live_path = _resolver_conflict(monkeypatch, tmp_path, "v = merged-by-hand\n")
    _patch_host(monkeypatch, tmp_path, {})

    result = config_updates.handle_update_package_configuration(
        str(live_path), action="merge", notes="edited with edit_file"
    )

    assert result["status"] == "ok"
    assert result["live_updated"] is False
    assert result["removed_pending"] == [str(tmp_path / "etc" / "._cfg0000_x.conf")]
    assert live_path.read_text(encoding="utf-8") == "v = merged-by-hand\n"


def test_resolver_records_the_resolution_in_the_journal(
    journal_session: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    live_path = _resolver_conflict(monkeypatch, tmp_path)
    _patch_host(monkeypatch, tmp_path, {})

    config_updates.handle_update_package_configuration(
        str(live_path), action="keep_existing", notes="the old values win"
    )

    (entry,) = read_journal_entries().values()
    assert entry["tool"] == "update_package_configuration"
    assert entry["parameters"] == {
        "path": str(live_path),
        "action": "keep_existing",
        "draft_path": None,
        "notes": "the old values win",
    }
    assert entry["finished"] is True


# --- build_config_update_snapshot ---------------------------------------------------


def _patch_scan(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, protect: tuple[str, ...] = ("/etc",)
) -> None:
    monkeypatch.setattr(
        portage_config_updates,
        "config_protect_snapshot",
        lambda: ConfigProtectSnapshot(protect=protect, mask=(), root=str(tmp_path)),
    )


def test_snapshot_groups_rows_by_live_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    etc = tmp_path / "etc"
    _touch(etc / "a.conf")
    _touch(etc / "._cfg0000_a.conf")
    _touch(etc / "._cfg0001_a.conf")
    _touch(etc / "b.conf")
    _touch(etc / "._cfg0000_b.conf")
    _patch_scan(monkeypatch, tmp_path)

    snapshot = config_updates.build_config_update_snapshot()

    assert snapshot.status is ConfigUpdateSnapshotStatus.UPDATES_PENDING
    assert [(row.path, row.pending) for row in snapshot.rows] == [
        (str(etc / "a.conf"), 2),
        (str(etc / "b.conf"), 1),
    ]
    assert snapshot.reason is None


def test_snapshot_quiet_when_nothing_is_pending(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "etc").mkdir()
    _patch_scan(monkeypatch, tmp_path)

    snapshot = config_updates.build_config_update_snapshot()

    assert snapshot.status is ConfigUpdateSnapshotStatus.NO_UPDATES_PENDING
    assert snapshot.rows == ()


def test_snapshot_unavailable_when_the_scan_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def _boom() -> ConfigProtectSnapshot:
        raise OSError("settings unavailable")

    monkeypatch.setattr(portage_config_updates, "config_protect_snapshot", _boom)

    snapshot = config_updates.build_config_update_snapshot()

    assert snapshot.status is ConfigUpdateSnapshotStatus.UNAVAILABLE
    assert "settings unavailable" in (snapshot.reason or "")


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every directory")
def test_snapshot_unavailable_when_entries_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    etc = tmp_path / "etc"
    etc.mkdir()
    os.chmod(etc, 0o000)
    try:
        _patch_scan(monkeypatch, tmp_path)
        snapshot = config_updates.build_config_update_snapshot()
    finally:
        os.chmod(etc, 0o755)

    # A scan that could not read every protected entry degrades honestly
    # even when nothing was found.
    assert snapshot.status is ConfigUpdateSnapshotStatus.UNAVAILABLE
    assert snapshot.problems
    assert str(etc) in (snapshot.reason or "")
