# Design

## Context

See proposal.md — Why. The current state that shapes the approach
(`src/mcp_gentoo/package_history.py`):

- Both handlers share one argument grammar (`package`, `offset`, `limit`)
  and one response pipeline: `_scan` parses the whole log into `_Entry`
  records (epoch seconds from the line prefix), `_response` filters by the
  atom matcher, sorts newest-first, and pages. A window predicate slots
  into the same filter step — no scan change.
- `_require_page` establishes the project's misuse rule: arguments outside
  the accepted domain are rejected with a reason, never silently corrected.
- `_matcher_for` establishes the refusal-pair pattern: a validator check
  plus a parse step, both reporting one status (`invalid_atom`) with a
  reason.
- Responses render every timestamp as ISO-8601 UTC (`_iso`); entries
  therefore round-trip: a client can pass an entry's `time` back as a
  bound.
- Unit tests isolate the log via monkeypatched
  `portage_read.get_emerge_log_dir` and stub the atom facade — the new
  parsing is pure stdlib over fixture entries, so it stays Portage-free
  under the same seam (config rules: unit tests independent of Gentoo and
  Portage).

No time parameter exists anywhere in the project today (verified: news,
session listing, depclean status) — this is the first, and the grammar is
scoped to `package-history` rather than promoted to query-conventions.

## Goals / Non-Goals

**Goals:**

- Server-side time-window filtering for both history tools: an absolute
  window (`since`/`until`) and a relative one (`last`, resolved against
  the moment of the call).
- One honest, specifiable grammar per parameter, with explicit refusals in
  the project's `invalid_*` vocabulary.
- An additive response change: the resolved window is echoed; no existing
  key changes meaning.

**Non-Goals:**

- Time filters for other tools (news `posted`, depclean status, session
  listing) — no second consumer exists yet.
- Log rotation or multi-file queries — current-file-only stays.
- Scan-performance work — the full-log pass is already sub-second on the
  reference host's 13.7 MB log.
- A new shared convention in query-conventions — promotion happens when a
  second capability actually needs the grammar.

## Decisions

1. **Parameter shape: `since` + `until` (ISO-8601) plus `last` (duration
   string).** The requirement has two lenses — "period X to Y" and "last X
   (to now)" — and only this pair of shapes covers both with the server,
   not the client, computing "now". Names follow journalctl's
   `--since`/`--until`, the closest Linux analogue. Alternatives considered:
   `since`/`until` only (the "last X" requirement lands on the LLM client,
   which does error-prone date arithmetic and drifts from the host's
   "now"); `last_days` integers (one parameter per unit, and "last 3 hours"
   inexpressible); a dual-grammar parameter accepting ISO *or* a duration
   (journalctl-style `--since "-2h"` — ambiguous to specify and to parse
   honestly).

2. **ISO-8601 for `since`/`until`, not epoch integers.** The response's
   `time` field is ISO-8601 UTC, so bounds and entries share one grammar
   and round-trip. Epoch would sit closer to the log's internals but force
   every caller to convert, and mix two timestamp representations in one
   contract. Python ≥ 3.12 (verified in `pyproject.toml`) parses the `Z`
   suffix and offsets natively via `datetime.fromisoformat` — stdlib only,
   no new dependency.

3. **Timezone leniency on input, strictness on output.** A timestamp with
   an offset is honored; a naive one is interpreted as UTC; a date-only
   value means midnight UTC of that day. The output side stays ISO-8601
   UTC exactly as today. Evidence: `fromisoformat` returns naive
   datetimes for naive and date-only input, and the project's timestamp
   convention is UTC throughout. Alternative: require an explicit `Z` or
   offset — it would reject harmless client variation (a bare date is a
   natural LLM answer to "since December 1st") for no honesty gain, since
   the interpretation is stated in the spec and docs.

4. **`last` grammar: a positive integer plus a lowercase unit suffix —
   `s`, `m`, `h`, `d`.** Covers "last hour" through "last week"
   (`7d`); months are deliberately absent (their length is ambiguous) and
   weeks are sugar for `7d`. Strictly: no whitespace, lowercase only, no
   fractions — anything else is `invalid_time` with a reason naming the
   grammar, per the project's reject-don't-smooth rule (`_require_page`,
   `invalid_atom`). Alternatives considered: ISO 8601 durations (`PT36H` —
   verbose, and `P1M` vs `PT1M` is a live ambiguity); days-only integers
   (coarse); fractional values (parser complexity for no real query).

