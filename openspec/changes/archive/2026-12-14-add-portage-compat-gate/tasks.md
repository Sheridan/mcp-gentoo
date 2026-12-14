# Tasks

## 1. Compatibility module: manifest and gate

- [x] 1.1 Create `src/mcp_gentoo/portage_compat.py` with the manifest entry
  schema (symbol path, entry kind — module/class/function/method/attribute/
  exception/constant, required call contract with parameter kinds, usage
  site, trap reference, purpose line) and the verified-version constant
  (3.0.83, reported never enforced). Verify: `make typecheck` passes under
  mypy strict.
- [x] 1.2 Record the full used Portage surface as manifest entries: every
  lazy `import portage`/`from portage` target across the eight
  Portage-importing modules, every `portdb.*`/`vardb.*`/`settings.*` member
  the code calls, plus the constants and exception classes. Verify: a
  grep-driven audit — `from portage|import portage` targets and
  `(portdb|vardb|settings)\.[a-z_]+` members in `src/` — lists no gap
  against the manifest, and every entry with a known trap cites its
  `docs/portage-api-traps.md` number.
- [x] 1.3 Implement the check function: per-entry inspection (symbol
  existence, callable/attribute shape, required parameters and kinds via
  `inspect`), one `portage.config` probe for instance attributes, all
  discrepancies collected in a single pass, introspection failures recorded
  as "could not verify" discrepancies instead of aborting. Verify: unit
  tests on a fake `portage` module injected via `sys.modules` — positive
  (zero discrepancies), negative (removed parameter → exactly one
  discrepancy naming symbol and parameter; renamed symbol; missing
  attribute), resilience (`inspect.signature` raises → recorded
  discrepancy, remaining entries still checked) — pass via `make test-unit`.
- [x] 1.4 Implement the report builder: per-discrepancy lines (symbol,
  expected contract, observed state, affected capability), then the host
  Portage version, the verified version, and the remediation hint. Verify:
  a unit test asserts the rendered report carries every required field;
  `make test-unit` passes.

## 2. Startup and doctor integration

- [x] 2.1 Wire the gate into `__main__.main()` after `load_config` and
  before `build_server`/`warmup.start_warmup()`: discrepancies → one stderr
  report through the existing fatal tier and exit code 1, no socket bound.
  Verify: new unit tests with a fake `portage` — incompatible → `main()`
  returns 1 and the report is emitted; compatible → startup proceeds to
  build/serve — and the existing config/startup tests still pass
  (`make test-unit`).
- [x] 2.2 Reuse the same check entry point in `tools/check_env.py` so
  `make doctor` reports signature discrepancies in the same format (stdout
  is doctor's job; `tools/` stays T20-exempt). Verify: `make doctor` passes
  on the development host (real Portage 3.0.83 → zero discrepancies);
  `tests/unit/test_check_env.py` gains a fake-portage case for the new
  section; `make test-unit` passes.

## 3. Drift-aware facade handling

- [x] 3.1 Add the drift-exception classification and warning helper to
  `portage_read.py` and `portage_sets.py`: at the bare `except Exception`
  sites around Portage calls, `NameError`/`AttributeError`/`TypeError`/
  `ImportError` log a warning carrying the exception class and the call
  context; expected data errors (`PortageKeyError`, `CorruptionKeyError`,
  missing-file parse errors) keep today's quiet handling; degraded return
  values are unchanged. Verify: unit tests with fakes raising each class —
  drift → warning with class and context, data error → no warning, both
  with the degraded value unchanged (`make test-unit`).
- [x] 3.2 Apply the same handling to the remaining bare-exception Portage
  call sites in `portage_files.py`, `portage_news.py`, `portage_keywords.py`,
  `portage_masks.py`, and `portage_use_flags.py` (non-Portage bare excepts
  in `warmup`, transport, and file modules are out of scope). Verify: the
  3.1 unit tests extended per module pass; `make test-unit` passes.

## 4. Documentation

- [x] 4.1 Write `docs/adr/0023-portage-compat-gate.md`: the policy — verify
  the host's Portage by call contracts at startup and refuse to start on
  mismatch, never by version number — with the alternatives considered
  (version pinning, strict signature equality, live smoke probe). Verify:
  `make doc` builds and the ADR follows the existing short, numbered,
  English format.
- [x] 4.2 Cross-reference the gate and the manifest from
  `docs/portage-api-traps.md` ("When the traps resurface") and document the
  doctor signature section where `make doctor` is described (DEVELOPMENT.md
  and/or README). Verify: `make doc` builds with the links resolving.

## 5. Integration verification

- [x] 5.1 Add the gate to the integration suite run in the QEMU VM so real
  Portage is checked against the real manifest. Verify: `make qemu_test`
  passes with the gate reporting zero discrepancies on the VM's Portage.
- [x] 5.2 Boot the service in the QEMU environment with the gate active and
  confirm the journal shows the gate passing and the server binding.
  Verify: `make qemu_serve` plus the VM logs show a clean start; a
  deliberately broken manifest entry (temporary local edit) makes the VM
  run exit 1 with the full report — then revert the edit.
- [x] 5.3 Final gate-to-gate check on the host. Verify: `make check`
  (install, lint, typecheck, test-unit, doctor) passes end to end.

## Workflow follow-up

- Archive the change after the project's review requirements are satisfied.
- When a future Portage update breaks the contract, the gate's report is the
  entry point for the adaptation change: code, manifest, and traps doc are
  updated together there.