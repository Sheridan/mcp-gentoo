# mcp-gentoo

MCP server for Gentoo package management.

**Status:** the server is in place — Streamable HTTP transport, bearer-token
gate, loopback-only deployment — with the package, filesystem, host, news,
toolchain, and fetch capabilities landed; see the tools table below.

## Tools

<!-- tools:start -->

Every tool the server registers, in registration order. The table is
generated from the registry itself (`build_server(...).list_tools()`): when
a change adds, renames, or removes a tool, regenerate the rows between the
markers so the README and the registry stay equal. Each summary is the
first sentence of the tool's client-facing description; the per-capability
docs pages linked from the nav carry the full contracts.

| Tool | What it does |
|---|---|
| `inspect_package` | Report what the package tree and the installed database know about a package. |
| `get_build_dependencies` | Report a package's BDEPEND dependencies — the tools it needs on the build host (CBUILD). |
| `get_target_build_dependencies` | Report a package's DEPEND dependencies — what it needs to build for the target (CHOST). |
| `get_runtime_dependencies` | Report a package's RDEPEND dependencies — what it needs at runtime. |
| `get_post_dependencies` | Report a package's PDEPEND dependencies — runtime deps not required immediately at install. |
| `get_install_phase_dependencies` | Report a package's IDEPEND dependencies — what its ``pkg_*`` phase functions need. |
| `get_use_flag_info` | Report one USE flag's metadata: what it means and the host's state for it. |
| `find_packages_using_use_flag` | Find the packages that declare a USE flag or reference it in their dependencies. |
| `list_use_flags` | List every USE-flag name known to the system — names only. |
| `list_use_expand_flags` | List every USE_EXPAND variable with its documented values. |
| `search_packages` | Search packages for a regular expression, in the tree, the installed database, the orphans, or a package set. |
| `list_package_files` | List the files a package owns — what it installed and what appeared while it was running. |
| `list_sets` | List every package set on the host with its kind. |
| `get_set` | Show the members of a package set. |
| `create_set` | Create an empty user package set. |
| `delete_set` | Delete a user package set. |
| `add_to_set` | Add a list of package atoms to a user package set. |
| `remove_from_set` | Remove a list of package atoms from a user package set. |
| `add_keywords` | Accept keyword tokens for packages so Portage builds them with those keywords. |
| `remove_keywords` | Withdraw keyword tokens from packages so Portage builds them with what is left. |
| `list_configured_keywords` | List the keyword tokens the host's configuration accepts for its packages. |
| `mask_package` | Mask packages so Portage refuses to build them on this host. |
| `unmask_package` | Unmask packages so Portage builds them again on this host. |
| `list_configured_masks` | List the mask and unmask records the host's configuration carries. |
| `flag_on` | Enable USE flags for packages — or for the whole host — so Portage builds them with the flag on. |
| `flag_off` | Disable USE flags for packages — or for the whole host — so Portage builds them with the flag off. |
| `flag_rm` | Remove USE flags — in either form — from the host's USE configuration. |
| `get_portage_environment` | Report the host's effective Portage configuration. |
| `list_repositories` | List every repository configured on the host. |
| `list_available_repositories` | List the repositories available to add, from the remote catalog. |
| `get_repository_info` | Report one installed repository's meta as a card. |
| `add_repository` | Add a repository from the available catalog by name. |
| `add_repository_from_url` | Add a repository from a sync URI supplied by the caller. |
| `remove_repository` | Remove a repository: its configuration section and its tree. |
| `sync_repository` | Start a repository synchronization in the background and return at once. |
| `sync_status` | Report the current or most recent synchronization. |
| `stat_path` | Report one path's metadata: type, size, mode, owner, group, modification time. |
| `list_directory` | List a directory's immediate children: name, type, and size for files. |
| `read_file` | Read a file's content: the whole file, its first or last N lines, or a middle range. |
| `list_mounts` | List the host's mount points: mount point, source, filesystem type, read-only flag. |
| `create_path` | Create a file or a directory with explicit, umask-independent defaults. |
| `edit_file` | Replace a file's content and return the unified diff of the change. |
| `delete_path` | Delete a path and return the list of everything removed. |
| `rename_path` | Move a path to a new name or location. |
| `copy_path` | Duplicate a file or a whole directory tree. |
| `chown_path` | Set a path's owner and group, by name or numeric id, optionally recursively. |
| `chmod_path` | Set a path's mode from an octal value, optionally recursively. |
| `search_files` | Launch a background file search and return its id immediately. |
| `search_status` | Report a background search's phase, progress, and a page of results. |
| `get_os_info` | Report the host's identity, kernel, and liveness state. |
| `get_hardware_info` | Report the host's CPU, memory, and device inventory. |
| `get_storage_info` | Report the host's block devices and mount points. |
| `get_storage_smart_info` | Report SMART health for block devices. |
| `get_network_info` | Report the host's resolver configuration and network interfaces. |
| `list_news` | List the GLEP 42 news items of the host's repositories. |
| `read_news` | Read one news item's header and body. |
| `mark_news_read` | Mark news items as read. |
| `mark_news_unread` | Mark news items as unread again. |
| `count_unread_news` | Count the unread news items per repository and in total. |
| `count_read_news` | Count the read news items per repository and in total. |
| `list_toolchains` | List the host's compiler, interpreter, runtime, and build-tool toolchains. |
| `set_toolchain_version` | Activate one installed version of a toolchain. |
| `fetch_url` | Fetch a documentation URL and return its text, in chunks when asked. |
| `extract_package_source` | Unpack a package's source archives so you can read the code itself. |
| `get_package_documentation` | Map where a package's documentation lives — every source, as typed pointers. |
| `read_package_documentation` | Read a documentation file: decompressed, format-named, in chunks. |

