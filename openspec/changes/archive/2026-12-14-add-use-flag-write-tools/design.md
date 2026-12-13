# Design

## Context

See proposal.md — Why and Impact. The constraints below were verified during
exploration by read-only inspection of the target host (Gentoo, Portage
3.0.83 — the development machine is that live system) and its Portage source,
and the write mechanics were pinned by the two task-1 spikes (traps 36–39) —
not assumed:

- `make.conf` is parsed flat by the shlex-based `getconfig`
  (`portage/util/__init__.py`): `KEY=VALUE` assignments with an optional
  `export`, emulated `source` statements. Shell control flow is unparseable by
  Portage itself, so a conservative line-level policy covers everything Portage
  accepts.
- `make.conf` is parsed twice (`portage/package/ebuild/config.py`): an early
  pass (`expand=make_conf`, feeding only PORTDIR-style discovery) and the
  authoritative pass after profile loading (`expand=expand_map`, feeding
  `configdict["conf"]`). During a pass, `expand_map[key] = value` updates
  in-place, so a `${USE}` reference in a later line sees earlier assignments —
  the accumulation idiom works. `varexpand` drops unknown variables to empty,
  so `${USE}` with nothing behind it yields `""`, never an error.
- `USE` is one of `portage.const.INCREMENTALS`: the resolver applies every
  layer's USE strings as one sequence of set operations (`flag` adds, `-flag`
  discards, `-*` resets, `+flag` is refused), so a bare `USE="..."` in
  `make.conf` is **additive** to the profile USE. The source-reading
  assumption "the conf layer wins" is false and the QEMU-guest spike disproved
  it — a bare append kept all 222 profile flags (trap 39).
- The reference host's `make.conf`: flat, twenty-eight `USE` assignments —
  one plain `USE="rsync-verify ${CPU_FLAGS_X86}"` followed by twenty-seven
  `USE="${USE} ..."` accumulation lines — with section comments between them,
  no `source` statements, no separate `/etc/make.conf`, and the only
  non-self reference (`${CPU_FLAGS_X86}`, line 15) assigned before the first
  `USE` assignment (line 18). The maintainers declared the accumulation
  idiom a manual-management artifact obsoleted by automated management: the
  canonical form is a single `USE` assignment, and the tools consolidate the
  idiom on the first changing write (decision 4).
- Force/mask apply last and unconditionally over the merged USE
  (`config.py`: `myflags.update(self.useforce)` then
  `myflags.difference_update(self.usemask)`), including their `package.use`
  variants. Nothing a USE-config tool writes can defeat them.
- `package.use` loads through `UseManager._parse_user_files_to_extatomdict` →
  `grabdict_package(recursive=1, allow_wildcard=True, allow_repo=True,
  verify_eapi=False, allow_build_id=True, allow_use=False)`. USE-bracket
  atoms are not accepted, and the loader takes exact versions only — version
  globs are dropped (trap 36). The USE_EXPAND colon prefix is a **standalone**
  `VAR:` token (`PYTHON_TARGETS:` sets a parse-time prefix; a combined
  `VAR:value` passes through verbatim — trap 37), and the bare flag form
  (`python_targets_python3_12`) parses to the identical token — verified
  empirically, not just from source.
- Per-package `package.use` tokens are appended to the base USE per package
  (`configdict["pkg"]["USE"]` — "this gets appended to USE") with record
  ordering through `ordered_by_atom_specificity`.
- The reference host's `package.use`: directory, 50 files — per-category names
  plus arbitrary names (`_llvm_slots`) — `atom token -token` records, and one
  real wildcard record (`dev-qt/* widgets`).
- Shared machinery exists: `config_files.py` (loader-view scanner with
  file+line provenance, family-neutral input judge, crash-safe file→directory
  migration with orphan recovery, `_FilePlan` line-surgery + render, atomic
  tempfile+`os.replace` writer), the `package_sets` decision-4 injected-
  validator pattern, the ADR 0009 write boundary (direct atomic file I/O for
  configuration data, never the emerge subprocess), and the
  `tests/unit/test_portage_boundary.py` audit that sanctions adapter files.
