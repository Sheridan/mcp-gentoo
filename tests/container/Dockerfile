# mcp-gentoo — the container test environment (docs/adr/0011).
#
# The base image is pinned to a dated tag on purpose: bump it consciously,
# never by drift. Verified on the target host at adoption time: Python
# 3.14.10 (the project requires >=3.12) and Portage 3.0.83, with the full
# Portage 3.x API surface the project imports.
FROM gentoo/stage3:20261207

# uv, pinned to the version the host runs at adoption time, installed
# straight from a PyPI wheel — no pip involved: stage3's python is PEP 668
# "externally managed", so ensurepip's bootstrap refuses to install into
# the system interpreter (verified), and uv is a self-contained binary
# anyway. The wheel is selected for x86_64; a build on another
# architecture fails loudly at the URL-selection step. The uv project's
# own install-script host is unreachable from containers on the dev
# network while PyPI is reachable (evidence in ADR 0011).
RUN set -eux; \
    curl -sS https://pypi.org/pypi/uv/0.13.13/json -o /tmp/uv.json; \
    url=$(python3 -c "import json; d=json.load(open('/tmp/uv.json')); print(next(u['url'] for u in d['urls'] if 'manylinux' in u['filename'] and 'x86_64' in u['filename']))"); \
    curl -sSL -o /tmp/uv.whl "$url"; \
    python3 -m zipfile -e /tmp/uv.whl /tmp/uv-wheel; \
    install -m 755 /tmp/uv-wheel/uv-0.13.13.data/scripts/uv /usr/local/bin/uv; \
    rm -rf /tmp/uv.json /tmp/uv.whl /tmp/uv-wheel

COPY entrypoint.sh /usr/local/bin/entrypoint.sh
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]