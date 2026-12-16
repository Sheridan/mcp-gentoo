# Design

## Context

See proposal.md — Why and Impact, and the `package-env` spec for the required
behavior. This is the read side of the env family; it establishes the adapter and
handler structure the write change extends and the inspection / search changes
build on. The facts below were read from the Portage 3.x source and the live host
during the spike and are recorded as trap 62 in `docs/portage-api-traps.md`:

- `package.env` loads through `grabdict_package(recursive=1, allow_wildcard=True,
  allow_repo=True, verify_eapi=False, allow_build_id=True)`; the loader keeps
  USE-bracket atoms (`allow_use` defaults True) and merges a same-atom record
  across every file that names it.
- Env names are relative to `os.path.join(PORTAGE_CONFIGROOT, "env", name)`; a
  record naming a missing file is only a silent Portage warning.
- `config_files.py` provides the family-agnostic scanner (loader-view, file+line
  provenance), the injected-validator judge, and the file→directory migration;
  the `package_keywords` pattern is a thin handler over a Portage adapter.

## Goals / Non-Goals

**Goals:**

- `list_configured_envs` and `inspect_env`, read-only, with the atom→env mapping
  and the env-file directory cross-referenced for dangling and orphan detection.
- The validator bound to the `package.env` loader grammar less USE brackets, and
  the boundary sanction (`portage_env.py` as the one module that references the
  env paths) the write change operates inside.

**Non-Goals:**

- No mutation — the write tools (`add_package_env`, `remove_package_env`) are a
  separate change.
- No per-version env resolution — the `inspect_package` `envs` field is a
  separate change; `inspect_env` is a reverse lookup over records, not a match of
  a version against them.
- No `search_packages scope='env'` — a separate change.
- No env-file content editing — env files are make.conf fragments the file tools
  manage; this family owns the atom→env mapping and the existence of the
  referenced files.

## Decisions

### 1. Two modules on the existing family machinery

`portage_env.py` (adapter: the sanctioned boundary, ADR 0028) and `package_env.py`
(handler: thin, shapes adapter results, docstrings are the client-facing
descriptions), registered in `server.py`. The scan and the env-directory listing
come from `config_files.py`; the validator is injected (the `portage_sets`
decision-4 pattern) so the pure core is unit-testable without Gentoo. The
`portage` import is lazy (inside the validator binding). Alternative rejected: a
bespoke package.env reader — the shared machinery is proven by four families and
keeps env from drifting in file semantics.

### 2. The validator binds the loader grammar, less USE brackets

The injected validator mirrors `grabdict_package`'s accepted forms for
`package.env` (`allow_wildcard`, `allow_repo`, `allow_build_id`,
`verify_eapi=False`) and refuses a USE-bracket atom. The loader keeps brackets
(the `True` default for `allow_use`, trap 62), but per-package env carries no USE
support — a `cat/pkg[foo]` record applies regardless of `foo` — so the bracket is
a misleading promise. The write tools will refuse a bracketed atom as
`invalid_atom` (the `package.use` posture); this change's read tools use the same
validator to judge the atom filter, and a USE-bracket filter reports
`invalid_atom`. The read tools still report a USE-bracket record the host already
carries, atom as written.

### 3. `inspect_env` is a separate tool, the mirror of `inspect_package`

`inspect_package` will answer "what envs apply to this package?" (a later change);
`inspect_env` answers "what does this env apply to?" — the env file path and
status plus every referencing atom with provenance and its full env list. It is
config-level: atoms are reported as written, wildcards are not expanded into the
tree. The reverse lookup is a scan-and-filter over records — no version matching,
so no `ordered_by_atom_specificity` here. Alternative rejected: an `env` filter on
`list_configured_envs` (rejected — the symmetry with `inspect_package` and a
focused single-env view earn a distinct tool).

### 4. The listing reports both sides; the atom filter narrows records only

`list_configured_envs` cross-references the env-file directory with the records:
a record naming a missing env file is dangling, an env file no record references
is orphan. The `atom` filter narrows the records side only — orphan and dangling
status are facts about the whole configuration, so the env-file side is always
reported in full. Read-only by construction; a read never migrates.

## Risks / Trade-offs

- [The env-file listing and the record scan disagree on file selection] → both
  use `config_files`' loader-view file selection (hidden and `~`-suffixed names
  skipped, VCS directories not descended), so the two sides see the same world.
- [A read tool mutates the host] → both tools are read-only by construction; no
  migration, no write; the unit tests run against a `tmp_path` config root.
- [The validator's grammar drifts from the loader] → it binds the loader's own
  `Atom` flags lazily, and the boundary audit plus `make doctor` (the compat gate)
  catch a Portage surface change.