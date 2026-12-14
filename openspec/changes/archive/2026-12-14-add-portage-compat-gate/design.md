# Design

## Context

See proposal.md — Why. The state that shapes the approach:

- The shipped code imports ~30 Portage symbols across eight modules
  (`portage_read`, `portage_sets`, `portage_files`, `portage_news`,
  `portage_keywords`, `portage_masks`, `portage_use_flags`,
  `portage_repositories`) and calls ~25 methods/attributes on Portage
  objects (`portdb.*`, `vardb.*`, `settings.*`). Every import is lazy,
  inside the function or closure that needs it.
- `docs/portage-api-traps.md` records 43 API traps, each verified by
  execution against Portage 3.0.83 on the target host (Gentoo 2.18,
  Python 3.14.10). Most traps are shape traps (wrong module, wrong
  parameter order, legacy positional argument) — exactly what a contract
  check can catch; a few are semantic (trap 21: set resolution mutates the
  tree; trap 26: `lockfile` locks a sidecar) — what it cannot.
- `tools/check_env.py` (`make doctor`) verifies importability and data-path
  resolution only (ADR 0001). The startup sequence in `__main__.py` verifies
  configuration only. Nothing verifies the API surface.
- Facade call sites already wrap Portage calls in `try/except`; several use
  bare `except Exception`, which today converts API drift into silently
  degraded results (`None`, empty lists, "invalid atom").
- Project conventions that bind this change: unit tests never require
  Portage (the unit/integration split); logging is stderr-only through
  `logging_setup` (ADR 0002/0018); `portage` is never a project dependency
  (ADR 0001); mypy strict with `ignore_missing_imports` scoped to `portage.*`
  only.

## Goals / Non-Goals

**Goals:**

- A startup gate that answers "can this host's Portage run this service?"
  by call contracts, failing with one complete, human-readable report.
- The same manifest drives `make doctor`, so drift is visible pre-deploy.
- Drift that slips past the gate (semantic, same shape) becomes visible in
  the journal at the call site instead of vanishing into a degraded result.

**Non-Goals:**

- Version pinning or version-range checks; the gate never compares version
  numbers as a criterion (it reports them as context).
- Live smoke probes that build `portdbapi`/`vardbapi` or touch the tree.
- Verifying Portage *behavior* beyond shape; traps 21/26-class semantic
  drift stays a diagnosis job (traps doc) plus the layer-2 warnings.
- Changing the systemd unit: `Restart=on-failure` retry behavior stays.
- Manifest auto-sync tooling (a completeness test over `import portage`
  sites); manifest upkeep happens in the change that adapts to a Portage
  update.
- Updating, downgrading, or otherwise mutating the host's Portage.

## Decisions

### 1. Call-contract manifest, not full-signature equality

The manifest stores, per symbol, only what the call sites use: the required
parameters and their kinds. A check passes when the symbol exists, is
callable (or an attribute/exception/constant as applicable), and every
required parameter is present with a compatible kind. An added optional
parameter passes; a removed, renamed, or kind-changed required parameter
fails.

*Why:* full-signature equality fails the service on harmless additions —
and the cost of a false alarm is a refusal to start on a host that could
serve. Version checks fail in both directions: Gentoo Portage versions do
not track Python-API stability, and hosts legitimately run newer or older
releases than the dev host. The contract answers the actual question —
"will our call patterns still execute?" — and trap 7 (`vardbapi`'s legacy
first positional parameter) shows precisely what it must encode: the
keyword `settings` must exist, whatever else the signature grows.

*Alternatives considered:* strict signature equality (false alarms);
version floor/ceiling (brittle, rejected by the requester); runtime smoke
calls (see decision 2).

### 2. Static inspection plus one settings probe; no database construction

Shape checks run over modules and classes with `inspect` — no instances, no
locks, no tree access. Instance-level attributes (`settings.pkeywordsdict`,
`settings._getKeywords`, `settings.getPKeywords`, `settings.usemask`,
`settings.useforce`, …) are checked against a single
`portage.config(config_root=…, env=…)` construction — the same cheap call
every tool request already makes, with no Portage lock and no scan. Class-
level members (`portdbapi.aux_get`, `portdbapi.cp_list`, …) are checked via
`getattr` on the class, so no database instance is needed.

