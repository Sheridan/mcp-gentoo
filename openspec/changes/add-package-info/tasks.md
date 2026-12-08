# Tasks

## 1. Typed Portage read adapter

- [ ] 1.1 Create the adapter module with annotated dataclasses for package, version, and inspection result.
  Verify: `make typecheck` passes and no Portage type appears in any public signature outside the adapter.
- [ ] 1.2 Implement version listing via `portdbapi.cp_list`. Verify: unit tests cover a package with several
  versions, a package with one version, and an unknown package.
- [ ] 1.3 Implement metadata retrieval via `portdbapi.aux_get` for `DESCRIPTION`, `KEYWORDS`, and `IUSE`,
  always passing a full CPV. Verify: a unit test confirms that passing a category/package raises a clear error
  rather than an opaque `InvalidPackageName`, and that a missing description yields an empty string rather than
  a failure.
- [ ] 1.4 Implement installed-state lookup via `vardbapi.cpv_exists`. Verify: unit tests cover installed and
  not-installed cases.
- [ ] 1.5 Implement masking lookup via `getmaskingstatus(mycpv, settings=..., portdb=...)`, reporting a flag
  derived from whether the returned reason list is empty. Verify: unit tests cover masked, unmasked, and the
  case where the call raises.
- [ ] 1.6 Construct one `portage.config` per tool call and pass it through, so every version in a result is
  evaluated against the same view. Verify: a unit test confirms the settings object is built once per call.
- [ ] 1.7 Add an audit test asserting that no module outside the adapter imports `portage` directly. Verify:
  the test fails when a second module imports it.

## 2. Package information tool

- [ ] 2.1 Implement the tool returning every available version when no version is named, and the single named
  version when one is. Verify: integration tests cover both forms against a real package.
- [ ] 2.2 Populate all seven fields per version: description, available architectures, available USE flags,
  enabled USE flags, disabled USE flags, installed flag, masked flag. Verify: an integration test asserts every
  field is present and non-null for a curated package, and that the description matches the tree.
- [ ] 2.3 Report an unknown package and an unknown version as not-found rather than returning an empty result.
  Verify: integration tests cover both, and neither is confused with "no versions".
- [ ] 2.4 Register the tool on the server from `mcp-server-base`. Verify: an integration test lists the tool
  and calls it successfully with a valid credential.
- [ ] 2.5 Verify the tool is read only: no package state changes and no database lock is held after the call.
  Verify: an integration test compares package state before and after, and asserts no lock remains.

## 3. Test package list and harness

- [ ] 3.1 Add `tests/packages_for_tests` with one atom per line, choosing entries whose build or removal cannot
  affect critical parts of the operating system. Verify: the file is committed, parsed by the harness, and
  every entry exists in the tree.
- [ ] 3.2 Add the integration harness that reads the list and exposes it to tests. Verify: a unit test parses
  the file and rejects malformed lines with a clear message.
- [ ] 3.3 Add the subset guard: before any destructive operation, abort when the removal set is not a subset of
  the list. Verify: a unit test proves the guard aborts for a package outside the list and allows one inside
  it.
- [ ] 3.4 Document in `docs/` how to curate the list and what makes an entry safe. Verify: `make doc` builds
  and the page states the safety property an entry must satisfy.

## 4. Documentation

- [ ] 4.1 Document the four Portage API traps discovered during the spike, so implementation and future
  maintenance do not rediscover them. Verify: `make doc` builds and the page names each trap and its resolution.
- [ ] 4.2 Write an ADR recording the read-through-Python-API / write-through-`emerge`-subprocess preference as
  applied here, and noting that it is a preference rather than a hard rule. Verify: the ADR is short, numbered,
  in English, and rendered by `make doc`.
- [ ] 4.3 Document the tool's response shape and the meaning of each field, including that masking reflects the
  server's own keyword and USE configuration. Verify: `make doc` builds and the generated API reference matches
  the documented shape.

## Workflow follow-up

- Resolve the two open questions in `design.md` (masking reasons, machine-checkable list safety) before
  archiving.
- Archive the change once the integration tests pass against a real package.
- Verify the archived result with `openspec list --specs` and
  `openspec show package-inspection --type spec`.