# gentoo-packaging Specification

## Purpose

The project's Gentoo overlay and `emerge` installation path: what the package installs and where, systemd service ordering and enablement, configuration and credential bootstrap at install time, USE-flag gating of optional host-tool dependencies, and the installed documentation set.

## Requirements

### Requirement: Overlay-resolvable installation
The repository SHALL ship a Gentoo overlay that portage can consume, and `emerge app-admin/mcp-gentoo` against it SHALL resolve the complete dependency set from the overlay and the main tree without administrator intervention beyond overlay connection and keyword acceptance.

#### Scenario: Full closure resolves
- **WHEN** an administrator connects the overlay (repos.conf entry) and the required keywords (package.accept_keywords) and runs `emerge --pretend app-admin/mcp-gentoo`
- **THEN** the resolver reports the package and its complete dependency set with no missing or masked dependencies

#### Scenario: Overlay is self-contained
- **WHEN** the overlay is connected on a host whose only other repositories are the main tree, with no community overlays enabled
- **THEN** every dependency of `app-admin/mcp-gentoo` resolves from the overlay or the main tree

### Requirement: Installation layout
Installation SHALL place the server and credential-generation entry points in `/usr/bin` on the system Python that carries the system `portage`, the service unit in `/usr/lib/systemd/system`, and the documentation set in `/usr/share/doc`.

#### Scenario: Entry points runnable after install
- **WHEN** `emerge app-admin/mcp-gentoo` completes
- **THEN** `/usr/bin/mcp-gentoo-server --help` and `/usr/bin/mcp-gentoo-keygen --help` exit successfully, and the server's Python imports the system `portage` from a path under `/usr/lib`

#### Scenario: Unit installed at the package-managed location
- **WHEN** the merge completes
- **THEN** `mcp-gentoo.service` exists in `/usr/lib/systemd/system/` and `systemd-analyze verify` accepts it

### Requirement: Service ordering and opt-in enablement
The installed unit SHALL be ordered after `network-online.target` (Wants and After), and installation SHALL NOT enable or start the service — boot enablement remains the administrator's decision.

#### Scenario: Not enabled by installation
- **WHEN** `emerge app-admin/mcp-gentoo` completes on a host where the service has never been enabled
- **THEN** `systemctl is-enabled mcp-gentoo` reports the service as not enabled and it is not running

#### Scenario: Starts after network when enabled
- **WHEN** the administrator runs `systemctl enable --now mcp-gentoo`
- **THEN** the unit starts only after `network-online.target` is reached and `systemctl is-active mcp-gentoo` reports active

### Requirement: Configuration and credential bootstrap
After merge, `/etc/portage/mcp-gentoo.toml` SHALL exist owned by root with mode 0600. If the configuration carries the development placeholder credential, installation SHALL replace it with a freshly generated credential; a configuration carrying a real credential SHALL never be modified by installation. No credential value SHALL appear in emerge output or build logs.

#### Scenario: Fresh install yields a working configuration
- **WHEN** emerge completes on a host without a pre-existing configuration at the default path
- **THEN** `/etc/portage/mcp-gentoo.toml` exists with mode 0600 and its `server.token` is not the development placeholder

#### Scenario: Existing configuration untouched
- **WHEN** emerge completes on a host whose configuration at the default path carries a real credential
- **THEN** the configuration file is byte-for-byte unchanged after the merge and the existing credential still authenticates

#### Scenario: Placeholder configuration upgraded
- **WHEN** a configuration carrying the development placeholder exists at the default path before emerge
- **THEN** after the merge its `server.token` is a freshly generated credential and the file's ownership and mode are preserved

#### Scenario: Credential never printed
- **WHEN** emerge completes, including its post-installation output
- **THEN** no output contains the generated credential value

### Requirement: Dependency policy
The package's dependency set SHALL always include `sys-apps/pciutils`, `sys-apps/dmidecode`, and the Python packages the server imports directly (`dev-python/mcp`, `dev-python/pydantic`, `dev-python/starlette`, `dev-python/mcp-types`); optional host-tool packages SHALL install only when their USE flag is enabled, and every optional flag SHALL default to off.

#### Scenario: Default dependency set
- **WHEN** `emerge --pretend app-admin/mcp-gentoo` runs with default USE flags
- **THEN** the set includes `sys-apps/pciutils`, `sys-apps/dmidecode`, and the four Python packages, and excludes `sys-apps/usbutils`, `sys-apps/smartmontools`, `sys-fs/btrfs-progs`, `sys-fs/zfs`, `sys-fs/xfsprogs`, `sys-fs/e2fsprogs`

#### Scenario: Enabled flags pull their packages
- **WHEN** `emerge --pretend app-admin/mcp-gentoo` runs with `usb`, `smartctl`, `btrfs`, `zfs`, `xfs`, and `ext2` enabled
- **THEN** the set includes `sys-apps/usbutils`, `sys-apps/smartmontools`, `sys-fs/btrfs-progs`, `sys-fs/zfs`, `sys-fs/xfsprogs`, `sys-fs/e2fsprogs`

### Requirement: Installed documentation
The package SHALL install the project documentation (README, INSTALL, DEVELOPMENT, the docs tree, and the example configuration) under `/usr/share/doc`, and SHALL install no test files.

#### Scenario: Documentation present, tests absent
- **WHEN** the merge completes
- **THEN** `/usr/share/doc` contains the README, INSTALL, DEVELOPMENT, the docs tree including the ADRs, and the example configuration, and the package's file list contains no test files

### Requirement: Emerge-path documentation
INSTALL.md SHALL document the complete adoption procedure — overlay connection, keyword acceptance, emerge, service enablement, and the build-time Rust dependency — and README.md SHALL point to the installation path; the procedure SHALL be sufficient to reach a running, authenticated service from a clean Gentoo host.

#### Scenario: Procedure reaches a running service
- **WHEN** an administrator follows INSTALL.md from a clean Gentoo host with only the main tree
- **THEN** they reach a running `mcp-gentoo` service whose `/health` probe succeeds and whose `/mcp` endpoint rejects an unauthenticated request