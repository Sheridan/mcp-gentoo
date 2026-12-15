# Build diagnostics

The two read-only maps of the evidence a build leaves behind, so the
installation loop's diagnosis leg never guesses a path:
`package_install_work_files` maps a package's build work directory, and
`package_ebuild` maps the ebuild sources behind a build. The map is the
tool's whole contract — **no file contents are ever inlined**; contents
are read with the ordinary filesystem tools (`list_directory`, `read_file`
with its head/tail modes). The formal requirements live in the
`package-build-diagnostics` capability spec; the shared conventions live
in [Query conventions](query-conventions.md); the work-directory layout
the maps describe was verified on the QEMU stand against Portage 3.0.83
([traps page](portage-api-traps.md), trap 53).

## `package_install_work_files`

| Argument | Meaning |
|---|---|
| `atom` | A package atom — the work directory of its most recent build is mapped. |

The directory location comes from the run's own `Working directory:`
output line when one was recorded (`build_dir_source: run_output`), else
from the host's Portage temporary directory resolved through the settings
(`settings_scan`) — never a hardcoded path; this host's `PORTAGE_TMPDIR`
is not the default one.

What comes back:

| Key | Meaning |
|---|---|
| `build_state` | The story: `fresh` — a run is building it now; `failed` — it exists and the version is absent from the vdb (the build failed or was interrupted); `stale` — the version is installed and the directory is a leftover; `missing` — nothing was built, or it was cleaned. |
| `phases` | The work directory's phase markers (`.setuped`, `.unpacked`, `.prepared`, `.configured`, `.die_hooks`) as presence booleans — which phases completed. |
| `artifacts` | One entry per artifact — `temp/build.log`, `temp/environment`, the `build-info/<pf>.ebuild` snapshot, `work/`, and the `files` symlink (with its target): `path`, `exists`, `size` (files), `mtime`. |
| `context` | `installed_in_vdb`, `last_attempt` (the directory's mtime), and the read-only reminder. |

The build directory is `0700 portage:portage` — the root daemon reads it;
the deployment note lives in the [deployment docs](deployment.md).

## `package_ebuild`

| Argument | Meaning |
|---|---|
| `atom` | A package atom in the query-conventions grammar. |
| `version` | One version; omitted maps every version the tree carries (the inspection convention). |

Per version:

| Key | Meaning |
|---|---|
| `ebuild_path`, `repo_location` | The tree ebuild and its repository — resolved through Portage; the repository need not live at its default location. |
| `files_dir`, `files` | The package's `files/` inventory, each entry flagged `referenced_in_ebuild` — a best-effort scan of the ebuild text's `FILESDIR` tokens (both quoting styles). Referenced and unreferenced files are listed alike. |
| `build_snapshot` | The `build-info/<pf>.ebuild` of the most recent build of that version — **the ebuild the build actually used**. |
| `snapshot_authoritative` | True when the snapshot is present: for diagnosing a failed build the snapshot outranks the tree, which may have changed since. |
| `installed_copy` | The vdb's copy of the ebuild for installed versions. |

Not-found answers follow the query conventions: `invalid_atom`,
`package_not_found`, `version_not_found`. Both tools are reads — no
session, no journal record, no host change.