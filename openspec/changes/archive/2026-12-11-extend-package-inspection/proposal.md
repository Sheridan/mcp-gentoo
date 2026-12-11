# Proposal

## Why

`inspect_package` reports the tree's view of a package — versions,
architectures, USE flags, installed/masked — but the follow-up questions
clients ask go beyond it: which repositories carry which versions (main tree
versus overlays), where an installed package actually came from, which sets a
package belongs to, and the basics of license, homepage, and slot. The
installed database holds more than the tool reports, and `TODO.md` already
planned set membership for package metadata. This change closes that gap with
an additive response — no existing field or status changes.

## What Changes

- Add per-version `repositories`: every configured repository carrying that
  version, sorted by name. Existing metadata fields keep describing the
  highest-priority copy; that resolution (trap 10) becomes declared behavior
  in the spec instead of a silent fact.
- Add per-version installation facts read from the vdb (`null` when the
  version is not installed): `installed_from` (repository the version was
  installed from), `installed_use` (USE flags at build time), `installed_at`
  (build time as ISO-8601 UTC), `repo_revision` (repository → git-commit map
  recorded at build time), `inherited` (eclasses inherited at build time).
- Add per-version tree metadata: `license`, `homepage`, `slot`, `live` (from
  `PROPERTIES`), `restricted` (`RESTRICT` tokens), `required_use` (raw
  string), `src_uri` (raw string).
- Add a package-level `sets` field: the names of the sets the package belongs
  to, resolved only against a provenance-guarded whitelist — Portage-implemented
  sets among: user sets, repository (file-based) sets, `world`, `system`,
  `*-rebuild` except `module-rebuild`, and `security`. Sets outside the
  whitelist — including any set whose class comes from code outside Portage,
  whatever its name — are neither resolved nor reported. The whitelist is what
  keeps the tool's read-only guarantee and its latency bounded; the target
  host proved why: a third-party `smart-live-rebuild` set mutates the tree
  when resolved as root, and `module-rebuild` costs 22.6 s.
- Resolve `security` per call — ~2.6 s measured, stateless per ADR 0008 — and
  extend the startup warm-up to plain-read the GLSA files so the first call
  does not pay the cold-cache penalty (~10 s).
- Defer installed size: the vdb `SIZE` unit is inconsistent across observed
  packages (one matched bytes exactly, another did not) — verify separately
  before exposing it.
- This change introduces spec-level behavior: the `package-inspection` delta
  spec below. It is not pure tooling; no `skip_specs`.

Environment constraints verified against the target host (Portage 3.0.83),
not assumed:

- vdb entries carry `repository` (present for all 2172 installed packages),
  `USE`, `BUILD_TIME` (epoch), `REPO_REVISIONS` (present for 1883 of 2172),
  and `INHERITED`; `SIZE` is unit-inconsistent (see above).
- Set registry construction costs ~0.12 s; the `*-rebuild` family resolves in
  ~1.5 s total; `security` costs ~2.6 s per call with a fresh registry — its
  in-process cache does not survive registry rebuild, and ADR 0008 rejects
  in-process indexes.
- The set registry carries no static/dynamic marker (`_filename` exists on
  some dynamic sets), so the whitelist rule needs verification against
  Portage and a trap entry.

Affected conventions: Portage access (ADR 0003) — every new read goes through
the typed facade modules, which the boundary audit sanctions; the read/write
boundary (ADR 0007) — the set whitelist exists to preserve read-only;
logging (ADR 0002) — set-registry configuration notes keep going to the
stderr log through the existing pattern. Docs updated with the change:
`docs/package-inspection.md` (response shape) and `docs/portage-api-traps.md`
(new traps).

## Capabilities

### New Capabilities

None — this change extends an existing capability.

### Modified Capabilities

- `package-inspection`: requirements change — per-version repository
  presence and the declared winning-copy resolution, installation origin and
  vdb installation facts, curated set membership with its resolution
  whitelist, and the additional tree metadata fields. The per-call
  `security` resolution and the warm-up extension are part of the tool's
  observable behavior and cost.

## Impact

- Code: `src/mcp_gentoo/portage_read.py` (new `VersionInfo` fields,
  per-repository version enumeration), `src/mcp_gentoo/portage_sets.py`
  (curated set-membership lookup), `src/mcp_gentoo/package_info.py` (response
  shape and the client-facing docstring), `src/mcp_gentoo/warmup.py` (GLSA
  plain-read warm-up).
- Docs: `docs/package-inspection.md`, `docs/portage-api-traps.md`.
- Tests: unit tests stay Gentoo-independent (fake-injected cores); real
  Portage coverage in `tests/integration`, including the read-only guarantee
  over the new set resolution.
- Performance: `inspect_package` calls grow to ~4.5 s warm under
  `_PORTAGE_LOCK` (registry + rebuild family + security) — accepted under
  ADR 0008's operating strategy; the cold first-call penalty is mitigated by
  the warm-up extension.
- No removals: existing response fields, statuses, and tool behavior are
  unchanged; the MCP tool description (the handler docstring) changes with
  the response shape.