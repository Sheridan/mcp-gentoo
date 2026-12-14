# Design

## Context

See proposal.md — Why. The state that shapes the approach:

- `portage_read.get_selected_profile()` already returns the selected
  profile's resolved leaf (`settings.profiles[-1]`); `get_os_info` reports it.
  Effective configuration of the active profile — including the profile layer —
  is covered by `portage_environment`.
- `portage_repositories.list_repositories()` exposes every configured
  repository's name, location, and `is_main` (the real main repo, not eselect's
  hardcoded `gentoo`).
- `toolchains` (ADR 0016) is the project's management-tool write precedent:
  fixed argv, validated target, exit-status-plus-reread confirmation, never
  parsing human-oriented output; every spawn captures both streams (ADR 0019).
- Verified on the target host (Portage 3.0.83): the active `make.profile` is a
  **relative** symlink; `profiles.desc` exists for the main repo and for the
  `bentoo`/`spikyatlinux` overlays only; `spikyatlinux` profiles carry
  `gentoo:`-prefixed parent references; `LocationsManager(config_profile_path=...)`
  resolves an arbitrary overlay profile end to end (read-only proof run);
  `varexpand` silently drops `${VAR}` references missing from its map;
  `eselect profile set` requires `--force` for targets not declared for the
  host architecture.

## Goals / Non-Goals

**Goals:**

- One hierarchy-resolution path, delegated to Portage's own resolver, shared
  by the active and arbitrary profiles.
- Refusals before mutations: every `set_profile` failure mode is detected by
  validation, never by eselect's stderr.
- Parsers (`profiles.desc`, mask lines) pure and unit-testable without
  Gentoo or Portage.

**Non-Goals:**

- No `--force` override (see decision 2).
- No `${VAR}` expansion — values as written only; effective values remain
  `portage_environment`'s job.
- No profile authoring, editing, or creation — discovery, description,
  switching only.
- No listing of undeclared profile directories — settable targets only,
  eselect semantics.
- No parsing of eselect output.

## Decisions

### 1. `set_profile` writes through `eselect profile set` as a fixed-argv subprocess — recorded in ADR 0020

