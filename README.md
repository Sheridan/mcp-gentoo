# mcp-gentoo

MCP server for Gentoo package management.

**Status: under development.** The server is in place — Streamable HTTP
transport, bearer-token gate, loopback-only deployment — and every
capability in the tools table below has landed. Direct package management
is complete except for dependency cleaning: installing and updating
([ADR 0024](docs/adr/0024-installation-run-model.md)) and two-phase
removal ([ADR 0025](docs/adr/0025-two-phase-package-removal.md)) work;
depclean is **not implemented yet**. This block is removed once that tool
lands.

## Installation

The project ships a Gentoo overlay at `deployment/gentoo/` — connect it to
Portage and emerge the package:

```console
emerge app-admin/mcp-gentoo
systemctl enable --now mcp-gentoo
```

The merge installs the server and credential utility (`/usr/bin`), the
systemd unit, the documentation, and — on a first install — a configuration
carrying a freshly generated bearer credential. The full procedure (overlay
connection, keyword acceptance, configuration bootstrap) is
[INSTALL.md](INSTALL.md).

## Tools

<!-- tools:start -->

Every tool the server registers, grouped by domain; within a domain, one
table per registry module. The catalog is generated from the registry itself
(`build_server(...).list_tools()`): when a change adds, renames, or removes
a tool, regenerate the section between the markers so the README and the
registry stay equal. Each summary is the first sentence of the tool's
client-facing description, carried over verbatim — never written freehand.
Each block links to the capability docs page that carries its full contract.

Regeneration map — domain → registry module → block → docs page:

| Domain | Registry module | Block | Docs page |
|---|---|---|---|
| Packages | `package_info` | Package inspection | `docs/package-inspection.md` |
| Packages | `package_dependencies` | Package dependencies | `docs/package-dependencies.md` |
| Packages | `package_search` | Package search | `docs/package-search.md` |
| Packages | `package_files` | Package files | `docs/package-files.md` |
| Package installation | `package_install` | Package installation | `docs/package-installation.md` |
| Package installation | `package_build_diagnostics` | Build diagnostics | `docs/package-build-diagnostics.md` |
| Package installation | `config_updates` | Config file updates | `docs/config-file-updates.md` |
| Package removal | `package_uninstall` | Package removal | `docs/package-removal.md` |
| USE flags | `use_flags` | USE flags | `docs/use-flags.md` |
| USE flags | `package_use_flags` | USE flag configuration | `docs/package-use-flags.md` |
| Host configuration | `package_sets` | Package sets | `docs/package-sets.md` |
| Host configuration | `package_keywords` | Package keywords | `docs/package-keywords.md` |
| Host configuration | `package_masks` | Package masking | `docs/package-masking.md` |
| Host configuration | `package_licenses` | Package licenses | `docs/package-license.md` |
| Host configuration | `package_env` | Package environment | `docs/package-env.md` |
| Host configuration | `portage_environment` | Portage environment | `docs/portage-environment.md` |
| Host configuration | `profiles` | Profiles | `docs/profiles.md` |
| Repositories | `repositories` | Repositories | `docs/repositories.md` |
| Filesystem | `file_tools` + `file_search` | Filesystem tools | `docs/filesystem-tools.md` |
| Host | `host_info` | Host information | `docs/host-information.md` |
| Host | `toolchains` | Toolchains | `docs/toolchains.md` |
| News | `news` | News | `docs/news.md` |
| Fetch & package sources | `url_fetch` | URL fetch | `docs/url-fetch.md` |
| Fetch & package sources | `package_source_extraction` | Source extraction | `docs/package-source-extraction.md` |
| Fetch & package sources | `package_documentation` | Package documentation | `docs/package-documentation.md` |
| History | `session_history` | Session history | `docs/session-history.md` |
| History | `package_history` | Package history | `docs/package-history.md` |

Regeneration rules: domains appear in the order of the map; within a domain,
blocks appear in registration order (the order `build_server` registers the
modules); tools inside a block appear in registration order. A new module
joins its nearest domain — this map is edited in the same change that adds
the module — and a domain opens only when no existing one fits. The
under-development status block above the markers is not part of this section;
regeneration never moves or removes it.

