# Tasks

## 1. Skill

- [x] 1.1 Write `.opencode/skills/github-feedback/SKILL.md` per the design:
  frontmatter (`name`, `description` carrying the RU+EN trigger phrases and
  the github-issue boundary clause; no autoinvoke override), then the workflow
  sections — read-only fetch (resolve repo from `git remote origin`,
  `gh auth status`, target resolution with HEAD default, the four sources),
  resume check against in-flight changes, diagnose (classify
  code / infra-flake / CI-config; local reproduction via `make lint`,
  `make typecheck`, `make test-unit`, `make audit`), operator gate
  (Stop | Trivial | Non-trivial with openspec delegation by id; every side
  effect gated), close-the-loop after push; one target per run.
  Verification: the frontmatter parses as YAML; the skill ID matches the
  directory name; the description contains the trigger phrases and the
  boundary clause; the body delegates to the openspec skills by id and never
  restates their rules.
- [x] 1.2 Patch the frontmatter `description` of
  `.opencode/skills/github-issue/SKILL.md` with a boundary clause: GitHub
  issues (#N) only; what GitHub made of commits/PRs belongs to
  `github-feedback`. Verification: the diff touches the description only;
  both descriptions coexist without contradiction.

## 2. Verification

- [x] 2.1 Discovery check: in a fresh OpenCode session in this repository,
  `github-feedback` appears in the advertised skills list with its
  description, and `@github-feedback` force-loads it. Verification: the
  skill loads by id and its description is visible to the model.
- [x] 2.2 Gate dry-run against the current HEAD: invoke the skill
  («проверь, что там с реакцией на коммит»); confirm the fetch phase reports
  read-only and the run stops at the operator gate without acting.
  Verification: the operator confirms the gate was presented; `git status`
  is clean afterwards; no GitHub writes happened. If `add-ci-pipeline` has
  not landed yet, exercise the reviews/Dependabot sources or note the
  dependency in the report instead.
- [x] 2.3 `make check` green after all tasks (the skill change touches no
  code, but the ordering rule puts the gate last). Verification: exit 0.

## Workflow follow-up

- Archive the change after verification; the `commit-and-push` lifecycle
  lands the skill on `master`.
- After the first real CI failure is triaged through the skill, note whether
  the trigger phrases need tuning (a follow-up change if so; not a blocker).
- Once `add-ci-pipeline`'s first CodeQL run completes, re-verify the alerts
  source (design decision 8: the 404 becomes real data).