# Design

## Context

See proposal.md — Why. The four shipped capabilities (package inspection,
dependencies, search, USE flags) are read-only: ADR 0007 records that "the
write side stays out of scope until a change that needs it lands". This is
that change. The constraints below were verified against the target host
(Portage 3.0.83) during exploration, not assumed:

- The set registry loads through `portage._sets.load_default_config(settings,
  trees)`, which needs the **root-level** trees dict from
  `portage.create_trees(config_root="/", env=...)` (`trees["/"]`, keyed
  `porttree`/`vartree`/`bintree`). A bare `portage.config` + dbapi
  construction does not satisfy it (`AttributeError: 'portdbapi' object has
  no attribute 'dbapi'`, then `KeyError: 'bintree'` — both hit during the
  spike).
- Set construction is cheap; the expensive parts (`OwnerSet` file walks,
  GLSA loads) live in lazy `load()` calls that `list_sets` never makes. The
  scan-per-call strategy of ADR 0008 applies without a warm-up.
- User sets are the `usersets` section of the global sets.conf:
  `StaticFileSet`, `multiset = true`, directory `%(PORTAGE_CONFIGROOT)s` +
  `etc/portage/sets` → `/etc/portage/sets/` on the default host. The set
  name is the **full relative filename** (dots included; `files.py`
  `multiBuilder` verified), and files starting with `.`, ending with `~`, or
  ending with `.metadata` are skipped by the loader.
- Every set carries `creator` = the sets.conf section name that built it
  (`newsets[x].creator = sname` / `self.psets[setname].creator = setname`
  in `_sets/__init__.py`). Live on the host: 23 sets, all with `creator`
  equal to their section name; repository-provided sets carry the section
  names `"mva sets"` and `"rion sets"`.
- `SetConfig` does **not** protect against name collisions: a user file
  named `world` appends a "Redefinition of set" note to `SetConfig.errors`
  and `psets.update()` then lets the file shadow the system set.
- `EditablePackageSet.add()` parses with `Atom(..., allow_wildcard=True,
  allow_repo=True)` and on `InvalidAtom` silently moves the string into
  `_nonatoms` — no exception reaches the caller.
- The host has no `/etc/portage/sets/` directory yet; `list_sets` must
  succeed with zero user sets.

## Goals / Non-Goals

**Goals:**

- The five tools of the `package-sets` spec, with system sets strictly
  read-only and user-set edits applied partially with per-atom reasons.
- The ADR 0003 boundary stays enforced by the audit test, with the second
  adapter file sanctioned explicitly.
- Unit coverage that needs no Portage (tmp directories, injected validator);
  real-Portage coverage in `tests/integration`.
- A short ADR (0009) recording the write-boundary decision, as ADRs 0003
  and 0007 reserve.

**Non-Goals:**

- Showing set membership (`get_set`) — explicitly deferred by product
  decision; add/remove work by atom string without it.
- Managing `world` or any system set, set references (`@other-set` atoms as
  tool parameters), greedy sets, `.metadata` descriptions, or repository
  sets.conf files.
- Pagination for `list_sets` (the registry is bounded by host
  configuration; the query-conventions pagination requirement targets
  unbounded lists).
- Any change to authorization (the single credential already covers writes)
  or to the warm-up (set construction is cheap; nothing tree-wide is
  scanned).

## Decisions

### 1. Write boundary: direct atomic file I/O — new ADR 0009

Set writes go through plain file operations inside the typed facade:
tempfile + `os.replace` in the user-sets directory. Set reads and the
registry go through `portage._sets.load_default_config`. The emerge
subprocess is not used for anything in this capability.

Evidence: `emerge` has no operation for creating an empty set or deleting
one (deletion is `rm` by hand — proposal), so the subprocess cannot express
the required behavior at all; and what this change writes is configuration
data (one atom per line), not merge orchestration — the stability concern
that put installs behind the subprocess in ADR 0003 does not apply. ADR
0003 and ADR 0007 both reserve a different boundary for "its own ADR";
that ADR is 0009 (written as a task of this change).

Alternatives considered:

- **`emerge --select` subprocess for additions** — rejected: cannot create
  empty sets or delete sets, pays a full emerge startup per call, and would
  split one capability across two write paths.
