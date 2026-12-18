# Developing mcp-gentoo

How to set up an environment and work on the project. All base operations go
through the `Makefile` — the single entry point, a thin wrapper over `uv` and
`ruff` with no build logic of its own. For standing the service up on a
production host, see [INSTALL.md](INSTALL.md).

## Gentoo only — and why

The server talks to Portage through its Python library, and `portage` is never
installed from PyPI. A PyPI-installed copy resolves its data paths inside the
virtual environment (`.venv/lib/portage`, `/share/portage/config`), where
nothing exists; only the system copy resolves to the real `/usr/lib/portage`
and `/usr/share/portage/config`
(see [ADR 0001](docs/adr/0001-portage-system-site-packages.md)).

The development venv therefore has to see the system site-packages:

```console
make install    # creates .venv with --system-site-packages, syncs, runs the preflight
```

A plain `uv venv` cannot run the project: `import portage` fails outright, and
even if a PyPI `portage` were installed instead, it would look in the wrong
places. `make doctor` (`tools/check_env.py`) turns this environment failure
mode into a clear, actionable error instead of a confusing runtime crash. It
also verifies the installed Portage against the call-contract manifest the
server's startup gate checks (ADR 0023, `docs/adr/0023-portage-compat-gate.md`),
so an API drift from `emerge -u sys-apps/portage` shows up here — with the
full discrepancy report — before it becomes a refusal to start.

## Setting up the environment

| Command | What it does |
|---|---|
| `make install` | venv with `--system-site-packages` + dependencies + preflight |
| `make doctor` | verify this environment can support the project (the preflight alone) |
| `make run` | run the server in the foreground over Streamable HTTP with the committed development example configuration (`deployment/config.example.toml`), bound to loopback on port 1337 |
| `make sudo_run` | the same foreground server as root, via sudo — the privilege the package-set write tools need (`create_set`/`add_to_set`/`remove_from_set`/`delete_set` edit `/etc/portage/sets`); runs `install` first so the root server never starts against a half-built venv |

Development reads the example configuration as-is — no generation step, no
gitignored copy; its placeholder credential is deliberately not a secret on a
developer machine. Production configuration and secrets are a different
story: [INSTALL.md](INSTALL.md) and [docs/deployment.md](docs/deployment.md).

## The development cycle

| Command | What it does |
|---|---|
| `make install` | venv with `--system-site-packages` + dependencies + preflight |
| `make lint` / `make format` | ruff check / reformat + autofix |
| `make typecheck` | mypy (strict) |
| `make test` | unit tests on the host — the integration suite runs in the QEMU VM (`make qemu_test`) |
| `make test-unit` | unit tests on the host — no Gentoo or Portage needed |
| `make check` | everything above, including `make doctor` (host-only) |
| `make audit` | audit the locked dependency tree for known CVEs (`uv export` → `pip-audit` over PyPI/OSV; needs network — deliberately outside `make check`, so the host check stays network-free) |
| `make doc` | build the documentation site (mkdocs) |
| `make clean` | empty `trash/` (scratch and tool caches) |
| `make clean_all` | owner-only full reset: clean + `.qemu/` + `.venv` |
| `make doctor` | verify this environment can support the project |

Unit tests do not require Gentoo or Portage; integration tests do — they run
inside a QEMU VM against a real Gentoo system (see
[ADR 0014](docs/adr/0014-qemu-test-environment.md)), so `make test` and `make check`
are **host-only** and the integration suite runs exclusively through
`make qemu_test` (section below). That cycle needs KVM and the durable state
in `.qemu/`.

Scratch files and tool caches live under `trash/` (gitignored); `make clean`
empties it — the QEMU environment's scratch (ISO cache, storage disks, run
overlay, logs) is recreated on demand. `make clean_all` goes further (the
durable QEMU state in `.qemu/`, after stopping a running VM, and `.venv`)
and is the one documented exception to ".venv stays at the project root".

## Continuous integration

Every push to any branch and every pull request is validated remotely by
GitHub Actions. `.github/workflows/ci.yml` runs one `check` job on
`ubuntu-latest`: it builds a plain venv from the committed lock
(`uv sync --locked` — a stale lock fails the run, which is the drift
check by design) and runs `make lint`, `make typecheck`, and `make audit`.
Two more workflows share the triggers: `.github/workflows/codeql.yml`
(CodeQL analysis of the Python sources; findings land in the Security
tab) and `.github/dependabot.yml` (weekly update PRs for the `uv` lock
and the workflow action pins).

What deliberately does not run in CI (see
[ADR 0034](docs/adr/0034-ci-test-tier-placement.md)):

- `make install`, `make check`, `make doctor` — they need the system
  `portage` ([ADR 0001](docs/adr/0001-portage-system-site-packages.md))
  and the runners are not Gentoo; the host gate stays the full local
  check.
- `make test-unit` — 18 unit tests still import the system Portage;
  they stay host-side until a follow-up change makes them independent
  (ADR 0034).
- `make qemu_test` — the integration tier needs KVM, which
  GitHub-hosted runners do not expose
  ([ADR 0014](docs/adr/0014-qemu-test-environment.md)).

The audit step needs network (PyPI/OSV); an outage shows up as a visible,
rerunnable CI failure — not a silent one.

## GitHub issue workflow

GitHub issues are worked through a project-level OpenCode skill —
`.opencode/skills/github-issue/SKILL.md` is the authoritative flow; this
section is the summary. A prompt that references an issue by number —
"GitHub issue #N", "issue #N", "ишью #N", "разбери/изучи issue #N" — loads
the skill (it can also be force-loaded with `@github-issue`), and the
workflow runs:

