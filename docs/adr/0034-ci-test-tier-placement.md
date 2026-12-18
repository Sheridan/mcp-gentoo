# 0034. The test tiers' place in CI

The repository's automated verification splits into tiers: the static
checks and the unit suite (any machine with the venv), and the
integration suite (a real Gentoo system in the QEMU VM, ADR 0014). The
CI pipeline (`.github/workflows/ci.yml`, openspec change
`add-ci-pipeline`) validates every commit on every branch and every pull
request, but runs only the static half of the first tier: `make lint`,
`make typecheck`, and `make audit` on a plain venv built from the
committed lock (`uv sync --locked`). CodeQL and Dependabot ride the same
triggers for the security baseline.

What this commits to:

- **The unit-test tier stays host-side in v1.** The rule requires unit
  tests to be independent of Gentoo and Portage, but 18 of them
  transitively import the system `portage` through
  `portage_read.is_valid_atom`'s lazy `from portage.dep import Atom`
  (verified during apply: running the suite with the import blocked
  fails 18 of 2584 tests, all through that one import). A GitHub-hosted
  runner has no Portage, so `make test-unit` there would be red on the
  first run. The suite already carries the fix pattern —
  `_install_fake_portage_dep` injects a fake `portage.dep.Atom` through
  `sys.modules` — and a follow-up change applies it to the 18 tests,
  then adds the step back to the check job: a one-line workflow change.
  Shipping without the unit tier until then beats shipping a pipeline
  that is red on day one.
- **The QEMU integration tier stays host-side.** GitHub-hosted Linux
  runners expose no KVM, and the harness hard-fails without it
  (ADR 0014). A self-hosted runner with nested virtualization is a
  possible future tier, not a v1 concern.
- **`make install`, `make check`, and `make doctor` never run in CI.**
  They need the system `portage` (ADR 0001), and the CI venv is
  deliberately plain. The host gate remains the full local check; CI
  mirrors its static half exactly — same make targets, same tools, same
  config.