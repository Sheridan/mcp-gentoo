# Proposal

## Why

When a merge overwrites an admin-modified CONFIG_PROTECT file, Portage keeps the live
file, writes the new content beside it as `._cfgNNNN_<name>`, prints
`* IMPORTANT: config file '<path>' needs updating.` and exits 0 — verified on the QEMU
stand against Portage 3.0.83 (trap 51 of `docs/portage-api-traps.md`; captures
`r6-conf*`/`r7-conf*`/`r8-bg.log` under `tests/integration/fixtures/emerge-output/`).
Trap 51 already reserved this ground: "Config-conflict resolution remains the future
etc-update change's domain — the completion result may grow a conflicts scan over the
`._cfg` notice then." Today the server's completed-run status reports merged packages
and a news snapshot, but nothing about these conflicts: the LLM can neither discover
nor inspect nor resolve them, and the host tools that do (`etc-update`, part of
`sys-apps/portage`) are interactive menus with no clean non-interactive contract.
Without this capability, every update run through the server can silently leave config
conflicts unresolved.

This change introduces spec-level behavior (a new capability plus a delta to an
existing one); it is not pure tooling.

Mechanism facts beyond the captured notice — version numbering in
`portage.util.new_protect_filename`, the `find_updated_config_files` scan, emerge's own
end-of-run `chk_updated_cfg_files` state scan, confmem bookkeeping in `vartree._protect`,
and the `etc-update` menu semantics — were read from the Portage master sources during
exploration; stand re-verification of each is a task of this change, not an assumption.

## What Changes

- New capability `config-file-updates` with four tools:
  - `list_config_files_updates` — scans the host's CONFIG_PROTECT directories (minus
    CONFIG_PROTECT_MASK) for pending `._cfg????_*` files; per conflict: live path, all
    pending versions, the owning package from the vdb, and whether the live file was
    modified; read-only, no session.
  - `get_config_update_diff` — unified diff of the live file against a chosen (default:
    latest) pending version plus change statistics; read-only, no session.
  - `get_config_update_draft` — a two-way marker merge draft (`<<<<<<< current` /
    `=======` / `>>>>>>> update`) generated in pure Python under the scratch root;
    identical regions pass through; no host state changes, no session.
  - `update_package_configuration` — the session-gated, journaled resolver:
    `keep_existing` (discard pending), `accept_new` (install the latest pending content
    over the live file), `merge` (install a resolved draft, or acknowledge a manual
    file-tool merge); optional `notes`; refuses paths without pending conflicts and
    protected paths with the standard `protected_path` status.
- Completed install/update run status grows a post-merge config-updates snapshot — the
  news-snapshot pattern (design decision 12 of `add-package-installation`): a
  state-based scan at completion, pending rows, and an LLM-phrased reason pointing at
  the tools. A snapshot failure never fails the run.
- Every conflict-facing response carries the resolution rule — **the correct values are
  the ones from before the update; the format is always the new one** — and points at
  `get_package_documentation`/`read_package_documentation` and the news tools before a
  format-level merge.
- New write boundary recorded as an ADR (the fifth after sets 0009, repositories 0010,
  news 0015, make.conf 0017): the resolver is the only writer of conflict resolutions;
  it creates no new write permission beyond the protection model, performs atomic
  installs preserving the live file's owner and mode, and never touches confmem
  (Portage maintains it itself).
- Docs errata: the `.blk` claim in `INSTALL.md` and ADR 0026 is wrong — no `.blk` file
  exists anywhere in the Portage tree, and the project's own stand captures show
  `._cfg0000_*`. Fixed in this change after stand re-verification.

Explicitly out of scope (deferred, recorded in design): running application-provided
config validators (e.g. `nginx -t`, `sshd -t`). The server has no command execution on
the host (`toolchains` is version management, not exec), and adding one is a separate
security decision that would not ride along here.

## Capabilities

### New Capabilities

- `config-file-updates`: discovery, inspection, drafting, and resolution of
  CONFIG_PROTECT `._cfg` conflicts left by package merges — scanner semantics over the
  host's CONFIG_PROTECT, the values-vs-format guidance rule, the scratch draft, and the
  resolver's write boundary.

### Modified Capabilities

- `package-installation`: the completed-run status gains a post-merge config-updates
  snapshot (one new requirement; the existing news-snapshot requirement is unchanged).

## Impact

- New registry module `src/mcp_gentoo/config_updates.py` (scanner, diff, draft,
  resolver) registered in `server.py` under the "Package installation" domain; new docs
  page `docs/config-file-updates.md` plus mkdocs nav entry; README tools section
  regenerated between the `tools:start`/`tools:end` markers.
- `install_runner.py` / `install_state.py` / `package_install.py`: snapshot taken at the
  completed terminal state of real install/update runs through a replaceable seam (the
  `_count_news` pattern), new payload block in `install_status`.
- Conventions touched: Portage access (CONFIG_PROTECT/CONFIG_PROTECT_MASK read through
  the typed facade, ADR 0003); the session journal (the resolver mutation records like
  file-tool mutations); logging stays stderr-only with no new pattern. Packaging,
  deployment, and secrets are untouched — with one design note: a draft of a
  secret-bearing config (e.g. `mcp-gentoo.toml`) lands under `/tmp/mcp-gentoo`, so draft
  permissions and the cleanup hint follow the source-extraction precedent.
- Tests: unit tests for scanner, draft generation, and resolver guards stay independent
  of Gentoo and Portage; integration fixtures and QEMU-stand verification cover the
  real-Portage behavior (multi-version conflicts, subdirectories, symlinks, vdb md5
  semantics); prompt-coverage group `config-file-updates` exercises the tool set.