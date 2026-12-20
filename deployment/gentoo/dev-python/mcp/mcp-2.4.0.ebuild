# Copyright 1999-2026 Gentoo Authors
# Distributed under the terms of the GNU General Public License v2

EAPI=8

DISTUTILS_USE_PEP517=hatchling
PYPI_VERIFY_REPO=https://github.com/modelcontextprotocol/python-sdk
PYTHON_COMPAT=( python3_{12..15} )

inherit distutils-r1 pypi

DESCRIPTION="Model Context Protocol SDK"
HOMEPAGE="
	https://modelcontextprotocol.io/
	https://github.com/modelcontextprotocol/python-sdk/
	https://pypi.org/project/mcp/
"

LICENSE="MIT"
SLOT="0"
KEYWORDS="~amd64 ~arm64"

# No test phase: the SDK's suite is not run at build time; RESTRICT=test
# silences the QA notice about the test files the sdist carries.
RESTRICT="test"

# The dependency set mirrors the upstream METADATA Requires-Dist of
# mcp 2.4.0: every floor re-checked against the 2.4.0 metadata — the
# pydantic floor steps up on python3_15, the rest are unchanged from
# 2.3.0. The pywin32 requirement (sys_platform == 'win32') and the
# cli/rich extras are intentionally not packaged, and neither is the
# skills extra: its pyyaml payload lands with the change that packages
# skills support. The pyjwt crypto extra has no USE-flag counterpart in
# the tree's pyjwt, so its payload (cryptography) is an explicit
# dependency here.
RDEPEND="
	$(python_gen_cond_dep '
		>=dev-python/anyio-4.9[${PYTHON_USEDEP}]
	' 3.12 3.13)
	$(python_gen_cond_dep '
		>=dev-python/anyio-4.10[${PYTHON_USEDEP}]
	' 3.14 3.15)
	>=dev-python/httpx2-2.10.0[${PYTHON_USEDEP}]
	>=dev-python/jsonschema-4.20.0[${PYTHON_USEDEP}]
	=dev-python/mcp-types-2.4.0[${PYTHON_USEDEP}]
	>=dev-python/opentelemetry-api-1.28.0[${PYTHON_USEDEP}]
	$(python_gen_cond_dep '
		>=dev-python/pydantic-2.12.0[${PYTHON_USEDEP}]
	' 3.12 3.13 3.14)
	$(python_gen_cond_dep '
		>=dev-python/pydantic-2.14.0[${PYTHON_USEDEP}]
	' 3.15)
	>=dev-python/pyjwt-2.10.1[${PYTHON_USEDEP}]
	dev-python/cryptography[${PYTHON_USEDEP}]
	>=dev-python/python-multipart-0.0.9[${PYTHON_USEDEP}]
	>=dev-python/sse-starlette-3.0.0[${PYTHON_USEDEP}]
	$(python_gen_cond_dep '
		>=dev-python/starlette-0.27[${PYTHON_USEDEP}]
	' 3.12 3.13)
	$(python_gen_cond_dep '
		>=dev-python/starlette-0.48.0[${PYTHON_USEDEP}]
	' 3.14 3.15)
	>=dev-python/typing-extensions-4.13.0[${PYTHON_USEDEP}]
	>=dev-python/typing-inspection-0.4.1[${PYTHON_USEDEP}]
	>=dev-python/uvicorn-0.31.1[${PYTHON_USEDEP}]
"