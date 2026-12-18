# Profiles

The Portage **profile** is the foundation layer of the build environment: it
decides the USE defaults, the architecture, and the mask base every package
resolution starts from. `eselect profile` owns that layer on a Gentoo host —
`list` for the settable targets, `set` for the `make.profile` symlink — and the
three `*profile*` tools surface the same layer to an LLM administrator:
`list_profiles` reports the settable targets of every configured repository,
`describe_profile` reports what one profile actually configures, and
`set_profile` switches the selection. The formal requirements live in the
`profiles` capability spec; the shared request/response conventions live in
[Query conventions](query-conventions.md).

The read side shells out to nothing: the target set is parsed from each
repository's `profiles/profiles.desc` with eselect's own grammar, and the
hierarchy and the `make.defaults` variables are resolved and parsed by Portage
itself — its `LocationsManager` for parent references, its `getconfig` for
the flat assignment grammar — behind the typed facade (ADR 0003). The write
side is the management tool as a subprocess, the boundary recorded in [ADR
0020](adr/0020-profile-management-boundaries.md): `eselect profile set` under a
fixed command form with the target validated first, confirmed by a re-read of
the selection.

## Calling them

| Tool | Arguments | What it does |
|---|---|---|
| `list_profiles` | `offset`, `limit` | Every settable profile target of every configured repository, with the selected one marked. |
| `describe_profile` | `profile`, `repository` | One profile's declared facts, resolved hierarchy, `make.defaults` variables, and configuration files. |
| `set_profile` | `profile`, `repository` | Switch the host's selected profile to a declared target. |

A target is a profile **name** — a path relative to its repository's
`profiles/` directory (`default/linux/amd64/23.0/desktop/systemd`) — either
alone, in which case it resolves against the main repository, or qualified as
`repository:profile` (inline, or through the `repository` argument).
`describe_profile` with no arguments describes the selected profile. Profile
names are repository-relative: an absolute name, a `..` component, an empty
name, a doubled qualification, or a malformed inline qualification is caller
misuse and refused with `invalid_profile` — a well-formed name that resolves
to nothing keeps reporting `profile_not_found`.

## The listing

`list_profiles` reports the declared targets of **every configured repository**
— overlay repositories included; a host with an overlay that ships its own
`profiles.desc` (the shape `bentoo` and `spikyatlinux` carry) lists their
profiles too. A repository without a readable `profiles.desc` contributes
nothing, exactly as `eselect profile list` skips it. Entries are filtered to
the host's architecture and paginated per the query conventions:

```json
{
  "status": "ok",
  "profiles": [
    {
      "profile": "default/linux/amd64/23.0",
      "repository": "gentoo",
      "status": "stable",
      "selected": false
    },
    {
      "profile": "desktop-hardened-systemd",
      "repository": "spikyatlinux",
      "status": "stable",
      "selected": true
    }
  ],
  "active": {
    "path": "/var/db/repos/spikyatlinux/profiles/desktop-hardened-systemd",
    "profile": "desktop-hardened-systemd",
    "repository": "spikyatlinux"
  },
  "total": 121,
  "offset": 0,
  "limit": 512,
  "reason": null
}
```

Every entry carries its **declaring repository** — the same name `set_profile`
and `describe_profile` accept. `selected` marks the entry the profile link
resolves into; `active` reports the selection even when it is **not** a listed
entry (set by hand, or from a repository without a descriptor), with its
repository attribution and the resolved `path`. With no profile link at all,
`active` is `null`.

The statuses: `ok`, `architecture_undetermined` — the configuration
defines no usable `ARCH`, so the architecture-filtered set cannot be
determined; the call reports the failure rather than guessing (eselect dies
the same way) — and `invalid_page`, the pagination arguments outside their
query-conventions domain. Like every tree-reading tool, the listing refuses
with `sync_in_progress` while a repository synchronization runs.

## The description

`describe_profile` reports one profile — by default the selected one — as
structured facts, never prose: the tree carries no per-profile description
text, and what a profile *is* is exactly these facts.

```json
{
  "status": "ok",
  "reason": null,
  "profile": "desktop-hardened-systemd",
  "repository": "spikyatlinux",
  "selected": true,
  "declared_status": "stable",
  "eapi": "8",
  "deprecated": null,
  "hierarchy": [
    { "path": "/var/db/repos/gentoo/profiles/base", "repository": "gentoo", "eapi": "5" },
    { "path": "/var/db/repos/spikyatlinux/profiles/desktop-hardened-systemd",
      "repository": "spikyatlinux", "eapi": "8" }
  ],
  "hierarchy_error": null,
  "variables": [
    {
      "path": "/var/db/repos/gentoo/profiles/default/linux/amd64/23.0/make.defaults",
      "repository": "gentoo",
      "status": "ok",
      "variables": { "USE": "cet", "BOOTSTRAP_USE": "${BOOTSTRAP_USE} cet" },
      "reason": null
    }
  ],
  "masks": [
    { "name": "package.mask", "path": "...", "lines": ["=cat/pkg-1.0"], "error": null }
  ],
  "other_files": ["README"]
}
```

The pieces, and the rules behind them:

- **`declared_status`** — the `profiles.desc` status of the target, or `null`
  when no entry declares it (an undeclared profile directory is still
  describable; it is just not a listed switch target).