`profile.eselect` owns everything around the symlink swap: target validation
(arch reverse lookup, `deprecated` file), the **relative** symlink computation
(the host's link survives tree relocation), and the legacy `/etc/make.profile`
fallback. Reimplementing that semantics for one `os.symlink` is the same
fragility ADR 0015/0016 avoided. The command form is fixed:
`["eselect", "profile", "set", "<repo>:<profile>"]` — always the explicit
`repo:` qualification, so eselect's hardcoded `DEFAULT_REPO="gentoo"` never
matters and the project's real main repo (from the repositories facade)
decides bare-name resolution. The outcome is confirmed by exit status plus a
re-read of the selection (`get_selected_profile`), never by parsing stderr;
the spawn captures both streams (ADR 0019) under the toolchains timeout and
`_spawn` seam pattern. Missing `eselect` reports unavailable with
`suggested_package` (host-information convention) — a guard, not an
expectation: eselect ships with Gentoo.

Alternatives: **direct symlink write** — rejected: re-implements relative-path
computation, legacy-location handling, and validation; **read-only** —
rejected: the capability exists to steer the build environment.

### 2. The target is validated strictly before the run; there is no force

Validation mirrors eselect's non-force path so refusals carry server-written
reasons: the repository is configured (facade), `<repo>/profiles/<target>`
exists, the target is declared in that repository's `profiles/profiles.desc`
for the host architecture (the same 3-token line grammar eselect's `sed`
requires), and the existing `make.profile` (or legacy link) is a symlink or
absent — eselect refuses a non-symlink file, and so do we. `--force` exists in
eselect only for undeclared/cross-arch edge cases; exposing it to an LLM
administrator trades a typed refusal for a silent foot-gun. If a real need
appears, it returns as a spec change.

Alternatives: **`force` parameter passthrough** — rejected (contract surface,
silent breakage); **validation left to eselect's exit code** — rejected: the
reason would arrive as human-oriented stderr we never parse.

### 3. Hierarchy resolution delegates to Portage's `LocationsManager` behind the typed facade

`LocationsManager._addProfile` owns the parent grammar: relative and absolute
references, `repo:profile` colon form **gated by the repository layout's
`profile-formats`** (`spikyatlinux` on this host uses it), realpath for
outside-repo pointers, cycle detection, and `ParseError` for missing parents.
The constructor's `config_profile_path` parameter exists precisely for
resolving arbitrary profiles (repoman's usage) — the host proof run resolved
`spikyatlinux:desktop-hardened-systemd` through its `gentoo:` parents into the
full hardened chain. For the active profile the resolved nodes
(`location`, `eapi`, `portage1_directories`) are already on
`settings._locations_manager.profiles_complex` — no second construction.

`portage_read.py` gains the facade functions (ADR 0003): architecture read,
hierarchy resolution for a profile directory, per-file `make.defaults` parse.
One trap shapes the facade's contract: `load_profiles` swallows `ParseError`
into an **empty** hierarchy plus `writemsg` noise — the facade must
distinguish "broken chain" (profile path set, result empty → failure with
reason, per the spec's degradation scenario) from "no profile". New entries in
`docs/portage-api-traps.md`: the swallowed ParseError, the colon-form gate,
and the user custom profile directory (`/etc/portage/profile`, appended by
Portage when present — absent on this host; describe reports the hierarchy as
Portage resolved it, that layer included).

Alternatives: **hand-rolled parent walker** — rejected: two code paths
(active vs arbitrary) and a divergence risk on the gate, cycles, and realpath
rules; **raw parent entries only** — rejected: weak value for the cost.

### 4. `make.defaults` is parsed per file with `getconfig(expand=False)`; values stay as written

`portage.util.getconfig` is Portage's own flat-grammar parser —
`package/ebuild/config.py` uses it for exactly these files, passing
`recursive=<node>.portage1_directories`, which the facade mirrors. `expand=False`
is the fidelity decision the user made and the source confirms: `varexpand`
substitutes a reference only `if myvarname in mydict` and otherwise **drops it
silently**, so expansion would eat references to variables from `make.globals`,
`make.conf`, or the environment without a trace. As-written values (quotes
removed by shlex, `${...}` intact) match `portage_make_conf._parse_value`'s
philosophy and the "raw and complete / hides nothing" conventions. Parsing is
`tolerant=False` with `ParseError` caught per file: that file is reported as a
failure with a reason, the rest of the report continues (host_info
degradation pattern).

Alternatives: **expanded values via an accumulated map** — rejected: silent
loss outside the hierarchy; **`configdict` `defaults`/`features` layers** —
rejected: merged only, active configuration only, no per-file breakdown;
**`tolerant=True`** — rejected: undetectable truncation plus stderr noise.

Mask and configuration family files (`package.mask`, `package.use.mask`,
`use.mask`, and the rest of the family, mirroring the known profile-file set)
are reported as their non-blank lines, comments included; every other file in
the profile directory is named — the report hides nothing.

### 5. `list_profiles` parses every repository's `profiles.desc`, filtered by the host architecture

The canonical algorithm is eselect's `find_targets`: per repository, parse
`profiles/profiles.desc` lines of at least three tokens (`arch profile
status`), comments skipped, keep the entries whose arch matches the host;
repositories without a readable `profiles.desc` contribute nothing. Locations
come from the repositories facade — verified that the host's gentoo location
is `/storage/ceph/gentoo/portage`, **not** the stale `/var/db/repos/gentoo`
leftover directory; scanning a guessed base would silently miss the tree.
The architecture is read from settings through `keys()` membership and `.get()`
only (trap 17); when it cannot be determined the call fails with a reason —
eselect dies the same way.

The active profile is marked by comparing each entry's realpath with the
realpath of the profile link; an active profile that is no listed entry is
still reported, with repository attribution by eselect's `do_show` rule
(canonicalized link against each `<repo>/profiles` prefix, `repo:` qualification
for non-main repositories). Pagination (`offset`/`limit`/`total`, deterministic
order) and the `sync_in_progress` refusal follow the query conventions —
`profiles.desc` is tree data, and `news` sets the precedent for guarding tree
reads.

Alternative: **scanning every directory carrying `make.defaults`** — rejected:
mixins (`profiles/targets/*`) and `features/` directories are not settable
targets, and the listing would stop meaning "what can be switched to".

### 6. Module layout, tool surface, and guard placement

`src/mcp_gentoo/profiles.py` — registry module in the Host configuration
domain, registered in `server.py` after `portage_environment`. Tools:
`list_profiles`, `describe_profile`, `set_profile` (the `list_`/`set_` verb
style of `toolchains`), statuses as a `StrEnum` in the `ActivationStatus`
pattern. Pure parsing lives in `profiles.py` with no `portage` import
(`repos_conf.py` precedent) so unit tests need no Gentoo; every Portage read
crosses the `portage_read.py` facade, and `test_portage_boundary.py` is
updated to acknowledge the new entry points.

The profile-link path resolution mirrors eselect's `get_symlink_location`:
`${PORTAGE_CONFIGROOT:-/}/etc/portage/make.profile`, falling back to the
legacy `/etc/make.profile` when only the legacy link exists — used for the
protected-path pre-check and the re-read confirmation. Sync guards apply to
the reads only: the switch's mutation target sits outside the repository base,
which is what the mutation guard covers, and switching profiles does not touch
tree data.

One cross-cutting correction landed with this change: the repositories
facade's settings builder hard-coded `config_root="/"`, so repository
enumeration ignored the integration suite's `MCP_GENTOO_PORTAGE_CONFIG_ROOT`
seam — an isolated run would scan the host's repositories and miss the
scratch world entirely. `_build_settings` in `portage_repositories.py` now
reads the same seam the read adapter uses (production, where the seam is
unset, is unchanged); the profile tools' isolation depends on it, and the
eselect subprocess receives `PORTAGE_CONFIGROOT` from the same value so the
validation and the switch address one root.

## Risks / Trade-offs

- **`LocationsManager` is a private module with no stability guarantee** →
  confined behind the facade (decision 3), trap-documented, integration-tested
  against real Portage in the QEMU environment; a Portage upgrade breaks the
  resolution section with a reported reason, never a server crash.
- **`load_profiles` `writemsg` noise on a broken chain reaches the daemon's
  stderr unattributed** → accepted: stderr-only logging (ADR 0002/0018) and
  the noise lands only for genuinely broken parent chains; documented as a
  trap.
- **Overlay `profiles.desc` grammar drift** → the parser is strict (3-token
  lines, comments skipped) exactly like eselect's `sed`; malformed lines are
  skipped, matching what the host's own tooling would offer.
- **ARCH undeterminable** → rare on any working configuration; both the
  listing and the switch fail the call with a reason (eselect behaves the
  same).
- **`describe_profile` of the active profile includes the user custom profile
  directory when one exists** → reported as Portage resolved it; the layer is
  documented, absent on this host.

## Migration Plan

Additive capability; no deployment steps, no state migration. Rollback is a
revert of the change. `set_profile` is operationally reversible — switching
back restores the previous selection.

## Open Questions

- Whether a `--force` passthrough is ever needed for undeclared or cross-arch
  targets (would return as a spec change; v1 structure is unaffected).
- Whether clients ever need expanded values as an additional field (rejected
  here for silent loss; a safe design would need out-of-hierarchy reference
  seeding — deferred until a real need shows up).