- The read facade `portage_read` already classifies USE_EXPAND membership
  (`get_flag_info`'s `expand` field, `list_use_expands`) and builds settings
  snapshots under `_PORTAGE_LOCK`.

## Goals / Non-Goals

**Goals:**

- The three tools of the `package-use-flags` specs, with statuses written as
  English instructions for LLM readers (the family docstring convention).
- Per-package mode inheriting every family invariant: partial application,
  wildcard refusal and gate, consolidation, migration, atomic writes.
- Global mode editing `make.conf` conservatively: the canonical single
  `USE` assignment, gated lossless consolidation of the accumulation idiom,
  in-place replacement, the zero-assignment append form, refusal over
  guesswork, byte-preservation.
- The sanctioned `make.conf` write boundary: ADR + single writer module +
  audit test.

**Non-Goals:**

- No listing tool (maintainer decision); verification uses the existing
  read-only `use-flags` tools (`get_use_flag_info` reports `enabled_on_host`,
  `forced`, `masked`).
- No USE_EXPAND variable management in `make.conf` (separate variables — a
  future change at most); no `use.force`/`use.mask`/`package.use.force`/
  `package.use.mask` editing; no profile or `package.env` management.
- No checking of force/mask precedence at write time — the boundary is
  documented, not enforced (maintainer decision).
- No sync guard on the write tools (the keywords/masking writers do not guard;
  configuration files are not the syncing tree).

## Decisions

### 1. Three tools with explicit state semantics: `flag_on`, `flag_off`, `flag_rm`

USE has three states — on (`flag`), off (`-flag`), and default (token absent,
profile decides) — while keywords have two (present/absent). A token-model
pair (set/remove, per the original TODO `set_flags`/`rm_flags`) cannot reach
all three: removing a token does not turn a profile-enabled flag off, and
there is no token operation for "off". The three explicit tools map one-to-one
onto the states and onto LLM intent ("turn this on/off/away with it").
`flags` elements are bare flag names; a leading `-` is `invalid_flag` — the
direction is the tool choice, so the token form stays unambiguous.
Alternatives considered: add/remove token model (rejected — cannot express
"off" and makes global removal a frequent no-op); accepting `-flag` tokens in
a generic set tool (rejected — invites mixed-direction calls).
Names `flag_on`/`flag_off`/`flag_rm` are the maintainer's choice over the
verb-first family convention (`add_keywords`, `mask_package`); recorded here
so reviewers do not relitigate them.

### 2. `packages` presence selects the write target; omitted means global

The maintainer's contract: `packages` omitted → global edit of the `USE`
assignments in `make.conf`; present → `/etc/portage/package.use/<category>`.
Alternatives considered: `*/*` wildcard records for global mode (rejected —
`package.use` application is per-package, not the host-level USE that
`emerge --info` and clients read, and the family refuses wildcards as input);
separate tool pairs per target (rejected — doubles the surface for one
parameter difference). An empty `packages` list is `empty_parameter`, never
global — omission and emptiness stay distinguishable, like the families.

### 3. make.conf editing is line-level surgery with in-place replacement

The tool locates `USE` assignments by line (regex over the flat grammar),
edits token lists inside the value, and replaces edited lines **in place**.
Lines are never moved or deleted. Evidence: during a `getconfig` pass,
`expand_map` updates in-place, so a later line's `${USE}` sees the value at
its position — moving the assignment changes what later references expand to
and silently alters semantics. Atomic write (tempfile + `os.replace`), every
other byte preserved (the `_FilePlan` render pattern). Alternatives
considered: delete-and-append-at-end (rejected — the position argument);
read the value through `getconfig` and write it back (rejected twice: it
returns values without positions, and the expanded form freezes profile USE
into `make.conf`, shadowing future profile updates).

### 4. Canonical form: one `USE` assignment; the accumulation idiom is consolidated on write

The maintainers declared the `${USE}` accumulation idiom in the reference
host's `make.conf` a manual-management artifact obsoleted by automated
management, so the canonical form is **at most one `USE` assignment** and a
tool never creates a second one. New tokens are edited into the single
assignment in place; only a `make.conf` with **no** `USE` assignment gets an
appended `USE="${USE} ..."` line — the idiom the QEMU-guest spike verified
(S1: every profile flag remains and the new token is gained). A bare
`USE="flags"` append turned out additive as well (USE ∈ INCREMENTALS,
trap 39); the `${USE}` form stays the choice because it is the verified,
operator-expected idiom and keeps the append intent explicit in the file.

A global call that is about to change the file consolidates multiple
assignments first — the family's "maintain the canonical structure
automatically" precedent (record consolidation, file→directory migration) —
crash-safe in the migration pattern (hidden backup until the written content
is verified, then removed; atomic replacement). The merge is lossless by
construction:

- values concatenate **in order**; every literal token and every **external
  variable reference** (`${CPU_FLAGS_X86}`) is kept verbatim in its relative
  order — the maintainer's explicit requirement;
- the first assignment's own `${USE}` reference is kept (it points at the
  profile); the redundant `${USE}` self-references of later assignments are
  dropped — their expansion is already the concatenation prefix;
