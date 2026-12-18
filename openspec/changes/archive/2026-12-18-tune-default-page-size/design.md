# Design

## Context

See proposal.md — Why. The state that shapes the approach:

- The default page size is codified in `query-conventions` (「default limit
  512, no hard maximum」) and restated numerically in three per-tool specs
  (`package-files`, `package-history`, `package-removal`).
- In code the value is duplicated, not centralized: 14 modules each define
  `DEFAULT_LIMIT = 512` (tool modules and their portage adapters; `news.py`
  and `package_sets.py` import the constant from the adapter), plus
  `DEFAULT_MAP_LIMIT = 512` in `package_documentation.py`. ~15 handler
  docstrings state 「default 512」 — and docstrings are the tool
  descriptions, so they are also client-facing contract text.
- `query_args.py` already hosts the shared pagination domain (`require_page`,
  the `invalid_page` refusal) — the code's home for pagination conventions.
- The signature default flows into the JSON schema clients see
  (`limit: int = DEFAULT_LIMIT` → schema `default`; pinned by
  `test_server.py:356`).
- Audit measurements on the target host (2026-12-11): ghc
  `list_package_files` ≈ 234 B per entry → ~120 KB page at 512; clang
  `inspect_package` ≈ 33 KB carrying every version.

## Goals / Non-Goals

**Goals:**

- One default page size, 64 entries, consistent across spec, docs, code,
  schemas, tests, and prompts — with the code value having a single anchor.
- The worst-case default page stays well under LLM context pressure
  (ghc ≈ 15 KB, ~4K tokens).

**Non-Goals:**

- No change to the pagination grammar (offset/limit/total, domain,
  `invalid_page`), to `inspect_package`'s contract, or to any tool's
  argument set.
- No byte-budget or cursor pagination (see Decisions).
- No ADR: the value carries no recorded rationale to contradict, and this
  is a parameter tuning, not an environment or architecture decision.

## Decisions

1. **Default value 64** (audit range: 50–100).

   Evidence: at ghc's measured ~234 B per entry, a 64-entry page is ≈ 15 KB
   (~4K tokens) — the worst case stays comfortable; light-entry tools
   (keyword lists, ~40 B per entry) still get a full, useful page (~2.5 KB).
   512 remains reachable as an explicit `limit`, so nothing is lost for
   programmatic callers.

   Alternatives: **100** — ghc page ≈ 23 KB, still fine, fewer round-trips;
   rejected because 64 keeps the worst case further from context pressure
   and the round-trip cost only falls on default-relying full scans, which
   LLM callers do not do (they filter). **Keep 512** — contradicted by the
   audit measurements and the LLM-facing purpose.

2. **Centralize the constant in `query_args.py`** as the single code anchor
   for the convention, mirroring the spec anchor.

   All modules import `DEFAULT_LIMIT` from `query_args`; the 14 local
   definitions and `DEFAULT_MAP_LIMIT` go away (the documentation map's page
   size is the same convention default — one name, not two). `query_args.py`
   is already the home of the shared pagination domain (`require_page`), is
   a leaf module (no import cycles), and imported names remain module
   attributes, so existing `module.DEFAULT_LIMIT` references in tests keep
   resolving.

   Alternative: **update the 15 constants in place** — smaller diff, keeps
   the per-module pattern; rejected because fifteen copies make the next
   tuning a fifteen-file hunt, which is exactly the friction this audit item
   surfaced (the value was consistent, but only by coincidence of copy-paste
   discipline).

3. **Update the three per-tool spec restatements; do not remove them.**

   The numbers in `package-files`, `package-history`, and
   `package-removal` change to 64 in this pass, keeping the specs
   self-contained as they are today.

   Alternative: **drop the numbers and reference query-conventions** —
   removes the drift surface entirely (a future default change would touch
   one spec, not four); rejected for this change as a spec-style cleanup
   that deserves its own change and review. Recorded as a follow-up in
   Risks.

4. **`inspect_package` is out of scope; the gap is real and the fix shape
   is recorded for the follow-up.**

   The audit's inspect measurement is a genuine gap, not an extreme case:
   popular packages (clang, llvm, python, gentoo-sources) carry many
   versions, and the cross-version comparison flow — 「which versions
   exist, which are masked, which keywords are effective」 — has no
   narrowing lever: the spec *mandates* the full report (「without a
   version → every version」, package-inspection), and the per-version
   payload is heavy — 26 fields, including the IUSE/enabled/disabled
   triplet where `available == enabled ∪ disabled` by construction
   (`portage_read.py:719-720`), plus the full architectures list. The
   measured clang response is ~33 KB (~8K tokens). The `version`
   parameter covers only the focused flow (one version ≈ 4 KB); it is no
   lever for the comparison flow.

   Fix shape agreed for the follow-up change: an explicit `fields`
   projection over the version entries — omitted yields every field (so
   「no implicit filtering」 holds and the default stays full), an unknown
   name refuses with a tool-local status (`invalid_field`, per the
   `invalid_kind`/`invalid_payload`/`invalid_profile` precedent), `cpv`
   is always carried as identity, an empty list refuses, and the
   envelope (`status`/`sets`/`reason`) stays complete.

   Alternatives rejected on their merits: **version pagination** — it
   would not reduce the measured case (clang's versions fit any page,
   including the new default of 64), it would force the comparison flow
   — the one flow that needs every version — into N calls, and it would
   require modifying the spec's mandated 「every version」 requirement;
   the cost is per-version weight, not list length. **Dropping the
   derivable `available_use_flags`** — breaks the response contract and
   removes reported data for a marginal gain.

5. **No byte-budget pagination.**

   A size-capped page with a `next_offset` cursor would bound responses
   precisely for variable-size entries — the technically optimal fix for
   the default-page problem. Rejected here as out of proportion with this
   change's scope: it adds a second truncation mechanism alongside
   `limit`, tensions with 「no hard maximum — the response size is the
   caller's choice」, and rewrites the pagination grammar of every tool —
   none of which the default retuning needs. If entry-size variance ever
   becomes a real problem, this is the escalation path.

6. **No configuration key for the default.**

   Callers override per call already; the convention states the response
   size is the caller's choice. A config key would add deployment surface
   for a value that belongs to the convention.

## Risks / Trade-offs

- [Default-relying clients see smaller first pages] → `total` is always
  reported; explicit `limit` is unaffected; the change is visible in the
  spec deltas and in the tool descriptions.
- [Drift surface remains: the number lives in 4 specs, docs, and ~15
  docstrings] → this change updates every occurrence in one pass;
  decision 2 gives the code a single anchor; follow-up (separate change,
  optional): drop the per-tool numeric restatements in favour of a
  query-conventions reference.
- [Full-tree scans at the default need more round-trips] → such scans pass
  an explicit `limit` by nature; LLM callers filter instead of full-scanning.
- [Clients see the schema default change 512 → 64] → intended; pinned by
  `test_server.py:356`, which this change updates.
- [The inspect cross-version flow stays heavy (~33 KB measured) until the
  follow-up change lands] → accepted scope boundary: decision 4 records
  the problem, the agreed fix shape, and the rejected alternatives, so
  the follow-up starts from the analysis instead of re-deriving it.

## Migration Plan

No runtime state, no configuration, no data migration: the change is
constants, specs, docs, tests, and prompts. Rollback is a revert. `make
check` must pass after the last task (per project rules), and the README
tools section is regenerated because the docstrings — the descriptions —
change.