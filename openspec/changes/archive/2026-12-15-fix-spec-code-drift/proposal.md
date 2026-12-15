# Proposal

## Why

The 2026-12-15 specification↔code consistency audit (28 capabilities, ~350
requirements, 95 tools) found twelve places where the implementation diverges
from behavior the project's own specs already require. Five are real bugs no
test pins, because the spec scenarios were never exercised: `install_status`
leaking uninstall runs, the remove-guard blind to an orphaned sync after a
restart, a `startswith` collision in the build-directory scan, the
`covered_by_wildcard` gate ignoring tokenless records, and non-monotonic
comment ids that can overwrite an earlier comment. Seven more are places where
the owner has now decided the spec is right and the code must follow: the
`special_file` status for device nodes under `/dev`, `invalid_atom` on the
older inspection tools, `root:root` creation defaults, full IPv4 enumeration,
and the 512 documentation-map limit. Specs are the source of truth here: the
code changes, the specs do not.

## What Changes

- `install_status` ignores uninstall runs (reports `idle`), mirroring
  `uninstall_status`'s existing kind filter — no more `state: "unmerging"`
  outside the installation spec's vocabulary, and no more `merged` list
  carrying unmerged packages.
- `is_syncing_repository` detects an orphaned sync after a daemon restart
  (PID-file check, conservative refusal for every repository), closing the
  window where `remove_repository` could delete a tree an orphaned emerge is
  still writing.
- `package_install_work_files`' settings-scan branch matches work directories
  by exact package name via `portage.versions.catpkgsplit` (verified on the
  host) instead of `startswith` — `dev-java/openjdk` no longer reports
  `openjdk-bin`'s build directory.
- The `covered_by_wildcard` gate materialises tokenless records (`~` plus the
  host `ACCEPT_KEYWORDS`, trap 32) before testing them, mirroring the merge
  logic — a tokenless `cat/*` record can no longer let a redundant keyword
  write through.
- `add_session_comment` assigns ids through the monotonic guard
  (`_next_id_us`) under the journal lock, as the module docstring already
  promises — colliding microseconds can no longer overwrite an earlier
  comment.
- Mutations of special files (device nodes) under `/proc`, `/sys`, and `/dev`
  report `special_file` — the requirement's specific clause — instead of
  falling into the pseudo-filesystem `protected_path` catch-all; the
  previously unreachable `special_file_violation` becomes live.
- `inspect_package` and the five `get_*_dependencies` tools validate their
  atom through `portage_read.is_valid_atom` and report `invalid_atom` with a
  reason, per query-conventions; the stale "not retroactively widened"
  carve-out in `docs/query-conventions.md` is removed (the manual prompts
  already expect `invalid_atom` and become correct).
- `create_path` with omitted owner/group defaults the created path to
  `root:root` (explicit chown; a non-root development daemon keeps the
  inherited ownership on EPERM — recorded in design).
- `get_network_info` reports every IPv4 address of an interface, not only the
  primary one (enumeration mechanism to be verified on the target host —
  design decision 9).
- The package-documentation map's default `limit` is 512 per
  query-conventions, superseding the archived design decision 9's 100.
- Minor: the OS report's Portage source label reads "selected profile" (the
  value is the resolved leaf, not the hierarchy); the extraction cleanup hint
  lists already-extracted directories, as its docstring promises.

No spec-level behavior changes: every fix converges code onto requirements the
existing specs already state, so this change sets `skip_specs: true`. The
mirror-image drift — stale spec texts where the code intentionally moved
first — is handled by the companion change `update-stale-specs`.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

None — this change introduces no spec-level behavior changes (`skip_specs:
true`). The behaviours it fixes are already required by `package-installation`,
`package-removal`, `package-build-diagnostics`, `package-keywords`,
`session-history`, `filesystem-protection`, `filesystem-tools`,
`query-conventions`, `host-information`, and `package-documentation`.

## Impact

- Code: `src/mcp_gentoo/` — `package_install.py`, `sync_state.py`,
  `package_build_diagnostics.py`, `portage_keywords.py`, `session_journal.py`,
  `path_protection.py`, `package_info.py`, `package_dependencies.py`,
  `portage_read.py` (status enums), `file_tools.py`, `host_info_network.py`,
  `package_documentation.py`, `host_info.py`, `source_extraction.py`.
- Docs: `docs/query-conventions.md` (carve-out removal). No logging,
  packaging, deployment, or secrets conventions are touched.
- Portage access: `portage.versions.catpkgsplit` (a pure function) joins the
  typed surface for the build-directory scan; design records the import
  placement per ADR 0003.
- Tests: each fix gets the unit test pinning its spec scenario — the audit's
  core gap is that unpinned scenarios let the bugs live;
  `test_create_default_ownership_is_the_daemon_own` is rewritten; one prompt
  review task covers the response-contract changes (per the
  `openspec/config.yaml` rules.tasks contract clause).
- Environment constraints verified on the development host (Gentoo, Portage
  3.0.83 = `VERIFIED_PORTAGE_VERSION`): `catpkgsplit` splits `openjdk` vs
  `openjdk-bin` correctly; `SIOCGIFADDR` works (`lo` → 127.0.0.1). Anomalies
  observed in this shell only: `SIOCGIFCONF` returned 0 bytes and a raw
  `RTM_GETADDR` netlink dump got no response within 5 s — the D5 enumeration
  mechanism must therefore be verified on the target host before wiring
  (design decision 9), never assumed.