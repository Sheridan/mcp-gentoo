# Design

## Context

See proposal.md — Why. What this design plugs into:

- `portage_read.py` already returns `src_uri` in `VersionInfo` (raw string,
  read via `aux_get`); `portage_files.py` owns vdb CONTENTS parsing;
  `portage_make_conf.py` reads make.conf-style configuration. All Portage
  access is lazy, serialized by `_PORTAGE_LOCK`, and leaves the module
  boundary as frozen dataclasses (ADR 0003, foundation decision 13).
- `file_tools.py` shows the mutation-side patterns: `check_mutation` from
  `path_protection.py` for writes, `guard_during_sync` for tree readers,
  `ToolAnnotations` registration, `asyncio.to_thread` for blocking work.
- `fs_status.py` holds the shared status vocabulary.

Environment evidence (development host, 2026-12-14): Gentoo host —
`emerge` present; **DISTDIR is non-default** (`/storage/ceph/gentoo/distfiles`
per make.conf), so the distfile location must come from the Portage
configuration, never from a hardcoded `/usr/portage/distfiles`. Python 3.14
→ stdlib `tarfile` safe filter (`filter='data'`) available. `zstd` installed
here, but absence must degrade to a status.

## Goals / Non-Goals

**Goals:**

- The source tree of a package browsable through existing filesystem tools
  — this tool writes the files and points at them; it does not re-implement
  listing, reading, or searching.
- Unit-testable without Gentoo or Portage: fabricated archives in a tmp
  scratch root, download step stubbed.
- Zero surprises on disk: every byte lands under the configured scratch
  root or in DISTDIR via Portage.

**Non-Goals:**

- No source browsing API of its own — `list_directory`/`read_file`/
  `search_files` cover it.
- No server-side registry of extractions, no automatic cleanup, no TTL
  sweeper: cleanup is the caller's obligation, reported in the response.
- No USE-conditional SRC_URI evaluation in v1 (see decision 2).
- No package-manager-level integration beyond the download step.

## Decisions

1. **Download via `emerge --fetchonly` subprocess, not the Portage fetch
   API.** The fetch API (`portage.fetch.*`) is internal and was reshuffled
   in the 3.x reorganization that ADR 0001 warns about; published knowledge
   is stale and internal surfaces move. `emerge --fetchonly <atom>` is
   documented CLI that brings mirror selection, Manifest verification, and
   resume for free, and it matches foundation decision 13's split: data
   reads go through the API, operational side effects go through the CLI.
   The invocation gets a configurable timeout, and its stderr tail is
   carried into the failure reason — the same fix pattern the readability
   audit prescribed for `sync_status`. Lock contention surfaces as a
   non-zero exit with Portage's lock message; per spec it is reported, not
   retried. Alternative considered: `portage.fetch.fetcher` directly —
   rejected for the reasons above.

2. **SRC_URI parsing is best-effort at the entry level; USE-conditional
   entries are reported as skipped.** `aux_get` returns the raw SRC_URI
   string; entries gated by USE (`doc? ( … )`) and `mirror://` prefixes
   need handling. **Investigation result (task 1.2, verified against the
   installed Portage 3.x on the Gentoo development host, 2026-12-14):**
   no stable computed-distfiles surface exists — `portage.fetch` does not
   exist as a module, `portdbapi` exposes no `distfiles` aux key, and
   `portage.package.ebuild.fetch.fetch()` is an internal download
   operation that requires a pre-built filename→URIs mapping (so it would
   still need our own SRC_URI parsing, on an internal API). Decision:
   parse bare entries in the tool's own pure code, mark `mirror://`
   entries with their configured repository name when one matches
   (name-level resolution via the repositories facade — full fetch-URL
   resolution is Portage's business, and the DISTDIR filename is what
   every step keys on), and report every USE-gated entry with status
   `skipped` and its condition text — visible, not dropped. Downloads go
   through `emerge --fetchonly` (decision 1), which evaluates the real
   SRC_URI expansion itself.

3. **Layout: one subdirectory per distfile, no top-level stripping.**
   `/tmp/mcp-gentoo/<category>-<package>-<version>/<distfile-stem>/…`
   uniformly. The directory name is the full CPV with its slash
   flattened — the design's `<pf>` shorthand collides when two
   categories carry the same package-version, and a false
   `already_extracted` is a correctness bug, not a style nit; the
   flattened CPV cannot. The common single-tarball case gains one
   nesting level, but the cost is zero — the response names the exact
   path — and the rule stays collision-free when a version ships several
   archives (patches, docs, translations). Alternative considered: strip
   a single common top-level directory for the single-archive case —
   rejected: special-casing one archive count makes the layout
   unpredictable across packages.

