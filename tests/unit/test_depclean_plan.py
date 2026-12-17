"""Unit tests for the depclean output parser (:mod:`mcp_gentoo.depclean_plan`).

The inline fragments derive from the captured fixtures under
``tests/integration/fixtures/emerge-output/`` (``d1-depclean-pretend.log``,
``d2-depclean-empty.log``, ``d3-depclean-unresolved-deps.log``,
``d4-depclean-set-abort.log``, ``d10-unmerge-batch-25.log``,
``d11-depclean-pretend-verbose.log`` — real Portage 3.0.83 captures taken
2026-12-17 while verifying the depclean planner and executor, openspec
change ``add-package-depclean``, tasks 1.1–1.6), following the unit
suite's convention of inlining captured marker lines. The raw logs stay
the provenance the parser was written against (traps 69–74).
"""

from __future__ import annotations

from mcp_gentoo.depclean_plan import _NOTES_CAP, _RAW_CAP, DepcleanCapture, DepcleanPlan

# --- d1-depclean-pretend.log: the planner's real shape ------------------------------
# The preamble is clipped to its first lines — the raw-line assertions do not
# depend on the full advice text, and the fixture file is the byte-exact
# capture. The " * " lines and the summary carry the fixture's exact spacing.

D1_PLANNER = """\
 * Always study the list of packages to be cleaned for any obvious
 * mistakes. Packages that are part of the world set will always
 * be kept.  They can be manually added to this set with
 * `emerge --noreplace <atom>`.  Packages that are listed in
 * package.provided (see portage(5)) will be removed by
 * depclean, even if they are part of the world set.

Calculating dependencies ... done!
>>> Calculating removal order...

>>> These are the packages that would be unmerged:


!!! 'app-editors/nano' (virtual/editor) is part of your system profile.
!!! Unmerging it may be damaging to your system.


 app-editors/nano
    selected: 9.3
   protected: none
     omitted: none

All selected packages: =app-editors/nano-9.3

>>> 'Selected' packages are slated for removal.
>>> 'Protected' and 'omitted' packages will not be removed.

Packages installed:   752
Packages in world:    28
Packages in system:   50
Required packages:    751
Number to remove:     1
"""

# --- d2-depclean-empty.log: the empty case after the last candidate went ------------

D2_EMPTY = """\
Calculating dependencies ... done!
>>> No packages selected for removal by depclean
>>> To see reverse dependencies, use --verbose
Packages installed:   751
Packages in world:    28
Packages in system:   50
Required packages:    751
Number to remove:     0
"""

# --- d4-depclean-set-abort.log: the set-configuration abort (exit 1) ----------------

D4_SET_ABORT = """\
!!! The set 'selected' contains a non-existent set named 'definitely-not-a-set-xyz'.
!!! The set 'world' contains a non-existent set named 'definitely-not-a-set-xyz'.
!!! Aborting due to set configuration errors displayed above.
"""

# --- d3-depclean-unresolved-deps.log: the resolution refusal (exit 1) ---------------

D3_UNRESOLVED = """\
Calculating dependencies ... done!
 * Dependencies could not be completely resolved due to
 * the following required packages not being installed:
 *
 *   sys-apps/pciutils pulled in by:
 *     sys-boot/efibootmgr-18-r2
 *
 * Have you forgotten to do a complete update prior to depclean? The
 * most comprehensive command for this purpose is as follows:
"""


def _parse(text: str) -> DepcleanPlan:
    capture = DepcleanCapture()
    for line in text.splitlines():
        capture.feed(line)
    return capture.plan()


