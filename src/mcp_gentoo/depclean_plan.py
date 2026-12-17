"""The depclean output parser: ``emerge --depclean``'s planning output, structured.

The depclean pretend run prints the classic removal block — the same
grammar ``emerge --unmerge`` uses (fixture ``u1-unmerge-success.log``) —
plus depclean's own summary block. It does **not** print the resolver
merge list: zero ``[prefix field]`` entries appear at either verbosity
(trap 69), so the merge-list grammar in :mod:`mcp_gentoo.emerge_plan`
never exercises on this path, and this module is the only place that
reads depclean output. The grammar is **fixture-verified**, not guessed —
the captures are ``d1``–``d11`` under
``tests/integration/fixtures/emerge-output/`` (Portage 3.0.83, stand
captures of 2026-12-17, openspec change ``add-package-depclean``,
tasks 1.1–1.6; traps 69–74 of ``docs/portage-api-traps.md``):

- the removal candidates are the ``=cat/pkg-ver`` tokens of the single
  ``All selected packages:`` line (verified at 25 atoms — one line,
  space-separated, ``d10``); the per-package ``selected:``/``protected:``/
  ``omitted:`` block repeats identity the token already carries and falls
  through to the raw lines;
- the empty case is ``>>> No packages selected for removal by depclean``
  (``d2``), followed by the hint line and the summary block;
- the summary block is five fixed ``Key:   value`` lines — ``Packages
  installed``, ``Packages in world``, ``Packages in system``, ``Required
  packages``, ``Number to remove`` (``d1``) — parsed to ints; the tool
  reports portage's own numbers, never a recomputation;
- the ``!!!`` lines are the notes: the system-profile provider warning
  (``d9``) and the abort lines (``!!! Aborting due to set configuration
  errors``, ``d4``) — bounded, verbatim;
- everything else — the `` * `` preamble and advice lines (including the
  unresolved-dependencies abort text, ``d3``), the structural ``>>>``
  lines, the block lines, and the keep-reason dump a ``--verbose``
  injection would add (5182 lines vs 39, ``d11``) — falls through to the
  bounded raw lines. A line is never silently dropped past the caps; the
  caps bound the report, and the normal planner output (~39 lines) never
  approaches them.

The enrichment the report needs beyond the output — the slot and the
file inventory per candidate — is the runner's side job (the vdb and
``portage_files`` adapters behind the removal check); :class:`DepcleanPlan`
carries the parsed shape plus, once the runner enriches it, the enriched
``targets``.

Everything here is pure string handling — no Portage, no subprocess —
so the unit suite exercises it against captured output alone.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

_NOTES_CAP = 50
"""The bound on captured ``!!!`` notes — a plan report is not a log."""

_RAW_CAP = 400
"""The bound on the captured raw lines — the planner's normal output is ~39."""

_EMPTY_RE = re.compile(r"^>>> No packages selected for removal by depclean\s*$")
"""The empty-case marker: the resolver selected nothing (fixture ``d2``)."""

_SELECTED_RE = re.compile(r"^All selected packages:[ \t]+(?P<atoms>\S(?:.*\S)?)[ \t]*$")
"""The candidate line: ``All selected packages: =cat/pkg-ver …`` (traps 69, 74)."""

_SUMMARY_KEYS: dict[str, str] = {
    "Packages installed": "installed",
    "Packages in world": "world",
    "Packages in system": "system",
    "Required packages": "required",
    "Number to remove": "to_remove",
}
"""The five summary keys, normalized to the report's field names."""

_SUMMARY_RE = re.compile(
    r"^(?P<key>Packages installed|Packages in world|Packages in system|"
    r"Required packages|Number to remove):[ \t]+(?P<value>\d+)[ \t]*$"
)
"""One summary-block line: ``Packages installed:   752`` (fixture ``d1``)."""


@dataclass(frozen=True, slots=True)
class DepcleanPlan:
    """The parsed shape of one depclean pretend run's output.

    Attributes:
        cpvs: The removal candidates as bare cpvs — the ``=cat/pkg-ver``
            tokens of the ``All selected packages:`` line, ``=`` stripped.
            Empty when the resolver selected nothing.
        empty: Whether the run printed the empty-case marker.
        summary: The five normalized summary counts (``installed``,
            ``world``, ``system``, ``required``, ``to_remove``), or
            ``None`` when the output carried no summary block.
        notes: The ``!!!`` lines verbatim, bounded by :data:`_NOTES_CAP` —
            the system-profile provider warning and the abort lines.
        raw_lines: Everything the grammar did not claim — the preamble and
            advice lines, the structural ``>>>`` lines, the block lines,
            and any injected keep-reason dump — verbatim, bounded by
            :data:`_RAW_CAP`.
        targets: The enriched removal entries the runner attaches at the
            outcome (``cpv``, ``slot``, ``file_count``, ``file_size``,
            ``files``) — empty on the parsed shape; the journal record and
            the status report read them from here.
        warnings: The enrichment's degraded-resolution notes — a failed
            file inventory never drops a target silently.
    """

    cpvs: tuple[str, ...] = ()
    empty: bool = False
    summary: dict[str, int] | None = None
    notes: tuple[str, ...] = ()
    raw_lines: tuple[str, ...] = ()
    targets: tuple[dict[str, Any], ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(slots=True)
class DepcleanCapture:
    """The running parse of one depclean pretend run's output.

    ``feed`` classifies every output line cheaply (the grammar is five
    anchored patterns), and the runner hands :meth:`plan` to the run state
    at the outcome. The capture reads the depclean grammar on every run —
    an unmerge run's output carries one ``All selected packages:`` line
    too, and the parse is inert unless the outcome path asks for it.
    """

    cpvs: list[str] = field(default_factory=list)
    empty: bool = False
    summary: dict[str, int] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    raw_lines: list[str] = field(default_factory=list)

    def feed(self, line: str) -> None:
        """Classify one output line; store whatever grammar it matches."""
        if _EMPTY_RE.match(line):
            self.empty = True
            return
        selected = _SELECTED_RE.match(line)
        if selected is not None:
            for token in selected.group("atoms").split():
                if token.startswith("=") and len(token) > 1:
                    self.cpvs.append(token[1:])
                elif len(self.raw_lines) < _RAW_CAP:
                    # A malformed token is never dropped silently.
                    self.raw_lines.append(token)
            return
        summary = _SUMMARY_RE.match(line)
        if summary is not None:
            self.summary[_SUMMARY_KEYS[summary.group("key")]] = int(summary.group("value"))
            return
        if line.startswith("!!!"):
            if len(self.notes) < _NOTES_CAP:
                self.notes.append(line.strip())
            return
        if len(self.raw_lines) < _RAW_CAP:
            self.raw_lines.append(line.rstrip())

    def plan(self) -> DepcleanPlan:
        """The parsed plan as of the last fed line."""
        return DepcleanPlan(
            cpvs=tuple(self.cpvs),
            empty=self.empty,
            summary=dict(self.summary) if self.summary else None,
            notes=tuple(self.notes),
            raw_lines=tuple(self.raw_lines),
        )
