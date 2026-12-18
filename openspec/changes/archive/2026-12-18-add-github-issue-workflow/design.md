# Design

## Context

See proposal.md — Why. The current state that shapes the approach:

- The issue workflow already exists informally. Precedent: issue #1 went
  through `openspec` change `extract-tool-registration-helper` (explore →
  propose → Variant A/B/C implementation commits → archive), the archive
  commit carried `Refs #1`, and the issue was closed explicitly via
  `gh issue close` with a verification summary comment. Gaps observed:
  intermediate commits were not linked to the issue, and every step was
  manual.
- `gh` is authenticated on the dev host with `repo` scope; remote `origin` is
  `git@github.com:Sheridan/mcp-gentoo.git`; work lands on `master` (all 30+
  archived changes; the openspec `commit-and-push` lifecycle pushes the
  current branch after archive).
- The openspec skills `openspec-explore`, `openspec-propose`,
  `openspec-apply-change`, and `openspec-archive-change` are installed
  globally under `~/.agents/skills` and carry the project's planning
  conventions (`openspec/config.yaml` rules, lifecycle).
- OpenCode (V2) discovers project skills under `.opencode/skills/` (and
  `.agents/skills/` for compatibility) and advertises them to the model by
  their frontmatter `description`; the model loads a skill when a user request
  matches. This is the only mechanism that reacts to natural-language prompts;
  commands require explicit `/`-invocation.

## Goals / Non-Goals

**Goals:**

- One natural-language trigger ("Github issue #X" and language variants)
  starts the full issue workflow with the operator in control at the points
  where the proposal and the deferral happen.
- The issue, its commits, and its closing comment stay linked and truthful:
  every work commit references the issue; the issue closes only after
  verification.
- The workflow is versioned with the repository.

**Non-Goals:**

- No MCP server behaviour, tools, arguments, or response contracts change.
- No PR/branch-per-issue review flow in v1.
- No batch processing of multiple issues in one prompt in v1.
- No new GitHub-side automation (labels, projects, Actions) beyond issue
  comments and closing.

## Decisions

### 1. The automation is a project-level OpenCode skill, not a command, an
AGENTS.md section, or an MCP tool

- **Evidence**: OpenCode V2 skills docs — skills are advertised by
  `description` and model-loaded on matching requests, which is exactly the
  required reaction to prose like «Разбери issue #X». Commands are
  user-invoked only; an AGENTS.md workflow would load into every session's
  context permanently; an MCP tool would add server API surface that has
  nothing to do with Gentoo package management and would drag in the
  `tests/prompts/` coverage and README tools-section rules for no benefit.
- **Alternative rejected**: `/issue`-style command — fails the natural-language
  trigger requirement.

### 2. Placement: `.opencode/skills/github-issue/SKILL.md`, committed

- Project-scoped discovery (native V2 location) so the workflow ships with the
  repository and every clone gets it.
- **Alternative rejected**: global `~/.agents/skills` — machine-specific and
  invisible to other clones; the project's dependency on globally installed
  openspec skills is a toolchain fact, not a reason to hide project workflow.
- The frontmatter `description` carries trigger phrases in English and Russian
  ("GitHub issue #N", "issue #N", "ишью #N", "разбери/изучи issue") so
  semantic matching catches the operator's phrasing; the skill can also be
  force-loaded with `@github-issue`.

### 3. The skill orchestrates existing skills; it does not restate them

- Phase 2 delegates to `openspec-explore` (with its own no-implementation
  guardrails); the continue-path delegates to `openspec-propose` /
  `openspec-apply-change` / `openspec-archive-change` by skill id.
- **Rationale**: single source of truth for planning conventions; the global
  openspec skills evolve independently of this repo. The issue skill owns only
  what is issue-specific: fetch/triage, the gates, linking, closing.

### 4. Continue-path routes by scale, operator confirms the path at the gate

- The skill proposes: non-trivial work → full openspec change; trivial fix →
  direct edit + `make check` + commit + push. The operator confirms the path
  when answering the explore gate (decision recorded by the operator during
  exploration).
- **Alternative rejected**: always full openspec cycle — matches project
  culture but forces proposal/design/tasks overhead onto one-line fixes; the
  operator chose routing with gate confirmation instead.