def test_the_planner_capture_reads_candidates_summary_and_notes() -> None:
    plan = _parse(D1_PLANNER)
    assert plan.cpvs == ("app-editors/nano-9.3",)
    assert plan.empty is False
    assert plan.summary == {
        "installed": 752,
        "world": 28,
        "system": 50,
        "required": 751,
        "to_remove": 1,
    }
    assert plan.notes == (
        "!!! 'app-editors/nano' (virtual/editor) is part of your system profile.",
        "!!! Unmerging it may be damaging to your system.",
    )
    # The preamble and the structural lines fall through to the raw lines.
    assert any("Always study the list" in line for line in plan.raw_lines)
    assert any("slated for removal" in line for line in plan.raw_lines)
    # The block lines repeat identity the token already carries.
    assert any(line.startswith(" app-editors/nano") for line in plan.raw_lines)


def test_the_empty_case_is_the_marker_not_an_absent_plan() -> None:
    plan = _parse(D2_EMPTY)
    assert plan.empty is True
    assert plan.cpvs == ()
    assert plan.summary is not None
    assert plan.summary["to_remove"] == 0
    assert any("No packages selected" in line for line in plan.raw_lines) is False


def test_the_set_abort_surfaces_as_notes() -> None:
    plan = _parse(D4_SET_ABORT)
    assert plan.cpvs == ()
    assert plan.summary is None
    assert "!!! Aborting due to set configuration errors displayed above." in plan.notes
    assert len(plan.notes) == 3


def test_the_unresolved_deps_refusal_lands_in_the_raw_lines() -> None:
    plan = _parse(D3_UNRESOLVED)
    assert plan.cpvs == ()
    assert plan.summary is None
    assert plan.notes == ()
    assert any("Dependencies could not be completely resolved" in line for line in plan.raw_lines)
    assert any("Have you forgotten to do a complete update" in line for line in plan.raw_lines)


def test_a_twenty_five_atom_batch_parses_to_bare_cpvs() -> None:
    # d10's "All selected packages:" line is one line of =cat/pkg-ver tokens.
    tokens = " ".join(f"=app-arch/pkg-{i}-1.0" for i in range(25))
    plan = _parse(f"All selected packages: {tokens}\n")
    assert len(plan.cpvs) == 25
    assert plan.cpvs[0] == "app-arch/pkg-0-1.0"
    assert all(not cpv.startswith("=") for cpv in plan.cpvs)


def test_a_malformed_token_is_never_dropped_silently() -> None:
    plan = _parse("All selected packages: =app-arch/pkg-1.0 garbage-token\n")
    assert plan.cpvs == ("app-arch/pkg-1.0",)
    assert "garbage-token" in plan.raw_lines


def test_the_verbose_keep_reason_dump_bumps_into_the_raw_cap() -> None:
    # d11's shape: the dump for every installed package between resolution
    # and the removal order — the candidates and the summary still parse.
    lines = ["Calculating dependencies ... done!"]
    for i in range(751):
        lines.append(f"  app-misc/pkg-{i}-1.0 pulled in by:")
        lines.append(f"    sys-apps/systemd-261.2 requires >=app-misc/pkg-{i}")
    lines += [
        "All selected packages: =app-editors/nano-9.3",
        "Packages installed:   752",
        "Number to remove:     1",
    ]
    plan = _parse("\n".join(lines) + "\n")
    assert plan.cpvs == ("app-editors/nano-9.3",)
    assert plan.summary == {"installed": 752, "to_remove": 1}
    assert len(plan.raw_lines) == _RAW_CAP


def test_the_notes_are_bounded() -> None:
    text = "".join(f"!!! problem {i}\n" for i in range(_NOTES_CAP + 20))
    plan = _parse(text)
    assert len(plan.notes) == _NOTES_CAP


def test_the_unmerge_output_parses_but_stays_inert() -> None:
    # The capture reads the grammar on every run (the runner feeds it
    # unconditionally); an unmerge run's "All selected packages:" line
    # matches — the outcome path simply never asks for it on a real run.
    plan = _parse(
        "All selected packages: =app-text/html2text-2.2.3-r1\n"
        ">>> Unmerging (1 of 1) app-text/html2text-2.2.3-r1...\n"
    )
    assert plan.cpvs == ("app-text/html2text-2.2.3-r1",)
