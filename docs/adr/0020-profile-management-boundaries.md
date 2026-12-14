# 0020. Profile management: the eselect switch boundary and the private resolver

The `profiles` capability of `add-profile-management` exposes three tools —
`list_profiles`, `describe_profile`, `set_profile` — and needs two boundary
decisions that neither of the existing write boundaries covers: switching the
host's profile selection, and resolving a profile's parent hierarchy for a
profile that is *not* the active one.

## The switch writes through `eselect profile set`

`set_profile` switches the host's `make.profile` selection by running
`eselect` as a subprocess under a fixed command form:
`["eselect", "profile", "set", "<repo>:<profile>"]`, never a caller-built
string, under a timeout, with both output streams captured
([ADR 0019](0019-subprocess-output-capture.md)). The target is validated
*before* the run — repository configured, profile directory exists, target
declared in that repository's `profiles/profiles.desc` for the host
architecture, existing link a symlink or absent — mirroring eselect's
non-force path, so every refusal is a server-written reason and eselect's
human-oriented stderr is never parsed. The outcome is confirmed by exit
status plus a re-read of the selected profile, the confirmation rule
[ADR 0016](0016-toolchain-orchestration-subprocess.md) established.

Two facts make the alternatives wrong, verified against the target host
(Portage 3.0.83, `profile.eselect`, and the eselect libs):

- **The symlink swap is not the operation — its surroundings are.**
  `profile.eselect` owns the relative-symlink computation (the host's
  `make.profile` is relative: `../../usr/portage/profiles/...` — it survives
  tree relocation), the legacy `/etc/make.profile` fallback, the arch reverse
  lookup, and the `deprecated`-file handling. Reimplementing that for one
  `os.symlink` is the fragility [ADR 0015](0015-news-write-boundary.md) and
  [ADR 0016](0016-toolchain-orchestration-subprocess.md) each avoided.
- **The command carries an explicit `repo:` qualification always.** eselect
  hardcodes `DEFAULT_REPO="gentoo"`; the project's facade knows the real
  main repository, and the explicit form makes eselect's default irrelevant.
  The subprocess also receives `PORTAGE_CONFIGROOT` from the same seam the
  facade reads (`MCP_GENTOO_PORTAGE_CONFIG_ROOT`), so validation and the
  write always address one config root — without it, an isolated test root
  would have eselect writing the real `/etc/portage`.

There is no `--force` override: eselect's force escape hatch exists for
undeclared and cross-architecture edge cases, and exposing it to an LLM
administrator trades a typed refusal for a silent foot-gun.

Rejected alternatives: **direct symlink write** — rejected: re-implements
relative-path computation, legacy-location handling, and validation;
**read-only** — rejected: the capability exists to steer the build
environment; **a `force` parameter** — rejected as above; deferred until a
real need returns as a spec change.

## Hierarchy resolution delegates to Portage's private `LocationsManager`

`describe_profile` reports a profile's resolved parent hierarchy for any
profile, active or not. The parent grammar is not flat: references are
relative or absolute, may name another repository (`repo:profile` colon
form, gated by that repository's `layout.conf` `profile-formats`), may point
outside the repository (resolved through realpath), and are cycle-checked —
Portage's `LocationsManager._addProfile` owns all of it. The class's
`config_profile_path` constructor parameter exists precisely for resolving an
arbitrary profile (repoman's usage); the target host verified the shape:
`spikyatlinux:desktop-hardened-systemd` resolves through its `gentoo:`-form
parents into the full hardened chain. For the active profile the resolved
nodes (`location`, `eapi`, `portage1_directories`) come off
`settings._locations_manager.profiles_complex` with no second construction.

The resolution crosses the [ADR 0003](0003-typed-portage-facade.md) boundary
in `portage_read.py` and nowhere else: the facade distinguishes a broken
parent chain — `load_profiles` swallows `ParseError` into an empty hierarchy
plus `writemsg` noise — from no profile, and reports the failure with a
reason; the trap entries live in `docs/portage-api-traps.md`. `make.defaults`
parsing uses Portage's own `getconfig` per file with `expand=False`:
`varexpand` silently drops `${VAR}` references missing from its map, so
values are reported exactly as written. The module is private with no
stability guarantee — the facade confines it, the traps document records the
verified behaviors, and the integration suite pins them against real
Portage.

Rejected alternatives: **a hand-rolled parent walker** — rejected: two code
paths (active vs arbitrary) and a divergence risk on the colon gate, cycles,
and realpath rules; **raw `parent` entries only** — rejected: weak value for
the cost; **expanded `make.defaults` values** — rejected: the silent-drop
behavior above would eat references to variables from other layers without a
trace; effective values remain the `portage_environment` tool's job.