1. **Fetch and triage** (read-only): the repository is resolved from
   `git remote origin`, `gh` authentication is verified, and the issue is
   fetched. A closed issue is reported — who closed it, when, why, and the
   linked commits and PRs — and the workflow stops. An open issue's
   `blocked-by`/`blocking` relationships are checked and surfaced before
   any work starts.
2. **Explore**: the `openspec-explore` skill analyses the issue against the
   live codebase — still valid, real scope, what is already done, risks. An
   in-flight openspec change that already works on the issue is resumed
   instead of duplicated.
3. **Operator gate**: defer — a short reason is posted as an issue comment
   — or stop, or continue. Continue routes by scale: non-trivial work goes
   through a full openspec change (propose → design → tasks → apply →
   archive); a trivial fix goes direct (edit, verify, commit, push). The
   operator confirms the path.
4. **Work and verify**: every commit carries a `Refs #<N>` trailer, so the
   issue timeline records each one. `make check` must be green, and the
   QEMU integration tier runs when runtime behaviour is touched.
5. **Close**: only after the push succeeds, explicitly via
   `gh issue close <N> --comment` with a verification summary — never via
   `Closes #<N>` in a commit, which would close the issue on push before
   verification.

## Testing

Three tiers, in the order they run: unit tests on the host, the integration
suite in the QEMU VM, and the manual prompt tier an operator runs by hand.

### Unit tests — on the host

`make test` (an alias of `make test-unit`) runs `pytest tests/unit`. These
tests are independent of Gentoo and Portage — they run anywhere the venv
exists — and real-Portage coverage belongs to the integration suite, not
here.

### Integration tests — the QEMU test environment

The single integration test tier: a full QEMU VM running real Gentoo — real
kernel, systemd, bootloader, and the compound storages (mdraid, btrfs, zfs,
lvm). The harness lives in `tests/qemu/` (scripts + `configuration/`) and is
driven by the Makefile targets below; decisions and verified environment
constraints: [ADR 0014](docs/adr/0014-qemu-test-environment.md).

| Command | Meaning |
| --- | --- |
| `make qemu_test` | full cycle: boot (first boot installs Gentoo), storages, venv, service, `tests/integration` in-VM, report, overlay discarded |
| `make qemu_serve` | interactive session: boot (or reuse) the VM, serve the current working tree over MCP, stream logs — Ctrl-C stops the VM (first boot installs Gentoo, 10–25 min) |
| `make qemu_logs` | stream the environment's logs live: serial console, service journal (in-VM), pytest output of a running cycle — Ctrl-C stops |
| `make qemu_create` / `qemu_start` / `qemu_stop` | disk prep, boot, graceful stop |
| `make qemu_ssh` | interactive shell in the running VM |
| `make qemu_connect_info` | ssh / mcp / vnc endpoints of the running VM |
| `make qemu_vnc` | open the VM display (VNC on 127.0.0.1:5901) |

Prerequisites: user in the `kvm` group (the harness hard-fails without KVM —
no TCG fallback), QEMU ≥ 9, TigerVNC's `vncviewer`. Durable state (golden
image, pid/lock, SSH keypair) lives in `.qemu/` at the project root — like
`.venv`, `make clean` preserves it and `make clean_all` stops the VM and
removes it. Scratch (ISO cache, storage disks, run overlay, logs) lives under
`trash/qemu/` and is recreated on demand after `make clean`. The first boot
downloads a pinned minimal install ISO (checksum verified) and installs
Gentoo into the golden image (binpkg where the official binhost covers a
package; the kernel is built inside the VM); subsequent boots reuse the
golden through a disposable overlay, so tests can never corrupt the installed
system.

### Manual prompt testing

The tier the automated tests cannot provide: an operator pastes prompts from
[`tests/prompts/`](tests/prompts/README.md) into an LLM chat connected to a
running server and observes what the model does — whether the tool
descriptions steer it to the right call, and whether the `status`/`reason`
responses read clearly in a transcript. Nothing executes mechanically; the
prompts are paste-ready text, and
`tests/unit/test_prompt_coverage.py` keeps the prompt set in sync with the
tool registry in both directions. Three tiers: `global.md` (a tour of every
tool), `read-only.md` (the read-only surface — no state-changing tool, with
filesystem operations allowed under `/tmp` only), and `groups/` (one detailed
file per tool module). The operator guide — target choice, the read-only
definition, the `/tmp` sandbox convention, and the cleanup policy — is
[`tests/prompts/README.md`](tests/prompts/README.md).

To exercise prompts against a live server, `make qemu_serve` is the
fastest route: it boots (or reuses) the VM, serves the current working tree
over MCP, and prints the connection parameters.

## Documentation

`make doc` builds the mkdocs site into `trash/site` (strict mode — warnings
fail the build). The docs are Markdown in English under `docs/`: one page
per capability (contract, arguments, response shape, boundaries), the
generated [API reference](docs/api-reference.md) (built from docstrings with
mkdocstrings — edit the docstrings, not that page), and the numbered ADRs in
`docs/adr/` for load-bearing decisions. The site's entry point is
[docs/index.md](docs/index.md).

## Where things live

Pointers, not rules — `AGENTS.md` maps every convention to the file where it
lives (lint and types in `pyproject.toml`, logging in `docs/logging.md`,
Portage access in the typed facade, the change process in `openspec/`). Read
it before acting on a convention; this guide deliberately does not restate
them.