- **Portage's `EditablePackageSet.add()`/`remove()`/`write()`** (the
  `StaticFileSet` objects from the registry) — rejected: `add()` silently
  parks invalid atoms in `_nonatoms` (verified in `_sets/base.py`), so
  pre-validation is required either way; `write()` rewrites the file sorted
  from parsed atoms, dropping comments and blank lines; and `remove()`
  matches by `Atom` equality, which is less predictable for a client than
  exact-line matching (decision 5). Enumeration still goes through
  `portage._sets` — there is no public alternative — so the private-module
  exposure is taken once, for reads, and contained (risk 1).

### 2. Module layout: second adapter `portage_sets.py` + handler `package_sets.py`

- `src/mcp_gentoo/portage_sets.py` — the adapter: enumeration
  (`list_sets`), registry resolution for mutation calls, the usersets
  directory resolution, and the mutation core as pure functions taking an
  injected atom validator (the `portage_read.py` builder/core pattern).
  Only this file and `portage_read.py` may import `portage`.
- `src/mcp_gentoo/package_sets.py` — the thin handler module: tool schema,
  `_TOOL_HANDLERS` + `register(server)` exactly like `use_flags.py`,
  result shaping to the JSON contract.
- `tests/unit/test_portage_boundary.py` — `ADAPTER_FILE` becomes a
  sanctioned set `{portage_read.py, portage_sets.py}`; the test's contract
  (no module outside the adapters imports `portage`) is unchanged.

Alternatives considered:

