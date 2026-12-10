# Proposal

## Why

The server can inspect, search, and report on packages, but it knows nothing
about Portage package sets: an LLM client cannot enumerate the sets on the
host, create user sets, or curate their membership. The `emerge` CLI covers
sets only partially — it has no command to create an empty set or to delete a
set (deletion is removing the file by hand) — so the gap cannot be closed by
delegating to a subprocess either. The authorization spec already anticipates
write operations ("one credential is sufficient for read operations and for
write operations alike"), so package-set management is the natural first
write capability. This change introduces spec-level behavior (a new
capability); it is not pure tooling.

## What Changes

- Add five MCP tools: `list_sets` (every existing set with its name and
  `system`/`user` kind), `create_set`, `delete_set`, `add_to_set`,
  `remove_from_set`.
- Classify sets the way Portage itself does: a set is **user** when it comes
  from the `usersets` multiset (one file per set under
  `/etc/portage/sets/`), **system** otherwise — the global sets.conf sets
  (`world`, `system`, `selected`, `security`, `installed`, the rebuild sets)
  and repository-provided sets (verified on the target host: `openresty` from
  the mva overlay, `psiplus` from the rion overlay — both file-based, both
  classified system).
- Enforce read-only system sets: `delete_set`, `add_to_set`, and
  `remove_from_set` refuse a system set with a reason status.
- `add_to_set`/`remove_from_set` take a **list** of atoms and apply it
  partially: valid atoms are applied in one atomic file write; every atom not
  applied is returned with a per-atom reason (`invalid_atom` for a string
  Portage rejects; `not_in_set`, on removal, for a valid atom the set does
  not carry).
- `create_set` rejects a name that collides with any existing set. Verified
  hazard: a user file named `world` does not error out — `SetConfig` records
  a "Redefinition of set" note and `psets.update()` lets the file shadow the
  system set.
- Route the sets surface through the typed-facade boundary (ADR 0003) with a
  new adapter module, and update the boundary audit test that currently pins
  `portage_read.py` as the only importer of `portage`.
- Record the write-boundary decision in a new short ADR: set writes go
  through the Portage Python API and atomic file writes, not the emerge
  subprocess — ADR 0003 reserves exactly this decision for its own ADR, and
  the emerge subprocess cannot express set creation or deletion at all.

## Capabilities

### New Capabilities

- `package-sets`: enumeration of the host's Portage sets with the
  system/user classification, creation and deletion of user sets, and
  membership editing (add/remove a list of atoms with partial application and
  per-atom reasons); system sets are readable but never modified or deleted.

### Modified Capabilities

- None. The authorization requirements already cover writes under the single
  credential; the query-conventions atom grammar is reused unchanged by the
  new tools (`invalid_atom` status); `list_sets` paginates nothing because
  its list is bounded by host configuration, so the pagination requirement
  for unbounded lists is not engaged.

## Impact

- **Code**: new handler module `src/mcp_gentoo/package_sets.py` (registered
  in `server.py` like the existing capabilities) and a new Portage-access
  adapter behind the ADR 0003 boundary; `tests/unit/test_portage_boundary.py`
  learns the second sanctioned adapter file; unit tests (tmp directories,
  injected fakes — no Portage) and integration tests (real Portage, isolated
  config root) per the existing split.
- **Host state**: the first capability that mutates host configuration —
  user-set files under `/etc/portage/sets/` (directory created when absent).
  The daemon runs as root under systemd, matching the authorization spec's
  premise; no new credential, scope, or confirmation step is introduced.
- **Conventions touched**: Portage access (ADR 0003 boundary — new adapter
  module, new write-boundary ADR); logging unchanged (stderr-only, debug
  entries for the new operations); docs gain a page and an api-reference
  entry; deployment and secrets unaffected.
- **Environment constraints verified on the target host (Portage 3.x)**:
  - the set registry loads through `portage._sets.load_default_config`, which
    needs the root-level trees dict from `portage.create_trees`
    (`trees["/"]`, keyed `porttree`/`vartree`/`bintree`) — a bare
    `portage.config` + dbapi construction does not satisfy it;
  - user sets are the `usersets` section's `StaticFileSet` files
    (`creator == "usersets"`), one atom per line, edited atomically by
    Portage's own `write()` path;
  - `EditablePackageSet.add()` silently parks an invalid atom in `_nonatoms`
    instead of raising, so atom validation must happen in the facade before
    any write;
  - the host currently carries 23 sets, all system, and no
    `/etc/portage/sets/` directory yet.
- **No breaking changes**; no dependency, packaging, or deployment changes.