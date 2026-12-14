# Tasks

## 1. Root guides

- [x] 1.1 Create `INSTALL.md` per design decisions 2–3: prerequisites
  (Gentoo host, Python ≥ 3.12, system `portage` per ADR 0001, root for the
  service); package installation — interim path (`uv build` → wheel → system
  Python) with the "Planned: the emerge path" callout; configuration
  (`/etc/portage/mcp-gentoo.toml`, root:root 0600, placeholder credential
  replaced, start refusal without it, pointer to `deployment/config.example.toml`
  for every key); systemd unit from `deployment/gentoo/files/` (install,
  enable, the ADR 0013 no-sandbox note, log-level drop-in via
  `docs/logging.md`); verification (loopback bind, health route, token gate,
  journald); credential rotation; reverse-proxy hostname constraint (421);
  `fetch_url` egress as an administration decision; links to
  `docs/deployment.md`, `docs/logging.md`, ADR 0001/0013. Verification: every
  command, path, and config key referenced exists in the repository
  (cross-checked against the Makefile, `deployment/`, `pyproject.toml`,
  `config.example.toml`), every relative link resolves, and all eight topics
  above are covered.
- [x] 1.2 Create `DEVELOPMENT.md` per design decision 3: move the four README
  blocks nearly verbatim — Gentoo-only rationale, Development (Makefile
  commands table, scratch/`trash/`), Manual prompt testing, QEMU test
  environment (commands, prerequisites, durable state) — plus the dev-mode
  setup facts from the Makefile comments (`make install`, `make run`,
  `make sudo_run`, `make doctor`, `make check` composition, `make doc`) and
  pointers to the conventions (stderr logging → `docs/logging.md`, ADRs,
  unit-vs-integration split). Verification: every section of the four moved
  README blocks is present in the guide (none lost in the move), every
  command matches a real Makefile target, and every relative link resolves.
- [x] 1.3 Reword the ebuild statements in `docs/deployment.md` to planned
  tense (the `deployment/gentoo/` bullet and the "performed through the
  ebuild" paragraph) and link the page to `INSTALL.md`. Verification:
  `grep -n ebuild docs/deployment.md` shows no claim that an ebuild exists in
  the repository, and `make doc` builds without warnings.

## 2. README

- [x] 2.1 Slim `README.md` to the design decision 4 shape (apply after
  `add-readme-tools-catalog`): remove the six moved sections; add `## Install`
  (pointer + gist), `## Development` (keeps the Gentoo-only gist + pointer),
  and `## Documentation` (links to the docs site, `INSTALL.md`,
  `DEVELOPMENT.md`); leave the under-development block and the `## Tools`
  catalog untouched. Verification: the README's sections are exactly intro,
  under-development block, Tools, Install, Development, Documentation; every
  removed section's content is found in the two guides; every README link
  resolves.

## 3. Integration check

- [x] 3.1 Run `make check` and `make doc`, and scan the relative `.md` links
  in `README.md`, `INSTALL.md`, `DEVELOPMENT.md`, and `docs/deployment.md`
  (script or manual walk). Verification: both commands exit 0 and no
  dangling relative link remains in the four files.