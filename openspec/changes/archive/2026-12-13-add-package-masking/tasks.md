# Tasks

## 1. Shared config-file machinery extraction

- [x] 1.1 Lift the family-agnostic config-file machinery — recursive directory scan and line parsing with file+line provenance, the validator-injected per-atom judge, wildcard/category detection, the file plan + renderer, atomic tempfile+`os.replace` writes, and the crash-safe file→directory migration with orphan recovery — out of `portage_keywords.py` into a new pure `config_files.py` (no `import portage`; the loader-flag `Atom` validator arrives injected, the `portage_sets` decision-4 pattern), and rewire `portage_keywords.py` to import it. Pure move, no behavior change. Verification: `tests/unit/test_portage_keywords.py` and the full unit suite pass unchanged, and an AST/grep check confirms `config_files.py` imports no `portage`.

## 2. Masking adapter

- [x] 2.1 Implement the `portage_masks.py` core: bare-atom line rendering with the mask reason as a trailing comment (`atom # reason` / bare `atom`), `mask_package` (write the canonical mask record + remove the atoms' exact unmask records), `unmask_package` (remove the mask records + record the canonical unmask entry, unconditionally), the `list_configured_masks` read path, one-record-per-package consolidation by exact atom string, and the binding of the loader-flag `Atom` validator (lazy `from portage.dep import Atom`, as `portage_keywords` does). Verification: unit tests with an injected fake validator and an `MCP_GENTOO_PORTAGE_CONFIG_ROOT` tmp root cover both tools' write+cleanup, `already_masked`/`already_present` (including the cleanup on those paths), and scattered-record consolidation.
- [x] 2.2 Add the masking gates to `portage_masks.py`: `category_wildcard_unsupported`, `negative_atom_unsupported`, the `covered_by_wildcard` mapping (decision 8 — covering wildcard mask gates `mask_package`, covering wildcard unmask gates both tools, covering wildcard mask does NOT gate `unmask_package`), and the independent single-file→directory migration for both families including `migration_blocked_by_wildcards`. Verification: unit tests cover each gate, the cross-family cleanup never removing a wildcard, and per-family independent migration; the unit suite stays Portage-independent.
- [x] 2.3 Sanction `portage_masks.py` in the boundary audit: add it to `ADAPTER_FILES` and update the `tests/unit/test_portage_boundary.py` docstring (the seventh file, write boundary following the ADR 0009 precedent). Verification: `tests/unit/test_portage_boundary.py` passes and still flags any module outside the sanctioned set that imports `portage`.

## 3. Masking handler and docs

- [x] 3.1 Implement the `package_masks.py` handler: the `mask_package`, `unmask_package`, and `list_configured_masks` tool schemas with docstrings carrying the atom grammar and status vocabulary (no `not_found` — each write tool always records its own entry), result shaping into the `status`/`reason`/`applied`/`rejected` contract with English-instruction reasons that name the next call and the removed cross-family records, and `register(server)` wired into `server.py` like the keyword tools. Verification: unit tests confirm all three tools register with the expected names and schemas and shape results per the specs, and the server tool list includes them.
- [x] 3.2 Write `docs/package-masking.md` and add the api-reference entries for the three tools and their statuses. Verification: `make doc` builds and the page documents each tool, the status vocabulary, and the symmetric cross-family cleanup behavior.

## 4. masking_reasons in package-inspection

- [x] 4.1 Promote `portage_read.py`'s `_phrase_reasons` to a list-returning helper (the dependencies tool's joined string becomes a join over it); add `masking_reasons` to `VersionInfo` and the version builder, fed from the existing `getmaskingstatus` lookup (`masked` stays `bool(raw)`); surface it in `package_info.py`'s `_version_payload` and handler docstring. Verification: unit tests with fakes cover `masking_reasons` empty exactly when `masked` is false and the phrased vocabulary, and the existing `inspect_package` tests stay green.
- [x] 4.2 Update `docs/package-inspection.md` and the api-reference for the `masking_reasons` field. Verification: `make doc` builds and the docs describe the field and its relationship to `masked`.

## 5. Integration and QEMU coverage

- [x] 5.1 Add `tests/integration` coverage for both families against an isolated config root: `mask_package`/`unmask_package` write+cleanup, consolidation, migration, and the gates, on real Portage. Verification: the integration tests pass against a tmp root, never the real `/etc/portage`.
- [x] 5.2 Provision the QEMU fixtures for `package.mask` and `package.unmask` (directory form plus a single-file case carrying a wildcard line) and add the QEMU scenarios exercising `migration_blocked_by_wildcards`, the cross-family cleanup, and the `unmask_package` profile-override case. Verification: the QEMU integration run completes green on real Portage 3.0.83.

## 6. Prompts review and final check

- [x] 6.1 Review and update `tests/prompts/` — the Covers blocks and the prompt text — for the three new masking tools and the altered `inspect_package` contract (`masking_reasons`). Verification: `tests/unit/test_prompt_coverage.py` passes.
- [x] 6.2 Run `make check` and confirm ruff, mypy strict, the unit suite, the integration suite, and prompt coverage all pass. Verification: `make check` exits 0.

## Workflow follow-up

- Archive the change once the review requirements are satisfied; the project's `change.archive.completed` lifecycle then runs commit-and-push (see `openspec/config.yaml`).