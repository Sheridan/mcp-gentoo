# 0017. The make.conf write boundary: one sanctioned writer, one tool list

The USE-flag write capability (`package-use-flags` of
`add-use-flag-write-tools`) is the first in the project to write
`make.conf`: the global mode of `flag_on`, `flag_off`, and `flag_rm` edits
the `USE` assignment there. `package-keywords` and `package-masking`
explicitly promise never to touch it; this capability does, under a boundary
of its own — the fourth write-boundary decision after the sets
([ADR 0009](0009-sets-write-boundary.md)), the repositories
([ADR 0010](0010-repository-write-boundary-and-sync-guard.md)), and the news
state ([ADR 0015](0015-news-write-boundary.md)).

The facts that shape it were verified against Portage 3.0.83 on the target
host (traps 36–39 in `docs/portage-api-traps.md`; the spike output lives
under `trash/`):

- `make.conf` is parsed flat by `getconfig`'s shlex — `KEY=VALUE`
  assignments with an optional `export` and emulated `source` statements.
  Shell control flow is unparseable by Portage itself, so a conservative
  line-level policy covers everything Portage accepts.
- `USE` is one of `portage.const.INCREMENTALS`: the resolver applies every
  layer's USE strings as one sequence of set operations, so a bare `USE=`
  assignment in `make.conf` is additive to the profile USE — never a
  replacement.
- The `${USE}` accumulation idiom is lossless to consolidate into the first
  assignment's position when the file's references are position-independent;
  position-dependent references (a variable assigned between the `USE`
  assignments, or a non-`USE` line between them referencing `${USE}`)
  change what the file expands to and are refused.

What this commits to:

- **The permitted-tool list.** The tools that may write `make.conf` are
  exactly `flag_on`, `flag_off`, and `flag_rm` — global mode only (the
  per-package mode writes `package.use`, never `make.conf`). A future tool
  that needs `make.conf` — profile switching is the known candidate in
  `TODO.md` — joins this list through its own change and an amendment here.
- **One writer module.** Every `make.conf` edit goes through
  `src/mcp_gentoo/portage_make_conf.py`, the only module in the shipped
  package that opens the file for writing. The audit test in
  `tests/unit/test_portage_boundary.py` fails when any other module
  references a `make.conf` path in code (docstrings and separator-less
  labels excepted — a raw read would bypass the settings snapshot just the
  same).
- **The canonical single-assignment form.** At most one `USE` assignment.
  Multiple assignments consolidate on the first changing write: values
  concatenate in order, every literal token and external reference
  (`${CPU_FLAGS_X86}`) is kept verbatim, the first assignment's own
  `${USE}` is kept (it points at the profile), later redundant
  self-references are dropped, and comments survive. A `make.conf` without
  any `USE` assignment gets the appended `USE="${USE} ..."` form, which
  keeps the profile USE effective. A no-op call changes nothing — and so
  does not consolidate.
- **Refuse over guesswork.** `source` statements, `USE` values that cannot
  be tokenized and re-rendered conservatively, position-dependent
  references, and a separate `/etc/make.conf` sibling (Portage reads both)
  refuse the call with `make_conf_ambiguous`, the file untouched.
- **Direct atomic file I/O** per the [ADR 0009](0009-sets-write-boundary.md)
  precedent — tempfile, fsync, read-back verification, then the atomic
  swap — and never an `emerge` subprocess, which has no command that edits
  USE configuration.
- **The write scope is confined**: profiles, `make.globals`,
  `use.force`/`use.mask` and their `package.use` variants, other
  `make.conf` variables, and the package database and tree are never
  written. Force/mask configuration is applied by Portage over everything
  these tools write; that precedence is documented in the tool descriptions
  and the docs page, not enforced at write time (maintainer decision).

Rejected alternatives:

- **A separate normalization tool** — consolidation is a gated migration of
  the write path (the family's canonical-structure precedent), not a tool
  surface of its own.
- **`package.use` `*/*` records for global mode** — per-package application
  is not the host-level USE that `emerge --info` and the read tools report,
  and the configuration families refuse wildcards as input.
- **Bare `USE="flags"` appends** — equally additive under the INCREMENTALS
  semantics, but the `${USE}` idiom is the operator-expected form and keeps
  the append intent explicit inside the file.
- **A full shell parser for `make.conf`** — overreach for a config
  surgery; the loader-grammar line handling is the project's precedent
  (`config_files.py` for the configuration families).
- **Checking force/mask precedence at write time** — the boundary is the
  client's verification loop (`get_use_flag_info` is fresh per call), and
  a settings read in every write call would add latency and lock surface
  for a refusal the maintainer chose not to have.