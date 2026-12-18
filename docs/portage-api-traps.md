# Portage API traps

The typed adapters (`src/mcp_gentoo/portage_read.py` and
`src/mcp_gentoo/portage_sets.py`) are the only modules in the shipped
package that import `portage`, and their entry points were
verified against **Portage 3.0.83** on the target host by running them — not
read from documentation. Published tutorials predate Portage 3.x and mostly
do not import. Four traps cost the original spike its time, two more were
verified while building the dependency core, one more surfaced under
concurrent load, five more while building the USE-flag core, four more while
building the package-set adapter, two more while building the environment
read, three more while extending the package inspection (installation
records and set resolution), six more while building the keyword-configuration
adapter, and four more while pinning the `package.use` loader, the USE_EXPAND
write mechanics, and the incremental USE resolution; and ten more while
verifying emerge's CLI behavior and output for the installation run model
(`add-package-installation`); they are recorded here so
implementation and future maintenance do not rediscover them. Each is also marked at its call
site inside the adapter.

Portage 3.x reorganized the Python API: `portage.repo` and `portage.portdb`
no longer exist; the surface is `portage.repository`, `portage.dbapi.*`,
`portage.package`, `portage.sync`.

## 1. The class names are `portdbapi` and `vardbapi`

The database classes are `portdbapi` and `vardbapi`, and they live in the
modules `portage.dbapi.porttree` and `portage.dbapi.vartree`. The module
names suggest different class names, and the obvious
`from portage.porttree import ...` import fails.

**Resolution:** the adapter imports from `portage.dbapi.porttree` /
`portage.dbapi.vartree` and never relies on the module name matching the
class name.

## 2. `aux_get` requires a full CPV

`portdbapi.aux_get` takes a full `category/package-version`. Passing a
`category/package` raises `InvalidPackageName` with no guidance about the
missing version.

**Resolution:** the adapter resolves versions through `cp_list` first, so a
CPV is always available, and validates the shape before the call
(`_require_cpv`): a failure names the expected shape instead of surfacing
the opaque exception.

## 3. The masking entry point takes the CPV first

`getmaskingstatus(mycpv, settings=None, portdb=None, myrepo=None)` — the
package comes as the first **positional** argument. The obvious keyword-only
call (`getmaskingstatus(cpv=..., settings=..., portdb=...)`) raises
`AttributeError`.

**Resolution:** the adapter binds the call once per inspection in a closure
that takes only the CPV, so no call site can get the argument order wrong.

## 4. The effective USE flags are `settings["USE"]`

There is no `settings.use`, no `settings.myuse`, and no
`settings.usable_useflags`. The effective USE string is read item-style:
`settings["USE"]` (likewise `settings["ACCEPT_KEYWORDS"]`).

**Resolution:** the adapter reads `settings["USE"]` once per call — the same
snapshot every version in that result is evaluated against (design decision
7 of the `add-package-info` change).

## 5. `use_reduce(flat=True)` makes OR-group extents ambiguous

`portage.dep.use_reduce` with `flat=True` returns one flat token list: an
OR group's alternatives sit in the same list as standalone atoms, with no
marker telling you where the group started and ended — a standalone atom
between two groups is indistinguishable from a group member.

**Resolution:** the adapter calls `use_reduce(..., flat=False)` in
`_extract_dependencies`, where OR groups arrive as a `"||"` marker followed
by their alternatives as a nested list; `_dependency_entries` collapses the
markers into structured `{"or": [...]}` entries (design decision 4 of the
`add-package-dependencies` change). A unit test pins `flat=False` at the
call site.

## 6. `dep_getcpv` and `get_operator` are deprecated in favour of `Atom`

The module-level helpers `portage.dep.dep_getcpv` and
`portage.dep.get_operator` still exist but carry `.. deprecated::` in their
own docstrings, which point at the `portage.dep.Atom` class instead:
`Atom(...).cpv` yields the version-stripped `category/package-version` and
`Atom(...).operator` the dependency operator.

**Resolution:** the adapter never calls either helper — its structured
entries keep the declared atom strings as-is (design decision 4), so no
call site needs a CPV or operator extraction. Where this codebase later
needs one, `Atom.cpv` / `Atom.operator` is the supported surface (verified
on Portage 3.0.83: both attributes exist and parse operators, slots, and
package-side USE deps).

## 7. `vardbapi`'s first positional parameter is `categories`, and its lazy globals are not thread-safe

`vardbapi.__init__(categories=None, settings=None, vartree=None)` — the
first positional parameter is a legacy `categories` that the class
documents as unused. `vardbapi(settings)` compiles and runs: the settings
object lands in `categories`, `settings` stays `None`, and the constructor
silently falls back to `portage.settings` — a lazy proxy for the
legacy-global settings. The per-call settings snapshot is discarded with
no error. The fallback is also a concurrency hazard: with `vartree=None`
the constructor reads `portage.db[...]`, and the legacy globals are
constructed on first use — inside `_get_legacy_global`, the
`portage._initializing_globals = True` / `del` pair (lines 41–44) has no
reentrancy guard, so concurrent cold calls race: the second thread's `del`
hits the deleted attribute and raises
`AttributeError: 'module' object has no attribute '_initializing_globals'`.

**Resolution:** two halves. The adapter binds settings as a keyword —
`vardbapi(settings=settings)` in `_build_vardb` — so the per-call snapshot
is actually used (design decisions 6/7 of `add-package-info`) and a unit
test pins the binding. And because `vardbapi` reaches the legacy-global
path even with correct settings, the adapter serializes **all** Portage
access on a module lock (`_PORTAGE_LOCK` in `portage_read.py`): Portage's
module-level lazy state assumes a single thread, the MCP server runs tool
handlers in worker threads, and the reads are fast. Note the contrast with
`porttree`: `portdbapi.__init__(mysettings=None)` takes settings first, so
the positional `portdbapi(settings)` binds correctly.

## 8. `aux_get` raises `PortageKeyError` on broken ebuilds — via an expensive, noisy fallback

`aux_get` reads the metadata cache first; when the entry is missing or its
hash is stale it **runs the metadata phase** — a subprocess that sources
the ebuild. If the ebuild is broken (an eclass `die`s in the depend phase,
which stale overlays are full of), the phase fails and `aux_get` raises
`PortageKeyError`. The failed ebuild is added to `_broken_ebuilds` — but
that set is **per `portdbapi` instance**, so every fresh tree handle pays
the metadata-phase cost (and its error output) again. On the reference
host eight packages are in this state, all from overlays whose repositories
carry **no md5-cache at all** (8 of 14 configured repositories have zero
entries — egencache was never run for them).

The error output is also inescapable: the blocks come from the elog echo
module, which hardcodes `EOutput()` — its `quiet` flag is not wired into
the metadata-phase path, and a `sys.stderr` swap does not capture the
output (it reaches the fd regardless). There is no clean suppression
short of monkeypatching Portage internals; the noise is accepted as
bounded (one block per broken ebuild per scan call) and documented in
design decision 14 of `add-use-flags`.

**Resolution:** the adapter wraps `aux_get` in `_build_aux_get`, catching
`PortageKeyError` and `CorruptionKeyError` and turning them into `None` —
the scan records the version under `unreadable` with a reason and
continues. A tree-wide query never fails because one overlay ebuild is
broken, and an unreadable version never earns an "all versions" claim.

## 9. Portage loads no USE descriptions at all

There is no `portage` entry point for USE-flag descriptions — the string
`use.desc` does not appear in the Portage source at all. Descriptions are
external-tool territory (`equery uses`, `eix`), kept in the repositories'
`profiles/use.desc` (present in only 3 of 14 configured repositories on
the reference host) and `profiles/desc/<variable>.desc` (USE_EXPAND
values; the file name is the **lowercased** variable). `profiles/use.local.desc`
exists but is deprecated: its own header says GLEP 56 moved descriptions to
`metadata.xml`, and it is an egencache-generated mirror — sample-verified
byte-identical to the `metadata.xml` `<use>` sections, but absent from
several overlay repositories.

**Resolution:** the adapter reads the sources directly: `use.desc` and
`desc/*.desc` lines are parsed as `flag - description` (`_read_desc_lines`),
and per-package descriptions come from `portage.xml.metadata.parse_metadata_use`
— a public Portage parser for the GLEP 56 `<use>` section, returning
`{flag: {restrict: description}}` with descriptions ordered by language
preference. Portage's own parser uses the stdlib `xml.etree.ElementTree`,
not lxml (a transitive Portage dependency with no stubs), so the adapter's
reader does too. `use.local.desc` is deliberately not used.

## 10. `cpv_all` returns duplicate CPVs across repositories

With multiple configured repositories, `portdbapi.cpv_all()` lists a
version **once per repository** that carries it: 39,613 entries but 39,402
unique CPVs on the reference host — 211 duplicates from overlays that
override main-repository packages. `aux_get` on a duplicated CPV resolves
to the **winning** repository silently, and nothing in the CPV string says
which one won.

**Resolution:** the scan deduplicates the CPV list before reading
(`_scan_tree`), so each version is read once — the winner's data. The
repository name per version comes from `findname2(cpv)`, which returns
`(ebuild_path, repo_path)`, fed through `getRepositoryName`
(`_build_repo_of`). Package entries name the winning repository, and a
package present in several repositories is reported once.

The package search tool (`search_packages`) deliberately does **not**
apply this resolution: its result unit is the `(repository, package)`
pair, so it walks each repository on its own — `cp_all(trees=[repo])`
and `cp_list(cp, mytree=repo)` — reads each version's metadata from that
repository with `aux_get(cpv, keys, mytree=repo)`, and reports one entry
per repository whose copy matches. Duplicates are the point, not an
artifact to collapse (design decision 1 of `add-package-search`; see
[Package search](package-search.md)).

## 11. The atom matcher and the atom validator are not the same thing

`xmatch` and `Atom` disagree at the edges, in the direction that matters
for validation. `xmatch("match-all", "dev-libs")` (a bare category)
returns **zero matches silently** — no error; `xmatch("match-all",
"dev-libs/*")` raises `InvalidAtom`. `Atom("dev-libs")` and
`Atom("dev-libs/*")` both raise. So validation through the matcher would
pass a bare category and answer "no packages" for it — a silently wrong
result — while name globs fail only inside the matcher. Accepted forms
are the same in both: `category/package`, `=cat/pkg-version` with a glob
**after a digit** (`=cat/pkg-0.11*`), operator forms, slot suffixes, and
USE-dependency suffixes.

**Resolution:** validation goes through `portage.dep.Atom`
(`_build_atom_validator`), which rejects both malformed forms loudly —
the `invalid_atom` status of query-conventions — and matching goes
through `xmatch` on atoms that already passed.

## 12. Splitting a CPV is not `rsplit("-", 1)`