- every other line, comments included, is preserved as-is: section comments
  orphan, but are never deleted;
- the consolidated assignment takes the first assignment's position, so
  `${USE}` references after the last original `USE` assignment keep seeing
  the same full accumulation as before; references **between** assignments
  are the refusal case below.

Consolidation is **refused** (`make_conf_ambiguous`, file untouched) when it
would change what the file expands to: a variable referenced inside a `USE`
value that `make.conf` assigns between or after the `USE` assignments
(counterexample: `USE="a"` / `FOO=x` / `USE="${USE} ${FOO}"` — merged to the
top position, `${FOO}` would expand stale or empty), or a non-`USE` line
between `USE` assignments referencing `${USE}` (it would see the partial
value before, the full value after). On the reference host both checks pass:
the only external reference is assigned before the first `USE` line, and no
interleaved line references `${USE}`.

Alternatives considered: refusing multiple assignments outright (rejected —
the reference host itself carries twenty-eight, and the manual merge is
exactly the manual work automation replaces); supporting the accumulation
idiom as first-class (an earlier revision of this decision, overturned by
the maintainer: it would enshrine the obsolete idiom).

### 5. Refuse over guesswork: `make_conf_ambiguous`

A global call is refused with `make_conf_ambiguous` — file untouched — when
the tool cannot see or safely edit the whole picture: `source` statements (USE
may live in a sourced file, so `already_present`/`not_found` verdicts would be
lies); a `USE` value it cannot tokenize and re-render conservatively (exotic
quoting/escaping); the consolidation blockers of decision 4 (position-dependent
references); or a separate `/etc/make.conf` sibling — Portage reads both files
("Found 2 make.conf files") while the tool sees only the canonical
`/etc/portage/make.conf`. The refusals run **before any Portage access**: a
`make.conf` Portage itself cannot parse (a `source` statement to a missing
file, an exotic value) must be refused by the scanner — never crash the
settings snapshot the USE_EXPAND policy reads (found by the QEMU integration
run, pinned by a unit test). The allowed value shapes are the ones Portage
itself accepts in a flat pass: `"..."`, `'...'`, and bare single words,
`${...}` references kept raw. Shell control flow needs no special case —
Portage cannot parse it either, so such a file is already broken for Portage.
Alternatives: a full shell parser (rejected — overreach for a config surgery;
the project's precedent is loader-grammar line handling in `config_files.py`);
proceeding past `source` or a sibling file (rejected — the verdicts would be
lies).

### 6. Sanctioned writer module, ADR 0017, and a boundary audit

First `make.conf` writer in the project (`package-keywords` and
`package-masking` specs promise never to touch it), so the boundary gets the
project's write-boundary treatment (ADR 0009/0010/0015 precedent): a new ADR
`docs/adr/0017-make-conf-write-boundary.md` records the permitted-tool list —
initially exactly `flag_on`, `flag_off`, `flag_rm` global mode — and the rule
that every `make.conf` edit goes through one module
(`src/mcp_gentoo/portage_make_conf.py`). A boundary-audit test (the
`test_portage_boundary.py` pattern) fails when any other module opens
`make.conf` for writing. Future tools (profile switching from TODO.md) join
the list through their own change and ADR amendment. Alternative: documentation
only (rejected — no structural enforcement; the maintainer asked for the list
to exist as a fact, not prose).

### 7. USE_EXPAND: bare flag form only, per-package accepted, global refused

The `package.use` parser's standalone colon-prefix token (`PYTHON_TARGETS:`)
and the bare flag form (`python_targets_python3_12`) yield identical output
— verified empirically, and a combined `VAR:value` is **not** syntax (it
passes through verbatim; traps 36–38). The tools therefore accept bare flag
names: no new grammar, no prefix state, and the written record reads the same
to Portage. In global mode a USE_EXPAND value flag is refused
(`use_expand_unsupported`): USE_EXPAND in `make.conf` lives in separate
variables (`PYTHON_TARGETS="..."`), outside a `USE`-string editor. Variable
names are refused in both modes (as a bare token they would be meaningless
noise in a record). Detection does **not** reuse the read facade's
`_expand_of` — it is documented-value-precise and misses undocumented,
negated, and upper-case forms (trap 38); the write side classifies by exact
membership in the host's `USE_EXPAND` setting (variable names) plus
prefix matching on the dash-stripped, case-insensitive flag name
(`python_targets_…` → `PYTHON_TARGETS`), which also covers undocumented
values. The refusal is call-level, before any write. Alternatives: accepting
colon-form input and normalizing (rejected — identical outcome, extra
grammar, and the combined form is garbage); silently dropping expand flags
from a call (rejected — silent partial behavior).

### 8. Global `flag_rm` reports `not_found` with the layer explanation

When no `USE` assignment carries the token literally, there is nothing to
remove: the flag's effective state comes from another layer (profile,
`make.globals`, expansion). The maintainer confirmed the `not_found` status
with that reason — it teaches the client that removal-from-config is not
removal-from-effect, and points at `get_use_flag_info` for the truth.

