# 0028. The package-env write boundary: one writer, scoped guarded deletion

The `package-env` capability (`add-package-env-management`) manages the host's
per-package environment overrides: it maps package atoms to env files in
`/etc/portage/package.env` and creates and deletes the referenced env files in
`/etc/portage/env`. It joins the project's write-boundary decisions — the sets
([ADR 0009](0009-sets-write-boundary.md)), the repositories
([ADR 0010](0010-repository-write-boundary-and-sync-guard.md)), the news state
([ADR 0015](0015-news-write-boundary.md)), `make.conf`
([ADR 0017](0017-make-conf-write-boundary.md)), the profiles
([ADR 0020](0020-profile-management-boundaries.md)), and the config-file
updates ([ADR 0027](0027-config-update-write-boundary.md)) — and is the first
of them that **deletes a file** as part of an ordinary tool call.

The facts that shape it were verified against Portage 3.0.83 source and the
live host's `/etc/portage` during the change's spike (trap 62 in
`docs/portage-api-traps.md`):

- `package.env` is loaded through `grabdict_package`, which **merges** a
  same-atom record across every file of the directory; the merged records land
  in `settings._penvdict`, and a `*/*` record is folded into the global conf and
  never reaches `_penvdict`.
- An env name is relative to `os.path.join(PORTAGE_CONFIGROOT, "env", name)` and
  carries its extension (`lto.conf`); a record naming a missing env file
  produces only a silent `writemsg` (`noiselevel=-1`) and the build continues —
  Portage never fails on a dangling reference, so a tool that wrote one would
  create a silently broken mapping.
- The env file is a make.conf **fragment**: its content is build variables
  (`CFLAGS`, `USE`, `FEATURES`, …), authored by the operator, and the file tools
  already read and write it (it is not in the built-in protected floor).

What this commits to:

- **The sanctioned writer.** `src/mcp_gentoo/portage_env.py` is the only module
  that writes `/etc/portage/package.env` or `/etc/portage/env`. The
  permitted-tool list is exactly `add_package_env` and `remove_package_env`;
  `list_configured_envs`, `inspect_env`, the `inspect_package` `envs` field, and
  `search_packages scope='env'` are read-only. The boundary audit in
  `tests/unit/test_portage_boundary.py` fails when any other shipped module
  writes those paths.
- **Deletion is scoped, guarded, and reported.** `remove_package_env` deletes an
  env file only when the removal leaves it referenced by **no** record — counting
  every record including hand-written `category/*` and `*/*` — and only when
  **this call** orphaned it. A file already orphaned before the call is left for
  the operator (`list_configured_envs` flags it); the deletion is confined to a
  regular file under `/etc/portage/env`, resolves no symlink escape, and every
  deleted path is reported. This is the deliberate limit on a destructive
  operation: clean up what the call just orphaned, never sweep.
- **A missing env file is created empty, never silently referenced.** When
  `add_package_env` names an env file that does not exist, it creates the file
  empty (parents included), writes the mapping, and reports that the file was
  created and still needs configuring — turning Portage's silent dangling
  warning into an actionable status. The file's content is never touched when it
  already exists.
- **Atomic writes through the shared machinery.** `package.env` is written
  through the `config_files` plan and the atomic tempfile + `os.replace` writer,
  with the crash-safe single-file → directory migration; a wildcard line blocks
  the migration untouched (`migration_blocked_by_wildcards`).

Rejected alternatives:

- **Report orphans without deleting them** — rejected: the maintainer chose
  cleanup, and a dangling env file is exactly the configuration drift the family
  is meant to remove.
- **An unscoped sweep of every orphaned env file** — rejected: it would delete
  content the operator may still intend to reuse for a package not yet assigned;
  the deletion stays scoped to the current call.
- **Hard-refusing a missing env file on `add`** — rejected: it fails a call the
  operator can complete in one step; create-empty-plus-remind keeps the mapping
  and the reminder together.
- **An env-file content editing tool** — out of scope: the env file is a
  make.conf fragment the file tools already manage; this boundary owns the
  atom→env mapping and the existence of the referenced files, not their content.