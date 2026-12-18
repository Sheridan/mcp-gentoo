# Design

## Context

See proposal.md — Why. The current state that shapes the approach:

- `portage_files.py` holds the verified grammar: `_parse_contents_line`
  (private, five kinds `dir|dev|fif|obj|sym`, returns `ContentsEntry`
  without md5) plus the body-level `parse_contents` (skips blank lines,
  warns on malformed lines to stderr). The grammar was verified against
  `dblink._contents_re` in Portage 3.0.83 and the target host's 2172
  `CONTENTS` files (trap 22).
- `portage_config_updates.py` holds a private mirror `_parse_record` (two
  kinds `obj|sym`, returns `tuple(path, kind, md5, target)`, keeps the md5
  the owner lookup must report — trap 59). Its `owners_from_contents`
  loops the body itself and skips malformed lines silently.
- The two `obj` splits and the whole `sym` branch — including the legacy
  stat-tuple detection (`tail.find(" (")` + `tail.endswith(")")`, never a
  space-split) — are line-for-line identical.
- Consumers: `portage_files._collect` and `installed_records` (the latter
  feeds `package_documentation`), and `portage_config_updates`'s
  `owners_from_contents`. Unit tests pin both parsers; the config-updates
  suite pins the pure core through its public function.

Constraints: the tuple-vs-mtime disambiguation must be preserved exactly
(issue constraint); unit tests stay independent of Gentoo and Portage; the
per-module logging behaviour is pinned by existing tests
(`caplog` in `test_portage_files.py`, silence in
`test_portage_config_updates.py`).

## Goals / Non-Goals

**Goals:**

- One line parser and one record type for the `CONTENTS` grammar, so the
  subtle disambiguation has exactly one home.
- Zero observable behaviour change for both capabilities — same entries,
  same md5/target reporting, same logging, same rejection of malformed
  lines.

**Non-Goals:**

- No new module, no body-parser unification, no shared logging policy.
- No spec changes (`skip_specs: true`), no tool surface changes.
- No ADR: this is reversible code organisation inside existing sanctioned
  adapters — it adds no boundary, no Portage surface, no environment
  constraint (the boundary audit in `test_portage_boundary.py` is
  untouched: the parser imports nothing from `portage`). The decisions
  below are recorded here instead.

## Decisions

1. **The parser stays in `portage_files.py` and becomes public
   (`parse_contents_line`).** The issue proposes exactly this shape. The
   grammar's verification context — trap 22, the `dblink._contents_re`
   check, the 2172-file corpus — lives with the package-files adapter, so
   the code and its evidence stay together.
   *Alternative considered:* a new pure module (e.g. `contents.py`) as a
   neutral home, imported by both adapters. Cleaner layering (no
   adapter→adapter dependency), but it adds a module, an
   `api-reference.md` section, and a test file for ~40 lines, and would
   orphan the verification notes from the code. The
   adapter→adapter import already has precedent (`portage_make_conf` →
   `portage_use_flags`), and both modules are read-only adapters with no
   cycle risk (`portage_files` does not import `portage_config_updates`).

2. **Unify on one record type: `ContentsEntry` gains
   `md5: str | None = None`, placed after `target`.** The issue delegates
   this choice to explore; unifying is chosen over thin adapters. The
   parser already recovers the md5 while splitting `obj`'s trailing
   fields, so carrying it costs nothing and the record stays honest about
   the grammar; the owner lookup needs it (trap 59). Placement after
   `target` keeps every positional construction valid
   (`ContentsEntry("dir", "/usr")`, `ContentsEntry("sym", path, target)`)
   and the field is additive for `package_documentation`, which reads only
   `kind`/`path`.
   *Alternative considered:* keep `ContentsEntry` as-is and have the
   shared parser return a separate neutral record both modules map — two
   types plus two mapping layers for one grammar, the duplication the
   issue exists to remove.

3. **Share the line parser only; each module keeps its body loop.**
   Evidence: `parse_contents` warns on malformed lines (pinned by the
   `caplog` test) while `owners_from_contents` skips silently (no logging
   assertion, and a quiet owner lookup is the honest degradation the
   spec-shaped tests describe). Sharing the body parser would either add
   stderr noise to every owner lookup or lose the package-files warning.
   *Alternative considered:* a shared body parser with an injectable
   on-malformed callback — one parameter and one indirection to serve a
   single boolean difference; not worth it.

4. **The kind filter stays in `owners_from_contents`.** The shared parser
   parses the full five-kind grammar (what the grammar carries);
   config-updates keeps ownership of *which kinds make a config claim*
   (`obj`/`sym` — its `_CONTENT_KINDS` docstring: `dir`/`dev`/`fif` carry
   no claim). That is the adapter's domain semantics, not the grammar's.

5. **The legacy stat-tuple detection moves verbatim**, parenthesis-based:
   `tuple_at = tail.find(" (")`; tuple form when found and the tail ends
   with `)`, target is the prefix before the tuple; otherwise rpartition
   off the mtime. Both existing test forms pin it (modern mtime and the
   legacy `(1, 2L, ...)` tuple), so the move is covered before it starts.

## Risks / Trade-offs

- [Subtle disambiguation drifts during the move] → the code moves
  verbatim (no rewrite), both parsers' suites pin both forms, and the
  QEMU integration tier runs because runtime code is touched (precedent:
  issue #1).
- [Config-updates gains an import dependency on `portage_files`] →
  accepted trade-off of decision 1; precedent exists, both are read
  adapters, no cycle. The dependency is one pure function plus a record
  type.
- [`ContentsEntry` equality changes for existing tests] → mechanical
  expected-value updates in `test_portage_files.py` (the `obj` assertions
  gain the recovered md5); no production consumer compares
  `ContentsEntry` equality.
- [The public parser widens the adapter's API surface] → intentional:
  the issue asks for a shared entry point; the function is pure, typed,
  and documented with the grammar it implements.

## Migration Plan

Not applicable — no deployment or data. The change lands on the work
branch through the normal PR flow (git-workflow); rollback is a revert.