### Packages

**Package inspection** — full contract: [package-inspection](docs/package-inspection.md)

| Tool | What it does |
|---|---|
| `inspect_package` | Report what the package tree and the installed database know about a package. |

**Package dependencies** — full contract: [package-dependencies](docs/package-dependencies.md)

| Tool | What it does |
|---|---|
| `get_build_dependencies` | Report a package's BDEPEND dependencies — the tools it needs on the build host (CBUILD). |
| `get_target_build_dependencies` | Report a package's DEPEND dependencies — what it needs to build for the target (CHOST). |
| `get_runtime_dependencies` | Report a package's RDEPEND dependencies — what it needs at runtime. |
| `get_post_dependencies` | Report a package's PDEPEND dependencies — runtime deps not required immediately at install. |
| `get_install_phase_dependencies` | Report a package's IDEPEND dependencies — what its ``pkg_*`` phase functions need. |``

**Package search** — full contract: [package-search](docs/package-search.md)

| Tool | What it does |
|---|---|
| `search_packages` | Search packages for a regular expression, in the tree, the installed database, the orphans, or a package set. |

**Package files** — full contract: [package-files](docs/package-files.md)

| Tool | What it does |
|---|---|
| `list_package_files` | List the files a package owns — what it installed and what appeared while it was running. |
### Package installation

**Package installation** — full contract: [package-installation](docs/package-installation.md)

| Tool | What it does |
|---|---|
| `install_packages` | Install packages by starting an asynchronous emerge run and returning at once. |
| `install_updates` | Update a package set by starting an asynchronous ``emerge --update`` run. |
| `install_status` | Report the current or most recent install, update, or pretend run. |
| `cancel_install` | Stop the active install, update, or pretend run. |
| `list_packages_updates` | List what updating a set would do — the full planning report, asynchronously. |

**Build diagnostics** — full contract: [package-build-diagnostics](docs/package-build-diagnostics.md)

| Tool | What it does |
|---|---|
| `package_install_work_files` | Map the build work directory of a package's most recent build — a map, not the contents. |
| `package_ebuild` | Map a package's ebuild sources: the tree ebuild, its ``files/`` references, the build snapshot. |

**Config file updates** — full contract: [config-file-updates](docs/config-file-updates.md)

| Tool | What it does |
|---|---|
| `list_config_files_updates` | List the config files waiting for a merge decision after updates. |
| `get_config_update_diff` | Diff a live config file against its pending update. |
| `get_config_update_draft` | Draft a marker merge of a live config file against its pending update. |
| `update_package_configuration` | Resolve one config-file conflict after an update. |

### Package removal

**Package removal** — full contract: [package-removal](docs/package-removal.md)

| Tool | What it does |
|---|---|
| `uninstall_packages_check` | Resolve a package-removal request to the exact installed packages it would remove, and record the decision — with every package's full file list — in the session journal. |
| `uninstall_packages` | Remove the chosen packages by starting an asynchronous ``emerge --unmerge`` run and answering ``started`` immediately. |
| `uninstall_status` | Report the current or most recent uninstall run — the pull-style window into the removal, and the only status that reads uninstall runs (``install_status`` reports install, update, and pretend runs). |

### USE flags

**USE flags** — full contract: [use-flags](docs/use-flags.md)

| Tool | What it does |
|---|---|
| `get_use_flag_info` | Report one USE flag's metadata: what it means and the host's state for it. |
| `find_packages_using_use_flag` | Find the packages that declare a USE flag or reference it in their dependencies. |
| `list_use_flags` | List every USE-flag name known to the system — names only. |
| `list_use_expand_flags` | List every USE_EXPAND variable with its documented values. |

**USE flag configuration** — full contract: [package-use-flags](docs/package-use-flags.md)

| Tool | What it does |
|---|---|
| `flag_on` | Enable USE flags for packages — or for the whole host — so Portage builds them with the flag on. |
| `flag_off` | Disable USE flags for packages — or for the whole host — so Portage builds them with the flag off. |
| `flag_rm` | Remove USE flags — in either form — from the host's USE configuration. |
### Host configuration

