# Tasks

## 1. The skill

- [x] 1.1 Create `.opencode/skills/github-issue/SKILL.md`: frontmatter `name`/`description` with English and Russian trigger phrases ("GitHub issue #N", "issue #N", "ишью #N", "разбери/изучи issue #N"), English body per docs convention, covering the nine decisions of design.md — fetch/triage via `gh` (repo from `git remote origin`; closed → report who/when/why + linked commits/PRs and stop; `blocked-by`/`blocking` surfaced at the gate), delegation to `openspec-explore`, the operator gate (defer → ask reason → `gh issue comment` → stop; stop; continue → propose path: full openspec change vs direct fix, operator confirms), `Refs #X` trailer on every work commit, verification (`make check`; QEMU tier when runtime behaviour is touched), commit+push ordering with the archive lifecycle, explicit `gh issue close --comment` with a verification summary (never `Closes #X`), and resume of an in-flight change that already references the issue. Verification: the file exists at that path, its frontmatter parses with a non-empty `description`, and a point-by-point review against design.md decisions 1–9 finds each one represented in the body.

## 2. Dry-run verification (read-only)

- [x] 2.1 Verify skill discovery: after the file is in place (reload config if needed), OpenCode advertises the skill under id `github-issue` with its description. Verification: the skill appears in the available-skills list of a fresh session, and `@github-issue` force-loads it.
- [x] 2.2 Walk the workflow manually against real issues without executing side effects: the closed-issue branch with #1 (report state/closer/summary and stop) and the open-issue branch with #2 (fetch body and comments, check blocking fields, reach the gate and stop there). No comments are posted, no issue is closed, no commit is made during the walk. Verification: `gh issue view 1` and `gh issue view 2` show unchanged state and comment counts before and after the walk; any gaps found during the walk are folded back into SKILL.md and the walk repeats clean.

## 3. Documentation

- [x] 3.1 Add a short "GitHub issue workflow" section to `DEVELOPMENT.md`: the trigger prompts, the gate structure (explore → defer/stop/continue, path routing), the `Refs #X`-on-every-commit and explicit-close conventions, and a pointer to `.opencode/skills/github-issue/SKILL.md` as the authoritative flow. Verification: manual review that the section matches the skill body step for step; no MCP tool changed, so the `tests/prompts/` and README tools-section rules do not apply (recorded in proposal.md).

## 4. Final verification

- [x] 4.1 Run `make check` and confirm it is green — the change adds no code, so lint/types/units must pass untouched. Verification: `make check` exits 0.

## Workflow follow-up

- Archive the change once the review requirements are satisfied; the `commit-and-push` lifecycle commits and pushes the archived work.
- First live use: trigger «разбери issue #N» on an open issue (e.g. #2), walk the gates, and let the skill's own close step finish it — that run is the end-to-end proof of the workflow.