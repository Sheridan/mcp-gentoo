# Tasks

## 1. ADR, traps, and the facade

- [x] 1.1 Write `docs/adr/0020-profile-management-boundaries.md`:
  `set_profile` switches the host's profile through `eselect profile set` as a
  fixed-argv subprocess (`["eselect", "profile", "set", "<repo>:<profile>"]`,
  always explicitly repository-qualified) with the target validated before the
  run and the outcome confirmed by exit status plus a selection re-read —
  following the ADR 0016 pattern; and hierarchy resolution delegates to
  Portage's private `LocationsManager` behind the typed facade, for the active
  and arbitrary profiles alike. Record the evidence (the `profile.eselect`
  module owns validation, the relative symlink, and the legacy location;
  `config_profile_path` is repoman's arbitrary-profile entry point; the host
  proof run resolved `spikyatlinux:desktop-hardened-systemd` through its
  `gentoo:` parents) and the rejected alternatives (direct symlink write,
  hand-rolled parent walker, `--force` passthrough) from design decisions 1–3.
  Add the ADR to the `mkdocs.yml` nav after 0019. Verify: `make doc` builds
  strict and lists ADR 0020.
- [x] 1.2 Add the profile facade functions to `src/mcp_gentoo/portage_read.py`
  under `_PORTAGE_LOCK`: the host architecture (settings read through `keys()`
  membership and `.get()` only — trap 17), profile-hierarchy resolution for a
  profile directory via `LocationsManager(config_profile_path=...)` returning
  ordered nodes (`location`, `eapi`, `portage1_directories`) and distinguishing
  a broken parent chain (profile path set, result empty → failure with reason)
  from no profile, and per-file `make.defaults` parsing via
  `portage.util.getconfig(path, expand=False, recursive=<portage1_directories>,
  tolerant=False)` letting `ParseError` reach the caller. The active profile's
  hierarchy is read from `settings._locations_manager.profiles_complex`. Update
  `tests/unit/test_portage_boundary.py` to acknowledge the new entry points.
  Verify: `uv run pytest tests/unit/test_portage_boundary.py` passes;
  `uv run mypy` clean on the module.
- [x] 1.3 Add the trap entries to `docs/portage-api-traps.md` for the
  behaviors verified during exploration: `LocationsManager.load_profiles`
  swallows `ParseError` into an empty hierarchy plus `writemsg` noise;
  `varexpand` silently drops `${VAR}` references missing from its map (hence
  `expand=False`); colon-form `repo:profile` parents are gated by
  `layout.conf` `profile-formats = portage-2`; the user custom profile
  directory (`/etc/portage/profile`) is appended to the resolved hierarchy when
  present. Verify: `make doc` builds strict and the entries reference design
  decisions 3–4.

## 2. The listing — `list_profiles`

- [x] 2.1 Create `src/mcp_gentoo/profiles.py` with the pure parsing, importing
  no `portage` (`repos_conf.py` precedent): the `profiles/profiles.desc`
  line grammar (three-token `arch profile status` lines, comments and shorter
  lines skipped — eselect's `sed` semantics), the mask/configuration family
  file set with non-blank line collection (comments included), and the
  profile-link path resolution mirroring eselect's `get_symlink_location`
  (`${PORTAGE_CONFIGROOT:-/}/etc/portage/make.profile`, legacy
  `/etc/make.profile` fallback). Unit-test the parsers with fixture text —
  bentoo-style and spikyatlinux-style descriptors, malformed lines, mask files.
  Verify: the new unit tests pass; `uv run pytest
  tests/unit/test_portage_boundary.py` still shows no `portage` import in
  `profiles.py`; `uv run mypy` clean.
- [x] 2.2 Implement the listing assembly and the `list_profiles` handler in
  `profiles.py`: scan every repository's `profiles.desc` (locations from the
  repositories facade — never a guessed base), filter by the facade
  architecture (call fails with a reason when it cannot be determined), mark
  the active entry by realpath comparison, report an active profile that is no
  listed entry with eselect's `do_show` repository attribution, paginate with
  `offset`/`limit`/`total` in a deterministic order, and refuse with
  `sync_in_progress` while a synchronization runs. Unit-test the assembly with
  fake repository entries and parsed descriptors. Verify: the new unit tests
  pass; `uv run mypy` clean.
- [x] 2.3 Integration test for the listing in `tests/integration/test_profiles.py`
  in the QEMU environment: entries from the main repository and from an
  overlay declaring its own `profiles.desc` (bentoo-style), every entry
  carrying its repository; a repository without `profiles.desc` contributing
  nothing without failing the call; the selected profile marked, and reported
  with attribution when it is not a listed entry; a foreign-architecture entry
  absent; pagination reaching every entry across pages. Verify:
  `make qemu_test` passes with the new integration tests.

## 3. The description — `describe_profile`