*Why:* the gate must be fast, side-effect-free, and able to run on a host
whose tree state is unknown. Constructing `portdbapi`/`vardbapi` would add
locks and scan cost and would overlap the warm-up's job. A probe failure
is classified by exception: drift-class (`NameError`/`AttributeError`/
`TypeError`/`ImportError` — the API moved under the gate's feet) becomes a
discrepancy that refuses the start; a host-configuration error (an
unparseable `make.conf`) becomes a logged warning with the settings tier
skipped — configuration validity is the tool layer's per-call business, not
the gate's subject. The integration suite's isolated-root world (intentionally
unparseable `make.conf` fixtures) proved the unclassified version wrong: it
refused starts on hosts the service could always serve.

*Alternatives considered:* full smoke probe (build both databases, one
`aux_get`) — catches semantic drift too, but heavier, side-effecting, and
a poor fit for a fail-fast gate; deferred, not forbidden, as a future
option.

### 3. Manifest entry schema and placement

A new shipped module `src/mcp_gentoo/portage_compat.py` holds the manifest
and the check. Each entry records: the symbol path (`portage.dbapi.vartree.
vardbapi`), the entry kind (module, class, function, method, attribute,
exception, constant), the required call contract (positional and keyword
parameters with kinds), where the symbol is used (module and function —
the report must tell the adapting developer where to look), the trap
reference from `docs/portage-api-traps.md` where one exists, and a
one-line purpose string that doubles as the report's "affected capability"
wording. A module-level constant records the verified version (3.0.83) and
is reported, never enforced. The manifest covers the full used surface —
every Portage symbol, method, and attribute the shipped code touches.

### 4. Gate position, exit path, and report

The gate runs in `main()` after `setup_logging`/`load_config` (so the
report obeys the configured level and reaches stderr through the existing
fatal tier, ADR 0002/0018) and before `build_server` and
`warmup.start_warmup()`. Discrepancies are collected across all entries —
never fail-fast on the first — and emitted as one report: per-discrepancy
symbol/expected/observed/affected-capability lines, then the host Portage
version, the verified version, and the remediation hint. Exit code 1, the
same fatal tier as configuration errors. `make doctor` imports the same
module and prints the same report data (stdout is its job; `tools/` is the
T20 exemption).

*Why after config load:* the configuration check is cheap, and the report
should honor the configured log level; a broken configuration is still the
first thing the administrator sees. *Alternative considered:* gate before
config — rejected for the level-reporting reason; the order is observable
only through which error surfaces first.

The systemd unit is unchanged: a permanent mismatch means `Restart=
on-failure` retries every 5 s and the journal fills with the fatal report —
the existing honest behavior for a startup failure, and the spam is the
signal that wakes the administrator.

### 5. Layer 2: drift-aware exception handling at facade call sites

At the bare `except Exception` sites in the Portage-importing modules, the
handler distinguishes drift exceptions — `NameError`, `AttributeError`,
`TypeError`, `ImportError` — from data errors and everything else. Drift
exceptions are logged as warnings carrying the exception class and the call
context (the binding function and the Portage symbol involved); the degraded
return value is unchanged. Expected data errors (`PortageKeyError`,
`CorruptionKeyError`, parse errors on missing files) keep today's quiet
handling verbatim. Non-Portage bare excepts (`warmup` file I/O, transport
failures) are out of scope.

*Why:* the gate catches shape drift at startup; what slips through (or what
appears in a process that outlives an `emerge -u portage`) currently lands
in `None`/empty results with no trace. A warning keeps the degradation
behavior but makes it diagnosable — the traps doc becomes the follow-up
diagnosis, as it is designed to be.

### 6. Testing: fake Portage in unit tests, real Portage in QEMU

Unit tests inject a fake `portage` module tree via `sys.modules` and run
the check against it — no real Portage, per the project split. Three axes:
positive (fake matching every contract → zero discrepancies); negative
(fake with a removed parameter, a renamed symbol, a missing attribute →
exactly that discrepancy, with assertions on the report text, which makes
"clear reason" an executable requirement); resilience (a fake whose
`inspect.signature` raises → recorded as a "could not verify" discrepancy,
gate completes). Layer-2 handling is unit-tested with fakes that raise the
drift and data exception classes. Real-Portage coverage lives in
tests/integration and the QEMU harness (`tests/qemu/`), where each image
carries one Portage version; multi-version behavior is observed by running
the gate against different images, not by simulating versions in one run.

### 7. ADR

The policy — verify the host's Portage by call contracts at startup, refuse
to start on mismatch, never by version number — is load-bearing for every
future Portage-touching change and gets a short ADR
(`docs/adr/0023-portage-compat-gate.md`), cross-referenced from
`docs/portage-api-traps.md` ("When the traps resurface") so the traps page
and the manifest point at each other.

## Risks / Trade-offs

- **[Risk] Contract checks miss semantic drift** — same shape, different
  behavior (traps 21/26 class). → *Mitigation:* layer-2 warnings make the
  fallout visible in the journal; the traps doc stays the diagnosis entry
  point; the gate covers the dominant failure mode (imports and shapes move
  first).
- **[Risk] The manifest lags the code**: a feature starts using a Portage
  symbol without a manifest entry and the gate silently covers less. →
  *Accepted by design* — upkeep happens in the change that adapts to a
  Portage update; the facade discipline and traps doc encourage the entry;
  a completeness test remains available if the lag ever bites.
- **[Risk] The settings probe is slow or fails on an exotic host
  configuration.** → *Mitigation:* it is the same construction every tool
  request performs. A failure is classified, not conflated: a drift-class
  exception (the API moved) is a discrepancy that refuses the start; a
  host-configuration error — an unparseable `make.conf`, an unreadable
  file — logs a warning and skips the settings tier, because the service
  has always met such hosts per call as tool errors and configuration
  validity is not the gate's subject. The integration suite caught the
  original conflation: its isolated-root world carries intentionally
  unparseable `make.conf` files, and the service must still start there.
- **[Risk] Layer-2 warnings false-positive**: `AttributeError` from a
  data-dependent path (the atom validator already treats any `Atom` failure
  as "invalid") logs a drift warning that is really data noise. →
  *Mitigation:* warnings are non-fatal and carry the call context, so noise
  is attributable and ignorable; the message stays compact.
- **[Trade-off] Startup cost**: importing ~30 symbols plus one settings
  probe adds seconds to startup, once. Accepted — the alternative is
  discovering the same cost as a failed first request.
- **[Trade-off] Hot restart loop** on a permanent mismatch (decision 4).
  Accepted — existing systemd behavior, unchanged unit.

## Migration Plan

Nothing is deployed by this change and no state is created. The gate becomes
active with the next service start after installation; `make doctor` picks
it up immediately. Rollback is reverting the commit. Before restarting the
production service, `make doctor` on the host shows whether the gate will
pass — the intended observation order.

## Open Questions

- Whether `make doctor` should also run the settings probe (it requires a
  constructible host configuration, which doctor already assumes) or stick
  to pure inspection — deferrable without changing specs, approach, or task
  breakdown.
- Whether a future change wants an opt-in live smoke probe (decision 2's
  deferred alternative) — only worth revisiting if semantic drift actually
  bites after layer-2 warnings land.