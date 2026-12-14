# Proposal

## Why

The server can report which Portage profile is selected (`get_os_info`) and the
effective configuration it produces (`portage_environment`), but an LLM
administrator cannot discover what profiles exist, inspect what a profile
actually contains, or switch to another one. The profile is the most load-bearing
layer of the build environment — it decides USE defaults, architecture, and the
mask base for every package — so steering it is the same class of host-configuration
capability the `toolchains` capability already provides for compilers and
interpreters. The Gentoo-native workflow (`eselect profile list` / `show` / `set`)
is exactly what is missing.

## What Changes

- New capability `profiles` with three tools in the Host configuration domain:
  - `list_profiles` — the settable profile targets of **every configured
    repository**: entries parsed from each repo's `profiles/profiles.desc`
    (overlay repos included — verified on the target host: `bentoo` and
    `spikyatlinux` declare their own), filtered by the host's architecture,
    each entry always attributed to its repository, with the active profile
    marked (and reported even when it is not a declared entry). Paginated per
    the query conventions; refuses with `sync_in_progress` (tree read).
  - `describe_profile` — a structured report for any profile (default: the
    active one): repository, `profiles.desc` status, the resolved parent
    hierarchy, per-profile EAPI, deprecation plus recommended upgrade, the
    `make.defaults` variables of every hierarchy member **as written**
    (`${...}` references left intact), the profile's mask/config file lines,
    and the names of any other files in the profile directory. The hierarchy
    is resolved by Portage's own profile resolver, so cross-repository
    `repo:profile` parent references (gated by `layout.conf`
    `profile-formats = portage-2`) resolve correctly.
  - `set_profile` — the write: switches the host's `make.profile` symlink
    through `eselect profile set` as a fixed-argv subprocess (ADR 0016
    pattern), with the target validated before the run (profile directory
    exists in a configured repository and is declared for the host
    architecture — no `--force` escape hatch in this change), the outcome
    confirmed by re-reading the selected profile, and experimental /
    deprecated warnings surfaced from the server's own data (eselect's
    human-oriented output is never parsed).
- Portage access facade (`portage_read.py`) gains the verified entry points
  this needs: the host architecture, profile-hierarchy resolution (via
  Portage's `LocationsManager`, including for arbitrary inactive profiles),
  and per-file `make.defaults` parsing (via `portage.util.getconfig` with
  `expand=False`). New entries in `docs/portage-api-traps.md` for the
  resolver and parser behaviors verified during exploration.
- New ADR 0020 records the `set_profile` write boundary (eselect subprocess)
  and the private-resolver read decision.
- No breaking changes; no new dependencies; deployment, secrets, and logging
  conventions unchanged (eselect's stderr is captured, never parsed).

## Capabilities

### New Capabilities

- `profiles`: discovery, description, and switching of the host's Portage
  profile layer across all configured repositories, including overlay-declared
  profiles.

### Modified Capabilities

None. The profile tools are new instances of existing conventions
(pagination, `sync_in_progress` refusals, the single-credential write model,
protected-path rules); no existing requirement changes.

## Impact

- **Code**: new registry module `src/mcp_gentoo/profiles.py` (three handlers,
  registered in `server.py` after `portage_environment`); facade additions in
  `src/mcp_gentoo/portage_read.py`; `test_portage_boundary.py` may need the
  new entry points acknowledged.
- **Host state**: `set_profile` mutates `/etc/portage/make.profile` (through
  `eselect`); the path gets the same protected-path pre-check the other
  `/etc/portage` writers apply.
- **Docs**: `docs/profiles.md` capability page; new trap entries in
  `docs/portage-api-traps.md`; ADR 0020; README tools section regenerated
  (new Host configuration block).
- **Tests**: unit suite for the parsers and validators (no Gentoo/Portage
  needed), integration coverage in the QEMU environment, new
  `tests/prompts/groups/profiles.md` plus prompt-coverage update.
- **Environment constraints verified on the target host** (not assumed):
  Portage 3.0.83; the active profile is a relative `make.profile` symlink;
  `profiles.desc` exists for the main repo and for the `bentoo` /
  `spikyatlinux` overlays only; `spikyatlinux` profiles carry `gentoo:`-prefixed
  parent references; `LocationsManager(config_profile_path=...)` resolves an
  arbitrary overlay profile end to end (read-only proof run);
  `varexpand` silently drops `${VAR}` references missing from its map (hence
  `expand=False`); `eselect profile set` requires `--force` for targets not
  declared for the host architecture (hence strict validation, no force).

Affected conventions: **Portage access** (new verified entry points behind the
typed facade, ADR 0003), **logging** (stderr only; subprocess output captured
per ADR 0019, never parsed). Packaging, deployment, and secrets are untouched.
This change introduces spec-level behavior (new capability), so `skip_specs`
is not set.