- **Extend `portage_read.py`** — rejected: the module's name and docstring
  promise read-only typed access ("The call is read only" appears in every
  entry point's contract); host-mutating writes belong in a module whose
  name says so, and the audit test's single-file pin exists to keep Portage
  access reviewable at a glance.
- **One `package_sets.py` importing `portage` directly** — rejected: breaks
  the ADR 0003 boundary and the audit test for no gain.

### 3. Kind classification: `creator == "usersets"`

A set is `user` when the registry object's `creator` is `"usersets"` —
Portage's own section-name signal, the same one its redefinition warnings
use — and `system` otherwise. Repository-provided file-backed sets
(`"mva sets"`, `"rion sets"` on this host) classify `system` because their
sections are not `usersets`.

For mutation, the file path of a user set comes from the registry object's
own `_filename` attribute (the path Portage built), guarded by the
`creator` check; the directory/name construction is the fallback only.

Alternative considered: classify by checking the set's file path against the
usersets directory — rejected as the primary rule: it leans harder on
private attributes and string prefixes, while `creator` is the signal
Portage itself maintains. Accepted residual risk: a repository sets.conf
section literally named `usersets` would misclassify (risk 4).

### 4. Concurrency: one lock hold, a lock-free atom validator

`_PORTAGE_LOCK` in `portage_read.py` is a plain `threading.Lock` — a
mutation that held it and then called the *locking* `portage_read.is_valid_atom`
would deadlock itself. The mutation flow therefore does all of its work under
one lock hold (build trees + registry, resolve the name, validate the atoms,
perform the line surgery, write atomically), and validates atoms through a
**lock-free** validator: `portage_read._build_atom_validator()` returns the
`Atom` closure that `is_valid_atom` merely wraps with the lock, so calling it
under the already-held lock does not re-acquire. The same lock-free validator
judges both the input atoms (`invalid_atom`) and the file's member lines
(decision 5), so one definition of the query-conventions grammar decides
everything in a call — and a set that resolves to `system_set` or
`set_not_found` never pays for atom validation at all.

Two concurrent `add_to_set` calls serialize: the second reads the first's
result from the file and reports `already_in_set` instead of losing an
update. This matches ADR 0008's accepted serialization ("a running scan
blocks other tool calls"); mutation holds are file-speed.

Alternative considered: validate the input atoms through the locking
`is_valid_atom` *before* the hold and use a lock-free validator only for line
classification under it — rejected: two call paths for one grammar (they could
drift) and a redundant phase, and it left the line-classification validator
unspecified, which is the gap this closes. Switching `_PORTAGE_LOCK` to
`threading.RLock` was also rejected: a change to shipped read code for a
problem the lock-free validator already solves.

### 5. File-edit semantics: line surgery, exact matching, preserve everything else

The set file is read line by line. A line is a **member line** when its
trimmed text is a valid package atom under the query-conventions grammar
(the injected validator). Everything else — comments, blank lines, set
references (`@world`), repository atoms (`cat/pkg::gentoo`), unparseable
lines — is **not a member** and is preserved byte-for-byte on every write.

- `add`: a member line equal (trimmed, exact) to the atom → rejected
  `already_in_set`; otherwise the atom line is appended at the end.
- `remove`: matching member lines are deleted — all duplicates, set
  semantics; no match → rejected `not_in_set`.
- Nothing applied → the file is not rewritten at all (spec: unchanged).
- Write = tempfile in the same directory + `os.replace` (atomic, same
  filesystem).

Matching is exact-after-trim rather than `Atom`-normalized: predictable for
a client ("remove `cat/pkg` removes the line `cat/pkg`"; a line
`>=cat/pkg-1.0` is a different atom and stays), and testable without
Portage. New atoms append rather than trigger Portage's sorted rewrite —
minimal diffs, and `emerge` re-sorts on its own edits anyway.

Alternatives considered: full sorted rewrite à la `StaticFileSet.write()`
— rejected: drops comments and blank lines (admin content destroyed by a
tool call); `Atom`-equality matching — rejected: less predictable, drags
Portage into the edit semantics.

Note: `@`-reference and repo-atom lines are invisible to the tools'
membership view but real to Portage. The tools do not manage those forms
(non-goal); preserving them verbatim is the honest behavior.

### 6. `create_set` grammar: the spec's forms plus the loader's skip rules

Rejected names (`invalid_set_name`, reason names the rule):

- empty, containing `/`, containing a `..` path component, beginning with
  `@` — the spec's grammar;
- beginning with `.`, ending with `~`, ending with `.metadata` — the
  `multiBuilder` loader skips exactly these (verified in `files.py`), so
  accepting them would create a set that `list_sets` (and `emerge`) never
  shows — a direct violation of the spec requirement that a created set is
  listed.

Collisions (`set_exists`): the name resolves to any registry set (system or
user — the shadowing hazard, decision 3 of the proposal) **or** a filesystem
entry already exists at the target path (covers directories and files the
loader skips, e.g. a stale `foo~`). Creation makes the usersets directory
when absent and writes an empty file.

### 7. Status and result vocabulary

`SetStatus`: `ok`, `system_set`, `set_not_found`, `set_exists`,
`invalid_set_name`. `SetKind`: `system`, `user`. `RejectionReason`:
`invalid_atom`, `already_in_set`, `not_in_set` (one enum; which values a
tool emits depends on the operation).

Result dataclasses in the adapter, shaped to plain dicts by the handlers
(the `portage_read` pattern): a mutation result carries `status`, optional
`reason` (set-level), `applied` atoms, and `rejected` entries with
per-atom reasons. `list_sets` returns entries `(name, kind)` sorted by
name. An empty atom list is a no-op `ok` (no write). Input duplicates are
deduped keeping first occurrence.

`SetConfig.errors` (redefinitions, broken sections) are logged at WARNING —
diagnostics belong in the stderr log (ADR 0002), while the tool output stays
name+kind per the product scope. Alternative considered: surfacing errors in
the `list_sets` output — rejected by scope; a client that needs them can
read the journal.

### 8. Tool surface and registration

Five tools, registered by `package_sets.register(server)` from
`build_server` like the existing capabilities (registration touches no
Portage state):

| Tool | Parameters | Result |
|---|---|---|
| `list_sets` | — | `{"sets": [{"name", "kind"}, ...]}` sorted by name |
| `get_set` | `name`, `offset`, `limit` | `{"status", "set", "kind", "atoms": [...page sorted...], "total", "offset", "limit", "reason"?}` |
| `create_set` | `name` | `{"status", "reason"?}` |
| `delete_set` | `name` | `{"status", "reason"?}` |
| `add_to_set` | `name`, `atoms` (list of strings) | `{"status", "reason"?, "applied": [...], "rejected": [{"atom", "reason"}, ...]}` |
| `remove_from_set` | `name`, `atoms` (list of strings) | same shape |

Handler docstrings are the client-facing descriptions (the SDK takes them;
no separate description strings — the `use_flags` convention).

### 9. Tests

- **Unit, no Portage:** the mutation core against tmp directories with a
  fake validator — create/collide/grammar, delete, add partial
  application, `already_in_set`, duplicate lines, preservation of comment
  and `@`-reference lines, remove partial application, `not_in_set`,
  no-rewrite-when-nothing-applied. Handlers against a faked adapter (the
  `monkeypatch.setattr(portage_read, ...)` pattern).
- **Boundary audit:** `ADAPTER_FILES` updated; the test still fails for any
  third importer.
- **Integration, real Portage:** `list_sets` against the host — `world`,
  `system`, `security` report `system`; entries sorted; user entries match
  the real user-sets directory. Mutation end-to-end runs against an
  **isolated config root**: the tests set `MCP_GENTOO_PORTAGE_CONFIG_ROOT`
  to a tmp directory (the set adapter honors it — risk 2), so the real
  registry and the real file-edit path are exercised without touching
  `/etc/portage/sets`; the lifecycle (create → list → partial add/remove →
  delete), system-set refusal, collision/grammar refusal, and missing-set
  reporting are all asserted. `get_set` is verified against the real host
  (the reference-defined `world` resolves to its members, not zero;
  `system`/`installed` list with kind `system`) and against an isolated
  user set (membership matches the file; pagination slices a sorted list;
  an unknown name reports `set_not_found`).

### 10. get_set reports resolved membership, not the literal body

`get_set(name)` reports a set's members through Portage's own resolution —
`SetConfig.getSetAtoms(name)` — not the set object's raw `getAtoms()`. A
probe on the target host (Portage 3.0.83) settled it: `world`'s definition is
a reference body (`@profile @selected @system`), so its raw `getAtoms()` is
**0** while the resolved membership is **633**; reporting the literal body
would tell a client `world` is empty. Resolved form also expands `@`-references
in a user set (a 2-atom set referencing `@world` resolves to 586) — the
effective membership emerge would merge. `getSetAtoms` returns `Atom` objects
that do not support `<` ordering (sorting raises `TypeError`), so the adapter
stringifies and sorts them; the result paginates (`offset`/`limit`/`total`,
default limit 512) because membership is unbounded (`installed` is 2172 on
this host). `get_set` is read-only, so it is offered for system sets too —
read-only forbids modification, not listing.

Alternatives considered: reporting raw `getAtoms()` — rejected, misleading for
reference-defined sets (`world` looks empty); a separate raw-mode flag —
rejected as scope creep on the membership question. A set whose load fails (a
broken section) propagates, following the read tools' convention rather than
inventing an error status.

## Risks / Trade-offs

1. **`portage._sets` is a private module** (no public set API exists;
   `emerge` itself uses it) → the boundary audit confines the exposure to
   `portage_sets.py`; integration tests pin live behavior against the
   installed Portage; every verified trap lands in
   `docs/portage-api-traps.md` so a Portage upgrade diagnoses against a
   record instead of from scratch.
2. **Mutation integration tests need a writable user-sets directory, and the
   real `/etc/portage/sets` is root-owned** — a non-root test run raises
   `PermissionError` creating it (confirmed during the spike). Isolation is
   the answer and it is wired: the set adapter resolves its Portage config
   root from `MCP_GENTOO_PORTAGE_CONFIG_ROOT` (default `/`, so production is
   unchanged), and the tests launch the server with it pointed at a tmp
   directory — the real registry and the real file-edit path are exercised
   without touching the host. The spike (`trash/spike_sets_isolation.py`)
   confirmed Portage normalizes a tmp config root and recognises a seeded set
   under `tmp/etc/portage/sets`. The original fallback F (uniquely named
   files under the real `/etc/portage/sets` with `try/finally` cleanup) was
   rejected: it still needs root. Trade-off: the variable is a seam only the
   set adapter honors — `portage_read` always uses `/` — so under a
   non-default config root the read and set tools would diverge; it is
   documented as a test seam and never set in production.
3. **Concurrent external writers** (`emerge --select` while the daemon
   edits the same file): `os.replace` keeps every write whole — no
   corruption — but last-writer-wins semantics are inherent to the shared
   file and identical to what Portage itself does (it does not lock set
   files either). Accepted; documented.
4. **A repository sets.conf section named `usersets`** would classify its
   sets as user (and make them deletable through the tool, deleting files
   inside the repository) → contrived; the `creator` signal is Portage's
   own; accepted.
5. **Registry build per mutation call** (`create_trees` + `SetConfig`,
   sub-second warm per ADR 0008 measurements) → accepted: set operations
   are low-frequency, and freshness per call matches every other tool.
6. **First host-mutating capability** — a bug writes outside intended
   paths → the name grammar (decision 6), the collision guards, the
   `creator`-guarded path resolution, and unit tests pinning "no file is
   created/modified for a rejected name" contain the blast radius; writes
   only ever target `<usersets dir>/<validated name>`.

## Migration Plan

None — new capability, no state to migrate. User-set files are plain data
created by this change; rolling back the code leaves them intact and they
remain valid Portage sets.

## Open Questions

None that affect the specs, the approach, or the task breakdown. The
integration-isolation wiring (risk 2) is a task-level spike with a chosen
fallback, not an open design question.