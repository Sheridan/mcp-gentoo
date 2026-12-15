"""mcp-gentoo-keygen: the credential-generation utility.

A standalone administrator console script (``mcp-gentoo-keygen``) that
generates a cryptographically secure bearer credential and saves it into the
mcp-gentoo configuration file's ``server.token`` key. It is a separate
package from the server itself: the server never imports it, and it reuses
the server package's configuration constants and logging setup rather than
duplicating them (design decision 2 of the ``add-token-keygen`` change).
"""
