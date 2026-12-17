# Design

## Context

See proposal.md — Why. The current state that shapes the approach: reported
timestamps are rendered in roughly nine places — five per-module `_iso` copies
(`package_history`, `package_install`, `package_uninstall`,
`package_depclean`, `package_build_diagnostics`), `portage_read._iso_utc`, and
inline `datetime.fromtimestamp(..., UTC)` in `file_tools`, `repositories` (two
timestamp parsers), and `url_fetch` — all producing ISO-8601 UTC. Only
`session_journal` already renders host-local (`datetime.fromtimestamp(...).
astimezone()`), and it is the precedent for "local". Persistent storage is
epoch everywhere (vdb `BUILD_TIME`, emerge-log epoch prefixes, session-journal
microseconds). The project is not deployed.

## Goals / Non-Goals

**Goals:**

- Render every reported timestamp as host-local ISO-8601 with an explicit UTC
  offset.
- Consolidate the ~9 renderers into one shared helper so the convention has a
  single source of truth.
- Flip `package_history` time-window input parsing to host-local, mirroring the
  output convention.
- Record the global convention in a new short ADR.

**Non-Goals:**

- No data migration — persistent storage stays epoch.
- No change to `session-history` (already host-local).
- No configurable timezone — "local" is the host system timezone only.
- No change to `last` semantics (relative `now − duration`, timezone-agnostic).
- No format pin added to specs that do not already pin it (`repositories`,
  `package-build-diagnostics`, `filesystem-tools`) — the ADR and the docs pages
  carry the convention for those.

## Decisions

### 1. One shared helper; host-local, offset, second precision

Introduce `src/mcp_gentoo/timestamps.py` with a single renderer that turns an
epoch into `2026-12-17T14:30:00+03:00` — `datetime.fromtimestamp(epoch).
astimezone().isoformat(timespec="seconds")`, mirroring
`session_journal.local_time_str`. Route every renderer through it. It accepts
`float | None` and returns `None` for `None`, preserving the existing
optional-epoch contract; callers keep their own empty-string guards (e.g.
`portage_read._iso_utc`).

- *Why second precision:* matches the current `_iso` (`%Y-%m-%dT%H:%M:%SZ`)
  and `session_journal` (`timespec="seconds"`); no consumer needs microseconds.
- *Alternatives:* edit each of the nine copies in place (rejected — perpetuates
  duplication and drift); reuse `session_journal.local_time_str` directly
  (rejected — it takes epoch *microseconds* and lives in a journal-specific
  module; a neutral home suits a cross-cutting convention).

### 2. Hermetic test seam through an optional `tz`

The helper takes an optional `tz: tzinfo | None = None`. Production omits it
(system-local via `astimezone()`); unit tests inject a fixed `ZoneInfo` so they
stay deterministic and independent of the host timezone (design rule: unit
tests independent of Gentoo and Portage). This mirrors the project's existing
frozen-clock seams (`package_history._now_epoch`, `session_journal._now_us`).

- *Alternative:* manipulate global `TZ` / `time.tzset()` in tests (rejected —
  global state, flaky across the suite).

### 3. "Local" = host system timezone, no config key

Resolve through `datetime.astimezone()`, the same call `session_journal` uses.
No `[time]` configuration key.

- *Why:* the maintainer confirmed the host system timezone, and the daemon
  reports on the host it runs on, so a separate timezone knob adds operational
  surface for no benefit.
- *Alternative:* a configurable timezone key (rejected as over-engineering for a
  single-host daemon).

### 4. Time-window input mirror: naive → host-local; explicit offset/`Z` still honored

`_parse_iso_bound` replaces `moment.replace(tzinfo=UTC)` with
`moment.astimezone()` (Python treats a naive datetime as system-local). The
`invalid_time` reason string, the accepted-grammar text, and the docstrings flip
from "read as UTC / midnight UTC" to "read as host-local / host-local midnight";
the expressible-range wording drops the UTC qualifier.

- *Why:* the coherent mirror of the output convention. The archived
  `add-history-time-filter` design explicitly flagged the "naive-as-UTC
  surprises a client meaning host-local time" risk; with the convention now
  local, naive-as-local is the consistent choice.
- *Alternative:* keep naive → UTC for input while rendering local (rejected —
  incoherent: filtering a local timeline with UTC-interpreted bounds).

### 5. DST edge for naive input resolves through the system timezone; no special case

A naive timestamp that lands in a fall-back fold or a spring-forward gap is
resolved by `astimezone()` under the host's rules — the same class of ambiguity
session ids already carry. Recorded as an accepted edge in the ADR.

- *Alternative:* refuse an ambiguous naive bound with `invalid_time` (rejected —
  too strict for the lenient-input convention).

### 6. Storage stays epoch; `url_fetch` age arithmetic stays aware

No migration. `url_fetch`'s in-memory `fetched_at` string flips to local+offset;
`_age_seconds` keeps working because `fromisoformat` of an offset-bearing string
returns an aware datetime, so `datetime.now(UTC) - fetched` remains valid
(optionally switch to `datetime.now().astimezone()` for symmetry — same instant).

- *Why:* epoch is the correct internal representation; changing it is a
  migration with no upside.

### 7. The ADR is the canonical home for the convention

Add a short numbered ADR — "Timestamps are host-local with offset" — covering
every family, including `repositories`, `package-build-diagnostics`, and
`filesystem-tools` whose specs do not pin the format, plus storage-stays-epoch
and naive-input-is-host-local. Per the config rules, conventions live in
docs/ADRs, not specs; the three specs that already pinned UTC are updated to
local+offset.

## Risks / Trade-offs

- **[Local wall clock is ambiguous in a DST fall-back / nonexistent in a
  spring-forward]** → the offset in the output makes each rendered instant
  unique; a naive *input* edge resolves through the host timezone (Decision 5).
  The same accepted class as session ids.
- **[A client coded against `Z` breaks]** → not deployed; the maintainer
  confirmed no live consumer. Clean pre-release switch, rollback is a clean
  revert.
- **[The shared helper becomes a single point of formatting]** → mitigated by
  hermetic unit tests injecting a fixed timezone (Decision 2) plus integration
  coverage of real rendering.
- **[Specs that do not pin the format leave the convention invisible to a spec
  reader]** → the ADR and updated docs pages carry it; a pre-existing gap, not
  introduced here.

## Migration Plan

None — the project is not deployed. No data migration (storage stays epoch).
Rollback is a clean revert of the rendering and parsing changes.