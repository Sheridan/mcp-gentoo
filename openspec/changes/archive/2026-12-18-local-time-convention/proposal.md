# Proposal

## Why

The project renders every reported timestamp as ISO-8601 UTC ("the project's
timestamp convention"), while the `session-history` capability already renders
local time with an offset — so the codebase carries two conflicting time
conventions. The maintainer has decided that **all** timestamps should be
host-local with an explicit timezone offset, matching the session-history
precedent, so a human reading any tool response sees the host's own clock. The
project is not deployed, so this is a clean pre-release switch with no data
migration and no backward-compatibility burden.

## What Changes

- **BREAKING** Every reported timestamp switches from ISO-8601 UTC (`...Z`) to
  host-local time with an explicit offset (`2026-12-17T14:30:00+03:00`). Safe
  because the project is not deployed — no live client depends on the `Z` form.
- **BREAKING** `package_history` time-window input: a naive `since`/`until` and
  a date-only value are interpreted as **host-local** time (were UTC / midnight
  UTC); an explicit offset or `Z` is still honored as the instant it states.
- Consolidate the ~9 duplicated renderers (five per-module `_iso` copies,
  `portage_read._iso_utc`, inline `datetime.fromtimestamp(..., UTC)` in
  `file_tools`, `repositories`, `url_fetch`) into one shared host-local helper.
- Persistent storage is unchanged — vdb `BUILD_TIME`, emerge-log epochs, and
  session-journal microseconds all stay epoch; only rendering and input parsing
  change.
- Record the global convention in a new short ADR (the canonical home for a
  cross-cutting convention); update the three specs that pin the format.

This change introduces spec-level behavior (three modified capabilities); it is
not pure tooling, so `skip_specs` does not apply.

## Capabilities

### New Capabilities

- None. The global convention is recorded in an ADR, not a new spec capability;
  this change modifies the timestamp requirements of existing capabilities.

### Modified Capabilities

- `package-history`: reported `time` and `window` bounds switch from ISO-8601
  UTC to host-local with offset; `since`/`until` naive and date-only input is
  interpreted as host-local (were UTC / midnight UTC); the `invalid_time`
  grammar and range wording follow the local+offset convention.
- `package-inspection`: `installed_at` (build time) switches from ISO-8601 UTC
  to host-local with offset.
- `url-fetch`: `fetched_at` switches from ISO-8601 UTC to host-local with
  offset.

## Impact

- **Code (rendering)**: `package_history`, `package_install`,
  `package_uninstall`, `package_depclean`, `package_build_diagnostics` (five
  `_iso` copies), `portage_read._iso_utc`, `file_tools` (`modified`),
  `repositories` (`last_sync`, two timestamp parsers), `url_fetch`
  (`fetched_at`) — routed through one shared host-local helper.
  `url_fetch._age_seconds` stays correct (aware-datetime arithmetic).
- **Code (input parsing)**: `package_history._parse_iso_bound` (naive →
  host-local), its `invalid_time` reason string, and the affected docstrings.
- **Specs**: `package-history`, `package-inspection`, `url-fetch` (the three
  that pin "ISO-8601 UTC"). `repositories`, `package-build-diagnostics`, and
  `filesystem-tools` mention time fields but do not pin the format, so their
  requirements are unchanged — code, tests, and docs only.
- **Docs**: `package-history.md`, `package-inspection.md`, `url-fetch.md`; a
  new ADR under `docs/adr/`; the timestamp note in `todo-tmp.md`.
- **Tests**: fixtures asserting `...Z` / UTC rendering (e.g.
  `test_package_inspection.py`) and the naive-input-as-UTC window tests.
- **Convention affected**: the project's timestamp rendering convention. This
  change does not touch logging, Portage access, packaging, deployment, or
  secrets.
- **Environment constraints (verified, not assumed)**: "local" resolves through
  the host system timezone via `datetime.astimezone()` — the same precedent
  `session_journal` already uses; persistent storage is epoch-based everywhere;
  the project is not deployed (confirmed with the maintainer), so there is no
  data migration and no compatibility shim.