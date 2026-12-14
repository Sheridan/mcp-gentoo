# Proposal

## Why

The server runs on Portage's internal Python API, which moves between
releases: a routine `emerge -u sys-apps/portage` can rename, move, or reshape
any of the ~30 symbols and ~25 methods/attributes the codebase depends on —
43 such traps are already documented in `docs/portage-api-traps.md`, each
verified by execution against Portage 3.0.83 on the target host. Nothing
checks this at service startup today: `make doctor` only verifies that
`portage` is importable and its data paths resolve
(`docs/adr/0001-portage-system-site-packages.md`), so an incompatibility
surfaces in production either as an opaque failure at the first request or —
worse — as silently wrong results, because the facade's call sites swallow
every exception into empty answers. The service must answer "can this host's
Portage run me?" before it opens a socket, and exit with a clear, complete
reason when it cannot.

## What Changes

- Add a startup compatibility gate: a declarative manifest of the Portage API
  surface the service uses — each entry records a **call contract** (only the
  parameters and kinds the call sites actually use, not the full signature),
  where the symbol is used, and its trap reference — checked with `inspect`
  against the installed Portage before `build_server` and warm-up. One
  lightweight `portage.config` probe covers instance attributes such as
  `settings.pkeywordsdict`.
- On incompatibility: collect **all** discrepancies in a single pass, log one
  report to stderr (symbol → expected → actual → affected capability → host
  Portage version → verified Portage version → remediation hint) and exit
  non-zero before any socket is bound. Portage version numbers are reported
  as context but never used as the criterion.
- Reuse the same manifest in `make doctor`, so signature drift is visible in
  the development environment before deployment.
- At facade call sites that currently swallow everything: distinguish expected
  data errors (`PortageKeyError`, `CorruptionKeyError`, … — still silent) from
  API-drift exceptions (`NameError`, `AttributeError`, `TypeError`,
  `ImportError` — logged as warnings with the exception class and call
  context), so drift that slips past the gate becomes visible in the journal
  instead of silently wrong answers.
- No version pinning, no systemd unit change, no configuration schema change.
  Manifest upkeep is not continuous: when a Portage update breaks the
  contract, the gate's report is the entry point for a new change that adapts
  code and manifest together.

## Capabilities

### New Capabilities

- `portage-compat`: the service verifies at startup that the host's Portage
  satisfies the recorded call-contract manifest, refuses to start with a
  complete human-readable report on mismatch, and makes runtime API drift
  visible at facade call sites instead of swallowing it.

### Modified Capabilities

None. No existing capability's requirements change: `portage-environment`
reports the host's Portage configuration as a tool and says nothing about
startup verification; the remaining specs cover tool behavior, not the
service's compatibility with its own dependency.

## Impact

- **Code**: new `src/mcp_gentoo/portage_compat.py` (manifest + gate);
  `src/mcp_gentoo/__main__.py` gains one fail-fast step in the startup
  sequence (after logging/config setup, before `build_server`/warm-up);
  drift-aware exception handling in the facade modules that import Portage
  (`portage_read`, `portage_sets`, `portage_files`, `portage_news`,
  `portage_keywords`, `portage_masks`, `portage_use_flags`);
  `tools/check_env.py` reuses the manifest for `make doctor`.
- **Conventions**: Portage access (ADR 0003 — the gate is a new in-process
  consumer of the Portage surface, confined to its own module); logging
  (ADR 0002/0018 — the report goes to stderr through the existing fatal tier,
  drift warnings through the same handler); deployment (the unit is unchanged,
  but the service can now refuse to start on an incompatible host —
  systemd's `Restart=on-failure` retries every 5 s, the existing honest
  behavior for a permanent startup failure); `make doctor` output grows a
  signature-check section.
- **Environment constraints** (verified against the target host, not assumed):
  Gentoo 2.18 with Portage 3.0.83, Python 3.14.10; the manifest records the
  shapes verified on that host. Unit tests inject a fake `portage` module via
  `sys.modules` — no real Portage needed, per the project's unit/integration
  split.
- **Docs**: a new ADR records the gate policy (call-contract verification over
  version pinning); `docs/portage-api-traps.md` gains a cross-reference so the
  traps page and the manifest point at each other.
- This change introduces spec-level behavior (new capability `portage-compat`);
  it is not pure tooling.