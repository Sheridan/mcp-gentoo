# Portage API traps

The typed adapter (`src/mcp_gentoo/portage_read.py`) is the only module in
the shipped package that imports `portage`, and its entry points were
verified against **Portage 3.0.83** on the target host by running them — not
read from documentation. Published tutorials predate Portage 3.x and mostly
do not import. Four traps cost the original spike its time, two more were
verified while building the dependency core, and one more surfaced under
concurrent load; they are recorded here so implementation and future
maintenance do not rediscover them. Each is also marked at its call site
inside the adapter.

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

## When the traps resurface

A routine `emerge -u sys-apps/portage` can move this API. The typed adapter
confines the damage to one module, the integration suite exercises real
Portage so breakage surfaces on a test run rather than in use, and this page
is where the diagnosis starts: check the traps first, then the Portage
version the adapter was verified against.