4. **Scratch root `/tmp/mcp-gentoo` is the default, configurable.** Rationale
   (project decision): `/tmp` is cleared on reboot, so cache policy is
   free — no LRU, no sweeper, no state. It is outside every protected
   path, so `check_mutation` rules are untouched and later deletion goes
   through the ordinary `delete_path` tool under the human-approval flow.
   Trade-off recorded under Risks: on a tmpfs `/tmp` the extraction
   consumes RAM; the byte cap bounds it and the configurable root lets an
   admin move it to disk.

5. **Safety: stdlib safe filter for tar, hand-rolled guard for zip.**
   `tarfile.extractall(filter='data')` (Python ≥3.12) strips absolute
   paths, refuses links escaping the target, and raises on members it
   cannot sanitize — a raised member becomes `extract_failed` naming the
   member, and partial content stays on disk flagged as partial (never
   silently rolled back — "output hides nothing"). `zipfile` has no
   equivalent filter, so each member path is validated against the target
   root before writing (no `..`, no absolute, no symlink-escape via
   pre-existing links). A distfile's on-disk size is checked against the
   byte cap before unpacking starts.

6. **Version selection: omitted version → all matched versions.** The
   query convention says omitted filters yield the full result set, and
   `list_package_files` already processes every matched version with
   per-CPV tagging. Extraction follows: deterministic order (by version),
   one directory per `<pf>`, per-version entries in the result, global
   byte/file caps bounding the worst case (dozens of versions of python
   would hit the cap and report it — visible, per convention). Alternative
   considered: a `version_required` status listing choices — rejected as
   breaking the convention for convenience; the caps already make the
   heavy case honest.

7. **Annotations: mutating, not destructive, idempotent, open-world.**
   The tool writes to disk (not read-only) but never overwrites or
   deletes existing data (`already_extracted` short-circuits), so
   `destructiveHint=False`; re-running is a no-op that reports the
   existing extraction, so `idempotentHint=True`; the download step
   reaches out to mirrors, so `openWorldHint=True`. The SDK's
   `ToolAnnotations` carries all four hints individually (verified:
   `read_only_hint`, `destructive_hint`, `idempotent_hint`,
   `open_world_hint`), so the fine-grained registration is used rather
   than the project's two-constant shorthand. `guard_during_sync`
   applies — the tool reads tree metadata.

8. **Statuses.** Reuse: `invalid_atom`, `package_not_found`,
   `sync_in_progress`. New: `already_extracted`, `download_failed`,
   `extract_failed`, `unsupported_format`, `missing_dependency` (names the
   tool/package to install — the explicit-dependency principle from
   `fetch_url`), `limits_exceeded`, `skipped` (USE-gated entries), and an
   overall `partial` flag when entries failed.

9. **No ADR.** The scratch-root choice and the download mechanism are
   scope-level decisions with cheap reversal (config key, one subprocess
   call); they are recorded here, in the docs page, and in
   `deployment/config.example.toml`. ADR-worthy would be a change to the
   protection model, which this does not make.

## Risks / Trade-offs

- [`/tmp` may be tmpfs — extractions consume RAM] → Byte cap (default
  512 MiB) bounds a call; `[extraction] root` is configurable so admins
  on tmpfs hosts can point at disk; the docs page states the trade-off.
- [`emerge --fetchonly` inherits Portage's operational surface: locks,
  logs, USE-driven mirror choices] → Timeout + stderr tail in every
  failure reason; contention reported per spec, never retried; the tool
  passes an exact `=cat/pkg-ver` atom, never a widened one.
- [Raw SRC_URI parsing misses portage's USE/mirror evaluation] →
  Investigation task first (decision 2); skipped entries stay visible with
  their condition; the spec covers both outcomes.
- [Partial extraction leaves files behind after a failure] → Flagged as
  partial in the response with what was written; deletion remains the
  caller's explicit, permission-asking action — silent rollback would
  violate "output hides nothing" in the other direction.
- [zip-slip via `zipfile` has no stdlib filter] → Hand-rolled member path
  validation (decision 5) plus unit tests with a crafted zip.
- [Many versions × downloads = network load] → Caps bound disk; the
  deterministic all-versions behavior is the convention; the response
  accounts for every entry so the caller sees what was attempted.
- [Scratch root shared between server instances or users] → Single-daemon
  deployment is the project's model; the directory is created 0700-owned
  by the daemon user; `check_mutation` still gates any later delete.

## Migration Plan

Additive: new module, new `[extraction]` config section (defaults apply
when absent), new README row, new docs page. Rollback: unregister the
tool; the scratch root is disposable by design.

## Open Questions

- ~~Whether the installed Portage exposes computed distfiles~~ — resolved
  by task 1.2: it does not; the best-effort parse stands (decision 2).
- Final default numbers (byte cap, file cap, download timeout) — shipped
  as designed; the spec leaves them configurable.