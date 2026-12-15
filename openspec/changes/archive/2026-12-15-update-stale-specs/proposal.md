# Proposal

## Why

The same 2026-12-15 consistency audit that produced `fix-spec-code-drift`
found the mirror-image drift: fourteen places where the code intentionally
moved first — each decision documented in a docstring, an ADR, or a pinning
test — and the spec text never caught up. Specs are the durable contract
future changes are written against, so stale requirements mislead: two of
them even contradict themselves internally (package-removal's journal
finalization is both "observed through `uninstall_status`" and "strictly
read-only"), and the manual prompt set already expects behavior the specs
describe but the old code refused. The owner has ruled on every direction
here: the specs converge onto the documented code behavior.

## What Changes

Spec-text updates only — no code changes in this change (the companion
`fix-spec-code-drift` owns those):

- **package-sets**: `create_set` grammar gains the three rules the code
  enforces (leading `.`, trailing `~`, trailing `.metadata` — the usersets
  loader skips those names, so a created set is always listed); write tools
  gain the session-journal/`no_active_session` requirement the license spec
  already carries; `get_set`'s `sync_in_progress` refusal is documented.
- **package-keywords**: `remove_keywords`' `not_found` covers the second
  case the code reports (records exist but carry none of the requested
  tokens); the session-journal requirement is added.
- **package-masking**: the session-journal requirement is added.
- **package-license**: the consolidation clause "wildcard records SHALL
  never be merged or moved" is clarified — wildcard atoms are first-class
  targets in this family and may be consolidated/migrated when they are the
  targeted atom or a migration splits them.
- **package-use-flags**: the position-dependent-reference refusal drops
  "or after" — the code, its docstring, and ADR 0017 all say "between" the
  `USE` assignments; a reference assigned after the last `USE` line is
  position-independent.
- **use-flags**: the `expand` membership report says "documented value" of
  a USE_EXPAND variable, matching the read facade's precision.
- **repositories**: add-by-URL documents the probe carve-out — sync types
  without a probe implementation (anything other than git and rsync) are
  accepted on the tool check alone (archived design decision 11).
- **portage-compat**: the "verification never crashes" requirement gains
  the ADR 0023 carve-out — a host-configuration error that stops the
  settings probe skips the settings tier with a warning instead of
  recording a discrepancy.
- **host-information**: the storage server address is specified for NFS and
  CIFS mounts (the scenarios already say so; the requirement text did not);
  the DMI scope is pinned to the record types the code reports
  (0, 1, 2, 16, 17), including the empty-in-scope outcome.
- **toolchains**: the `unsupported` status (php — recognized, deliberately
  unmodelled state) gains a requirement: listing shape, no suggested
  package, activation refusal, and its distinction from
  unavailable-for-activation.
- **package-source-extraction**: the scratch layout is the flattened CPV
  `<category>-<package>-<version>`, not `<pf>` — the code, descriptor, and
  tests agree; only the spec line was stale.
- **package-documentation**: the map MAY embed maintainer identities
  (emails from metadata.xml) in a source entry's detail; the no-inlining
  rule stays for document text (owner decision).
- **session-history**: `list_sessions` states gain the fourth value
  `unreadable`; the "unfinished records are finalized exactly once"
  requirement describes both real mechanisms — the worker finalizes when
  the run ends (installation, uninstallation), observation finalizes where
  the worker does not (repository syncs) — and status tools never write.
- **filesystem-tools**: the search name pattern matches each entry's full
  path (the code documents this as intentional), not just the basename.
- **package-removal**: the journal record is finalized by the uninstall
  runner when the run ends, regardless of polling; `uninstall_status`
  stays strictly read-only — removing the internal contradiction.
- **README**: the under-development status block (lines 5-12) drops the
  stale "removing packages ... not implemented yet" claim — the `uninstall_*`
  tools are in the registry; dependency cleaning (depclean) remains the
  only unlanded piece, and the block is rewritten or removed per its own
  rule.

Out of scope (audit items left open, low confidence or awaiting the owner):
news relevance of invalid items, un-instrumented defensive getattr sites,
malformed `CONTENTS` surfacing, the portage-environment "three sources"
scenario wording, repeated `--jobs` tokens, merge-plan prefixes outside
`[a-z]+`, the "no output tails" vs reason-text contradiction, `MISSING`
entries in the uninstall journal snapshot, the uninstall failure-class
vocabulary, Origin "same local address" wording, and session-gate refusals
in the mutation audit log.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `package-sets`: create_set name grammar extended; session-journal and
  sync-guard requirements added.
- `package-keywords`: `not_found` second case; session-journal requirement.
- `package-masking`: session-journal requirement.
- `package-license`: wildcard consolidation/migration clause clarified.
- `package-use-flags`: position-dependent refusal narrowed to "between".
- `use-flags`: `expand` report qualified to documented values.
- `repositories`: add-by-URL probe carve-out for unprobeable sync types.
- `portage-compat`: host-configuration settings-probe carve-out.
- `host-information`: NFS/CIFS server scope; DMI record-type scope.
- `toolchains`: `unsupported` status requirement added.
- `package-source-extraction`: scratch layout is the flattened CPV.
- `package-documentation`: maintainer identities may be embedded.
- `session-history`: `unreadable` state; finalization mechanisms described.
- `filesystem-tools`: search name pattern matches full paths.
- `package-removal`: runner-side journal finalization; read-only status.

## Impact

- Artifacts: 15 delta spec files under this change's `specs/`; on archive
  they sync into `openspec/specs/`.
- Docs: the capability pages mirror several changed contracts ("by name" in
  `docs/filesystem-tools.md`, `<pf>` in `docs/package-source-extraction.md`,
  and siblings) — tasks align them.
- README: status block rewrite (not the tools catalog — no tool changes).
- Prompts: contract-description review of the affected group files
  (per `openspec/config.yaml` rules.tasks).
- No code, no tests' behavior, no config, no conventions touched; the
  companion change owns the code side.