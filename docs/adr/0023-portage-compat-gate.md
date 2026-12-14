# 0023. Portage compatibility is verified by call contract, never by version

The server runs on Portage's internal Python API — roughly 30 symbols and
25 methods/attributes across the adapters, with 43 documented traps
(`docs/portage-api-traps.md`), every one verified against Portage 3.0.83 by
execution. That API moves between releases: a routine `emerge -u
sys-apps/portage` can rename, move, or reshape any of it. Nothing checked
this at startup before this ADR: `make doctor` verified importability and
paths (ADR 0001), and an incompatibility surfaced in production either as
an opaque failure at the first request or — worse — as silently wrong
results, because the facade's call sites swallow every exception.

What this commits to:

- **The startup gate.** `src/mcp_gentoo/portage_compat.py` holds a
  call-contract manifest of the used surface and checks it before the
  server builds, warms up, or binds: symbol presence, the parameters and
  kinds the call sites actually pass, and one lightweight settings probe
  for instance attributes. A mismatch produces one complete report on
  stderr — per discrepancy: symbol, expected contract, observed state,
  affected capability, call sites, trap reference — plus the host Portage
  version, the verified version, and a remediation hint — and exits 1
  before any socket is bound and before any host state is touched. All
  discrepancies are collected in a single pass, and the gate itself never
  crashes: a check that cannot be performed becomes a "could not verify"
  discrepancy, so one broken run tells the whole story.
- **Contracts, not versions.** The criterion is whether the recorded call
  patterns still execute, not what the version string says: an added
  optional parameter passes; a removed, renamed, or kind-changed required
  parameter fails. Versions are reported as context only. Gentoo Portage
  versions do not track Python-API stability, and hosts legitimately run
  releases other than the development host's.
- **One manifest, two consumers.** `make doctor` runs the same check and
  prints the same report, so drift is visible in the development
  environment before deployment. The gate stands outside the adapters — it
  diagnoses them, so it cannot route through them; it is the ninth
  sanctioned Portage consumer in the ADR 0003 boundary audit.
- **Drift visibility at the call sites (layer 2).** The gate catches shape
  drift at startup; semantic drift that slips past lands at facade call
  sites that swallow exceptions. Those now distinguish expected data errors
  (`PortageKeyError`, `CorruptionKeyError`, … — still quiet, as they are
  host conditions) from API-drift exceptions (`NameError`, `AttributeError`,
  `TypeError`, `ImportError` — logged as warnings with the exception class
  and the call context). Degraded results are unchanged; the difference is
  that drift now leaves a trace in the journal instead of vanishing into
  empty answers.
- **Upkeep is change-driven.** The manifest is not continuously synced:
  when a Portage update breaks a contract, the gate's report is the entry
  point for a new change that adapts code, manifest, and traps doc
  together.

Alternatives considered:

- **Version floor/ceiling checks.** Rejected: they fail in both directions
  — Gentoo Portage versions do not correlate with Python-API shape, so a
  version gate blocks hosts that could serve and waves through hosts that
  cannot. The version appears in the report as context, never as the
  criterion.
- **Strict signature equality against the verified release.** Rejected:
  every harmless optional-parameter addition would fail the service — and
  the cost of a false alarm is a refusal to start on a host that could
  serve. The contract records only what the call sites use, so additions
  pass and breakage fails.
- **A live smoke probe (build `portdbapi`/`vardbapi`, one `aux_get`).**
  Rejected for the gate: it adds locks and scan cost, side effects on a
  host whose state is unknown, and overlaps the warm-up's job. Deferred as
  a future option should semantic drift ever bite after layer 2 lands.

The unit suite exercises the gate against a fake `portage` tree — no real
Portage needed, per the project's test split; real-Portage coverage runs in
the QEMU integration environment, one version per image.