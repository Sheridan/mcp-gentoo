# Design

## Context

See proposal.md and the `package-inspection` spec delta. The `envs` field mirrors
how `inspect_package` already reports `configured_keywords` / `effective_keywords`:
`portage_keywords.keyword_facts_for_version` reads the merged configuration view,
builds a `_pkg_str`, and calls `ordered_by_atom_specificity` (compat-gated, trap
33). The env facts follow that pattern. The loader facts are trap 62:
`grabdict_package` merges a same-atom record across files, and `*/*` is folded
into the global conf (never into `_penvdict`).

## Goals / Non-Goals

**Goals:**

- A per-version `envs` field: the env names that apply to the version, in the
  cumulative order Portage applies them, computed from the same scanned records
  the read tools use.

**Non-Goals:**

- No per-package USE resolution — the USE-flag fields stay the host baseline
  (decision 2).
- No historical env ("what was applied at the last build") — the vdb does not
  record it; the field reports the env that applies now / on rebuild.

## Decisions

### 1. The `envs` field reuses `ordered_by_atom_specificity` over the adapter's own scan

The record source is the adapter's own `config_files` scan of `package.env`, not
`settings._penvdict` (private): the scan is the source the list and `inspect_env`
tools read, so all three agree by construction. The spike (trap 62) showed the
scan must first replicate the loader's cross-file merge before it can feed the
matcher: `grabdict_package` concatenates a same-atom record's env names across
every file that names it, so the adapter groups its scanned records by atom,
concatenates the env names in scan-file order, dedupes keeping order (a
multi-file duplicate is not a second application), and prepends the `*/*` env
names the scan exposes — `_penvdict` has popped `*/*` into the global conf, so the
scan is the only source for it. The matcher reuses Portage's `best_match`
semantics (`ordered_by_atom_specificity`, compat-gated) rather than reimplementing
atom matching, so it cannot drift from the engine on pinned/repo/slot/build-id
forms. For a version, the env names are flattened least-to-most specific — the
cumulative application order. Alternatives rejected: reimplementing atom matching
in pure Python (drift risk on `best_match` edge forms); reading `_penvdict`
(private, misses `*/*`).

### 2. The USE-flag fields stay the host baseline — accept and document

The `envs` field reports which env files apply; it does not resolve their effect
on USE. `enabled_use_flags` / `disabled_use_flags` remain computed from the host
`settings["USE"]`, exactly as today — they already ignore per-package
`package.use`, and resolving env (or `package.use`) USE per version would need
`setcpv`, which the read path deliberately never calls. This is recorded as a
limitation in the tool docstring and the docs page: an env that sets `USE` is
visible as an applying env file, and its flags are read from the file content (the
file tools), not folded into the inspect USE lists. Alternative rejected:
per-package USE resolution via `setcpv` (a large change, state-mutating, against
the read-path design; a possible future change).

## Risks / Trade-offs

- [The `envs` field drifts from what Portage actually applies] → reuse
  `ordered_by_atom_specificity` (Portage's own matcher), and assert parity in a
  QEMU integration test: the reported `envs` must equal the env files Portage's
  own settings apply for a version on a host carrying pinned, bare, `category/*`,
  and `*/*` records.
- [The merge order diverges from `grabdict_package` on a nested `package.env`] →
  the flat case is verified to match (both orderings sort ascending); the parity
  test is the safety net for the nested case.
- [A client expects the env's USE to show in the USE flags] → documented
  limitation (decision 2); the applying env is listed and its content is readable
  with the file tools.