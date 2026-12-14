# Proposal

## Why

The README is a catch-all: six operational sections (Gentoo-only rationale,
Development workflow, manual prompt testing, the QEMU test environment,
Configuration and secrets, Logging) sit between the tools catalog and the end
of the file, so an administrator standing the service up and a developer
working on the code read the same page — and neither finds a step-by-step
procedure. Production installation is documented nowhere: `docs/deployment.md`
describes artifacts and constraints but is not a walkthrough, and the ebuild it
describes in the present tense does not exist in the repository (`git log
--all --diff-filter=A -- "*.ebuild"` is empty; `make release` is a failing
placeholder).

## What Changes

- **New `INSTALL.md`** at the repository root (English): a detailed
  production-installation guide grounded in what actually exists —
  prerequisites (Gentoo host, Python ≥ 3.12, system `portage` in system
  site-packages per ADR 0001, root for the service); package installation via
  a repository build (`uv build` → wheel → install into the system Python),
  with the intended emerge/ebuild path explicitly marked **planned, not yet
  in the repository**; creating `/etc/portage/mcp-gentoo.toml` (root:root,
  0600, placeholder credential replaced, service refuses to start without
  it); installing and enabling the systemd unit from `deployment/gentoo/files/`;
  verification (loopback bind, health route, token gate, journald); credential
  rotation; the reverse-proxy hostname constraint (the 421 trap); `fetch_url`
  egress as an administration decision. Deep semantics are linked from
  `docs/deployment.md` and `docs/logging.md`, never restated.
- **New `DEVELOPMENT.md`** at the repository root (English): the development
  guide including the dev-mode setup — Gentoo-only rationale and environment
  (`make install`, `make run`/`sudo_run`, `make doctor`), the development
  cycle (Makefile commands), the test tiers (unit on the host, integration in
  the QEMU VM), manual prompt testing, the QEMU test environment (commands,
  prerequisites, durable state), the docs build (`make doc`), and pointers to
  the conventions (`trash/` scratch, stderr logging, ADRs). Content moves from
  the README blocks nearly verbatim, plus the existing `run`/`sudo_run`/`doc`
  facts.
- **README.md slimmed**: the six moved sections are removed; short pointer
  sections remain — `## Install`, `## Development` (keeping the Gentoo-only
  gist in a few sentences) — and a `## Documentation` links section. The
  `## Tools` catalog and the under-development block belong to
  `add-readme-tools-catalog` and are not touched.
- **Minimal accuracy fix in `docs/deployment.md`**: its present-tense ebuild
  statements ("`mcp-gentoo-9999.ebuild` tracks…", "performed through the
  ebuild") contradict the repository's reality; they are reworded to planned
  tense and the page links to `INSTALL.md`. The page stays as the mkdocs
  artifact reference.
- Pure docs: no spec-level behavior changes → `skip_specs: true`. No `src/`
  or test changes; no tool is added, renamed, or removed, so the
  prompt-coverage rule is not triggered.

Ordering: applied **after** `add-readme-tools-catalog` (that change rewrites
the `## Tools` section and adds the under-development block; the sections
moved here do not overlap it, so the order is a recommendation, not a hard
dependency).

Non-goals: creating the ebuild or defining the release process; refreshing
the stale `Pages` list / status paragraph in `docs/index.md`; adding the root
guides to the mkdocs site (they live outside `docs_dir`).

## Capabilities

### New Capabilities

None — pure docs change (`skip_specs: true` in `.openspec.yaml`).

### Modified Capabilities

None — no requirement changes.

## Impact

- `INSTALL.md`, `DEVELOPMENT.md` — new root-level guides.
- `README.md` — slimmed to intro, under-development block, tools catalog,
  Install/Development pointers, Documentation links.
- `docs/deployment.md` — ebuild statements reworded to planned tense, link
  to `INSTALL.md`; no nav change.
- Affected conventions: documentation only (Markdown, English). Logging,
  Portage access, packaging, deployment, and secrets conventions are
  untouched. The one environment fact — the ebuild's absence — was verified
  against the full git history, not assumed.