- Both paths end in the same verification and linking steps; the direct path
  skips openspec artifacts entirely (the openspec lifecycle only fires on
  archive, so the direct path commits and pushes itself).

### 5. Linking: `Refs #X` trailer on every work commit; explicit `gh issue close`

- Every commit produced for the issue carries `Refs #X` in its message, which
  makes GitHub record a cross-reference in the issue timeline. This fixes the
  #1 precedent gap (only the archive commit referenced the issue).
- Closing is explicit (`gh issue close X --comment <summary>`), never
  `Closes #X`/`Fixes #X` in a commit message: closing keywords fire on push to
  the default branch, which would close the issue before verification and
  before the operator sees the final state. The closing comment follows the
  #1 format: what was done, where, and how it was verified.
- **Alternative rejected**: `Closes #X` on the final commit — loses the
  verification gate and can close prematurely if anything is pushed
  mid-flight.

### 6. Work happens on `master`; no branch-per-issue in v1

- **Evidence**: all 30+ archived changes landed on `master`; the
  `commit-and-push` lifecycle pushes the current branch; there is no PR review
  culture in this solo-maintained repo.
- **Alternative rejected**: branch + PR per issue — adds review overhead
  without a second reviewer; can be revisited if the repo grows contributors.

### 7. Deferral leaves a comment with the operator's reason

- At the gate, "отложить" prompts for a short reason, which is posted as an
  issue comment, then the workflow stops.
- **Alternatives rejected**: stop silently (no trace — the next «разбери #X»
  would re-litigate the same question); TODO.md entry (two ledgers of record
  drift apart; the issue is the source of truth).

### 8. Fetch checks state and blocking relationships before anything else

- `gh issue view <N> --comments` (plus JSON fields for state, closedAt,
  closedBy) decides the branch: closed → report who/when/why plus linked
  commits/PRs, then stop. Open → check `blocked-by`/`blocking` (GitHub-native
  fields, visible in `gh issue view`) and surface any open blocker to the
  operator at the gate instead of silently starting blocked work.
- Repository is resolved from `git remote origin` (works for clones/forks);
  ambiguity → ask.

### 9. Resume, don't duplicate

- Before proposing a new change, the skill checks `openspec list` and the
  change directories for an in-flight change that already references the
  issue (task lists or proposal mention `#N`); if found, it resumes that
  change.

### 10. No ADR for this change

- The ADR set (0001–0033) records server architecture, environment, and
  behaviour decisions. This change is a development-workflow convention with
  no server-side or environment impact; `design.md` plus the skill file itself
  carry the rationale. If the linking/close conventions later bind server
  behaviour or CI, an ADR should be written then.

## Risks / Trade-offs

- [`gh` auth expires or lacks scope] → the fetch phase fails first and the
  skill reports `gh auth status` output instead of proceeding blind; read-only
  phase cannot cause harm.
- [False-positive skill triggers on prompts that merely mention issues] →
  the description scopes activation to explicit issue references; a wrong
  load is harmless because the first action is a read-only `gh issue view`
  and the operator can abort at any gate.
- [Direct-fix path skips design review] → the operator explicitly confirms the
  path at the gate, and verification (`make check`, QEMU tier when runtime is
  touched) is identical to the openspec path.
- [Issue closed or edited externally mid-flight] → re-check state immediately
  before closing; if it changed, report instead of forcing.
- [Archive lifecycle pushes before the closing comment is composed] → the
  close step runs after push succeeds and only then comments; a failed push
  stops the workflow before closing (per the lifecycle's own stop-and-report
  rule).
- [Concurrent sessions on the same issue] → out of scope for v1; the `Refs`
  trailers keep the history honest even if two sessions overlap.

## Migration Plan

None — the change adds one new file and touches nothing deployed. Rollback is
deleting `.opencode/skills/github-issue/SKILL.md`.

## Open Questions

- Whether deferrals should also carry a GitHub label (e.g. `deferred`) in
  addition to the comment — cosmetic, decide after first use.
- Whether batch triggers ("разбери #5 и #6") are ever needed — revisit after
  the single-issue flow proves out.