The obvious split breaks on revisions: `"app-editors/mg-1.0-r1".rsplit("-",
1)` yields version `"r1"`, not `"1.0-r1"`. Package names may also contain
hyphens, so the boundary is not "the last hyphen" either — it is the
first hyphen after the package name whose remainder is a version.

**Resolution:** the adapter splits through `portage.versions.catpkgsplit`
(`_build_cpv_split`), which returns `(category, package, version, rev)`
with `rev` defaulting to the implicit `"r0"`; the version is reassembled
with its revision unless it is `r0`.

## 13. `load_default_config` demands the root-level trees dict

The set registry loads through `portage._sets.load_default_config(settings, trees)`. Its `_getfiles` helper does `trees["porttree"].dbapi.repositories`, and the set builders reach for `trees["vartree"].dbapi` and `trees["bintree"].dbapi` (the `rebuilt-binaries` builder), so `trees` must be the **root-level** dict from `portage.create_trees(...)` — `trees["/"]`, a lazy-singleton dict keyed `porttree` / `vartree` / `bintree` / `virtuals`, where each value is a tree exposing `.dbapi`. A hand-built `{name: dbapi}` mapping fails immediately: `trees["porttree"].dbapi` raises `AttributeError` (a bare dbapi has no `.dbapi`), and patching that reveals the next gap, `KeyError: 'bintree'`. The outer `create_trees` return is keyed by eroot, so the root level is `trees["/"]`.

**Resolution:** the adapter calls `portage.create_trees(config_root=…, env=…)`, takes `trees["/"]`, and reads `settings` from `trees["/"]["porttree"].dbapi.settings` (verified on Portage 3.0.83). Set *construction* is cheap — the expensive parts (`OwnerSet` file walks, GLSA loads) live in lazy `load()` calls the adapter never makes, so listing needs no warm-up (ADR 0008).

## 14. A set's `creator` is its sets.conf section name, and a duplicate name only warns