**Package sets** — full contract: [package-sets](docs/package-sets.md)

| Tool | What it does |
|---|---|
| `list_sets` | List every package set on the host with its kind. |
| `get_set` | Show the members of a package set. |
| `create_set` | Create an empty user package set. |
| `delete_set` | Delete a user package set. |
| `add_to_set` | Add a list of package atoms to a user package set. |
| `remove_from_set` | Remove a list of package atoms from a user package set. |

**Package keywords** — full contract: [package-keywords](docs/package-keywords.md)

| Tool | What it does |
|---|---|
| `add_keywords` | Accept keyword tokens for packages so Portage builds them with those keywords. |
| `remove_keywords` | Withdraw keyword tokens from packages so Portage builds them with what is left. |
| `list_configured_keywords` | List the keyword tokens the host's configuration accepts for its packages. |

**Package masking** — full contract: [package-masking](docs/package-masking.md)

| Tool | What it does |
|---|---|
| `mask_package` | Mask packages so Portage refuses to build them on this host. |
| `unmask_package` | Unmask packages so Portage builds them again on this host. |
| `list_configured_masks` | List the mask and unmask records the host's configuration carries. |

**Package licenses** — full contract: [package-license](docs/package-license.md)

| Tool | What it does |
|---|---|
| `accept_license` | Accept a license so Portage installs packages under it on this host. |
| `decline_license` | Decline a license so Portage refuses packages under it on this host. |
| `accept_license_group` | Accept a license group so Portage installs every license in it on this host. |
| `decline_license_group` | Decline a license group so Portage refuses every license in it on this host. |
| `list_licenses` | List every license the host's repositories carry, with its acceptance status. |
| `list_license_groups` | List every license group the host's repositories define, with its members. |
| `list_configured_licenses` | List the license records the host's ``package.license`` configuration carries. |
| `show_license` | Show the text of one license. |
| `show_license_group` | Show one license group's membership and its expanded concrete licenses. |

**Package environment** — full contract: [package-env](docs/package-env.md)

| Tool | What it does |
|---|---|
| `list_configured_envs` | List the env files and package.env records the host's configuration carries. |
| `inspect_env` | Report one env file and every package atom it applies to. |
| `add_package_env` | Assign env files to package atoms so Portage applies them when building. |
| `remove_package_env` | Detach env from package atoms so Portage no longer applies them. |

**Portage environment** — full contract: [portage-environment](docs/portage-environment.md)

| Tool | What it does |
|---|---|
| `get_portage_environment` | Report the host's effective Portage configuration. |

**Profiles** — full contract: [profiles](docs/profiles.md)

| Tool | What it does |
|---|---|
| `list_profiles` | List the settable Portage profile targets of every configured repository. |
| `describe_profile` | Describe one Portage profile — by default the host's selected one. |
| `set_profile` | Switch the host's selected Portage profile to a declared target. |

### Repositories

**Repositories** — full contract: [repositories](docs/repositories.md)

| Tool | What it does |
|---|---|
| `list_repositories` | List every repository configured on the host. |
| `list_available_repositories` | List the repositories available to add, from the remote catalog. |
| `get_repository_info` | Report one installed repository's meta as a card. |
| `add_repository` | Add a repository from the available catalog by name. |
| `add_repository_from_url` | Add a repository from a sync URI supplied by the caller. |
| `remove_repository` | Remove a repository: its configuration section and its tree. |
| `sync_repository` | Start a repository synchronization in the background and return at once. |
| `sync_status` | Report the current or most recent synchronization. |
### Filesystem

**Filesystem tools** — full contract: [filesystem-tools](docs/filesystem-tools.md)

| Tool | What it does |
|---|---|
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
### Host

**Host information** — full contract: [host-information](docs/host-information.md)

| Tool | What it does |
|---|---|
| `get_os_info` | Report the host's identity, kernel, and liveness state. |
| `get_hardware_info` | Report the host's CPU, memory, and device inventory. |
| `get_storage_info` | Report the host's block devices and mount points. |
| `get_storage_smart_info` | Report SMART health for block devices. |
| `get_network_info` | Report the host's resolver configuration and network interfaces. |

