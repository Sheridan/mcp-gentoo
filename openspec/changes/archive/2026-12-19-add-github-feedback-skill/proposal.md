# Proposal

## Why

The repository is about to gain GitHub-hosted validation (sibling change
`add-ci-pipeline`): from that point on, GitHub tools "speak" about every
commit — check runs, CodeQL alerts, Dependabot PRs, reviews. Today, when the
operator says «github lint не прошёл» or «проверь, что там с реакцией на
коммит», the investigation is manual and its steps depend on memory — the same
gap `add-github-issue-workflow` closed for issues. A project-level OpenCode
skill that codifies the feedback-triage workflow with an explicit operator
gate closes the loop: read-only fetch, diagnosis, gate, then the standard
openspec path (change → work → commit) by the operator's decision.

## What Changes

- Add a project-level OpenCode skill `.opencode/skills/github-feedback/SKILL.md`
  that orchestrates GitHub-feedback triage for commits and PRs:
  - **Trigger**: natural-language prompts about what GitHub made of a commit
    or PR (RU+EN phrases carried in the frontmatter `description` —
    «github lint не прошёл», «CI упал», «проверь реакцию на коммит», «CI
    failed», «checks failed» —) and force-load via `@github-feedback`. The
    description states the boundary to `github-issue` explicitly: issues #N
    are not this skill's territory.
  - **Fetch (read-only)**: resolve the repository from `git remote origin`;
    `gh auth status` or stop; resolve the target (named commit/PR/branch,
    default HEAD of the current branch); collect from four sources — check
    runs (`gh run list`, `gh run view --log-failed`, `gh api .../check-runs`),
    CodeQL alerts (`gh api .../code-scanning/alerts`), Dependabot PRs
    (`gh pr list --author app/dependabot`), PR reviews/comments
    (`gh pr view --comments`).
  - **Resume check**: an in-flight openspec change already working on the
    same failure is resumed, not duplicated (mirrors github-issue §2).
  - **Diagnose**: classify the failure — code / infra flake / CI config —
    and reproduce locally via `make lint`, `make typecheck`, `make test-unit`,
    `make audit`.
  - **Operator gate**: Stop | Trivial (edit → verify → commit → push) |
    Non-trivial (delegate to `openspec-propose` → `openspec-apply-change` →
    `openspec-archive-change` by id). Every side effect (`gh run rerun`,
    Dependabot merges, posted comments) sits behind the gate.
  - **Close the loop**: after a push, check the reaction to the new commit;
    green → report; red → back through the gate. No ungated retry loops.
  - **One target per run**: batch prompts are out of scope for v1 (mirrors
    github-issue).
- Patch the `description` of `.opencode/skills/github-issue/SKILL.md` with an
  explicit boundary clause so the two skills' triggers cannot collide.
- Out of scope: issue workflows (`github-issue`'s territory), auto-merge or
  auto-rerun without a gate, a "check everything" dashboard mode.

This change is **pure tooling**: it adds a development-workflow skill and does
not change any MCP server behaviour, tool, argument, or response contract.
`.openspec.yaml` sets `skip_specs: true`, following the
`add-github-issue-workflow` precedent. None of the project conventions
(logging, Portage access, packaging, deployment, secrets) are touched; the
workflows and the skill introduce no new secret (gh auth is the operator's).

## Capabilities

### New Capabilities

None — pure tooling (`skip_specs: true`). The skill describes a
human-in-the-loop development workflow, not observable server behaviour.

### Modified Capabilities

None.

## Impact

- **New file**: `.opencode/skills/github-feedback/SKILL.md`, versioned with
  the repository so every clone gets the workflow. OpenCode discovers project
  skills under `.opencode/skills/` and advertises them by their frontmatter
  `description`, which is what makes natural-language triggers work (verified
  against the OpenCode V2 skills documentation).
- **Edited file**: `.opencode/skills/github-issue/SKILL.md` — one boundary
  clause in its frontmatter `description`.
- **No changes** to `src/`, `tests/`, `Makefile`, `pyproject.toml`, `docs/`,
  or the README tools section — no MCP tool is added, renamed, or removed, so
  the prompt-coverage and tools-section rules do not apply.
- **Environment constraints verified on the target host, not assumed**:
  - `gh` is authenticated as `Sheridan` with `repo` scope — enough to read
    runs, alerts, and PRs; comments, reruns, and merges happen only behind
    the operator gate.
  - Remote `origin` is `git@github.com:Sheridan/mcp-gentoo.git`; the repo is
    worked on `master` (all archived changes landed there).
  - The `openspec` CLI (spec-driven schema) and the delegation targets
    (`openspec-explore`, `openspec-propose`, `openspec-apply-change`,
    `openspec-archive-change`) are installed globally under
    `~/.agents/skills` — the same toolchain github-issue depends on.
  - The code-scanning alerts endpoint currently answers 404 "no analysis
    found": no CodeQL analysis exists yet. That source becomes live only
    after `add-ci-pipeline` lands and its first run completes; the skill must
    treat the 404 as "code scanning has not run yet", not as an error.
- **Dependency**: soft — `add-ci-pipeline` provides the primary scenario
  (failed check runs) and the `make audit` target the diagnose step calls.
  The reviews/comments source works without it. Apply order: after
  `add-ci-pipeline`.
- **Risk**: the skill drives external side effects (reruns, merges,
  comments, pushes). Every irreversible step sits behind the operator gate;
  the fetch/triage phase is read-only. Trigger collision with `github-issue`
  is mitigated by explicit boundary clauses in both descriptions.