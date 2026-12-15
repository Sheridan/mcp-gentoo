"""Unit tests for the merge-list parser (:mod:`mcp_gentoo.emerge_plan`).

The grammar is source-verified (trap 57) and the fixtures are real
captures: the operator's console output of ``emerge @world -pvuDN``
(binhost binaries, soft blocks, USE markers) and a full host run
(the ``Total:`` summary with locale-grouped sizes, the ``!!!`` world
problems, the news notices, multi-slot old versions). Synthetic lines
cover the edges the captures do not: unknown prefixes, unresolved
blocks, fetch restrictions, narrow-no-break-space grouping.
"""

from __future__ import annotations

from pathlib import Path

from mcp_gentoo.emerge_plan import (
    PlanCapture,
    derive_issues,
    parse_symbols,
)

FIXTURES = Path(__file__).resolve().parents[1] / "integration" / "fixtures" / "emerge-output"

NBSP = "\u00a0"
NNBSP = "\u202f"


def _capture(lines: list[str]) -> PlanCapture:
    cap = PlanCapture()
    for line in lines:
        cap.feed(line)
    return cap


def _fixture(name: str) -> PlanCapture:
    text = (FIXTURES / name).read_text(encoding="utf-8")
    return _capture(text.splitlines())


# --- the operator's console capture ---------------------------------------------------------


def test_console_capture_parses_every_entry_and_block() -> None:
    cap = _fixture("verbose-world-update-console.log")
    assert len(cap.entries) == 14
    assert len(cap.blocks) == 4
    assert all(not block["unresolved"] for block in cap.blocks)
    assert cap.resolution == {"seconds": 6.24, "backtrack": 0, "max_backtrack": 20}
    # The paste predates the summary — no totals, honestly None.
    assert cap.totals is None


def test_console_update_entry_carries_identity_old_and_size() -> None:
    cap = _fixture("verbose-world-update-console.log")
    glibc = next(e for e in cap.entries if e["cpv"] == "sys-libs/glibc-2.43-r8")
    assert glibc["source"] == "ebuild"
    assert glibc["update"] is True
    assert glibc["slot"] == "2.2"
    assert glibc["repository"] == "gentoo"
    assert glibc["size_kib"] == 20021
    old = glibc["old"][0]
    assert old["cpv"] == "sys-libs/glibc-2.43-r7"
    assert old["slot"] == "2.2"
    assert old["repository"] == "gentoo"


def test_console_binary_entry_keeps_its_symbols_and_binhost_flag() -> None:
    cap = _fixture("verbose-world-update-console.log")
    pciutils = next(e for e in cap.entries if e["cpv"] == "sys-apps/pciutils-3.15.0-1")
    assert pciutils["source"] == "binary"
    assert pciutils["symbols"] == "N g"
    assert pciutils["new"] is True
    assert pciutils["binhost"] is True
    assert pciutils["size_kib"] == 0


def test_console_unstable_entry_and_use_change_markers() -> None:
    cap = _fixture("verbose-world-update-console.log")
    rust = next(e for e in cap.entries if e["cpv"] == "dev-lang/rust-bin-1.100.0")
    assert rust["mask"] == "~"
    assert rust["new_slot"] is True
    assert rust["slot"] == "1.100.0"
    qttools = next(e for e in cap.entries if e["cpv"] == "dev-qt/qttools-6.12.1")
    tokens = [change["token"] for change in qttools["use_changes"]]
    assert tokens == ["23%*", "-22*"]
    assert all(change["variable"] == "LLVM_SLOT" for change in qttools["use_changes"])
    issues = derive_issues(cap.entries, cap.blocks)
    assert "unstable keyword: dev-lang/rust-bin-1.100.0" in issues


# --- the full host capture --------------------------------------------------------------------


def test_host_capture_totals_carry_portage_own_numbers() -> None:
    cap = _fixture("host-world-update-verbose.log")
    assert len(cap.entries) == 33
    assert cap.totals is not None
    assert cap.totals["packages"] == 33
    assert cap.totals["counts"] == {
        "upgrades": 15,
        "new": 1,
        "in new slots": 10,
        "reinstalls": 7,
    }
    # The locale grouping separator survives raw; the KiB value normalizes.
    assert NNBSP in cap.totals["size_of_downloads"]
    assert cap.totals["size_kib"] == 213547
    assert cap.resolution == {"seconds": 164.6, "backtrack": 1, "max_backtrack": 20}


def test_host_capture_notes_and_news_notices() -> None:
    cap = _fixture("host-world-update-verbose.log")
    assert "!!! Problems have been detected with your world file" in cap.notes
    joined = [note for note in cap.notes if "masked or don't exist" in note]
    assert joined and "app-misc/evemu" in joined[0]  # the atom list continues the note
    assert any("gentoo" in notice and "news items" in notice for notice in cap.news_notices)
    assert any("eselect news read" in notice for notice in cap.news_notices)


