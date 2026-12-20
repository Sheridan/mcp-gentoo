# Copyright 1999-2026 Gentoo Authors
# Distributed under the terms of the GNU General Public License v2

EAPI=8

DISTUTILS_USE_PEP517=hatchling
PYPI_VERIFY_REPO=https://github.com/modelcontextprotocol/python-sdk
PYTHON_COMPAT=( python3_{12..15} )

inherit distutils-r1 pypi

DESCRIPTION="Model Context Protocol wire types"
HOMEPAGE="
	https://modelcontextprotocol.io/
	https://github.com/modelcontextprotocol/python-sdk/
	https://pypi.org/project/mcp-types/
"

LICENSE="MIT"
SLOT="0"
KEYWORDS="~amd64 ~arm64"

# No test phase; RESTRICT=test silences the QA notice about the test files
# the sdist carries.
RESTRICT="test"

# The dependency set mirrors the upstream METADATA Requires-Dist of
# mcp-types 2.4.0: the pydantic floor steps up on python3_15.
RDEPEND="
	$(python_gen_cond_dep '
		>=dev-python/pydantic-2.12.0[${PYTHON_USEDEP}]
	' 3.12 3.13 3.14)
	$(python_gen_cond_dep '
		>=dev-python/pydantic-2.14.0[${PYTHON_USEDEP}]
	' 3.15)
	>=dev-python/typing-extensions-4.13.0[${PYTHON_USEDEP}]
"

# The sdist carries no git metadata, and the version source is the
# uv-dynamic-versioning hatchling plugin: the tree's convention for such
# packages (dev-python/httpx2) is the plugin in BDEPEND plus the bypass
# environment variable during the build.
BDEPEND="
	dev-python/uv-dynamic-versioning[${PYTHON_USEDEP}]
"

python_compile() {
	local -x UV_DYNAMIC_VERSIONING_BYPASS=${PV}
	distutils-r1_python_compile
}