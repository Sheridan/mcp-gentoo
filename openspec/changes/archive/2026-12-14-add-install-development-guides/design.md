# Design

## Context

See proposal.md — Why. The state that shapes the approach:

- `README.md` (199 lines, 8 sections); the six operational ones (lines 91–199:
  Gentoo only, Development, Manual prompt testing, QEMU test environment,
  Configuration and secrets, Logging) are the move sources. The `## Tools`
  section and the under-development block are owned by the sibling change
  `add-readme-tools-catalog` and stay untouched here.
- Production artifacts that exist: `deployment/gentoo/files/mcp-gentoo.service`,
  `deployment/config.example.toml` (every key documented in comments, bind
  `127.0.0.1:1337`, placeholder token), `pyproject.toml` (hatch build,
  `requires-python >= 3.12`, script `mcp-gentoo-server`). What does not
  exist: any ebuild (never committed), the release process (`make release`
  fails by design).
- `docs/deployment.md` (149 lines, mkdocs nav) is the artifact reference:
  authorship-vs-execution, configuration semantics (credential, protected
  paths, read limits, fetch, egress), the systemd unit (root, no sandbox
  until the hardening pass, ADR 0013), reverse-proxy hostname constraint.
  `docs/logging.md` (22 lines) is the canonical logging page; the level comes
  from `MCP_GENTOO_LOG_LEVEL`, never from the config file.
- Makefile comments already carry the development facts: `run` serves the
  example config on loopback:1337; `sudo_run` is the root run the set-write
  tools need; `check` = install + lint + typecheck + test-unit + doctor;
  the `qemu_*` targets are thin wrappers over `tests/qemu/*.sh` (ADR 0014);
  `clean`/`clean_all` own the `trash/` and `.qemu/` state.

## Goals / Non-Goals

**Goals:**

- An administrator can stand the service up on a Gentoo host following
  `INSTALL.md` alone, using only what exists in the repository today.
- A developer can set up and work following `DEVELOPMENT.md` alone; the
  README becomes an entry point, not a manual.
- No contradictions: the guides, `docs/deployment.md`, and the repository
  artifacts tell one consistent story about the ebuild gap.

**Non-Goals:** as listed in the proposal — ebuild/release work, `docs/index.md`
refresh, mkdocs integration of the root guides.

## Decisions

### 1. Root-level guides, English, outside the mkdocs site

`INSTALL.md` and `DEVELOPMENT.md` live at the repository root — the GitHub
convention readers expect — and are linked from the README. They sit outside
mkdocs' `docs_dir`, so they are GitHub-facing; `docs/` remains the canonical
site for semantics (deployment.md, logging.md, ADRs), and the guides link
into it instead of duplicating. Alternative considered: putting the guides
under `docs/` (on the site, but hidden from GitHub's root and away from the
README's audience).

### 2. Installation path: current reality plus an explicit planned-emerge callout

Evidence: no `.ebuild` ever existed (`git log --all --diff-filter=A --
"*.ebuild"` empty); `make release` is a failing placeholder;
`docs/deployment.md` describes the ebuild in the present tense. `INSTALL.md`
therefore documents the only executable path today: `uv build` → wheel →
install into the system Python ≥ 3.12 (production needs no venv flag —
`portage` already lives in the system site-packages the package lands in; see
the venv-constraint note in `docs/deployment.md`), then the unit, then the
config, then enable. A short "Planned: the emerge path" callout states that
the ebuild and the release process are not defined yet, that the callout and
this guide get revisited by whichever change defines them, and points at the
same artifacts. Alternatives considered: an emerge-centered guide (would
document a procedure nobody can execute today — rejected); creating the
ebuild inside this change (packaging scope, rejected by decision).

Consequence: `docs/deployment.md`'s present-tense ebuild statements are
reworded to planned tense in this change, so the reference page cannot
contradict the guide. Minimal edit; the page and its nav entry stay.

### 3. Content sourcing: move, do not re-fabricate

`DEVELOPMENT.md` absorbs the README blocks nearly verbatim (they are already
curated prose) plus the existing Makefile-comment facts (`run`, `sudo_run`,
`doc`, the `check` composition). `INSTALL.md` is assembled exclusively from
existing artifacts — `config.example.toml` comments, `docs/deployment.md`
sections, the unit file, ADRs 0001/0013 — and states no procedure that is not
verifiable against the repository. Every command, path, and config key each
guide references must exist in the repo; the task verifications enforce that.

### 4. README target shape (after both changes land)

```
# mcp-gentoo
<intro>
<under-development block>     <- sibling change
## Tools                      <- catalog, sibling change, untouched
## Install                    <- 2–3 sentences + links: INSTALL.md, docs/deployment.md
## Development                <- keeps the Gentoo-only gist (a few sentences) + link: DEVELOPMENT.md
## Documentation              <- links: docs site (docs/index.md), INSTALL.md, DEVELOPMENT.md
```

The README's Logging block moves into `INSTALL.md` (operational context:
journald, the `systemctl edit` drop-in); `DEVELOPMENT.md` links to
`docs/logging.md` for the environment-variable level. The Gentoo-only gist
stays in the README — it is the most surprising fact about the project — with
the full rationale in `DEVELOPMENT.md`.

### 5. No ADR, no new standing rule

The docs-structure decision is recorded here, not as an ADR: it is not a
load-bearing environment or architecture decision. The "update INSTALL.md
when the ebuild/release lands" obligation travels with the planned-path
callout and the `make release` placeholder; a second `rules.tasks` entry
would duplicate a mechanism for a one-time future event.

## Risks / Trade-offs

- [INSTALL.md documents an interim wheel-install path that goes stale when
  the ebuild/release lands] → The callout marks it interim and names the
  successor obligation; the `make release` placeholder already fails loudly
  until the process is defined. Accepted by decision.
- [docs/deployment.md contradicts INSTALL.md about the ebuild] → Decision 2's
  tense fix lands in this same change.
- [Prose duplication across README, guides, deployment.md, logging.md] →
  Strict role split: README = pointers, guides = procedures, docs/ =
  semantics; the guides link rather than restate.
- [Root guides are invisible in the mkdocs site] → Accepted: the site keeps
  canonical semantics; the guides are the GitHub-facing entry points.

## Migration Plan

Docs-only; rollback is `git revert`. Apply after `add-readme-tools-catalog`
(recommended order; the edited sections do not overlap, so a reversed order
still works but the README diff is cleaner in this order).

## Open Questions

None.