- [x] 3.1 Implement the description assembly and the `describe_profile`
  handler in `profiles.py`: target resolution (bare name against the real main
  repository, `repo:profile` qualification, unknown profile refused with a
  reason); the report sections — repository, `profiles.desc` status or an
  explicit absence, EAPI, `deprecated` first line as the recommended upgrade,
  the resolved hierarchy (active via `settings._locations_manager`, arbitrary
  via the facade resolver), per-hierarchy-member `make.defaults` variables as
  written with a per-file failure carrying a reason for an unparseable file,
  the family files' lines, and every other file named; a broken parent chain
  degrades the hierarchy section with a reason while the rest reports; refuse
  with `sync_in_progress` during synchronization. Unit-test the assembly with
  the facade faked — no Gentoo. Verify: the new unit tests pass;
  `uv run mypy` clean.
- [x] 3.2 Integration test for the description in
  `tests/integration/test_profiles.py` in the QEMU environment: describing the
  selected profile by default agrees with `get_os_info`'s `portage_profile`
  leaf; an overlay profile with cross-repository `gentoo:`-form parents
  resolves through the referenced repository's chain (the spikyatlinux case,
  or a scratch overlay modeled on it); a `make.defaults` line carrying
  `${...}` reports the reference intact and unexpanded; a scratch profile with
  a dangling parent reference degrades the hierarchy section with a reason
  while the other sections report; an unknown profile is refused. Verify:
  `make qemu_test` passes with the new integration tests.

## 4. The switch — `set_profile`

- [x] 4.1 Implement validation and the switch in `profiles.py`: the
  protected-path pre-check on the resolved profile-link path (refuse with
  `protected_path`, changing nothing); validation mirroring eselect's non-force
  path — repository configured, profile directory exists, target declared in
  that repository's `profiles.desc` for the host architecture, existing link a
  symlink or absent — each refusal carrying a server-written reason and
  changing nothing; the fixed-argv `["eselect", "profile", "set",
  "<repo>:<profile>"]` run under the toolchains `_spawn` seam pattern, timeout,
  both streams captured (ADR 0019), missing `eselect` reported unavailable
  with `suggested_package`; confirmation by exit status plus a selection
  re-read (mismatch reports failure with the actually selected profile);
  experimental and deprecated warnings carried from the server's own data.
  Statuses as a `StrEnum` in the `ActivationStatus` pattern. Unit-test
  validation, command-form construction, confirmation, and the refusal paths
  with a faked subprocess and state. Verify: the new unit tests pass;
  `uv run mypy` clean.
- [x] 4.2 Integration test for the switch in `tests/integration/test_profiles.py`
  in the QEMU environment only — the target host's selection is not switched:
  the refusal paths (undeclared target, unknown repository, protected link
  path) each leave the selection unchanged; the happy path switches to a
  declared overlay target, the re-read selection matches, and a subsequent
  listing marks it; an experimental or deprecated target carries its warning.
  Verify: `make qemu_test` passes with the new integration tests.

## 5. Registration, docs, prompts

- [x] 5.1 Create `register()` in `profiles.py` over the three handlers and
  register it in `server.py` after `portage_environment` (Host configuration
  domain), updating the server module docstring's tool inventory. Verify:
  `make check` passes (install, lint, typecheck, unit tests, doctor).
- [x] 5.2 Write `docs/profiles.md` — the three tools: their parameters,
  response shapes, and statuses; the repository-always attribution and
  overlay coverage; the hierarchy resolution model and its degradation rules;
  the ADR 0020 switch boundary. Add the page to the `mkdocs.yml` nav. Verify:
  `make doc` builds strict and lists the page.
- [x] 5.3 Regenerate the README tools section between the `tools:start` /
  `tools:end` markers: add the `profiles` row to the regeneration map (Host
  configuration domain, `docs/profiles.md` page link) and the block with the
  three tools and their first-sentence summaries. Verify: manual review that
  the section equals `build_server(...).list_tools()` and every module links
  to its docs page.
- [x] 5.4 Review and update `tests/prompts/`: add `groups/profiles.md` (the
  existing group format) whose `Covers:` block names all three tools, with
  prompt text exercising listing, describing, and switching; add
  `list_profiles` and `describe_profile` to `read-only.md`'s `Covers:` list —
  they are legal in a read-only run — and keep `set_profile` out of it.
  Verify: `uv run pytest tests/unit/test_prompt_coverage.py` — no stale names,
  no gaps.

## 6. Final verification

- [x] 6.1 Run the full gates: `make check` and `make qemu_test`. Verify: both
  exit 0 with the profile unit, integration, prompt-coverage, and
  boundary-audit tests all passing.

## Workflow follow-up

- Archive the change after the project's review requirements are satisfied.
- Verify the archived result: the `profiles` spec lands under
  `openspec/specs/`, ADR 0020 is present, and `docs/profiles.md` is in the nav.