- **`hierarchy`** — the resolved parent chain in Portage's own resolution
  order (duplicates kept — the order is the merge order), every member
  attributed to its repository. Parent references resolve exactly as Portage
  resolves them: relative, absolute, and `repo:profile` colon form gated by
  the referencing repository's `layout.conf` `profile-formats`, outside-repo
  pointers realpath-ed, cycles caught. The resolver is Portage's own
  `LocationsManager` behind the facade (ADR 0020), so a chain that cannot be
  resolved is reported in `hierarchy_error` with a reason — a broken `parent`
  reference degrades the section, never the whole report. The user custom
  profile directory (`/etc/portage/profile`) appears in the hierarchy when it
  exists, because Portage appends it.
- **`variables`** — one entry per hierarchy member that carries a
  `make.defaults`, parsed by Portage's own `getconfig`. Values are **exactly
  as written**: quotes removed, `${...}` references intact and never expanded
  — Portage's expansion would silently drop references to variables from
  other layers (trap 41), and the effective, fully merged values are the
  `get_portage_environment` tool's job. A file that cannot be parsed is
  reported per entry with its reason; the rest stand.
- **`masks` / `other_files`** — the profile's mask and configuration family
  files with their non-blank lines (comments included; a portage-1 directory
  contributes the sorted files beneath it), and the name of every other file
  in the profile directory. The report hides nothing.

Refusals: `profile_not_found` (no such directory — or no selection to default
to), `repository_not_found`, and `invalid_profile` (the `profile` argument
is malformed — empty, absolute, `..`-carrying, doubled, or a malformed
inline qualification), each with a reason; every field is present on
every outcome. Like the listing, the description refuses with
`sync_in_progress` during a synchronization.

## The switch

`set_profile` is a **write**: the selection decides what every later build
resolves against. It runs `eselect profile set` under the fixed command form
`["eselect", "profile", "set", "<repo>:<profile>"]` — always the explicit
repository qualification, so eselect's hardcoded default repository never
matters — with the subprocess bounded by a timeout and both output streams
captured ([ADR 0019](adr/0019-subprocess-output-capture.md)). The subprocess
receives `PORTAGE_CONFIGROOT` from the same seam every facade read uses, so
the validation and the switch address one config root.

The target is validated **before** the run, mirroring eselect's non-force
path: the repository is configured, the profile directory exists, and the
target is declared in that repository's `profiles.desc` for the host
architecture. The link path passes the server's protected-path rules. The
outcome is confirmed by exit status **plus a re-read of the selection** — the
management tool's human-oriented output is logged on failure and never parsed.
There is no force override: eselect's `--force` exists for undeclared and
cross-architecture edge cases, and exposing it here would trade a typed
refusal for a silent foot-gun.

```json
{
  "status": "switched",
  "reason": null,
  "profile": "desktop-hardened-systemd",
  "repository": "spikyatlinux",
  "selected": "/var/db/repos/spikyatlinux/profiles/desktop-hardened-systemd",
  "warnings": [
    "the target profile 'desktop-hardened-systemd' is deprecated; the profiles tree recommends upgrading to '...'"
  ],
  "suggested_package": null
}
```

`warnings` are computed from the server's own data: an experimental status
from `profiles.desc`, a deprecation from the profile's `deprecated` file
naming the recommended upgrade. `selected` always carries the selection as
re-read at the end of the call — on a refusal it is the unchanged selection.

| `status` | Meaning |
|---|---|
| `switched` | The target is now selected; `selected` carries the re-read result. |
| `sync_in_progress` | A repository synchronization runs — the target validation reads tree data; nothing ran and the selection is unchanged. |
| `profile_not_found` / `repository_not_found` | The target does not resolve; nothing ran. |
| `invalid_profile` | The `profile` argument is malformed — empty, absolute, `..`-carrying, doubled, or a malformed inline qualification; nothing ran. |
| `invalid_target` | The directory exists but no descriptor declares it for the host architecture. |
| `architecture_undetermined` | No usable `ARCH` — the target cannot be validated. |
| `link_not_a_symlink` | The link path exists but is not a symlink. |
| `protected_path` | A protection rule covers the link path. |
| `unavailable` | `eselect` is not installed; `suggested_package` names it. |
| `switch_failed` | The management tool failed: non-zero exit, spawn failure, or timeout. |
| `confirmation_failed` | It exited successfully but the selection did not move to the target. |

Authorization is the existing single-credential model — a valid credential
grants the whole API — so the safety here is the validation, the fixed command
form, and the protected-path check, not a separate gate.

Like the listing and the description, the switch refuses with
`sync_in_progress` while a repository synchronization runs: the target
validation reads repository tree data — the `profiles/profiles.desc`
declaration for the host architecture, the profile directory's existence, and
the `deprecated` marker — that the synchronization is modifying, and a verdict
taken mid-sync could accept a target the new tree does not declare or reject
one it adds. The refusal comes after the session gate and before
`eselect profile set` is spawned, leaving the selected profile unchanged. The
mutation target itself sits outside the repository base, but the validation
that gates it reads the tree, and the tree-read refusal follows the read
([query conventions](query-conventions.md)).