### 9. Force/mask precedence is documented, not checked

Evidence in Context: force/mask apply last and unconditionally, so `flag_off`
cannot defeat a forced flag. The maintainer chose documentation over
checking: the tools' docstrings (client-facing) and the docs page state that
forced/masked configuration takes precedence; clients verify with
`get_use_flag_info`, which is fresh per call. Alternative: an advisory field
in the response (rejected — a settings read in every write call, and the
verification loop already exists client-side).

### 10. The family machinery is reused; the plan/render pattern is generalized

Per-package mode is a new family adapter (`portage_use_flags.py`) on
`config_files.py`: the scanner, `judge_input_atom` (wildcard policy before
grammar), `ensure_directory_form` migration with orphan recovery, and the
atomic writer come as-is; the injected validator binds the `package.use`
loader grammar (spike task pins the exact accepted forms — `allow_use=False`
means USE-bracket atoms are `invalid_atom`). Consolidation, the
`covered_by_wildcard` gate, and the migration statuses inherit their
keywords-family semantics. Gate adaptation: it fires when a covering wildcard
record mentions the flag in **either** form — a wildcard statement about the
flag makes the per-package outcome operator-visible business. Note the
accepted trade-off: specificity ordering (`ordered_by_atom_specificity`) would
let a specific record win over a wildcard anyway; the gate is deliberately
more conservative than the engine. `_FilePlan`/`_render_file`/`_write_atomic`
are private to `config_files.py`; the `make.conf` writer reuses them by
promoting the pattern into the shared module (decision recorded in the ADR's
neighbours, not relitigated here).

### 11. Result normalization and response shape

