# 0027. The config-update write boundary: one sanctioned resolver

The `config-file-updates` capability (`add-config-file-updates`) resolves
the CONFIG_PROTECT conflicts package merges leave behind as
`._cfgNNNN_<name>` files. It is the fifth write-boundary decision after the
sets ([ADR 0009](0009-sets-write-boundary.md)), the repositories
([ADR 0010](0010-repository-write-boundary-and-sync-guard.md)), the news
state ([ADR 0015](0015-news-write-boundary.md)), and `make.conf`
([ADR 0017](0017-make-conf-write-boundary.md)).

The facts that shape it were verified against Portage 3.0.83 on the target
host (trap 51 and traps 58–61 in `docs/portage-api-traps.md`; the stand
captures are the `c0`–`c7` files under
`tests/integration/fixtures/emerge-output/`):

- A merge over a modified CONFIG_PROTECT file keeps the live file, lands
  the new default beside it as `._cfgNNNN_<name>`, and exits 0 — Portage
  never prompts outside a TTY, and its end-of-run notice is a state scan
  rendered in two shapes, so the state glob scan is the source of truth and
  the notice is never parsed.
- After a conflict merge the vdb CONTENTS entry records the *new default's*
  md5, not the kept live file's — the live-vs-record comparison means
  "unresolved", and the diff of the live file against the pending one is
  the primary merge signal.
- confmem (`/var/lib/portage/config`) is written by Portage itself at merge
  time (`vartree._protect`) and suppresses identical re-offers; resolution
  never needs — and never writes — it.
- The protection model's built-in floor is five paths (`/boot` and the four
  `/etc` account files); ordinary configs stay editable through the file
  tools unless the operator protects them. A resolver writing directly
  would therefore create no new permission — and it creates none on
  purpose: it performs the operations the file tools do not do well.

What this commits to:

- **The sanctioned writer.** `src/mcp_gentoo/config_updates.py` is the only
  module that writes conflict resolutions — installing a pending or draft
  file over the live config and deleting the pending `._cfg` files. The
  permitted-tool list is exactly the capability's four tools:
  `list_config_files_updates`, `get_config_update_diff`,
  `get_config_update_draft`, and `update_package_configuration`. The
  boundary audit in `tests/unit/test_portage_boundary.py` fails when any
  other shipped module references the `._cfg` pattern in code.
- **Atomic installs with attribute preservation.** `accept_new` and `merge`
  write through the ADR 0009 pattern — tempfile in the target directory,
  fsync, read-back verification, atomic `os.replace` — then restore the
  live file's owner and mode from its pre-install facts; when the live file
  is gone (the bug-#523684 case: Portage produced the pending file for a
  config the admin deleted), the pending file's attributes supply them.
- **The resolution rule lives in the tools.** The correct values are the
  ones from before the update; the format is always the new one. Every
  conflict-facing response carries the rule and the documentation/news
  detour from one shared constant, and the resolver's `merge` description
  carries it where the decision is made.
- **Protection wins.** A target covered by the built-in floor or an
  operator `[protected_paths]` pattern refuses with the shared
  `protected_path` status, the machine-readable rule, and a reason naming
  the pattern — the shape the file tools and the profile links use. The
  draft still generates for such a config (the draft is a scratch file),
  but applying it is the operator's own hands, outside the server: where
  protection refuses a path, protection wins (the package-removal rule).
- **Drafts stay in scratch.** The merge draft lands under the scratch root
  (`/tmp/mcp-gentoo`, the source-extraction precedent) at mode `0600` — a
  config can carry secrets — with the cleanup hint, and a protected scratch
  root refuses the whole call.
- **The manual merge is an acknowledgment.** `merge` without a draft
  records the caller's statement that the live file was edited through the
  file tools and cleans the pending files up; the server cannot verify it,
  and the session journal plus the optional `notes` carry the audit.

Rejected alternatives:

- **Shelling out to `etc-update` or `dispatch-conf`** — interactive menus,
  positional selection, human-oriented output, and no clean non-interactive
  per-file contract: the ADR 0015 reasoning verbatim. `etc-update`'s
  `--automode` accepts or discards every file at once, which violates the
  resolution rule.
- **A full-content `merge` parameter** — configs can be huge while only a
  few lines change; the LLM edits the live file with `edit_file` (the
  protection model allows it) or resolves a scratch draft, and the tool
  never carries a whole file through a parameter.
- **GNU `diff3` for the draft** — a host dependency that would push draft
  coverage into the integration suite; the pure-Python two-way marker
  merge degrades to larger honest blocks, never to wrong content, and the
  three-way base is unrecoverable anyway (the vdb keeps only md5s, and the
  old version's documentation is removed with the old merge).
- **A resolver that overrides protection** — breaks the meaning of the
  operator patterns.
- **Writing confmem at resolution** — Portage owns it; a divergent writer
  risks suppressing real conflicts.