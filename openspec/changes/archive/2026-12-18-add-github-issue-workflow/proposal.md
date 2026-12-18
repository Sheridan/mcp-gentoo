# Proposal

## Why

The repository is already managed through GitHub issues (14 filed; #1 completed
by hand through a full openspec cycle), but every step of that cycle — fetch,
triage, explore, plan, implement, test, link commits, close — is performed
manually and depends on the operator remembering each step. The precedent set
by #1 left gaps: only the archive commit carried `Refs #1`, so the intermediate
commits were not linked to the issue, and the closing summary had to be
composed from scratch. A project-level OpenCode skill that triggers on
natural-language prompts ("Github issue #X", "Разбери issue #X", "Изучи ишью
#X") codifies the workflow with explicit operator gates.

## What Changes

- Add a project-level OpenCode skill `.opencode/skills/github-issue/SKILL.md`
  that orchestrates the issue workflow end to end:
  - **Fetch**: resolve the repository from `git remote origin`, fetch the issue
    with the `gh` CLI. If the issue is already closed, report the details (who
    closed it, when, why, linked commits/PRs) and stop.
  - **Blocking check**: surface `blocked-by`/`blocking` relationships before
    any work starts.
  - **Explore**: delegate the in-depth analysis to the `openspec-explore`
    skill against the live codebase (is the issue still valid, scope, risks,
    what is already done).
  - **Operator gate**: defer — ask for a short reason, record it as an issue
    comment, stop — or stop, or continue.
  - **Continue, routed by scale**: the skill proposes the path and the
    operator confirms it. Non-trivial work goes through a full openspec change
    (propose → design → tasks → apply → archive, the archive lifecycle
    committing and pushing automatically); trivial fixes go direct (edit,
    test, commit, push).
  - **Linking**: every commit of the work carries a `Refs #X` trailer.
  - **Verify**: `make check` green; the QEMU integration tier when runtime
    behaviour is touched (precedent: #1).
  - **Close**: explicitly via `gh issue close --comment` with a verification
    summary, only after tests pass — never via `Closes #X` in a commit, which
    would close the issue on push before verification.
- Resume an in-flight openspec change that already references the issue
  instead of creating a duplicate.
- Out of scope for v1: handling multiple issues in one prompt (one trigger =
  one issue).

This change is **pure tooling**: it adds a development-workflow skill and does
not change any MCP server behaviour, tool, argument, or response contract. It
sets `skip_specs: true` in `.openspec.yaml`. None of the project conventions
(logging, Portage access, packaging, deployment, secrets) are touched.

## Capabilities

### New Capabilities

None — pure tooling (`skip_specs: true`). The skill describes a human-in-the-loop
development workflow, not observable server behaviour.

### Modified Capabilities

None.

## Impact

- **New file**: `.opencode/skills/github-issue/SKILL.md`, versioned with the
  repository so every clone gets the workflow. OpenCode discovers project
  skills under `.opencode/skills/` and advertises them by their frontmatter
  `description`, which is what makes natural-language triggers work
  (verified against the OpenCode V2 skills documentation).
- **Environment constraints verified on the target host** (not assumed):
  - `gh` CLI installed and authenticated as `Sheridan` with `repo` scope —
    enough to read, comment on, and close issues.
  - Remote `origin` is `git@github.com:Sheridan/mcp-gentoo.git`; the repo is
    worked on `master` (all 30+ archived changes landed there; the openspec
    `commit-and-push` lifecycle pushes the current branch).
  - `openspec` CLI 2.4.1 with the `spec-driven` schema and the
    `commit-and-push` archive lifecycle configured in `openspec/config.yaml`.
  - The openspec skills the workflow delegates to
    (`openspec-explore`, `openspec-propose`, `openspec-apply-change`,
    `openspec-archive-change`) are installed globally under `~/.agents/skills`;
    the project already depends on that toolchain.
- **No changes** to `src/`, `tests/`, `Makefile`, `pyproject.toml`, `docs/`,
  or the README tools section — no MCP tool is added, renamed, or removed, so
  the prompt-coverage and tools-section rules do not apply.
- **Risk**: the skill drives external side effects (issue comments, closes,
  pushes). Every irreversible step sits behind an operator gate or follows the
  project's existing auto lifecycle, and the fetch/triage phase is read-only.