**Toolchains** — full contract: [toolchains](docs/toolchains.md)

| Tool | What it does |
|---|---|
| `list_toolchains` | List the host's compiler, interpreter, runtime, and build-tool toolchains. |
| `set_toolchain_version` | Activate one installed version of a toolchain. |
### News

**News** — full contract: [news](docs/news.md)

| Tool | What it does |
|---|---|
| `list_news` | List the GLEP 42 news items of the host's repositories. |
| `read_news` | Read one news item's header and body. |
| `mark_news_read` | Mark news items as read. |
| `mark_news_unread` | Mark news items as unread again. |
| `count_unread_news` | Count the unread news items per repository and in total. |
| `count_read_news` | Count the read news items per repository and in total. |
### Fetch & package sources

**URL fetch** — full contract: [url-fetch](docs/url-fetch.md)

| Tool | What it does |
|---|---|
| `fetch_url` | Fetch a documentation URL and return its text, in chunks when asked. |

**Source extraction** — full contract: [package-source-extraction](docs/package-source-extraction.md)

| Tool | What it does |
|---|---|
| `extract_package_source` | Unpack a package's source archives so you can read the code itself. |

**Package documentation** — full contract: [package-documentation](docs/package-documentation.md)

| Tool | What it does |
|---|---|
| `get_package_documentation` | Map where a package's documentation lives — every source, as typed pointers. |
| `read_package_documentation` | Read a documentation file: decompressed, format-named, in chunks. |

### History

**Session history** — full contract: [session-history](docs/session-history.md)

| Tool | What it does |
|---|---|
| `start_session` | Open a session — the journaling context for one user request, however many changes it involves. |
| `close_session` | Close the active session and report how much it recorded. |
| `list_sessions` | List the journal's sessions, most recent first, with the active one marked. |
| `get_session_record` | Report one session's lifecycle, its recorded calls, and its comments — the entry point into the session. |
| `get_session_meta` | Return one recorded call's full stored payload: tool, parameters, and result. |
| `get_session_comment` | Read one session comment: the whole text, its first or last N lines, or a middle range. |
| `add_session_comment` | Add a comment to a session, explaining why its changes were made. |

**Package history** — full contract: [package-history](docs/package-history.md)

| Tool | What it does |
|---|---|
| `package_install_history` | Report when a package was installed or updated — the merge timeline from the emerge log. |
| `package_uninstall_history` | Report when a package was removed — the unmerge timeline from the emerge log. |

<!-- tools:end -->

## Install

The service runs as a root systemd daemon on a Gentoo host, configured by a
single TOML file at `/etc/portage/mcp-gentoo.toml`. The project ships the
deployment artifacts — the service unit and the fully documented example
configuration — and does not deploy. The step-by-step production guide,
including the interim package-install path until the Gentoo ebuild lands, is
[INSTALL.md](INSTALL.md); the artifact reference — credential handling,
protected paths, fetch bounds, egress, reverse proxies — is
[docs/deployment.md](docs/deployment.md).

## Development

mcp-gentoo is Gentoo-only: it imports the system `portage` library through
its Python API and never a PyPI copy, so the development venv is created
with `--system-site-packages` — `make install` owns that flag, and
`make doctor` turns an environment that cannot support the project into a
clear, actionable error instead of a confusing runtime crash; it also
verifies the installed Portage against the call contracts the service
requires, the same check the server's startup gate runs, so Portage API
drift surfaces as an actionable report (ADR 0023). The full
guide — environment setup, running the server in the foreground, the
Makefile commands, unit tests on the host, the QEMU VM integration tier,
manual prompt testing, and the docs build — is [DEVELOPMENT.md](DEVELOPMENT.md).

## Documentation

- [INSTALL.md](INSTALL.md) — production installation, step by step.
- [DEVELOPMENT.md](DEVELOPMENT.md) — development setup and workflow.
- [Documentation site](docs/index.md) — the per-capability contracts, query
  conventions, deployment and logging details, and the ADRs; built with
  `make doc`.
