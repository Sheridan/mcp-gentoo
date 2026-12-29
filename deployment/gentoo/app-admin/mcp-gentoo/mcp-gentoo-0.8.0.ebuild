# Copyright 1999-2026 Gentoo Authors
# Distributed under the terms of the GNU General Public License v2

EAPI=8

DISTUTILS_USE_PEP517=hatchling
PYTHON_COMPAT=( python3_{12..15} )

inherit distutils-r1 systemd

DESCRIPTION="MCP server for Gentoo package management"
HOMEPAGE="https://github.com/Sheridan/mcp-gentoo"
SRC_URI="https://github.com/Sheridan/mcp-gentoo/archive/refs/tags/v${PV}.tar.gz -> ${P}.tar.gz"

LICENSE="GPL-3+"
SLOT="0"
KEYWORDS="~amd64 ~arm64"

# No test phase by design: the suite lives in `make check` and the QEMU
# stand — ebuild-time tests would need a real Portage environment.
# RESTRICT=test silences the QA notice about the test files the checkout
# carries.
RESTRICT="test"

# The installed Python target must match the Python carrying sys-apps/portage:
# the server imports the system portage from its own site-packages and never
# from a PyPI-installed copy (ADR 0001). Pick the python_targets of the
# interpreter on which `emerge --info` shows portage's portage directory.
#
# Optional host-tool dependencies (all off by default):
#   usb, smartctl  gate the commands the host-information tools run; with the
#                  flag off, those sections degrade to command_absent with an
#                  install suggestion — the designed behavior.
#   btrfs, zfs, xfs, ext2
#                  gate filesystem tooling the project does not invoke yet —
#                  declared ahead of future filesystem support; while unused
#                  they install nothing.
IUSE="usb smartctl btrfs zfs xfs ext2"

# pciutils and dmidecode are hard requirements; the four Python packages are
# declared explicitly because src/ imports them directly (mcp everywhere,
# pydantic in auth/message_log, starlette in server/auth, mcp_types in the
# tool modules) rather than relying on transitive resolution through mcp.
RDEPEND="
	sys-apps/pciutils
	sys-apps/dmidecode
	>=dev-python/mcp-2.4[${PYTHON_USEDEP}]
	<dev-python/mcp-3[${PYTHON_USEDEP}]
	dev-python/pydantic[${PYTHON_USEDEP}]
	dev-python/starlette[${PYTHON_USEDEP}]
	dev-python/mcp-types[${PYTHON_USEDEP}]
	usb? ( sys-apps/usbutils )
	smartctl? ( sys-apps/smartmontools )
	btrfs? ( sys-fs/btrfs-progs )
	zfs? ( sys-fs/zfs )
	xfs? ( sys-fs/xfsprogs )
	ext2? ( sys-fs/e2fsprogs )
"

src_install() {
	distutils-r1_src_install

	systemd_dounit "${FILESDIR}/mcp-gentoo.service"

	# The full documentation set from the checkout. Tests are not installed:
	# the wheel never contains them, and the suite lives in `make check` and
	# the QEMU stand rather than in the package. `dodoc -r docs` places the
	# tree at /usr/share/doc/${PF}/docs/ on its own — no `docinto` (it would
	# nest the tree one level deeper and leak into the following dodoc).
	dodoc README.md INSTALL.md DEVELOPMENT.md
	dodoc -r docs
	dodoc deployment/config.example.toml

	# The production configuration at the default path. postinst replaces the
	# placeholder credential with a freshly generated one; the file is a
	# package file, so an administrator-modified configuration is preserved
	# by CONFIG_PROTECT on upgrades.
	insinto /etc/portage
	newins deployment/config.example.toml mcp-gentoo.toml
	fperms 0600 /etc/portage/mcp-gentoo.toml
}

pkg_postinst() {
	local config="${EPREFIX}/etc/portage/mcp-gentoo.toml"

	# The development placeholder must never reach production. keygen replaces
	# a placeholder without asking (and postinst is non-TTY, so no prompt can
	# hang the merge); --force makes the replacement unconditional once the
	# grep guard matched. A refusal on an admin-modified file is safe — keygen
	# parses the TOML and leaves the file untouched — so warn, never die: the
	# server fails loudly at startup if a token is ever missing. The credential
	# value is never printed.
	if grep -q 'dev-placeholder-not-a-real-token' "${config}" 2>/dev/null; then
		if ! "${EPREFIX}/usr/bin/mcp-gentoo-keygen" --force; then
			ewarn "mcp-gentoo-keygen refused to update ${config};"
			ewarn "set the server.token value in that file manually before starting the service."
		fi
	fi

	elog "Configuration: ${config} (the bearer credential lives in server.token;"
	elog "it is never printed — read the file to obtain it)."
	elog "Enable the service with: systemctl enable --now mcp-gentoo"
}