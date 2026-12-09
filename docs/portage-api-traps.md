# Portage API traps

The typed adapter (`src/mcp_gentoo/portage_read.py`) is the only module in
the shipped package that imports `portage`, and its entry points were
verified against **Portage 3.0.83** on the target host by running them — not
read from documentation. Published tutorials predate Portage 3.x and mostly
do not import. Four traps cost the original spike its time; they are recorded
here so implementation and future maintenance do not rediscover them. Each
is also marked at its call site inside the adapter.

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

## When the traps resurface

A routine `emerge -u sys-apps/portage` can move this API. The typed adapter
confines the damage to one module, the integration suite exercises real
Portage so breakage surfaces on a test run rather than in use, and this page
is where the diagnosis starts: check the four traps first, then the Portage
version the adapter was verified against.