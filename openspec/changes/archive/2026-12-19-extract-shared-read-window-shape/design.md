# Design

## Context

See proposal.md — Why. The current state that shapes the approach:

- `text_modes.py` owns the in-memory contract: `slice_text` (the mode
  slicing), `truncate_lines` (the per-line cap), and the
  `HEAD_TAIL_LINES` bridge (`resolve_head_tail_lines`). Its docstring
  names it the shared home for every in-memory consumer.
- `query_args.py` owns the argument domains: `require_read_window`
  returns `(INVALID_CHUNK, reason) | None` — a return, never an
  exception — and its docstring states the convention: "the calling
  handler shapes it into its own response convention".
- The envelope seed is restated five times: `url_fetch._base_shape`; the
  `handle_read_package_documentation` shape and `_read_doc_sync`'s `base`
  (the same file, two copies — the worker needs its own because the
  refusal branches `not_found`/`is_binary`/… must carry every key); and
  `session_history`'s inline shape, which omits `line_truncated` and
  re-implements the slicing `slice_text` already owns.
- The bare `invalid_chunk` refusal — `{"status", "reason"}` with no shape
  keys — is the existing, test-pinned behaviour of all four read-window
  handlers (`file_tools` included).
- `file_tools.read_file` keeps a streaming implementation under scan caps
  and must not be re-plumbed through an in-memory helper (issue
  constraint; `text_modes.py`'s docstring says the same).

Constraints: unit tests stay independent of Gentoo and Portage (project
rule); the "every key present for every status" contract holds; no new
config keys — the default line count and the truncation cap are the
existing `[read_limits]` values (ADR 0033).

## Goals / Non-Goals

**Goals:**

- One home for the mode-fragment envelope seed and one home for the
  default-limit + domain-check preamble, so a contract fix lands once.
- `get_session_comment` slices through `slice_text` and reports exactly
  what `read_file` reports — the knowledge-transfer property the contract
  exists for.
- Zero observable change for `fetch_url` and `read_package_documentation`
  (same keys, same values).

**Non-Goals:**

- No change to `file_tools.read_file` — its streaming shape and preamble
  copies stay (issue constraint); adopting the helpers there is possible
  future work, not this change.
- No spec changes (`skip_specs: true`), no tool surface changes, no new
  config keys, no ADR (decision 6 explains why none is load-bearing).

## Decisions

1. **Both helpers live in `text_modes.py`; `mode_shape(mode)` seeds the
   fragment keys only — no `mode` echo.** The issue places the helper in
   the contract's stated home. Excluding the `mode` echo preserves every
   handler's current JSON key order: each handler keeps its identity keys
   and `mode` where they are and merges the fragment in place.
   *Alternatives considered:* (a) include `mode` in the seed — would move
   `package_documentation`'s `format`/`compressed`/`converter`/`size_bytes`
   keys after the fragment for zero benefit; (b) put the preamble in
   `query_args` — it would need `resolve_head_tail_lines` from
   `text_modes`, inverting the dependency the issue drew; `query_args`
   stays the domain-check owner and `text_modes` imports it, one
   direction, no cycle (`query_args` imports nothing from the project).

2. **`resolve_read_window(mode, lines, start_line)` returns
   `(lines, refusal | None)` — the resolved count plus the rejection.**
   Mirrors the `query_args` return-not-raise convention: no exception
   surface grows where a return suffices, and the handler keeps shaping
   the bare `{"status", "reason"}` refusal itself — `invalid_chunk` stays
   shapeless exactly as today.
   *Alternative considered:* a single helper returning the whole
   envelope plus the refusal — bundles the handler-specific keys it does
   not own and forces one response shape where three differ.

3. **`session_history` aligns fully on `slice_text`** — the behaviour
   change, enumerated in the proposal. Evidence it is drift, not intent:
   the handler docstring already promises "the ``read_file`` content
   conventions, so a comment reads exactly like the files the host
   carries"; the session-history spec already says "the read tool's
   content modes"; and `read_file`'s tests pin the aligned semantics
   (`first_line == start_line` past the end, `lines_returned is None` in
   full mode, `line_truncated` flag with the cap).
   *Alternatives considered:* (a) share the envelope seed but keep the
   inline slicing — the seeded `line_truncated: false` would be a lie
   (no truncation ever runs) and the flag would diverge from the
   contract; (b) exclude `session_history` — the scope drops below the
   issue's explicit affected-modules list; (c) give `slice_text` a
   truncation toggle — a parameter serving zero consumers beyond
   preserving the drift.

4. **`package_documentation` gets one private `_reader_shape(path, mode)`
   consumed by both the handler and `_read_doc_sync`.** The two copies in
   one file are the same dict; the helper is parameterised by `path`
   because the handler seeds the raw argument (the `invalid_path` refusal
   carries the shape) while the worker seeds the validated target.
   *Alternative considered:* pass the handler's shape into `_read_doc_sync`
   — couples the worker function to handler state across the thread
   boundary for no gain.

5. **Test strategy follows the house pattern.** New-helper unit tests
   land in `test_text_modes.py` (pure, host-runnable, no Gentoo); the
   alignment deltas land in `test_session_history.py` (full-mode
   `lines_returned`, a long-line truncation case using the existing
   cap-bridge monkeypatch pattern); `test_url_fetch.py` and
   `test_package_documentation.py` are the regression gate and must pass
   with zero edits. The QEMU tier runs because runtime code is touched
   (precedent: issues #1 and #9).

6. **No ADR.** Reversible code organisation inside an existing module:
   no new boundary, no Portage surface, no environment constraint, no
   config key — the same rationale `extract-shared-contents-parser`
   recorded. The decisions live here and in the `text_modes.py`
   docstrings.

## Risks / Trade-offs

- [Comment readers lose the full-mode line count] → intentional: the
  contract converges on `read_file`'s semantics (`null`), which the
  tool's own description already promised; the key-presence contract
  holds (`line_truncated` is added to every status, never removed).
- [Key-order shift in `fetch_url` range responses] → JSON object key
  order carries no meaning; the key-set test is a subset assertion and
  passes.
- [`resolve_read_window` hides two calls behind one name] → its docstring
  names both halves; `require_read_window` stays public for callers that
  need the domain check on its own (and `read_file` keeps its own
  order: path validation before the window check).
- [The alignment surfaces a latent bug class in long comment lines] →
  that is the fix: lines over the cap now truncate with the flag instead
  of passing through whole, matching every other reader.
- [QEMU tier cost] → accepted; the runtime behaviour of a served tool
  changed, and the precedent (issues #1, #9) ran the tier.

## Migration Plan

Not applicable — no deployment or data. The change lands on the work
branch through the normal PR flow (docs/git-workflow.md); rollback is a
revert.