5. **Combination rules: `last` supplies the lower bound, `until` the
   upper, and `since` + `last` together is refused.** `last` is defined as
   shorthand for `since = now − last`, so combining it with an explicit
   `since` is a caller contradiction — refused with `invalid_time` rather
   than resolved by a silent winner. `last` + `until` is coherent (a window
   ending before a known past bound) and allowed.

6. **Inclusive bounds on both ends.** `since <= entry time <= until`.
   Entries are second-grained, and inclusivity matches the naive reading of
   "history of this day/period"; the date-only `until` consequence (midnight
   at the day's start — the day itself excluded) is documented rather than
   special-cased. Alternative: half-open `[since, until)` — it trades one
   surprise for another ("up to and including T" becomes awkward) without
   removing the date-only subtlety.

7. **One status, `invalid_time`, for every window refusal**: unparseable
   `since`/`until`, malformed `last`, `since` after `until`, the
   `since`+`last` conflict, and a resolved bound outside the range
   expressible as ISO-8601 UTC — each with its own reason string. Evidence:
   `invalid_atom` already covers two distinct refusal causes in one status;
   the reason carries the detail. The fifth cause exists because the
   grammar sets no ceiling: `last`'s integer is unbounded, and the offsets
   `since`/`until` carry can resolve a bound past datetime's ends (years
   1..9999 UTC) — letting the response echo crash would trade the refusal
   contract for an opaque tool error, so the unrenderable bound is refused
   like every other argument the tools cannot honor. Alternatives:
   per-cause statuses (vocabulary bloat for one capability) or a
   `ValueError`-style tool error (the project reports argument misuse as a
   status with a reason, not an exception, so clients and tours can
   exercise it).

8. **The response echoes the resolved window** as `window: {since, until}`
   (ISO-8601 UTC strings, `null` for an unbounded side), present on every
   `ok` response. For `last`, the echoed `since` is the actual cut — "now"
   as of the call becomes visible fact, per query-conventions' "tool output
   hides nothing". Alternative: echo the parameters as passed — the client
   could not tell which timestamps a `last: 7d` query actually applied.

9. **The window applies after the scan, before the sort and pagination;
   `total` counts in-window entries.** The existing `total` contract is
   "all matching entries" — matching now includes the window predicate, so
   the semantics extend without redefinition, and paging stability
   (deterministic tie order) is untouched. Membership follows the entry's
   own recorded time, so a failed install whose start precedes the window
   is not reported — attributing it by some completion-in-window rule
   would invent semantics the log does not carry; this limit is documented.

10. **The requirement lives in `package-history`, not
    query-conventions.** Only these two tools filter by time (verified);
    promoting the grammar to the shared conventions spec now would freeze
    it without a second consumer. When one appears (news `posted` dates
    are the likely candidate), the promotion is a small spec move.

## Risks / Trade-offs

- [A date-only `until` excludes that day — a client may expect the whole
  day] → Documented in `docs/package-history.md` and the handler
  docstring; the spec pins midnight-UTC semantics; callers wanting a full
  day pass the next day's bound.
- [`last` resolves at call time, so two identical calls can differ] →
  Snapshot semantics already exist ("each call reflects the log as of that
  call"); the echoed `window` makes the resolved cut visible, so a client
  can see exactly what it got.
- [Clients pass epochs, "7 days", or `PT7D` instead of the grammar] →
  `invalid_time` with a reason naming the accepted grammar turns the
  mistake into a learnable error, per the project's refusal style.
- [The additive `window` key breaks a client that asserts exact response
  dicts] → The key is additive and every existing key keeps its meaning;
  the unit suite's shape assertions are updated in the same change.
- [Naive-input-as-UTC surprises a client meaning host-local time] → The
  interpretation is stated in the spec, the docstring, and the docs page;
  responses are and remain UTC, so the convention is one-directional and
  visible.

## Migration Plan

None needed: the parameters are optional and default to "no bound", so
every existing call behaves exactly as before; the response change is one
additive key. Rollback is a revert of `package_history.py` and the docs —
no state, no migration, no configuration.