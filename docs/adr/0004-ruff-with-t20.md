# 0004. Ruff lints and formats, with T20 enforced on daemon code

One tool — ruff — replaces black, isort, and flake8. The `flake8-print` rules
(`T20`) are enabled so that `print()` cannot pass the linter in `src/` and
`tests/`. `tools/` is exempt via `per-file-ignores`: those are CLI helpers
whose whole job is writing to stdout.

The exemption is deliberate and narrow; granting it broadly would gut the rule
in the one place it matters.

`T20` is necessary but not sufficient — it cannot see
`logging.StreamHandler(sys.stdout)`. See ADR 0002 for the audit test that
complements it.