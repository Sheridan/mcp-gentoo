# Tasks

## 1. Shared timestamp helper

- [x] 1.1 Create `src/mcp_gentoo/timestamps.py` with one renderer that formats an epoch as host-local ISO-8601 with a UTC offset at second precision — `datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="seconds")` — accepting `float | None` and returning `None` for `None`, plus an optional `tz: tzinfo | None = None` seam (when given, render via `datetime.fromtimestamp(epoch, tz)`). Verification: new hermetic `tests/unit/test_timestamps.py` passes under `make test-unit` — a fixed `ZoneInfo("Europe/Moscow")` yields a `+03:00` suffix, a `timezone.utc` zone yields `+00:00`, `None` yields `None`, and no output ends in `Z`; `make typecheck` clean.

## 2. package-history — rendering, window echo, and input parsing

- [x] 2.1 Route `package_history._iso` (entry `time` and the `window` bound echo) through the shared helper so both render host-local+offset; update the two handlers' `since`/`until` Args docstrings and `_parse_iso_bound` docstring to the host-local convention while keeping each handler's first sentence verbatim (README summaries stay). `_now_epoch` stays epoch-based (relative `last`, timezone-agnostic). Verification: `make test-unit` and the package-history integration tests pass with rendering assertions expecting a `+HH:MM` offset rather than `Z`.
- [x] 2.2 Flip `_parse_iso_bound` to interpret a naive `since`/`until` and a date-only value as host-local (replace `moment.replace(tzinfo=UTC)` with `moment.astimezone()`); update the `invalid_time` reason string and accepted-grammar text from "read as UTC / midnight UTC" to "read as host-local / host-local midnight", and drop the UTC qualifier from the expressible-range reason. Verification: unit tests cover naive input filtering against the host-local interpretation, date-only = host-local midnight, and an explicit offset or `Z` still honored as the instant it states — `make test-unit` passes.
- [x] 2.3 Update `docs/package-history.md`: the `since`/`until` argument table (naive → host-local, date-only → host-local midnight), the `time` and `window` response tables (host-local+offset), and the `invalid_time` wording. Verification: `make doc` builds and the page renders the updated tables and links.

## 3. package-inspection — installed_at rendering

- [x] 3.1 Route `portage_read._iso_utc` through the shared helper so `installed_at` renders host-local+offset, keeping the empty-record → `None` guard and the corruption-propagates behavior. Verification: `make test-unit` and `tests/integration/test_package_inspection.py` pass — update the build-time assertion (currently `%Y-%m-%dT%H:%M:%SZ`) to expect a `+HH:MM` offset; `make check` clean for the touched modules.
- [x] 3.2 Update `docs/package-inspection.md`: describe `installed_at` as a host-local ISO-8601 timestamp with its UTC offset. Verification: `make doc` builds.

## 4. Package run & diagnostic renderers

- [x] 4.1 Replace the local `_iso` UTC renderers in `package_install.py`, `package_uninstall.py`, `package_depclean.py`, and `package_build_diagnostics.py` with the shared helper (delete the per-module copies). Verification: `make test-unit` and the install/uninstall/depclean/build-diagnostics integration tests pass; `grep -rn "tz=UTC" src/` no longer matches these four modules; `make check` clean.

## 5. filesystem-tools & repositories renderers

- [x] 5.1 Route `file_tools`' `modified` (`datetime.fromtimestamp(st_mtime, UTC).isoformat()`) and `repositories`' two timestamp parsers (`_parse_timestamp_chk`, `_parse_timestamp_x` — `.astimezone(UTC)` → host-local) through host-local rendering. Verification: the filesystem-tools and repositories tests pass with offset-format assertions; scan `docs/filesystem-tools.md` and the repositories docs page for stale "UTC" wording and update any found; `make check` clean.

## 6. url-fetch — fetched_at and cache age

- [x] 6.1 Flip `url_fetch`'s `fetched_at` rendering to host-local+offset and confirm `_age_seconds` stays correct — `fromisoformat` of an offset-bearing string returns an aware datetime, so `datetime.now(UTC) - fetched` remains valid (optionally switch to `datetime.now().astimezone()` for symmetry; same instant). Verification: url-fetch tests pass, including a unit test that cache freshness/age still resolves with an offset-bearing `fetched_at`; `make check` clean.
- [x] 6.2 Update `docs/url-fetch.md`: `fetched_at` is a host-local ISO-8601 value with its UTC offset. Verification: `make doc` builds.

## 7. Convention record

- [x] 7.1 Add a short numbered ADR in `docs/adr/` (next free number) — "Timestamps are host-local with offset": every reported timestamp renders in the host system timezone with an explicit UTC offset; naive `since`/`until` and date-only input are host-local; persistent storage stays epoch; a naive input landing in a DST fold/gap resolves through the system timezone. Verification: the ADR file exists with the next number and `make doc` builds.
- [x] 7.2 Update the timestamp note in `todo-tmp.md` (the `installed_at ISO-8601 UTC` line) to host-local+offset. Verification: `grep -n "ISO-8601 UTC" todo-tmp.md` returns no convention line.

## 8. Prompt & response-contract review

- [x] 8.1 Review `tests/prompts/` (group files and `read-only.md`) for stale timestamp-format wording — responses now render host-local+offset (not `Z`/UTC) and `since`/`until` input is host-local; update any prompt text or Covers blocks that assert the old convention. This change alters a tool's response contract and arguments, so the review is warranted even though no tool is added, renamed, or removed. Verification: `uv run pytest tests/unit/test_prompt_coverage.py` passes and `grep` finds no prompt text asserting the old UTC/`Z` format.

## 9. Integration gate

- [x] 9.1 Run the full check after all prior tasks. Verification: `make check` (lint, format, typecheck, unit, integration) passes with zero failures.

## Workflow follow-up

- Archive the change once the project's review requirements are satisfied; archiving syncs the delta specs into `openspec/specs/`.
- The `commit-and-push` lifecycle action then commits and pushes the archived change and its synced specs.