<!-- tools:end -->

## Gentoo only — and why

The server talks to Portage through its Python library, and `portage` is never
installed from PyPI. A PyPI-installed copy resolves its data paths inside the
virtual environment (`.venv/lib/portage`, `/share/portage/config`), where
nothing exists; only the system copy resolves to the real `/usr/lib/portage`
and `/usr/share/portage/config`
(see `docs/adr/0001-portage-system-site-packages.md`).

The development venv therefore has to see the system site-packages:

```console
make install    # creates .venv with --system-site-packages, syncs, runs the preflight
```

A plain `uv venv` cannot run the project: `import portage` fails outright, and
even if a PyPI `portage` were installed instead, it would look in the wrong
places. `make doctor` (`tools/check_env.py`) turns this environment failure
mode into a clear, actionable error instead of a confusing runtime crash.

## Development

All base operations go through the `Makefile` — the single entry point, a thin
wrapper over `uv` and `ruff` with no build logic of its own:

| Command | What it does |
|---|---|
| `make install` | venv with `--system-site-packages` + dependencies + preflight |
| `make lint` / `make format` | ruff check / reformat + autofix |
| `make typecheck` | mypy (strict) |
| `make test` | unit tests on the host — the integration suite runs in the QEMU VM (`make qemu_test`) |
| `make test-unit` | unit tests on the host — no Gentoo or Portage needed |
| `make check` | everything above, including `make doctor` (host-only) |
| `make doc` | build the documentation site (mkdocs) |
| `make clean` | empty `trash/` (scratch and tool caches) |
| `make clean_all` | owner-only full reset: clean + `.qemu/` + `.venv` |
| `make doctor` | verify this environment can support the project |

Unit tests do not require Gentoo or Portage; integration tests do — they run
inside a QEMU VM against a real Gentoo system (see
`docs/adr/0014-qemu-test-environment.md`), so `make test` and `make check`
are **host-only** and the integration suite runs exclusively through
`make qemu_test` (section below). That cycle needs KVM and the durable state
in `.qemu/`.

Scratch files and tool caches live under `trash/` (gitignored); `make clean`
empties it — the QEMU environment's scratch (ISO cache, storage disks, run
overlay, logs) is recreated on demand. `make clean_all` goes further (the
durable QEMU state in `.qemu/`, after stopping a running VM, and `.venv`)
and is the one documented exception to ".venv stays at the project root".

## Manual prompt testing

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

## QEMU test environment

The single integration test tier: a full QEMU VM running real Gentoo — real
kernel, systemd, bootloader, and the compound storages (mdraid, btrfs, zfs,
lvm). The harness lives in `tests/qemu/` (scripts + `configuration/`) and is
driven by the Makefile targets below; decisions and verified environment
constraints: `docs/adr/0014-qemu-test-environment.md`.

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

## Configuration and secrets

One TOML file, two known locations: development reads
`deployment/config.example.toml` (every key documented, obviously non-secret
placeholder credential); production reads `/etc/portage/mcp-gentoo.toml`,
created by the administrator. Secrets never live in the repository. See
`docs/deployment.md`.

## Logging

All logging goes to stderr — the service runs under systemd and journald
collects stderr. The level comes from the `MCP_GENTOO_LOG_LEVEL` environment
variable. See `docs/logging.md`.