After a successful call the target configuration carries exactly the requested
literal state for each flag — `flag_on`: `flag`; `flag_off`: `-flag`;
`flag_rm`: neither — with no contradicting occurrence left (a negated token is
replaced, not left beside the positive one; last-wins resolution in the USE
string is an engine detail the contract must not lean on). Responses follow
the family shape: `status` + `reason` + per-package `applied` (`atom`;
`added`/`replaced`/`already_present`/`removed`/`not_found` — the last for
`rm` flags the atom's records do not mention, reported per flag;
`consolidated_from` with file+line provenance) and `rejected` (`atom`; reason
status; `detail`), uniform even on call-level refusals. Global mode returns
`status`, `reason`, the edited `file`, and the same per-flag token outcomes;
the resulting `USE` lines ride along for operator audit.

## Risks / Trade-offs

- [Regex line surgery mis-edits an exotic `make.conf`] → conservative
  allowlist with `make_conf_ambiguous` refusal; byte-preservation unit tests
  on host-shaped fixtures; integration verification in the QEMU VM (the
  single integration tier, ADR 0014).
- [`${USE}`-append assumption wrong on some profile setup] → pinned by the
  QEMU-guest spike (task 1.2) against a real settings snapshot before the
  writer shipped — and the spike disproved the stronger "bare append is
  destructive" assumption (USE ∈ INCREMENTALS, trap 39), which the design no
  longer relies on. Write probes never run on the host, which is a live
  Gentoo system (ADR 0014).
- [`make.conf` corruption is system-wide impact] → refuse-over-guesswork
  policy, atomic writes, gated consolidation with crash-safe backup/verify,
  ADR, and the boundary audit.
- [Consolidation rewrites a twenty-eight-line system-critical `make.conf`] →
  lossless by construction (ordered concatenation, verbatim external
  references, dropped self-references only) plus the refusal rules of
  decision 4; the integration suite proves settings-snapshot equality between
  the original multi-assignment form and the consolidated one (task 2.4).
- [Section comments orphan after consolidation] → accepted trade-off:
  comments are preserved, never deleted; cosmetic cleanup stays with the
  operator.
- [`package.use` loader grammar differs from the keywords loader in small
  ways (slot suffixes, `::repo`, build-id)] → spike task pins the accepted
  forms; the injected-validator pattern localizes any difference.
- [Literal-scan misses variable-expanded flags → redundant appended entries]
  → accepted (idempotent, harmless, explicit); documented in the tool
  description; effective-state check deferred as a possible refinement.
- [Consolidation moves records the operator scattered intentionally] →
  family precedent: exact-atom records consolidate with `consolidated_from`
  provenance; wildcard records are never touched; the result says where
  everything went.

## Migration Plan

No data migration ships with the change. A single-file `package.use` converts
to the directory form on first write through the inherited crash-safe
mechanism (backup until verified, orphan recovery); wildcard lines block the
conversion untouched. Rollback: every edit is an atomic file replacement of
configuration the operator owns; `flag_rm` reverses `flag_on`/`flag_off` and
consolidation provenance (`consolidated_from`) tells the operator what moved
where.

## Open Questions

- ~~The exact atom grammar the `package.use` loader accepts beyond the plain
  and `=pinned` forms (slot suffixes, operator atoms, `::repo`, build-id)~~ —
  **answered by task 1.1(a), trap 36**: slot, repo, operator, and build-id
  forms are accepted; version globs, bare CPVs, bare categories/stars, and
  USE brackets are dropped. The specs' "forms the loader accepts" wording
  covers this; the glob refusal gained an explicit scenario so the divergence
  from the query-conventions atom grammar is visible to clients.
- ~~Whether undocumented USE_EXPAND values need anything beyond prefix
  matching~~ — **answered by task 1.1(b), trap 38**: prefix matching on the
  dash-stripped, case-insensitive name is exactly what the write side needs;
  the read facade's documented-value-precise `_expand_of` is not reusable
  there.
- Whether the global response should also carry the pre-edit `USE` lines —
  an additive response detail, decidable during implementation.