def test_host_capture_multi_slot_old_versions() -> None:
    cap = _fixture("host-world-update-verbose.log")
    llvm = next(e for e in cap.entries if e["cpv"] == "llvm-core/llvm-23.1.6")
    olds = llvm["old"]
    assert len(olds) == 5
    assert olds[0]["cpv"] == "llvm-core/llvm-18.1.8-r6"
    assert olds[0]["slot"] == "18/18.1"
    assert olds[-1]["cpv"] == "llvm-core/llvm-22.1.8"


def test_host_capture_reinstalls_and_unstable_surface_as_issues() -> None:
    cap = _fixture("host-world-update-verbose.log")
    issues = derive_issues(cap.entries, cap.blocks)
    assert "unstable keyword: www-client/yandex-browser-26.10.0.1890" in issues
    assert "forced reinstall: gui-libs/wlroots-0.20.2" in issues
    wlroots = next(e for e in cap.entries if e["cpv"] == "gui-libs/wlroots-0.20.2")
    assert wlroots["reinstall"] is True
    assert wlroots["replace"] is True


# --- synthetic edges ----------------------------------------------------------------------------


def test_unknown_prefix_surfaces_as_an_entry() -> None:
    cap = _capture(['[weird    X    ] cat/pkg-1.0::gentoo  USE="-test" 5 KiB'])
    assert len(cap.entries) == 1
    entry = cap.entries[0]
    assert entry["source"] == "weird"
    assert entry["cpv"] == "cat/pkg-1.0"
    assert entry["size_kib"] == 5


def test_operation_prefix_entries_surface() -> None:
    cap = _capture(
        [
            "[nomerge       ] cat/pkg-1.0::gentoo",
            "[uninstall     ] cat/other-2.0::gentoo",
        ]
    )
    sources = [entry["source"] for entry in cap.entries]
    assert sources == ["nomerge", "uninstall"]


def test_unresolved_block_and_fetch_restriction_summary() -> None:
    cap = _capture(
        [
            '[blocks B      ] <cat/soft-1 (:0) ("<cat/soft-1>" is hard blocking cat/hard-2)',
            "Total: 2 packages (1 upgrade, 1 new), Size of downloads: 1.5 MiB",
            "Fetch Restriction: 1 package (1 unsatisfied)",
        ]
    )
    assert cap.blocks[0]["unresolved"] is True
    assert cap.totals is not None
    assert cap.totals["size_kib"] == 1536
    assert cap.totals["fetch_restriction"] == {"restricted": 1, "unsatisfied": 1}
    issues = derive_issues(cap.entries, cap.blocks)
    assert any(issue.startswith("unresolved blocker:") for issue in issues)


def test_grouped_size_with_narrow_and_plain_spaces() -> None:
    cap = _capture(
        [
            f"[ebuild     U  ] a/b-1.0::gentoo 1{NNBSP}234 KiB",
            f"[ebuild     U  ] c/d-1.0::gentoo 1{NBSP}234 KiB",
        ]
    )
    assert [entry["size_kib"] for entry in cap.entries] == [1234, 1234]


def test_short_symbol_field_pads_without_shifting() -> None:
    # A six-position field (verbosity 1, no mask column) still reads U at 4.
    flags = parse_symbols("    U ")
    assert flags["update"] is True
    assert flags["interactive"] is False
    assert flags["mask"] is None


def test_non_plan_lines_are_ignored() -> None:
    cap = _capture(
        [
            "Calculating dependencies ... done!",
            ">>> Emerging (1 of 1) cat/pkg-1.0::gentoo",
            ">>> Completed (1 of 1) cat/pkg-1.0::gentoo",
            "",
        ]
    )
    assert cap.entries == []
    assert cap.blocks == []
    assert cap.totals is None
    assert cap.notes == []


def test_notes_are_bounded() -> None:
    cap = _capture([f"!!! problem line {i}" for i in range(80)])
    assert len(cap.notes) == 50


def test_conflict_line_captures_the_block_counts() -> None:
    cap = _capture(
        [
            '[blocks b      ] <cat/soft-1 (:0) ("<cat/soft-1>" is soft blocking cat/hard-2)',
            "Total: 4 packages (2 upgrades, 2 new), Size of downloads: 10 MiB",
            "Conflict: 4 blocks (all satisfied)",
        ]
    )
    assert cap.totals is not None
    assert cap.totals["conflicts"] == {"blocks": 4, "unsatisfied": 0, "all_satisfied": True}
    # The unsatisfied variant reports the count and stops being "all".
    cap2 = _capture(
        [
            "Total: 2 packages (1 upgrade), Size of downloads: 1 MiB",
            "Conflict: 2 blocks (1 unsatisfied)",
        ]
    )
    assert cap2.totals is not None
    assert cap2.totals["conflicts"] == {"blocks": 2, "unsatisfied": 1, "all_satisfied": False}
    # Singular grammar ("1 block") parses too.
    cap3 = _capture(
        [
            "Total: 1 package (1 new), Size of downloads: 1 MiB",
            "Conflict: 1 block (all satisfied)",
        ]
    )
    assert cap3.totals is not None
    assert cap3.totals["conflicts"]["blocks"] == 1