Every set object carries `creator` — the sets.conf **section name** that built it (`world`, `system`, … for the global config; `mva sets`, `rion sets` for a repository's own section). That attribute is the only signal separating the user sets (built by the `usersets` section) from everything else; there is no `is_user` flag, and the adapter classifies on `creator == "usersets"`.

A duplicate set name is **not** an error: `SetConfig` appends a "Redefinition of set" note to `SetConfig.errors` and then `psets.update()` lets the later definition silently shadow the earlier one. A user file named `world` would therefore replace the system `world` in the registry with no exception raised.

**Resolution:** the adapter reads `creator` for classification and logs `SetConfig.errors` at WARNING (diagnostics on the stderr log, not tool output — ADR 0002). Because a duplicate only warns, `create_set` refuses any name already in the registry — or already a file on disk — with `set_exists` rather than trusting Portage to catch the shadowing.

## 15. `EditablePackageSet.add()` silently parks an invalid atom

Portage's editable set API (`StaticFileSet` inherits `EditablePackageSet`) does **not** validate on the way in: `add()`/`update()` try `Atom(a, allow_wildcard=True, allow_repo=True)` and, on `InvalidAtom`, move the string into `_nonatoms` instead of raising. An apparently successful `add()` can therefore have stored nothing usable, with no signal to the caller.

**Resolution:** the adapter never routes writes through `EditablePackageSet`. It validates every atom itself — the query-conventions grammar, through the lock-free `Atom` closure `portage_read._build_atom_validator()` returns — before any file edit, reports each rejected atom as `invalid_atom`, and writes the set file by line surgery. An invalid atom is reported, never silently parked (ADR 0009).

## 16. The `usersets` loader skips dotfiles, `~` backups, and `.metadata`, and names a set by its full relative filename

The `usersets` multiset (`StaticFileSet.multiBuilder`) walks the usersets directory and, per file: skips names starting with `.`, ending with `~`, or ending with `.metadata`; and names the set by the file's **full relative path** (a file `foo.bar` is the set `foo.bar`; a file under a subdirectory is named `sub/name`). A set the daemon creates must not collide with those skip rules — a created `.hidden` or `foo~` would never be listed by Portage or by `list_sets`.

**Resolution:** `create_set` rejects names beginning with `.`, ending with `~`, or ending with `.metadata` — alongside `/`, a leading `@`, and emptiness — as `invalid_set_name`, so a created set is always one Portage shows. Dotted names (`foo.bar`) are accepted; the loader keeps them.

## 17. Indexing settings for an absent key raises `NameError`, not `KeyError`

`settings[var]` for a variable the settings do not carry is supposed to
raise `KeyError`. On Portage 3.0.83 it does not: `_getitem` raises the
`KeyError`, and `__getitem__`'s except-handler then calls
`warnings.warn(...)` for its deprecated-key check — but `warnings` is never
imported in `portage/package/ebuild/config.py`'s scope, so the handler
itself dies with `NameError: name 'warnings' is not defined`. The caller
sees a `NameError` instead of the `KeyError` and loses the signal about
which key was missing. Verified with `EMERGE_DEFAULT_OPTS`, which the
target host's configuration does not carry: `settings["EMERGE_DEFAULT_OPTS"]`
raises `NameError`, while `settings.get("EMERGE_DEFAULT_OPTS")` returns
`None` — the `.get` path never enters the broken handler.

**Resolution:** the environment read enumerates `settings.keys()` once and
reads values through `.get()` only — never index settings for a key that
has not been seen in `keys()` (`get_environment` in `portage_read.py`).

## 18. The deprecated `mygcfg` property crashes the same way

`settings.mygcfg` — the raw make.conf dict — is deprecated, and its getter
calls `warnings.warn("portage.config.mygcfg is deprecated", ...)`
unconditionally: the same unimported `warnings` name as trap 17, so
accessing the property raises `NameError` instead of emitting a
deprecation warning or returning the dict. Verified on Portage 3.0.83.

**Resolution:** the environment read never touches `mygcfg`; the per-layer
provenance it needs comes from `settings.configdict`, whose `conf` layer
carries the make.conf content without the deprecated property.

## 19. The vdb installation record carries far more than `cpv_exists`, and its fields differ in coverage

The installed database is consulted by the inspection tools only for
presence, but each vdb entry also carries the installation's own record:
`repository` (the repository the install came from), `USE` (the flags
recorded at build time, host-derived ones included), `BUILD_TIME` (a unix
epoch), `REPO_REVISIONS` (a JSON repository → commit map), `INHERITED`
(the eclasses inherited at build time), and `SIZE`. Coverage measured on
the target host (Portage 3.0.83, 2172 installed packages): `repository`,
`USE`, `BUILD_TIME`, and `INHERITED` for all of them; `REPO_REVISIONS`
for 1883 — the 289 that lack it get `''` from `aux_get`, not a
`KeyError`, because the consolidated metadata reader serves a field the
snapshot never carried as empty. `SIZE` is present everywhere but its
unit is not what the name suggests: `acct-group/adm-0-r3` records `8`,
exactly the byte size of its single CONTENTS file, while
`dev-libs/libev-4.33` records `516378` against a CONTENTS sum of
328008 bytes — neither a consistent bytes nor a consistent kilobytes
reading.

**Resolution:** the adapter reads the record through one
`vardb.aux_get(cpv, _VDB_KEYS)` per installed CPV (`_VDB_KEYS` in
`portage_read.py`), never for an absent CPV — the vdb's `aux_get` raises
`KeyError` for one. An empty record value is definitive: no repository
(`None`), no flags (`()`), no build time (`None`), no revision map
(`None`); a `BUILD_TIME` that is not an integer and a `REPO_REVISIONS`
that is not JSON are corruption and propagate rather than becoming
guessed values. `SIZE` is deliberately not exposed until its unit is
verified — the inconsistency above is the evidence for deferring it.

## 20. The set registry carries no static/dynamic marker, and a set class can come from third-party code

The set registry (`SetConfig.getSets()`) presents every set uniformly, but
they are not uniform underneath. There is no "safe to resolve" attribute:
`_filename` exists on some dynamic sets (`WorldSelectedPackagesSet`,
`WorldSelectedSetsSet`), so the presence of a file cannot classify a set;
`world` is a `DummyPackageSet` and `system` is a `PackagesSystemSet` — both
identified by name, not by class. Worse, a set's class can come from code
outside the `portage` package: the target host's registry carried 22 sets,
one of them — `smart-live-rebuild` — implemented by an installed third-party
package (`smartliverebuild.sets.SmartLiveRebuildSet`, registered through
host configuration), and its `load()` runs that tool's own code instead of
reading files.

**Resolution:** membership resolution (design decision 6 of
`extend-package-inspection`) classifies every set before resolving it: a
provenance guard requires the class module to be `portage` or to start with
`portage.` — a class with no readable `__module__` counts as foreign — and a
whitelist picks which Portage sets are resolved: creator `usersets`,
file-based `StaticFileSet` (imported from `portage._sets.files`; the
`portage._sets` package does not re-export it), name in
`{world, system, security}`, or name ending in `-rebuild` except
`module-rebuild`. Verified on the target host against Portage 3.0.83: 10 of
22 sets included, 12 excluded.

## 21. Resolving some sets mutates the tree or costs tens of seconds

Set resolution is not read-only by nature, and its cost varies by orders of
magnitude. Measured on the target host (Portage 3.0.83):

- `smart-live-rebuild` (third-party, trap 20): as root, resolution passes the
  tool's `euid == 0` gate and spawns VCS processes updating live ebuilds
  ("Updating the repositories...") — working trees mutated from inside a
  library call. As non-root it raises `SLRFailure` after printing "Superuser
  privileges are required!" on stderr. A daemon running as root triggers the
  mutating path.
- `module-rebuild` (Portage `OwnerSet`): 22.6 s isolated — its file-glob
  configuration against per-path vdb mapping. No subprocess; the cost is
  latency alone. (An earlier note during this change's design blamed the
  privileged stderr message on this set — stderr/stdout buffering order
  misattributed it; isolating each set in its own subprocess pinned the
  message to `smart-live-rebuild`.)
- `security` (`NewAffectedSet`): parses every GLSA in the tree per
  resolution — 3872 files on the host, ~2.6 s with a fresh registry; the
  in-process cache does not survive a `load_default_config` rebuild, so
  per-call resolution pays the full cost every time. ADR 0008's strategy
  accepts this with the warm-up plain-reading the GLSA files.
- The graph-built sets (`changed-deps`, `changed-subslot`, `unavailable`,
  `downgrade`): ~0.8–1.4 s each, building dependency graphs.

**Resolution:** the membership whitelist (trap 20) excludes `module-rebuild`
(latency) and the graph family (cost and semantics), and the provenance guard
excludes every third-party set class; `security` is included and accepted at
~2.6 s per call. A whitelisted set whose load raises propagates — the read
tools' convention. Accepted risk: a whitelisted set's own file can `@`-refer
a set outside the whitelist and `getSetAtoms` expands references regardless;
set files are admin-authored, such a reference is pathological, and this
entry is the diagnosis path if one ever appears.

## 22. `CONTENTS` is a line-oriented vdb field with a five-kind grammar, and its paths already carry `EPREFIX`

The installed database's file list lives in each entry's `CONTENTS` file.
Its grammar (verified against `dblink._contents_re` in Portage 3.0.83 and
against the target host's 2172 `CONTENTS` files — 1,776,320 lines, zero
unparsed) is five record kinds, not one:

- `dir|dev|fif <path>` — directories, device nodes, FIFOs; the path runs
  to end of line and may contain spaces.
- `obj <path> <md5> <mtime>` — regular files; the two trailing fields are
  fixed, so the path is whatever precedes them (spaces included).
- `sym <path> -> <target> <mtime>` — symlinks, with the recorded target;
  an older merge generation wrote a stat tuple instead of the mtime, and
  the tuple contains spaces, so it must be detected by its parenthesis
  rather than split on spaces.

`CONTENTS` is a **line-oriented** field: `vardbapi._aux_multi_line_re`
matches it, and `aux_get` serves it verbatim as one string — the
`" ".join(split())` normalisation every other vdb field gets does not
apply. It is absent from the consolidated `metadata` file (trap 19's set
does not carry it), and a version whose `CONTENTS` file is missing is
served `""`, not a `KeyError` — injected packages are exactly that case
(`isInjected` treats a missing `CONTENTS` as an injection marker).

Paths in `CONTENTS` are absolute and already carry `EPREFIX` (the merge
code comments say so explicitly) — prefixing them again double-prefixes.

**Resolution:** the package-files adapter parses the grammar by hand
(`parse_contents` in `portage_files.py`) rather than through `dblink`,
whose constructor drags in settings, scheduler, and merge machinery the
read path does not need; an unrecognized line is logged to stderr and
skipped, never fatal. The line grammar has exactly one home: the
config-updates owner lookup consumes `portage_files.parse_contents_line`
instead of keeping a mirror. Symlink targets are re-read from disk with
`readlink` — the record is the package's claim at merge time, the disk is
the current truth.

## 23. Template unit instances live in per-template cgroup slices, and `User=` templates need instances to resolve

Two systemd facts the package-files service-user resolution leans on,
both verified on the target host:

- **Template instances are discoverable by instance name.** A unit like
  `ly@.service` with `User=%i` resolves only against a concrete instance:
  `systemctl show 'ly@*' --property=Id,ActiveState,UnitFileState` returns
  `Id=ly@tty11.service` with its states (verified). The cgroup layout
  backs it but is version-sensitive: current systemd files template
  instances under per-template slices (`system-ly.slice/ly@tty11.service`,
  verified), not directly under `system.slice` as older documentation
  implies — a cgroup scan written against the old layout silently finds
  nothing.
- **Not every `User=` is a username.** The host's 237 package-owned
  `.service` units carry `User=` on 26 of them, including template
  specifiers (`User=c-%i` on `capsule@.service`) and `User=root` (six
  units). `User=%i` on `user@.service` resolves to a numeric uid string,
  not a name.

**Resolution:** resolution goes through the read-only `systemctl show`
query (ADR 0012) — authoritative across layouts, one call per template
prefix; only `active` or `enabled` instances contribute; expanded values
are validated against `passwd` (by name, or as a uid when numeric) and
discarded when unknown. The cgroup and `*.wants/` alternatives were
rejected: the first is layout-drift-prone (above), the second sees only
enabled units and misses running-but-disabled ones.

## 24. The vdb serves `DEPEND`/`RDEPEND` for installed versions, and dependency tokens need atom normalisation

Reading an installed version's dependency records works —
`vardb.aux_get(cpv, ("DEPEND", "RDEPEND"))` serves both strings for every
matched CPV — with two wrinkles for the `acct-user` scan of the
package-files adapter:

- **Absent fields are served `""`, never `KeyError`** — but only for CPVs
  that exist: `aux_get` raises `KeyError` for an absent CPV (trap 19).
  The scan reads deps only for CPVs `vardb.match` returned, so the
  KeyError path is unreachable by construction.
- **Raw tokens are not `category/package`.** A dependency string carries
  operators, slots, and USE brackets (`>=acct-user/postgres-1`,
  `acct-user/x[foo]`); the `portage.dep.Atom` parser normalises each to
  its bare `cp`. `Atom` also rejects forms the scan never sees (`!`
  blockers raise `InvalidAtom`), so the parse is exception-guarded and an
  unparseable token is dropped.

Coverage caveat, measured on the target host: only 27 of 2172 installed
packages carry an `acct-user/*` dependency, and `dev-db/postgresql`
carries none — dependency-based user discovery is one source among three,
never the whole story (design decision 6 of `add-package-files-tool`).

**Resolution:** the adapter scans the matched CPVs' `DEPEND`/`RDEPEND`
under the same locked phase as `CONTENTS`, extracts `acct-user/*` tokens
by pattern, and normalises each through the injected `Atom` parser; the
core stays Portage-free so the unit suite injects a fake.

## 25. `NewsItem.parse` reports invalid items on stderr, and `isValid()` yields only a boolean

`portage.news.NewsItem.parse` validates an item the way emerge does: the
`News-Item-Format` must fnmatch `[12].*`, and every `Display-If-*`
restriction must be well-formed for that format. An invalid item is
reported through `writemsg_level` — "!!! Invalid news item: …" plus the
offending lines — which in the daemon lands on stderr (ADR 0002); the
public `isValid()` returns a bare boolean and never surfaces the detail.
`parse` also runs `errors="replace"`, so an undecodable byte survives as
replacement text rather than raising.

**Resolution:** the adapter judges validity with `NewsItem.isValid` —
Portage's own judgment, the single source — and phrases its own reason
from the observed header (the `News-Item-Format` value when present, else
the generic failure), reported per item in the tool output. The stderr
lines are accepted as Portage's own error reporting: a host carrying an
invalid item logs one per parse, and no client depends on them.

## 26. `portage.locks.lockfile(wantnewlockfile=1)` locks a sidecar, not the file you pass

With `wantnewlockfile=1`, `lockfile()` creates and locks
`<dir>/.<basename>.portage_lockfile` (umask 000, unlinked on unlock) — the
path you pass is only the sidecar's basis. It raises `DirectoryNotFound`
when the parent directory does not exist. A hand-rolled `os.flock` on the
state file itself is **not** equivalent: `NewsManager.updateItems` — the
scan emerge runs to fill `news-<repo>.unread` — takes exactly this sidecar
lock on the unread file, so only the same mechanism on the same path
serializes against it.

**Resolution:** the mark writes `ensure_dirs` the state directory first,
then take `lockfile(unread_path, wantnewlockfile=1)` around the
read-modify-write of both lists and release it in a `finally` (ADR 0015).

## 27. `NewsItem.isRelevant` wants the `NewsManager`-normalized profile, not a raw path

The `profile` argument of `isRelevant` is the active profile **relative to
the main repository's `profiles/` directory**: the realpath of the
settings' `profile_path` with the `<main repo>/profiles/` prefix removed —
the `NewsManager.__init__` construction. Passing the absolute realpath
instead never matches a `Display-If-Profile: default/linux/amd64/...`
restriction, so every such item would silently read as not relevant. And
when no profile path can be determined, Portage's own `count_unread_news`
bails out entirely rather than guessing.

**Resolution:** the adapter reproduces the `NewsManager` normalization
(`portage.util.normalize_path` + `removeprefix`). With no profile
determined, profile-restricted items are reported not relevant with a
per-item reason — mirroring the bail-out — while the installed and keyword
restrictions still evaluate against the host.

## 28. The news state lives outside the repositories, and `.skip` is emerge's evaluated-once record

The read state is not in the repositories: it is
`<EROOT>/var/lib/gentoo/news/news-<repo>.read|.unread` — `NEWS_LIB_PATH`
is a relative constant, so the settings' `EROOT` must be joined onto it.
Beside them sits `news-<repo>.skip`: when `updateItems` adds a relevant
item to `.unread`, it also records it in `.skip`, so a later scan never
re-adds it — that is what keeps a marked-read item from coming back. Writing
`.skip` would therefore change emerge's notification behavior, and the two
lists are the only safe surface for a writer that is not emerge. GLEP 42
ownership is part of the contract: root-owned, portage-grouped,
group-writable (`664` files — what eselect writes and what the host carries;
Portage's `NewsManager` uses `644` for the files it rewrites, and the flap
between the two is harmless).

**Resolution:** the adapter reads and writes only the two lists, never
touches `.skip`, and never calls `NewsManager.updateItems`; its writes carry
`root:portage` `664` through `apply_secpass_permissions`, created `0775`
when the state directory is missing (ADR 0015).

## 29. The keyword-config loader accepts a narrower atom grammar than the dep layer, and a bare CPV is not an atom

`grabdict_package` parses the first field of each line with
`Atom(k, allow_wildcard=True, allow_repo=True, allow_build_id=True, eapi=None)`
(the exact flags `KeywordsManager` passes for user configuration). Verified
against Portage 3.0.83 with `trash/spike_keywords.py`: plain `cat/pkg`,
version-pinned `=cat/pkg-1.2.3`, operator atoms (`>=`, `<=`, `~`), slot
suffixes (`cat/pkg:3`), repository suffixes (`cat/pkg::gentoo`), and the
wildcards `cat/*` and `*/*` all parse. Rejected: the **bare CPV without `=`**
(`cat/pkg-1.2.3` — the dep layer's most obvious atom form), glob versions
(`=cat/pkg-*`), bare categories (`cat`), bare stars (`*`), and name globs
(`cat/pkg/*`). Line handling: whitespace-split, `#` tokens end the line
(trailing comments drop), lines with no tokens survive (see trap 32), and
repeat atoms merge in line order (`incremental=True`). Invalid atoms are
skipped with a `writemsg`, never raised.

**Resolution:** the keyword adapter validates tool input with the same
`Atom(...)` flags the loader uses — whatever the loader rejects, the tools
reject as `invalid_atom` — and its scanner reproduces the line grammar.

## 30. The recursive keyword-config read skips dotfiles, `~`-suffixed files, and VCS directories — but eats an `eapi` file

`_recursive_file_list` (used by `grabdict_package` with `recursive=1`)
yields regular files whose basename passes `_recursive_basename_filter`
(`not f.startswith(".") and not f.endswith("~")`) and skips the
`portage.const.VCS_DIRS` entries (`CVS`, `RCS`, `SCCS`, `.bzr`, `.git`,
`.hg`, `.svn`) as directories. Verified: `.hidden`, `backup~`, and `.git/**`
are not read; a directory named `eapi` — or a file named `eapi` — is treated
as an ordinary configuration file and its lines parsed as atoms (the
`verify_eapi=False` path never consults it as an EAPI marker).

**Resolution:** the keyword adapter's scanner mirrors exactly this selection
so the records it consolidates are the records Portage reads; the migration's
hidden temporary backup (`.package.accept_keywords.mcp-gentoo-migrating`) is
therefore invisible to the loader by the same rule.

## 31. `getPKeywords` returns only configuration tokens — the caller must seed `ACCEPT_KEYWORDS` before intersecting

`KeywordsManager.getPKeywords(cpv, slot, repo, global_accept_keywords)`
returns the *configuration-side* tokens (profile `package.accept_keywords`
plus the user's `pkeywordsdict` matches); the `global_accept_keywords`
argument only feeds the `~arch` default for profile entries. The real
acceptance model (`getMissingKeywords`, replicated in `getmaskingstatus`)
seeds `pgroups = global_accept_keywords.split()` **first** and then extends
it with `getPKeywords` — the first spike run that skipped the seeding called
a stable package with a redundant `~amd64` record inconsistent
(`acct-user/ollama-0`: tree `amd64`, config `~amd64`, accepted). The
`backupenv` `ACCEPT_KEYWORDS` branch (`_getEgroups`) only matters inside an
emerge run with a backup environment and is empty for the server.

**Resolution:** the keyword adapter computes acceptance as
`pgroups = set(ACCEPT_KEYWORDS.split()) | set(getPKeywords(...))` and never
consults `backupenv`; the formula is cross-checked against
`settings._getMissingKeywords` in `trash/spike_keywords.py` (all probes
consistent).

## 32. A tokenless configuration record means "~arch", materialised at load time

An entry with no keyword tokens (`cat/pkg` alone) is not empty: user entries
get `"~" + kw` for each `ACCEPT_KEYWORDS` token that lacks a `~`/`-` prefix
in `KeywordsManager.__init__`, and profile accept entries get the same
default inside `getPKeywords`. Verified: on an `amd64` host the tokenless
record accepts a `~amd64` ebuild (`getMissingKeywords` returns `[]`), and
`settings.pkeywordsdict` reports the materialised `("~amd64",)`.

**Resolution:** the keyword adapter treats `pkeywordsdict`'s materialised
tokens as the configured truth for read fields, never writes tokenless
records itself (the tools always write explicit tokens), and when it edits a
tokenless record it makes the implied tokens explicit.

## 33. `settings.pkeywordsdict` is the public merged view of both user keyword files, matched through atom specificity

`settings.pkeywordsdict` (a property on the settings snapshot) returns
`{cp: {Atom: tokens}}` merged from **both** `package.keywords` (legacy) and
`package.accept_keywords` in the same `grabdict_package` pass — no
deprecation warning fires for the server because that warning is gated on
`portage._internal_caller`, which the server never sets. Per-version
matching is `ordered_by_atom_specificity(pkeywordsdict[cp], _pkg_str(cpv,
slot=..., repo=...))`, ascending by specificity — the most specific atom
last — and a CP absent from the dict simply has no records. Verified shapes
in `trash/spike_keywords.py` parts B1/B3.

**Resolution:** the keyword adapter reads user configuration through
`settings.pkeywordsdict` + `ordered_by_atom_specificity` for the read fields
and keeps its own line scanner only where file+line provenance is required
(the write tools' reports); it never imports `KeywordsManager` directly and
never sets `portage._internal_caller`.

## 34. Effective acceptance is `getmaskingstatus`'s keyword model: `**` first, then the intersection — and profile keyword groups ride the tree side

The keyword acceptance branch of `getmaskingstatus` resolves in this order:
if `"**"` is in the accepted set (`ACCEPT_KEYWORDS` plus configuration
tokens) the version is accepted **regardless of its `KEYWORDS`** (verified
against the host's live ebuilds `sys-apps/portage-9999` and
`sys-libs/glibc-9999`, whose empty `KEYWORDS` report missing `["**"]` until
`**` is accepted); otherwise acceptance is `mygroups ∩ pgroups`, where
`mygroups = settings._getKeywords(cpv, metadata)` folds in profile-level
`package.keywords` groups (this settles the design's open question: the
effective field follows the fold-in, the configured field stays
user-configuration-only) and tree `KEYWORDS` arrive with `-*` stripped.
Legacy branches also accept a version whose tree keywords contain `*` (any
accept) or `~*` (any testing token accepted) — rare live-ebuild
conventions, kept for fidelity.

**Resolution:** the keyword adapter computes `effective_keywords` exactly in
this order — `["**"]` when `**` is accepted, else the intersection, else the
legacy `*`/`~*` acceptance branches, else empty — sourced from
`settings._getKeywords` and `settings._keywords_manager.getPKeywords`, so the
reported field cannot drift from what emerge accepts.

## 35. `package.mask`/`package.unmask` lines are bare atoms — `grabfile` feeds the whole comment-stripped line to `Atom`

The mask loader (`MaskManager` → `grabfile_package` → `grabfile`) normalises
each line by whitespace, drops every field from the first `#` on, and hands
the **whole remaining line** to `Atom(...)` — a free-text "reason" after the
atom (`cat/pkg some reason`) is not a record: it fails the atom parse
(`--- Invalid atom`) and Portage silently ignores the line. Only a bare
atom — optionally with a trailing comment — is loader-valid; verified
empirically against Portage 3.0.83-r1 on the target host, consistent with
the repository's `profiles/package.mask` (zero trailing-text lines; reasons
live in comment blocks per its contribution rules). This differs from
`package.accept_keywords`, whose loader (`grabdict_package`) splits fields
and carries tokens — the keyword files take trailing words, the mask files
do not.

**Resolution:** the masking adapter (`add-package-masking`) writes bare-atom
records with the reason as a trailing comment (`cat/pkg # reason`), treats
trailing-text lines as invisible (never a record, never removed, never
listed), and its integration suite reads back through `MaskManager`'s merged
view so a format regression fails the tests rather than production.

## 36. The `package.use` loader accepts exact versions only — version globs, bare CPVs, and USE-bracket atoms are silently dropped

The user-config read of `package.use` (`UseManager._parse_user_files_to_
extatomdict` → `grabdict_package(recursive=1, newlines=1,
allow_wildcard=True, allow_repo=True, verify_eapi=False, allow_build_id=True,
allow_use=False)`) validates each line's first field with `Atom(...)`.
Pinned empirically against Portage 3.0.83 (spike output:
`trash/spike_use_flags_output.txt`): accepted forms are the plain CP
(`cat/pkg`), the exact pin (`=cat/pkg-1.2.3`), operators (`>=`, `<=`, `~`)
with exact versions, optional slot (`:3`), optional repository (`::gentoo`),
and build-id suffixes (`-<int>`, leading zeros rejected); `cat/*` and `*/*`
are first-class. Silently dropped — stderr warning, no record — are version
globs (`=cat/pkg-1.2.*`, **stricter than the query-conventions atom grammar,
which allows a glob after `=`**), bare CPVs (`cat/pkg-1.2.3`), bare
categories, the bare `*`, the `=*cat/pkg` star form, and USE-bracket atoms
(`cat/pkg[ssl]` — its own "not allowed to have USE flag(s)" warning from
`allow_use=False`). A tokenless record (`cat/pkg` alone) is accepted with an
empty token list — a no-op for USE, unlike the keyword family's "~arch"
materialisation (trap 32). `newlines=1` appends a `\n` sentinel token to
every line's token list, and duplicate-atom lines merge with tokens
accumulating in file order (`incremental=True`): `cat/pkg ssl` +
`cat/pkg -ssl` yields `('ssl', '\n', '-ssl', '\n')`.

**Resolution:** the `package-use-flags` write validator binds to **this**
grammar — not the read-side query-conventions one — so no write can produce
configuration Portage would drop: version-glob and bracket atoms are
`invalid_atom` in `packages`, and the integration suite reads back through
the loader so a format regression fails the tests, not production.

## 37. The USE_EXPAND colon prefix in `package.use` is a standalone `VAR:` token — a combined `VAR:value` passes through verbatim

The parser (`_parse_user_files_to_extatomdict`) applies a parse-time flag
prefix only to tokens **ending in `:`** (`PYTHON_TARGETS:` → prefix
`python_targets_`), to the following tokens of the same line until the `\n`
sentinel resets it. The intuitive combined single token
`PYTHON_TARGETS:python3_11` is **not** syntax: it passes through verbatim
into the package's USE token list. Verified empirically (spike part C): the
standalone colon form `cat/pkg PYTHON_TARGETS: python3_11 python3_12` and
the bare form `cat/pkg python_targets_python3_11 python_targets_python3_12`
yield **identical** final tokens, and the negated forms likewise
(`PYTHON_TARGETS: -python3_11` → `-python_targets_python3_11`). Reading the
source alone suggested the combined form was equivalent — the spike
disproved it. The method body touches no instance state, so probes can call
it unbound with `self=None`.

**Resolution:** the write tools emit bare flag-form tokens
(`python_targets_python3_12`) into `package.use` records — no prefix state
needed, identical parser outcome; a combined `VAR:value` input fails the
flag grammar and is refused (`invalid_flag`) rather than written as garbage.

## 38. The read facade's USE_EXPAND membership is documented-value-precise — the write side needs prefix matching on the dash-stripped name

`portage_read._expand_of` attributes a flag to a USE_EXPAND variable only on
an exact `f"{stem}_{value}"` match against values **documented** in the
repositories' `profiles/desc/<stem>.desc` files. Pinned empirically:
`python_targets_pypy3_12` (documented) → `PYTHON_TARGETS`, but
`python_targets_zzundoc999` (undocumented) → `None`, and the negated
`-python_targets_pypy3_12` → `None`. The write-side policy must catch
undocumented values too, so classification is prefix-based on the flag
**name**: strip a leading `-` first (the negation is not part of the name),
match case-insensitively (`PYTHON_TARGETS_python3_12` is caught instead of
being treated as a plain flag), and check variable names by exact membership
in the `USE_EXPAND` setting — 52 variables on the reference host, with no
stem-prefix ambiguity among them, and ~200 stem-prefix flags in the host's
effective USE. A bare stem (`python_targets`) matches nothing and stays a
plain flag.

**Resolution:** the write adapter classifies with the dash-stripped,
case-insensitive prefix rule and exact variable membership — never
`_expand_of` — and refuses variable names in both modes and value flags in
global mode with `use_expand_unsupported`.

## 39. USE is incremental — a make.conf `USE=` assignment is additive to the profile's, never a replacement

`USE` (with `USE_EXPAND`, `FEATURES`, and friends) is in
`portage.const.INCREMENTALS`. The settings resolver (`config.py`, the
incremental-variables block) collects every layer's USE strings in precedence
order and resolves them as one sequence of set operations: `flag` adds,
`-flag` discards the positive token, `-*` clears everything seen so far, and
`+flag` is refused with a warning ("Not legal. People assume too much."). The
resolved sorted set is written back as the layer's USE. A bare `USE="flags"`
in `make.conf` therefore **adds to** the profile USE — it does not replace
it. Verified empirically against Portage 3.0.83 in the QEMU VM (spike output:
`trash/spike_use_flags_vm_output.txt`): a fixture `make.conf` whose only line
was `USE="spikeflag_bbb"` yielded a settings snapshot containing all 222
profile flags plus the new token. The source-reading claim "the conf layer
wins over defaults for USE" is false — it holds for non-incremental variables
only.

Three consequences the write tools lean on, all pinned by the same spike:

- the `${USE}`-prefixed append (`USE="${USE} flag"`) keeps the profile flags
  and gains the token — parse-time expansion and incremental resolution
  agree — and chained appends accumulate;
- consolidation equivalence holds: a host-shaped multi-assignment fixture
  (external reference + `${USE}` accumulation lines + a negated token) and
  its consolidated single-assignment form yield identical snapshot USE
  (226 == 226 tokens, empty diff);
- the resolved snapshot drops masked tokens and resolves negated counterparts
  (`-gzip` removed `gzip`; the first run's `alpha` fixture token vanished
  into `profiles/arch/base/use.mask`) — test-fixture tokens must avoid
  masked and architecture names; and a naive consolidation of a fixture whose
  referenced variable is assigned between the `USE` assignments loses the
  value (the spike's S3 counterexample) — the refusal rule for
  position-dependent references is empirical, not theoretical.

**Resolution:** the `package-use-flags` writer appends the `USE="${USE} ..."`
idiom when no assignment exists (the verified form, and the operator-expected
one — a bare append turned out equally additive); its consolidation engine
follows the change's design decision 4, and its refusals are pinned by the S3
counterexample.

## 40. `LocationsManager.load_profiles` swallows a broken parent chain into an empty hierarchy plus stderr noise

A `parent` reference that dangles, or an empty `parent` file, raises
`ParseError` inside `_addProfile` — and `load_profiles` catches it: it
clears `profiles`/`profiles_complex` to `()`, writes `!!! Unable to parse
profile` plus the `ParseError` text through `writemsg` (stderr, unattributed
to the daemon's logging), and returns **normally** (unless
`portage._sync_mode` is set, which silences the noise and keeps the silence
just as empty). An empty hierarchy therefore means two different things: the
profile path was never set (no selection), or the chain is broken. Verified
in the Portage 3.0.83 source (`package/ebuild/_config/LocationsManager.py`,
the `except ParseError` arm of `load_profiles`).

**Resolution:** the profile facade's `_nodes_of` tells the two apart — an
empty result with a profile path set raises `ProfileResolutionError` with a
reason, so `describe_profile` reports the hierarchy section as a failure
instead of a hierarchy that silently looks absent; the `writemsg` noise is
accepted as stderr-only output (ADR 0002/0018) and documented here.

## 41. `varexpand` silently drops `${VAR}` references missing from its map

`getconfig(path, expand=<map>)` substitutes references through `varexpand`,
whose substitution arm reads `if myvarname in mydict: append` — a reference
to a variable **not in the map vanishes from the value without a trace**
(not an error, not a literal). A malformed `${` instead writes
`bad substitution` through `writemsg` and returns `""` for the **whole**
value. So expanding profile `make.defaults` against a hierarchy-local map
loses every reference to a variable from `make.globals`, `make.conf`, or the
environment — precisely the layers a profile file may legitimately mention.
Verified in the Portage 3.0.83 source (`util/__init__.py`, the `varexpand`
loop).

**Resolution:** the profile facade parses `make.defaults` with
`expand=False` — values exactly as written, shlex quote removal, `${...}`
references intact (the `portage_make_conf._parse_value` philosophy) — and
effective, fully expanded values remain the `portage_environment` tool's
job (ADR 0020).

## 42. Cross-repository `parent` references are gated by the repository's `layout.conf`

A `parent` file may name another repository's profile in `repo:profile`
colon form — but `LocationsManager._addProfile` expands it only when the
**referencing** repository's layout declares `profile-formats` containing
`portage-2` (`_allow_parent_colon`); without the gate the colon form is
treated as a relative path and the chain fails to resolve. The target host
carries the case: the `spikyatlinux` overlay's profiles reference
`gentoo:default/linux/amd64/23.0/desktop` and friends, and its
`metadata/layout.conf` declares the format. Hand-walking parent files
without the gate (and without the realpath rule for outside-repo pointers
and the cycle check) resolves such chains wrongly.

**Resolution:** hierarchy resolution delegates to `LocationsManager` itself
behind the typed facade (ADR 0020) — the gate, the realpath rule, and the
cycle check come with it, verified end to end on the target host.

## 43. The resolved hierarchy carries the user custom profile directory when one exists

When `<config_root>/etc/portage/profile` exists, `load_profiles` appends it
to the hierarchy after the tree profiles — as a node whose `location` is
that directory, `user_config` true, and whose EAPI comes from the directory's
own `eapi` file (defaulting to `None`). The directory is user configuration,
not tree data, and it is part of what Portage resolves — a hierarchy report
that stopped at the tree would hide a layer that decides variables. The
target host has no such directory; the behavior is verified in the
Portage 3.0.83 source (`LocationsManager.load_profiles`, the
`CUSTOM_PROFILE_PATH` block).

**Resolution:** `describe_profile` reports the hierarchy exactly as Portage
resolved it, the custom directory included; the layer is named in the
capability docs so a report showing a non-tree leaf is not mistaken for
breakage.

## 44. The `package.license` loader accepts the keyword loader's atom grammar

`LicenseManager._read_user_config` loads the family with
`grabdict_package(os.path.join(abs_user_config, "package.license"),
recursive=1, allow_wildcard=True, allow_repo=True, verify_eapi=False)` —
the same loader shape and flags as the keyword family (trap 29). Verified on
Portage 3.0.83: the accepted entry atoms are the plain `cat/pkg`, the
version-pinned `=cat/pkg-1.0`, the operator forms (`>=cat/pkg-1.0`), the
category and global wildcards (`cat/*`, `*/*`), and the `::repo` suffixes
(`cat/pkg::gentoo`, `*/*::gentoo`); a bare `category/package-version` CPV
with no slash is refused with an "Invalid atom" notice on stderr and dropped,
exactly as the keyword loader refuses it. The recursive read consumes the
same file set as trap 30 (hidden and `~`-suffixed names and VCS directories
skipped).

**Resolution:** the license tools validate their `atom` parameter with the
loader's own `Atom(k, allow_wildcard=True, allow_repo=True, allow_build_id=
True)` grammar (the `portage_keywords` validator pattern), so whatever the
loader refuses the tools refuse; `*/*` is a first-class *target* here — it is
the global lever, never an input refusal as in the keyword family.

## 45. `*/*` `package.license` entries fold into the global `ACCEPT_LICENSE`; `_accept_license` is the folded, group-expanded accept tuple

`config.py` folds the `*/*` records into the global accept list during
construction: `configdict["conf"]["ACCEPT_LICENSE"] =
_license_manager.extract_global_changes(configdict["conf"].get(
"ACCEPT_LICENSE", ""))` — `extract_global_changes` **pops** the `*/*` map out
of `_plicensedict` and appends its tokens to the base string. A `*/*
<license>` record is therefore exactly "add `<license>` to the global accept
list"; per-package records stay in `_plicensedict` and are matched per cpv by
`_getPkgAcceptLicense` through `ordered_by_atom_specificity`. The fold is
idempotent (the pop empties the map), so recomputing it over an already-folded
value is a no-op.

`LicenseManager.set_accept_license_str` (called from `config.py` with the
folded value, defaulting to `"* -@EULA"` when nothing is set) expands license
groups and stores the result in the private `_accept_license` tuple — the
expanded, folded accept list Portage itself evaluates. `expandLicenseTokens`
expands `@GROUP` to its member licenses and keeps a negation as `-TOKEN`
(`-@GROUP` → `-` + each member). The evaluation algebra
(`get_pruned_accept_license` / `getMissingLicenses`) is: `*` accepts every
license, `-*` clears the accepted set, `-X` discards one, a bare `X` is
accepted when the package carries it.

Two traps hide in the status question. First, `getMissingLicenses` does
**not** intersect the accept algebra with a real license inventory: under
`ACCEPT_LICENSE="*"` it returns `[]` even for a name no repository carries,
because `*` accepts whatever string the `LICENSE` field holds. A host-level
"is this real license accepted" answer must apply the algebra over the known
inventory (the `licenses/` directories), materialising `*` as the inventory.
Second, the `* -@EULA` default is applied only when the computed value is
empty: under an isolated config root with a `*/*` record and no `make.conf`,
the folded `*/*` tokens *are* the whole effective value, so the profile
default does not reappear around them.

**Resolution:** the license adapter reads the effective accept list from
`settings._license_manager._accept_license` (folded + expanded by Portage
itself), applies the algebra over the discovered inventory to compute each
license's accepted/declined status, and never routes status through
`getMissingLicenses`. The algebra lives in a pure function (unit-tested with
fakes); only the `_accept_license` read touches Portage.

## 46. License groups are merged across repositories by the `LicenseManager`; `expandLicenseTokens` resolves the nesting

`LicenseManager._read_license_groups` reads `license_groups` from every
profile location **plus** the user config (`abs_user_config`, i.e.
`/etc/portage`) and merges same-named groups with
`setdefault(k, []).extend(v)` — the same group defined in several
repositories unions its members. The merged view is the private
`_license_groups` dict (`{name: frozenset(members)}`); members may reference
other groups (`@GPL-COMPATIBLE`). `expandLicenseTokens(["@GROUP"])` resolves
the references recursively with a circular-reference guard (a cycle is kept
as a bare `@NAME` and warned), an undefined group is kept as a bare `@NAME`
with an "Undefined license group" warning, and a negated group negates every
expanded member. Verified on the target host: `@FREE` (3 raw members, two of
them groups) expands to 389 concrete licenses; `-@GPL-COMPATIBLE` expands to
79 `-`-prefixed tokens.

**Resolution:** the license adapter reads the merged groups from
`settings._license_manager._license_groups` (the raw members) and expands
through `settings._license_manager.expandLicenseTokens` (the concrete list),
so the displayed composition matches what Portage would accept; it never
re-implements the merge or the recursion. Both are private attributes — the
same tier as `settings._keywords_manager` (trap 31) — recorded in the
compatibility manifest.

## 47. The license inventory and group sources are per-repository; an isolated config root exposes only the main repository

The license names live in each repository's `licenses/` directory (one file
per license, the file's content the license text); the group definitions live
in each repository's `profiles/license_groups`. The configured repositories
come from `settings.repositories` (a `RepoConfigLoader`: iterable, `mainRepo()`
names the main repository — gentoo, which removal guards protect), each
`RepoConfig` carrying `name`, `location` (absolute), and `priority`. The base
repository for `show_license` precedence is `mainRepo()`; the overlays are
the rest. Verified on the target host: 10 repositories, the gentoo tree
carrying 661 license files, several overlays defining overlapping groups.

The isolated-config-root seam (`MCP_GENTOO_PORTAGE_CONFIG_ROOT`, the
integration suite's) redirects the **user config** only: with no `repos.conf`
under the isolated root, Portage falls back to the main repository alone —
the overlays are invisible — and the effective `ACCEPT_LICENSE` becomes the
profile default (`* -@EULA`) rather than the host's `make.conf` value. The
license inventory and group list under an isolated root are therefore the
main repository's, which is exactly what the integration tests assert against.

**Resolution:** the adapter enumerates `settings.repositories`, scans each
`location/licenses/` directory (plain file I/O — a missing directory is an
empty contribution, never an error), and merges; `show_license` reads the
base repository first, then the overlays in configuration order. The
integration suite's isolated-root assertions are written against the main
repository's inventory, never an overlay's.

## 48. Explicit atoms remerge even when installed — `--noreplace` is the skip

Verified on the QEMU stand (Portage 3.0.83): `emerge --pretend
app-misc/hello` for an already-installed hello plans `[ebuild   R    ]
app-misc/hello-2.12.3` — the same version, rebuilt. The same call with
`--noreplace` plans nothing. Dependencies never remerge by default, and
`--update` implies `--selective`, so a set update skips up-to-date members —
the remerge cost falls on explicit atoms only.

**Resolution:** the install runner passes `--noreplace` by default (design
decision 5 of `add-package-installation`), which makes the fail-fast restart
loop cheap: merged atoms stay merged, only the failed atom rebuilds.

## 49. Overlay ebuilds require a valid Manifest — a missing or empty one masks as `corruption`

An overlay package without a `Manifest` — or with an empty one (`: > Manifest`
was rejected too) — resolves to `masked by: corruption` and emerge refuses
before any fetch. `ebuild <ebuild> manifest` produces an accepted Manifest
(EBUILD and DIST entries); a hand-written DIST-only Manifest masked as
corruption until regenerated.

**Resolution:** nothing in server code works around this. A corruption-masked
package classifies as a `digest` problem (trap 52); regenerating the
overlay's Manifest is the operator's domain, and the classifier's reason
carries the marker so the LLM can name the remedy.

## 50. Emerge colors output even when redirected, and every failure line appears twice

With stdout redirected to a file (no TTY), the output still carries ANSI
escape sequences (`\e[31;01m*\e[0m …`) unless `--color=n` is passed — and
each failure line is emitted twice: colored in the live stream, plain in the
end-of-run summary.

**Resolution:** the runner passes `--color=n` (the
`source_extraction.emerge_fetchonly` precedent) and strips residual ANSI
sequences before marker matching regardless; classification scans the
captured marker list, so the duplicate is harmless.

## 51. Outside a TTY emerge neither prompts nor hangs: `--ask` exits, config conflicts auto-`._cfg`

Verified: `emerge --ask … < /dev/null` prints
`!!! "--ask" should only be used in a terminal. Exiting.` and exits 1 — it
never blocks on input. And a merge overwriting a modified CONFIG_PROTECT
file (a user-modified `/etc` config, remerged with `emerge -1`) does not
prompt either: Portage writes the new content to `._cfg0000_<name>`, keeps
the live file, prints `* IMPORTANT: config file '<path>' needs updating.`,
and exits 0.

**Resolution:** the runner's fail-fast contract does not depend on prompt
behavior; a host carrying `--ask` in `EMERGE_DEFAULT_OPTS` fails fast with a
recognizable marker instead of hanging. Config-conflict resolution remains
the future etc-update change's domain — the completion result may grow a
conflicts scan over the `._cfg` notice then.

## 52. The failure-marker vocabulary — verified formats on Portage 3.0.83

Verified live with a fake-overlay scenario per class (each doubled per
trap 50):

- build-phase failure: `* ERROR: <cpv>::<repo> failed (<phase> phase):` —
  phases observed: `compile`, `install`, `unpack`;
- per-package failure summary: `>>> Failed to emerge <cpv>, Log file:`
  followed by `>>>  '<workdir>/temp/build.log'`;
- masking: `!!! All ebuilds that could satisfy "<atom>" have been masked.` +
  `!!! One of the following masked packages is required to complete your
  request:` + `- <cpv>::<repo> (masked by: <reason>)` — reasons observed:
  `package.mask` (mask class), `missing keyword` (unstable class),
  `corruption` (digest class, trap 49);
- unresolvable atom: `emerge: there are no ebuilds to satisfy "<atom>".` +
  `emerge: searching for similar names...` (plus `Maybe you meant`
  suggestions);
- blocker (resolution phase): `[blocks B      ] <other> ("<other>" is hard
  blocking <cpv>)` + `* Error: The above package list contains packages
  which cannot be` / `* installed at the same time on the same system.`;
- fetch failure: `!!! Couldn't download '<file>'. Aborting.` after
  per-mirror errors (`ERROR 404: Not Found.`,
  `Connecting to 127.0.0.1:1... failed: Connection refused.`);
- digest mismatch: `Refetching... File renamed to
  '<distfile>._checksum_failure_.<suffix>'` — after which Portage re-fetches
  on its own, and when that re-fetch fails the final error is fetch-shaped:
  classification must let the digest marker win over later fetch errors;
- sandbox violation: `* ACCESS DENIED:  open_wr_creat:      <path>`;
- lock contention: NOT staged live (merge-phase timing is too tight to hit
  reliably) — the `[Aa]nother [Pp]ortage process` / `Waiting for lock`
  markers are best effort and unverified; the `source_extraction` precedent
  applies: report the output tail, never retry;
- USE-change, license, and slot-conflict messages were not staged; the
  documented formats ("The following USE changes are necessary", "The
  following license changes are necessary") are unverified on this stand.

**Resolution:** the classifier (`install_runner`) encodes these patterns as
an ordered marker table; anything unrecognized degrades to class `unknown`
with the captured text (spec: package-installation). Digest markers are
evaluated before fetch markers.

## 53. The crash-summary lines and the work-directory layout — verified on a failed compile

A failed build prints (both variants of trap 50):
`* The complete build log is located at '<wd>/temp/build.log'.`,
`* The ebuild environment file is located at '<wd>/temp/environment'.`,
`* Working directory: '<wd>'`. The work directory
(`<PORTAGE_TMPDIR>/portage/<cat>/<pf>/`, verified at
`/var/tmp/portage/<cat>/<pf>/` on the stand) holds: the empty phase markers
`.setuped`, `.prepared`, `.unpacked`, `.configured`, `.die_hooks`; `temp/`
with `build.log`, `environment`, and `logging/`; `build-info/<pf>.ebuild` —
the snapshot of the ebuild the build actually used; `work/` with the sources;
`files` symlinked into the repository's package directory; `.ipc/`,
`distdir/`, `empty/`, `homedir/`. The PF directory and `work/` are
`0700 portage:portage` — only the root daemon reads them (deployment docs).

**Resolution:** `package_install_work_files` prefers the `Working directory:`
line the runner recorded for the run and falls back to a settings-derived
scan; phase reporting reads the markers (`.setuped` included); every
artifact entry carries path, existence, size, and mtime.

## 54. An explicit `--keep-going=n` overrides `EMERGE_DEFAULT_OPTS`' implied `-k`

The stand's make.conf carries `EMERGE_DEFAULT_OPTS="--getbinpkg"`, and
`--getbinpkg` implies `--keep-going`. A run of
`emerge --keep-going=n <failing A> <failing B>` stopped at A: B was never
attempted (one failure-marker pair in the log, no second build) — the
command-line option beats the default-opts merge.

**Resolution:** the runner's fail-fast invariant (always pass
`--keep-going=n`) holds even on hosts whose default options imply `-k` —
verified, not assumed (design decision 3).

## 55. The per-package success markers, and emerge's own news notice

Package start: `>>> Emerging (N of M) <cpv>::<repo>`; merge:
`>>> Installing (N of M) <cpv>::<repo>`; per-package success:
`>>> Completed (N of M) <cpv>::<repo>` — all three carry the `::repo`
suffix. A run with unread GLEP 42 news ends with
` * IMPORTANT: 26 news items need reading for repository 'gentoo'.` +
` * Use eselect news read to view new items.` — emerge itself surfaces the
news after merges.

**Resolution:** the runner tracks the current package and the merged list
from the `Emerging`/`Completed` marker pair, stripping the `::repo` suffix;
the post-success news snapshot rides the completed result (spec:
package-installation), corroborated by emerge's own notice.

## 56. Pretend timing: resolution is the slow part, and it scales with the set

On the QEMU stand with its minimal world,
`emerge --pretend --deep --update @world` resolved in 5.7 s (7.0 s wall).
On the host's 584-atom `@world`, the same command took 1 m 51 s wall —
109.35 s of dependency resolution (backtrack 1/20).

**Resolution:** the asynchronous pretend contract holds — the plan arrives
through `install_status`, and no synchronous timeout path is needed (design
decision 14).

## 57. The merge-list grammar is rendered by `_emerge/resolver/output*.py` — read the source, not the man page

The pretend merge list — the planning report the installation capability
parses — is rendered by `_emerge/resolver/output.py` and
`_emerge/resolver/output_helpers.py` of the installed portage (3.0.83,
read on the host; the man page documents the symbols but not the layout).
Verified facts the parser encodes:

- **Entry prefixes**: `pkg.type_name` — `ebuild` or `binary` — for merges;
  the literal `blocks` for blocker annotations (symbols `b` satisfied,
  `B` unresolved); and the `operation` padded to 13 (`nomerge`,
  `uninstall`) for non-merge entries.
- **The symbol field is seven fixed positions** (`PkgAttrDisplay.__str__`):
  interactive `I`; new/reinstall `N`/`r`; new-slot/replace `S`/`R`;
  fetch-restriction `F`/`f`/binhost `g`; update `U`; downgrade `D`; and the
  keyword mask `#` (hard), `*` (missing), `~` (unstable) — the mask column
  prints only at verbosity > 1 (`include_mask_str`).
- **Verbosity maps `--verbose`→3, unset→2, `--quiet`→1**
  (`_DisplayConfig`), and slot, repository, and per-package size print
  **only at 3** — a pretend run without `--verbose` reports entries with
  no slot, no repository, and no size. USE strings print from 2, but the
  change markers come from `_create_use_string`: `*` (transition), `%`
  (added or removed) as **suffixes** on the token (`doc%*`, `(-doc%)`,
  `-22*`); a bare `-flag` is not a change marker.
- **Sizes are locale-grouped**: `localized_size` formats through
  `locale.format_string(grouping=True)` — the captures carry U+202F
  (narrow no-break space, `213\u202f547 KiB`) where another locale carries
  none. A size parser must normalize every grouping separator.
- **The summary line is portage's own arithmetic**: `Total: N package(s)
  (X upgrades, Y downgrades, Z new, W in new slots, V reinstalls, U
  binaries, T uninstalls, I interactive), Size of downloads: <size>`,
  optionally followed by a `Fetch Restriction:` line and a
  `Conflict: N blocks (all satisfied)` / `(N unsatisfied)` line (printed
  only when the graph contains blocks; `output_helpers.py`) — the tool
  reports these numbers, never recomputes them. After the plan, portage
  appends `!!!` problem notices (a broken world file, masked-or-missing
  members — with the atom list on the **next bare line**) and the news
  notices.

**Resolution:** the parser (`src/mcp_gentoo/emerge_plan.py`) encodes this
grammar with the verbatim fields kept beside the parsed ones, and the
runner passes `--verbose` for every pretend run so the full grammar
prints. The captures live under `tests/integration/fixtures/emerge-output/`
(`verbose-world-update-console.log`, `host-world-update-verbose.log`).

## 58. The config-conflict notice has two shapes, and it is a state scan

`chk_updated_cfg_files` runs at the end of **every** emerge invocation and
scans the CONFIG_PROTECT state (`portage.util.find_updated_config_files` — a
recursive `find` per protected directory). Its output depends on what it
finds, not on what the run did:

- exactly one pending file under a protected entry → `* IMPORTANT: config file
  '<live path>' needs updating.` — the live path is the pending name minus its
  `._cfgNNNN_` prefix (`r7-conf1.log`);
- several pending files under one protected directory → `* IMPORTANT: N config
  files in '<dir>' need updating.` — files in subdirectories are counted and
  attributed to the **parent** protected directory (`c1-conf-basic.log`: two
  conflicts, one aggregated line for `/etc`);
- conflicts left by earlier runs are re-noticed on every run: the `c2`
  remerge produced no new `._cfg` file yet still printed "2 config files in
  '/etc' need updating" — the notice reports state, not the run's doing.

**Resolution:** never parse the notice — it is ambiguous (two shapes,
parent-directory attribution, cross-run reporting). The state glob scan of
`._cfg????_*` under CONFIG_PROTECT minus CONFIG_PROTECT_MASK is the source of
truth (`add-config-file-updates`, design decision 1; trap 51 captured the
non-TTY behavior). Captures: the `c0`–`c4` logs and `c1`/`c3`/`c4` layouts
under `tests/integration/fixtures/emerge-output/`.

## 59. After a conflict merge the vdb records the *new* default, and confmem rejects identical updates

Verified (`c5-vdb-md5.txt`, `c7-final-state.txt`): when a merge protects a
modified config, the new version's vdb CONTENTS entry carries the md5 of the
**new default** — the `._cfg` file's content — not of the kept live file:
`obj /etc/mcgtest.conf 278ae748…` equals `md5sum /etc/._cfg0000_mcgtest.conf`
while the live file hashes to `521885fc…`. A live-vs-vdb comparison therefore
cannot mean "the admin modified it": it is true of every unresolved conflict.
confmem (`/var/lib/portage/config`, `CONFIG_MEMORY_FILE`) holds the md5 of the
last produced update per path, and a remerge whose content matches it is
silently rejected — no new `._cfg`, live untouched (`c2-conf-remerge.log`: the
merge ran to completion and the file list grew nothing).

**Resolution:** the `list_config_files_updates` live-vs-vdb flag is documented
as what it is — "the live file differs from the package's record", i.e.
unresolved — and the diff of the live file against the pending one stays the
primary merge signal. Resolution tooling never writes confmem; Portage owns it.

## 60. Version numbering, symlink forcing, and the `.blk` myth

One live path can carry several pending versions: each distinct update content
gets the next `._cfgNNNN_` number (`c7-final-state.txt`: `0000`/`0001`/`0002`
after the 1.1→1.2→1.3 upgrades, all three kept), while identical content
reuses the existing file (`new_protect_filename` re-offers it on an md5
match). A symlinked live file against a regular-file update **forces**
protection (`c4`: the live `sub.conf` was a symlink by then, and the 1.3 merge
still produced `._cfg0002_sub.conf` — bug #523684's path). And no `.blk` file
appears anywhere: `find / -xdev -name '*.blk'` after four conflict merges
returns nothing (`c6-blk.txt`) — the `.blk` claim in INSTALL.md and ADR 0026
was wrong and is corrected in both.

**Resolution:** resolvers key on the live path and treat every `._cfg????_*`
sibling as pending; `accept_new` takes the highest number; diff and draft
tools accept an explicit pending selection. Symlinked live configs are an
honest `unsupported_file_type` refusal in v1 (`add-config-file-updates`).

## 61. Building a throwaway conflict-test overlay — four gotchas

The `mcgtest` recipe (rebuilt 2026-12-16 for this research; the old stand's
overlay is gone with the VM overlay) cost an hour of debugging. What works:

- the layout is `<repo-location>/<category>/<package>/` — the category
  directory is **required** (`/usr/local/portage/mcgtest/mcgtest/mcgtest-conf/`);
  packages directly under the repo root are invisible to `cp_list`;
- the category must be listed in **`/etc/portage/categories`** — categories
  are read from `profile_and_user_locations` (the profile chain plus
  `/etc/portage`), the repo's own `profiles/categories` is not consulted for
  validity, and an unlisted category silently empties `cp_list`;
- the repo needs `metadata/layout.conf` with `masters = gentoo` and
  `profiles/repo_name`; every ebuild needs a `Manifest` (`ebuild … manifest`)
  or it is corruption-masked (trap 49), and a source-less ebuild needs
  `S="${WORKDIR}"` or the install phase dies;
- `insinto` applies to the **following** `doins` — two `insinto` before two
  `doins` install both files into the last directory.

**Resolution:** these traps plus the `c*` captures are the fixture for the
scanner semantics; task 10.1 of `add-config-file-updates` rebuilds the overlay
the same way for the end-to-end run.

## 62. The `package.env` loader merges same-atom records across files, and `*/*` never reaches `_penvdict`

The `package-env` spike (read against Portage 3.0.83 source and the live host's
`/etc/portage`) pinned the loader the four tools and the `inspect_package`
`envs` field read through:

- `package.env` loads through `portage.package.ebuild.config` via
  `grabdict_package(recursive=1, allow_wildcard=True, allow_repo=True,
  verify_eapi=False, allow_build_id=True)`. The loader does **not** pass
  `allow_use`, so it keeps its `True` default — a USE-bracket atom
  (`cat/pkg[foo]`) is grammatically accepted, unlike `package.use`, which passes
  `allow_use=False` and drops them (trap 36). The atom grammar is otherwise the
  keyword/mask loader's: `category/package`, `=category/package-version`,
  `category/*`, `*/*`, `::repo`, and build-id forms.
- `grabdict_package` **merges** a same-atom record across every file of the
  directory — `atoms.setdefault(k, []).extend(v)` — so an atom named in three
  files yields one record whose value is the concatenation of the env names,
  duplicates included (verified live: `dev-python/numpy` →
  `['lto.conf', 'lto.conf', 'no-march-native.conf']`).
- The merged records land in `settings._penvdict` — an `ExtendedAtomDict` keyed
  by `cp`, value `{atom: [env names]}` — materialised at config-load, so no
  `setcpv` is needed to read it (verified live).
- A `*/*` record is **popped before `_penvdict` is built** and folded into the
  global conf (`config.py`: `penvdict.pop("*/*")` → `_grab_pkg_env` →
  `conf_configdict`), so `*/*` is never a `_penvdict` key (verified live) and
  its env names are recoverable only from a scan of `package.env`.
- Per-version matching is `ordered_by_atom_specificity(cpdict, pkg)` (trap 33):
  it takes a plain `{atom: value}` dict and a `_pkg_str`, returns the matched
  value groups least-to-most specific, and needs no separate `repo` argument
  when the `_pkg_str` was built with `repo=…` (`helper.py` only appends the repo
  separator when `pkg` has no `.repo`).
- An env name is relative to `os.path.join(PORTAGE_CONFIGROOT, "env", name)` and
  carries its extension (`lto.conf`); a record naming a missing file produces
  only a silent `writemsg` (`noiselevel=-1`, "references non-existent file") and
  the build continues.

**Resolution:** the `package-env` adapter scans `package.env` with
`config_files` (the one source of truth the list, `inspect_env`, and the
`inspect_package` `envs` field all read), replicating the loader's cross-file
merge — group the records by atom and concatenate the env names in scan file
order — then matches a version's `cp` with `ordered_by_atom_specificity`
(compat-gated, trap 33), dedupes the env names keeping order (a multi-file
merge duplicate is not a second application), and prepends the `*/*` env names
recovered from the scan (least specific first). The QEMU parity test asserts the
reported `envs` equal the env files Portage's own settings apply.

## 63. `--update`, `--newuse`, and `--changed-use` each imply `--selective`

Portage 3.0.83, `_emerge/create_depgraph_params.py`: the `selective`
parameter is set when any of `--update`, `--newrepo`, `--newuse`,
`--reinstall` (`--changed-use` maps to `--reinstall=changed-use` in
`_emerge/main.py`), `--noreplace`, `--changed-deps`, `--changed-slot`, or
`--selective` is present; the man page agrees for each («This option also
implies the --selective option»). Verified live: `emerge --pretend
--changed-use <installed atom>` with unchanged USE plans **nothing**,
where the same call without the flag plans `[ebuild   R    ]` (trap 48).
Stand capture: `tests/integration/fixtures/emerge-output/facts-63-selective-implications.log`.

**Resolution:** the runner omits `--noreplace` when `update` is set (the
flag would be redundant), and the tool contract documents that
`noreplace: false` loses its remerge meaning whenever `update`, `newuse`,
or `changed_use` is set — `--selective` is implied in all three.

## 64. `--noreplace` does not cancel a USE-change rebuild

Verified live on Portage 3.0.83: with an installed package whose enabled
USE differs from its build (forced through a throwaway `PORTAGE_CONFIGROOT`
copy with one `package.use` entry — the host vdb untouched, `--pretend`
only), `emerge --pretend --noreplace --changed-use <pkg>` still plans
`[ebuild   R    ]` for the package **and its USE-changed dependency
chain**. The rebuild-node bookkeeping (`_reinstall_nodes`,
`_emerge/depgraph.py`) outranks the selective skip: a package marked for a
USE rebuild rebuilds under `--noreplace` too. Stand capture:
`tests/integration/fixtures/emerge-output/facts-64-noreplace-does-not-cancel-drift.log`.

**Resolution:** `install_packages` with `changed_use`/`newuse` rebuilds
USE-drifted atoms even under the default `noreplace: true` — the restart
loop stays cheap (nothing drifted, nothing merges), and USE drift gets
repaired by a restart instead of being skipped forever.

## 65. Without `--update`, an explicit atom resolves to its installed version

`_emerge/depgraph.py` (`avoid_update`): when `--update` is absent, the
matcher returns the installed package for an atom it matches — an installed
atom remerges at its installed version and is never upgraded to a newer
one in the tree (verified live: `emerge --pretend` of an installed atom
plans `R` of the installed cpv; the upgrade semantics belong to `--update`
alone — man page: «Updates packages to the best version available»).

**Resolution:** the tool's base behavior is a plain install — an installed
atom remerges at its version (trap 48), and upgrades happen only under
`update: true`. The docstring says so; «just install» never means
«upgrade».

## 66. `--deep` is a no-op on the install path

`--deep` deepens *update* decisions — «instead of checking only the
immediate dependencies of the packages» (man page) — catching library
upgrades no package lists directly. Without `--update` there are no
update decisions to deepen (trap 65), and fresh-install dependencies are
resolved transitively anyway. Verified live: `emerge --pretend --noreplace
[--deep] <atom>` plans identically with and without the flag. Stand
capture: `tests/integration/fixtures/emerge-output/facts-66-deep-noop-install-path.log`.

**Resolution:** the tool documents `deep` as meaningful only with
`update`. The flag still passes through verbatim — the caller's intent is
preserved in the argv, and the docs state the no-op rather than hiding it.

## 67. `--newuse` strictly subsumes `--changed-use`

`_emerge/depgraph.py` (`_reinstall_for_flags`): the `newuse` branch
computes the IUSE symmetric difference (a flag added to or removed from
the ebuild) **unioned with** the enabled-flags symmetric difference the
`changed_use` branch computes, and the `changed_use` branch is an `elif` —
unreachable when `--newuse` is set. So `emerge --newuse --changed-use
<atom>` behaves as `--newuse` alone, and `--newuse` fires in strictly more
cases: IUSE changes across a revbump and toggles of disabled flags
included. Verified live: both flags plan the same `R` set for an enabled-
flag change. Stand capture:
`tests/integration/fixtures/emerge-output/facts-67-newuse-subsumption.log`.

**Resolution:** the tool documents the subsumption in its description
(«passing both behaves as `newuse` alone»); the runner passes both flags
through verbatim when both are set — harmless, and identical to emerge's
own CLI.

## 68. USE changes among merge nodes switch the resolver to complete-graph mode

`--complete-graph-if-new-use` defaults to `y` (man page;
`_emerge/depgraph.py`): when an installed package among the graph's merge
nodes will change USE or IUSE, the resolver enables complete traversal
even without `--deep`. This is why the rebuild flags reach USE-drifted
*dependencies*: verified live, a forced `package.use` change re-planned
the package and its dependency chain (`R` entries with `*` transition
markers) with no `--deep` in the command.

**Resolution:** no server code depends on this; it explains the plan shape
when `changed_use`/`newuse` is set — dependency rebuilds appear without
`--deep`, and the resolution time grows with the complete graph.

## 69. `emerge --depclean --pretend` prints a classic removal block, not the resolver merge list

The depclean pretend output carries **no merge-list entries at all**
(`grep -cE '^\['` over the stand capture: 0) — the `[prefix field] rest`
grammar of trap 57 and its `uninstall`/`nomerge` operation entries never
appear on this path. The removal list is the classic block format
`emerge --unmerge` uses (u1): the package name with
`selected:`/`protected:`/`omitted:`, the `All selected packages:
=cat/pkg-ver` line, then the `>>> 'Selected' packages are slated for
removal.` notices — plus depclean's own summary block (`Packages
installed:`, `Packages in world:`, `Packages in system:`, `Required
packages:`, `Number to remove:`). The empty case prints
`>>> No packages selected for removal by depclean` followed by
`>>> To see reverse dependencies, use --verbose` and the same summary
with `Number to remove:     0`. Verified live on Portage 3.0.83. Stand
captures: `tests/integration/fixtures/emerge-output/d1-depclean-pretend.log`,
`d2-depclean-empty.log`, `d10-unmerge-batch-25.log` (the block format is
shared with the unmerge output).

**Resolution:** the depclean planner parses the classic block grammar it
shares with the unmerge output plus the summary block — not the merge
list. Per-target slot, repository, and file summaries come from the vdb
and the check's file snapshot, because the removal block carries identity
and version only (trap 70).

## 70. `--verbose` adds a keep-reason dump to depclean pretend and nothing to the removal list

Verbosity 3 on the depclean pretend inserts a `pulled in by:`
reverse-reason dump for **every installed package** between
`Calculating dependencies ... done!` and `>>> Calculating removal
order...` — 751 entries, 5182 lines versus 39 — while the removal block
and the summary are byte-identical to the non-verbose run. Neither
verbosity prints a slot, a repository, or a size for the candidates: the
verbose enrichment the install pretend relies on (trap 57) belongs to the
merge-list path, which depclean never takes. Verified live on Portage
3.0.83. Stand captures: `d11-depclean-pretend-verbose.log` against
`d1-depclean-pretend.log`.

**Resolution:** the depclean planner runs **without** `--verbose` — the
39-line shape is the whole contract. The dump matters only if
`EMERGE_DEFAULT_OPTS` injects `--verbose` (the runner deliberately passes
no `--ignore-default-opts`): then its lines surface as raw report lines,
never dropped (query-conventions).

## 71. Depclean aborts with exit 1 on two pre-removal failure classes

Both abort before any removal list, and both exit 1 with raw `!!!`/`*`
lines. (a) **Set configuration errors**: a world-set reference to a
non-existent set (`/var/lib/portage/world_sets` holding
`@definitely-not-a-set-xyz`) prints
`!!! The set 'selected' contains a non-existent set named …` (twice —
`selected` and `world`) and `!!! Aborting due to set configuration
errors displayed above.` (d4 — the same class a broken user set produces
on any host). (b) **Unresolved dependencies**: when the tree moved past
the installed system, the resolver refuses to plan — `* Dependencies
could not be completely resolved due to the following required packages
not being installed:` with the pull-in chain and `* Have you forgotten to
do a complete update prior to depclean?` (d3 — a fresh golden after
sync: `efibootmgr-18-r2` requires `sys-apps/pciutils`, not installed).
Verified live on Portage 3.0.83.

**Resolution:** both classify as `unknown` with the raw lines as the
reason (design decision 8 of `add-package-depclean`) — no distinct class;
the check report surfaces the lines verbatim so the operator sees
portage's own remedy advice.

## 72. `--with-bdeps=y` is the depclean default on 3.0.83; `--ask` and `--jobs` are inert on the pretend run

The depclean pretend output is byte-identical with and without
`--with-bdeps=y` (d1 versus d5): build dependencies are accounted for by
default, so the flag changes nothing on this Portage. `EMERGE_DEFAULT_OPTS`
injected into a non-TTY pretend run is harmless: `--ask` is ignored
(exit 0, full list — the trap 51 `--ask` refusal belongs to merge runs,
which have something to ask about), and `--jobs=8` has no effect because
pretend compiles nothing (d6, d7). Verified live on Portage 3.0.83.

**Resolution:** the `with_bdeps` tool flag maps to `--with-bdeps=y` for
hosts whose default differs; on 3.0.83 it is a no-op, and the default is
portage-as-is (no flag passed). The injection surface that matters is the
real unmerge run, whose argv and markers are already verified (u1, d9,
d10).

## 73. The depclean preamble overstates `package.provided` removal: world membership wins

The preamble claims «Packages that are listed in package.provided … will
be removed by depclean, even if they are part of the world set.» The
stand shows the opposite: the single depclean candidate placed in **both**
the real world (`/var/lib/portage/world`) and `package.provided` was not
selected (`Number to remove:     0`, the world count raised by one), while
the same package with `package.provided` alone remained a candidate.
Verified live on Portage 3.0.83. Stand captures:
`d8-depclean-provided-world.log` against `d1-depclean-pretend.log`.

**Resolution:** the docs page describes protection in world-set terms —
the native `emerge --noreplace` workflow — and does not repeat the
preamble's provided claim as behavior. The `!!!` lines the run prints are
surfaced verbatim regardless (query-conventions), so the operator sees
portage's own text without the server endorsing it.

## 74. Unmerge atom lists: exact forms validated, and `qlist -I` is not a cpv source

Verified live on Portage 3.0.83. A batch of 25 `=cat/pkg-ver` atoms
unmerges in one run with `>>> Unmerging (i of 25)` numbered 1..25 and
exit 0 (d10) — the per-package marker regex scales to depclean-sized
lists. Two invalid forms fail before any removal: a `=`-atom without a
version (`=acct-group/adm` → `!!! '=acct-group/adm' is not a valid
package atom.`, exit 1) and an empty atom list (`emerge unmerge can only
be used with specific package names`, exit 1). Tooling fact for building
such lists on the stand: `qlist -I` prints bare `cat/pkg` names, not
cpvs — the vdb directories `/var/db/pkg/*/*` are the cpv source. Stand
capture: `d10-unmerge-batch-25.log`.

**Resolution:** the depclean executor passes the check record's cpv atoms
verbatim (the `=cpv`/slot-qualified forms the removal capability already
resolved); handlers validate atoms per the query-conventions grammar
before the run, so the two invalid forms never reach emerge from the
server.

## When the traps resurface

A routine `emerge -u sys-apps/portage` can move this API. The typed adapter
confines the damage to one module, the integration suite exercises real
Portage so breakage surfaces on a test run rather than in use, and this page
is where the diagnosis starts: check the traps first, then the Portage
version the adapter was verified against.

Since `add-portage-compat-gate` (ADR 0023) the first line of defence is the
compatibility gate: `src/mcp_gentoo/portage_compat.py` records the
call-contract manifest of the surface this page describes, and the server
verifies it against the installed Portage at startup — `make doctor` runs
the same check. Shape drift (renames, moves, signature changes) is caught
before the service serves, and the failure report names the manifest entry
and the trap recorded here. Semantic drift — the same shape with different
behaviour, the trap-21/trap-26 class — passes the gate and surfaces as a
drift warning at the facade's swallowing sites instead of an empty answer.
Either way this page remains where the diagnosis starts, and when a Portage
update forces an adaptation, code, manifest, and this page are updated
together in one change.