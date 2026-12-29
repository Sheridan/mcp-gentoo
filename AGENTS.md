# AGENTS.md

Pointers, not rules — where each convention lives. Read the target before
acting on it; this file deliberately does not restate the rules.

| Area | Where the rule lives |
|---|---|
| Base operations | `Makefile` — the single entry point; wraps `uv` and `ruff`, holds no build logic, never deploys or mutates the host |
| Gentoo-only environment | `docs/adr/0001-portage-system-site-packages.md` (rationale and evidence), `README.md` (user-facing statement) |
| Portage access | typed facade under `src/` only — `docs/adr/0003-typed-portage-facade.md`; API-vs-subprocess split: design decision 13 in `openspec/changes/add-project-foundation/design.md` |
| Portage 3.x API surface | design decision 14 in the same file — `portage.repo`/`portage.portdb` are gone; published tutorials are stale |
| Logging | `docs/logging.md`; rationale: `docs/adr/0002-stderr-only-logging.md` |
| Lint, format, types | `pyproject.toml` (ruff incl. `T20`, mypy strict); rationale: `docs/adr/0004-ruff-with-t20.md` |
| MCP SDK | `docs/adr/0005-mcp-sdk-2x.md` |
| Secrets and configuration | `docs/deployment.md`; documented example: `deployment/config.example.toml` |
| Scratch and caches | `trash/` (gitignored), emptied by `make clean`; `.venv` stays at the root — design decision 8 in the foundation design |
| QEMU test environment | `tests/qemu/` harness + `tests/qemu/configuration/`; durable state in `.qemu/` (only `make clean_all` removes it); decisions: `docs/adr/0014-qemu-test-environment.md`. **Never run the integration suite on the host** — `pytest tests/integration` is host-forbidden; the VM via `make qemu_test` is the only place it runs |
| Docs | Markdown, English, `make doc`; ADRs are short, numbered, English, in `docs/adr/` — read existing ones before contradicting, add one for load-bearing decisions |
| Tools catalog | `README.md` `## Tools`, between the `tools:start`/`tools:end` markers — domains → module tables → per-capability docs pages; the update rule lives in `openspec/config.yaml` `rules.tasks` |
| Change process | `openspec/` — proposals, designs, specs, tasks; project context and per-artifact rules in `openspec/config.yaml` |
| Git workflow | `docs/git-workflow.md` — pipeline, phase gates, `<login>/<slug>` naming, snapshot principle; lifecycle actions in `openspec/config.yaml`; rationale: `docs/adr/0035-git-branch-workflow.md` |
| Release process | `.opencode/skills/release/SKILL.md` — gated release workflow (analysis → version gate → doc audit → release-prep PR → `make release` gate → tag → GitHub release → ebuild PR); `make release` is the read-only gate-runner; decisions: `docs/adr/0040-release-process.md` |