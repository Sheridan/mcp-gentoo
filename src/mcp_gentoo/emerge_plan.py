"""The merge-list parser: emerge's planning output, structured.

Pretend runs print emerge's own merge list, and this module is the only
place that reads it. The grammar is **source-verified**, not guessed —
the renderer lives in the installed portage's
``_emerge/resolver/output.py`` and ``_emerge/resolver/output_helpers.py``
(3.0.83, read on the host; see trap 57 of ``docs/portage-api-traps.md``):

- entry lines are ``[<prefix> <field>]<rest>``: the prefix is
  ``pkg.type_name`` — ``ebuild`` or ``binary`` — for merges, ``blocks``
  for blocker annotations (symbols ``b`` satisfied / ``B`` unresolved),
  and the padded ``operation`` (``nomerge``, ``uninstall``) for the
  non-merge entries our merge-only, ordered runs never print. Any prefix
  outside the known set still parses, with its body kept as text: a line
  is never silently dropped (design decision 16).
- the merge ``field`` is the seven-position symbol string of
  ``PkgAttrDisplay.__str__``: interactive ``I``, new/reinstall ``N``/``r``,
  new-slot/replace ``S``/``R``, fetch-restriction ``F``/``f``/binhost
  ``g``, update ``U``, downgrade ``D``, and the mask character
  ``#``/``*``/``~``. The field is kept verbatim next to the parsed
  positions — when the grammar drifts, the raw string still tells the
  truth (design decision 19).
- the merge ``rest`` is ``<cpv-spec> [<old-spec>] VAR="…" … <size>``,
  where the cpv spec carries ``:slot::repository`` and the old bracket
  the previously installed best; ``--verbose`` (verbosity 3 — what the
  runner passes for every pretend run) is what makes portage print the
  slot, the repository, and the size at all.
- ``Dependency resolution took <s> s (backtrack: <n>/<m>).`` and the
  closing ``Total: <n> package(s) (<counts>), Size of downloads: <size>``
  summary are captured verbatim: the tool reports portage's own numbers,
  never a recomputation.

Everything here is pure string handling — no Portage, no subprocess —
so the unit suite exercises it against captured output alone (the
fixtures under ``tests/integration/fixtures/emerge-output/``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

_ENTRY_RE = re.compile(r"^\[(?P<prefix>[a-z]+) (?P<field>[^\]]*)\]\s?(?P<rest>.*)$")
"""One merge-list line: ``[prefix field] rest`` (the renderer's format).

The separator between the prefix and the field is exactly one space —
the symbol field is position-based and its leading positions are spaces
(``[ebuild     U  ]``), so a greedy ``\\s+`` here would shift every
position and read ``U`` as if it were at index 0.
"""

_RESOLUTION_RE = re.compile(
    r"^Dependency resolution took (?P<seconds>[\d.]+) s \(backtrack: (?P<n>\d+)/(?P<m>\d+)\)\."
)
"""The resolution timing line portage prints after the graph is built."""

_SUMMARY_RE = re.compile(
    r"^Total: (?P<packages>\d+) packages?(?: \((?P<counts>[^)]*)\))?"
    r"(?:, Size of downloads: (?P<size>[^,]+))?(?P<extra>.*)$"
)
"""The closing ``Total: …, Size of downloads: …`` summary line."""

_FETCH_RESTRICTION_RE = re.compile(
    r"^Fetch Restriction: (?P<restricted>\d+) packages?(?: \((?P<unsatisfied>\d+) unsatisfied\))?"
)
"""The fetch-restriction note that follows the summary when any exist."""

_CONFLICT_RE = re.compile(
    r"^Conflict: (?P<blocks>\d+) blocks?(?: \((?P<unsatisfied>\d+) unsatisfied\)| \((?P<all>all satisfied)\))?"
)
"""The block-conflict count that follows the summary (output_helpers.py:158):
``Conflict: N blocks (all satisfied)`` or ``(N unsatisfied)`` — printed only
when the graph contains blocks."""

_COUNT_ENTRY_RE = re.compile(r"^(?P<count>\d+)\s+(?P<label>.+)$")
"""One ``N label`` item inside the summary's parenthesised counts."""

_ATOM_SPEC_RE = re.compile(r"^(?P<head>[^\s\[]+)")
"""The cpv/slot/repository token that opens a merge entry's rest — it stops
at whitespace or the old-version bracket, and keeps the `:slot::repo`
suffixes (the slot itself may carry a slash, never a bracket)."""

_OLD_SPEC_RE = re.compile(r"^\s*\[(?P<old>[^\]]*)\]")
"""The old-installed bracket that may follow the atom token."""

_VARIABLE_RE = re.compile(r'(?P<name>[A-Z][A-Z0-9_]*)="(?P<value>[^"]*)"')
"""One ``VAR="…"`` pair — USE and every USE_EXPAND variable alike."""

_SIZE_RE = re.compile(r"(?P<size>[\d.\u00a0\u202f \t]+)(?P<unit>KiB|MiB|GiB)[ \t]*$")
"""The trailing download size of a verbose merge entry.

``localized_size`` groups thousands through the locale — the captures
carry U+202F (narrow no-break space, ``213\u202f547 KiB``) where another
locale carries none (``213547 KiB``) — so the number accepts every
grouping separator and normalizes them away. The class excludes letters,
quotes, and brackets, so a match can only start at the size itself.
"""

_SIZE_SEPARATOR_RE = re.compile(r"[\u00a0\u202f \t]")
"""The locale grouping separators a size number may carry."""

_CHANGE_MARKER_RE = re.compile(r"[*%]")
"""The verbose USE markers, as suffixes on the token: ``*`` marks a
transition to or from the enabled state, ``%`` a newly added or removed
flag (``_create_use_string`` appends them — ``doc%*``, ``(-doc%)``,
``-22*``). ``-flag`` without a marker is merely not enabled, not a
change; USE flag names never contain ``*`` or ``%``, so the substring
test is exact."""

_PROBLEM_RE = re.compile(r"^!!!")
"""A portage problem notice — the ``!!!`` lines after the plan."""

_PROBLEM_CONTINUATION_SKIP = ("[", ">>>", "*", "#", "!")
"""Line starts that never continue a problem note."""

_NEWS_NOTICE_RE = re.compile(r"^\s*\* (?:IMPORTANT:.*news items|Use eselect news read)")
"""The news notice lines a pretend run ends with (traps 55, 57)."""

_NOTES_CAP = 50
"""The bound on captured problem notes — a plan report is not a log."""

_NEWS_CAP = 20
"""The bound on captured news notices."""

_SYMBOL_WIDTH = 7
"""The seven positions of ``PkgAttrDisplay.__str__`` (trap 57)."""

_SIZE_TO_KIB = {"KiB": 1, "MiB": 1024, "GiB": 1024 * 1024}


def parse_symbols(field_text: str) -> dict[str, Any]:
    """Parse the seven-position symbol field, keeping it verbatim.

    The positions follow ``PkgAttrDisplay.__str__`` exactly; a field
    shorter than the grammar (an older portage, a drifted format) is
    padded, and anything outside the known characters is ignored rather
    than guessed.
    """
    normalized = " ".join(field_text.split())
    padded = field_text[:_SYMBOL_WIDTH].ljust(_SYMBOL_WIDTH)
    mask = padded[6] if padded[6] in "#*~" else None
    return {
        "symbols": normalized,
        "interactive": padded[0] == "I",
        "new": padded[1] == "N",
        "reinstall": padded[1] == "r",
        "new_slot": padded[2] == "S",
        "replace": padded[2] == "R",
        "fetch_restricted": padded[3] == "F",
        "fetch_restricted_satisfied": padded[3] == "f",
        "binhost": padded[3] == "g",
        "update": padded[4] == "U",
        "downgrade": padded[5] == "D",
        "mask": mask,
    }


def _parse_atom_spec(token: str) -> dict[str, Any]:
    """Split ``cat/pkg-ver[:slot][::repo]`` into its parts.

    The slot may contain a slash (``0/0.5``) and the repository may be
    absent (the verbosity-2 rendering carries neither) — both optional.
    """
    spec: dict[str, Any] = {"cpv": token, "slot": None, "repository": None}
    rest = token
    if "::" in rest:
        rest, repo = rest.rsplit("::", 1)
        spec["repository"] = repo
    if ":" in rest:
        rest, slot = rest.rsplit(":", 1)
        spec["slot"] = slot
    spec["cpv"] = rest
    return spec


def _parse_old_spec(old: str, catpkg: str | None) -> list[dict[str, Any]]:
    """Parse the old-installed bracket — one spec per installed version.

    ``convert_myoldbest`` prints the previously installed versions, comma
    separated when several slots are installed (the llvm capture carries
    five), each shortened to the version when it shares the
    category/package; the full cpv is re-derived from the new entry's, so
    every consumer sees one shape. An unparseable bracket is kept raw,
    never dropped.
    """
    parsed: list[dict[str, Any]] = []
    for part in old.split(", "):
        item: dict[str, Any] = {"raw": part}
        body = part
        if "::" in body:
            body, repo = body.rsplit("::", 1)
            item["repository"] = repo
        version = body
        if ":" in body:
            body, slot = body.rsplit(":", 1)
            item["slot"] = slot
            version = body
        if "/" in body:
            item["cpv"] = body
            item["version"] = body.rsplit("-", 1)[-1] if "-" in body else None
        elif catpkg is not None and version:
            item["version"] = version
            item["cpv"] = f"{catpkg}-{version}"
        else:
            item["version"] = version or None
        parsed.append(item)
    return parsed


def _parse_size(rest: str) -> tuple[int | None, str | None]:
    """The trailing ``<number> <unit>`` download size, normalized to KiB."""
    match = _SIZE_RE.search(rest)
    if match is None:
        return (None, None)
    digits = _SIZE_SEPARATOR_RE.sub("", match.group("size"))
    try:
        value = float(digits)
    except ValueError:
        return (None, match.group(0).strip())
    kib = int(round(value * _SIZE_TO_KIB[match.group("unit")]))
    return (kib, _SIZE_SEPARATOR_RE.sub(" ", match.group(0).strip()))


def _parse_variables(rest: str) -> tuple[dict[str, str], list[dict[str, str]]]:
    """Every ``VAR="…"`` pair, and the verbose change markers among them.

    The markers are ``*`` (transition to or from the enabled state) and
    ``%`` (newly added or removed) — the only two that denote a change;
    ``-`` merely marks a flag that is not enabled.
    """
    variables: dict[str, str] = {}
    changes: list[dict[str, str]] = []
    for match in _VARIABLE_RE.finditer(rest):
        name = match.group("name")
        value = match.group("value")
        variables[name] = value
        for token in value.split():
            if _CHANGE_MARKER_RE.search(token):
                changes.append({"variable": name, "token": token})
    return (variables, changes)


_FIRST_VERSION_HYPHEN_RE = re.compile(r"-(?=\d)")
"""The first hyphen that opens a version — package names may carry
hyphens of their own (``mcgtest-fail-1.0``), so the split is at the
first digit-led segment, not the last."""


def _catpkg_of(cpv: str) -> str | None:
    """The ``category/package`` part of a CPV — the old-spec derivation's base."""
    if "/" not in cpv:
        return None
    cat, pkgpart = cpv.split("/", 1)
    match = _FIRST_VERSION_HYPHEN_RE.search(pkgpart)
    if match is not None:
        return f"{cat}/{pkgpart[: match.start()]}"
    return f"{cat}/{pkgpart}"


def _parse_entry(prefix: str, field_text: str, rest: str, line: str) -> dict[str, Any]:
    """One merge entry — the known grammar first, the raw line as the floor."""
    entry: dict[str, Any] = {"source": prefix, **parse_symbols(field_text)}
    if prefix == "blocks":
        entry["text"] = rest
        entry["unresolved"] = "B" in field_text
        return entry
    head = _ATOM_SPEC_RE.match(rest)
    if head is None:
        entry["text"] = rest
        entry["raw"] = line
        return entry
    spec = _parse_atom_spec(head.group("head"))
    entry.update(spec)
    after = rest[head.end() :]
    catpkg = _catpkg_of(str(spec["cpv"]))
    old = _OLD_SPEC_RE.match(after)
    if old is not None:
        entry["old"] = _parse_old_spec(old.group("old"), catpkg)
        after = after[old.end() :]
    variables, changes = _parse_variables(after)
    if variables:
        entry["variables"] = variables
    if changes:
        entry["use_changes"] = changes
    size_kib, size_raw = _parse_size(after)
    if size_kib is not None:
        entry["size_kib"] = size_kib
        entry["size_raw"] = size_raw
    return entry


def _parse_counts(counts: str) -> dict[str, int]:
    """The summary's parenthesised ``N label`` items, labels verbatim."""
    parsed: dict[str, int] = {}
    for part in counts.split(", "):
        match = _COUNT_ENTRY_RE.match(part.strip())
        if match is not None:
            parsed[match.group("label")] = int(match.group("count"))
    return parsed


@dataclass(slots=True)
class PlanCapture:
    """The running parse of one pretend run's output.

    ``feed`` classifies every output line cheaply (the merge-list lines
    are rare; the rest fall through the regexes), and the runner hands the
    collections to the run state at the outcome. A line that matches no
    grammar is ignored — the parser never invents an entry. The
    post-plan notices are part of the report: portage's ``!!!`` problem
    lines (a broken world file, masked-or-missing world members) with
    their continuation lines, and the news notices the run ends with.
    """

    entries: list[dict[str, Any]] = field(default_factory=list)
    blocks: list[dict[str, Any]] = field(default_factory=list)
    resolution: dict[str, Any] | None = None
    totals: dict[str, Any] | None = None
    notes: list[str] = field(default_factory=list)
    news_notices: list[str] = field(default_factory=list)

    def feed(self, line: str) -> None:
        """Classify one output line; store whatever grammar it matches."""
        if _NEWS_NOTICE_RE.match(line):
            if len(self.news_notices) < _NEWS_CAP:
                self.news_notices.append(line.strip())
            return
        if _PROBLEM_RE.match(line):
            if len(self.notes) < _NOTES_CAP:
                self.notes.append(line.strip())
            return
        if (
            self.notes
            and self.notes[-1].endswith(":")
            and line.strip()
            and not line.startswith(_PROBLEM_CONTINUATION_SKIP)
            and len(self.notes) < _NOTES_CAP
        ):
            # The atom list of a "… are either all masked or don't
            # exist:" note continues on the next bare line.
            self.notes[-1] = f"{self.notes[-1]} {line.strip()}"
            return
        resolution = _RESOLUTION_RE.match(line)
        if resolution is not None:
            self.resolution = {
                "seconds": float(resolution.group("seconds")),
                "backtrack": int(resolution.group("n")),
                "max_backtrack": int(resolution.group("m")),
            }
            return
        summary = _SUMMARY_RE.match(line)
        if summary is not None:
            size_raw = summary.group("size")
            totals: dict[str, Any] = {
                "packages": int(summary.group("packages")),
                "counts": _parse_counts(summary.group("counts")) if summary.group("counts") else {},
                "size_of_downloads": size_raw,
                "size_kib": _parse_size(size_raw or "")[0] if size_raw else None,
            }
            self.totals = totals
            return
        restriction = _FETCH_RESTRICTION_RE.match(line)
        if restriction is not None and self.totals is not None:
            self.totals["fetch_restriction"] = {
                "restricted": int(restriction.group("restricted")),
                "unsatisfied": int(restriction.group("unsatisfied") or 0),
            }
            return
        conflict = _CONFLICT_RE.match(line)
        if conflict is not None and self.totals is not None:
            unsatisfied = int(conflict.group("unsatisfied") or 0)
            self.totals["conflicts"] = {
                "blocks": int(conflict.group("blocks")),
                "unsatisfied": unsatisfied,
                "all_satisfied": unsatisfied == 0,
            }
            return
        entry_match = _ENTRY_RE.match(line)
        if entry_match is None:
            return
        entry = _parse_entry(
            entry_match.group("prefix"),
            entry_match.group("field"),
            entry_match.group("rest"),
            line,
        )
        if entry["source"] == "blocks":
            self.blocks.append(entry)
        else:
            self.entries.append(entry)


def derive_issues(entries: list[dict[str, Any]], blocks: list[dict[str, Any]]) -> list[str]:
    """The advisory issues list — derivations on top of the raw grammar.

    Every issue names the package and the symbol position that produced
    it (design decision 19): a downgrade (``D``), an unsatisfied
    fetch-restriction (``F``), an interactive package (``I``), a forced
    reinstall (``r``), a keyword problem in the mask position (``~``,
    ``*``, ``#``), and an unresolved block (``B``). When the grammar
    drifts the raw fields survive and this list simply goes quiet.
    """
    issues: list[str] = []
    for entry in entries:
        cpv = str(entry.get("cpv") or entry.get("text") or "?")
        if entry.get("downgrade"):
            issues.append(f"downgrade: {cpv}")
        if entry.get("fetch_restricted") and not entry.get("fetch_restricted_satisfied"):
            issues.append(f"fetch-restricted (must be fetched by hand): {cpv}")
        if entry.get("interactive"):
            issues.append(f"interactive (needs user input): {cpv}")
        if entry.get("reinstall"):
            issues.append(f"forced reinstall: {cpv}")
        mask = entry.get("mask")
        if mask == "~":
            issues.append(f"unstable keyword: {cpv}")
        elif mask == "*":
            issues.append(f"missing keyword: {cpv}")
        elif mask == "#":
            issues.append(f"hard-masked: {cpv}")
    for block in blocks:
        if block.get("unresolved"):
            issues.append(f"unresolved blocker: {block.get('text', '?')}")
    return issues
