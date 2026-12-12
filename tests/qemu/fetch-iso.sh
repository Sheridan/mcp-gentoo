#!/usr/bin/env bash
# mcp-gentoo — fetch the pinned Gentoo minimal install ISO (openspec change
# add-qemu-testing, task 1.1 / design decision 4a).
#
# Downloads GENTOO_ISO_FILE from the first mirror that serves it (curl must
# follow redirects — the Yandex mirror 302s to its CDN), aborts early on a
# slow transfer and switches mirrors, then verifies the sha512 from
# tests/qemu/configuration/iso.env. An existing ISO is re-verified; a
# checksum mismatch triggers a re-download. `make clean` removes the cache
# and this script simply re-downloads.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

# shellcheck source=/dev/null
source tests/qemu/configuration/iso.env

dest="trash/qemu/iso/${GENTOO_ISO_FILE}"

verify() {
    printf '%s  %s\n' "$GENTOO_ISO_SHA512" "$dest" | sha512sum -c --status -
}

if [ -f "$dest" ]; then
    if verify; then
        echo "fetch-iso: present and verified: ${GENTOO_ISO_FILE}"
        exit 0
    fi
    echo "fetch-iso: checksum mismatch — re-downloading" >&2
    rm -f "$dest"
fi

mkdir -p trash/qemu/iso

for mirror in "${GENTOO_ISO_MIRRORS[@]}"; do
    url="${mirror}/releases/amd64/autobuilds/${GENTOO_ISO_VERSION}/${GENTOO_ISO_FILE}"
    echo "fetch-iso: trying ${url}"
    # --speed-limit/--speed-time: abandon a transfer slower than 100 KB/s for
    # 60 s so a stalled mirror switches over instead of hanging the install.
    if curl -sSL --fail --max-time 3600 \
            --speed-limit 102400 --speed-time 60 \
            -o "${dest}.part" "$url"; then
        mv "${dest}.part" "$dest"
        if verify; then
            echo "fetch-iso: OK: ${GENTOO_ISO_FILE}"
            exit 0
        fi
        echo "fetch-iso: checksum mismatch from ${mirror}" >&2
        rm -f "$dest"
    fi
done

echo "fetch-iso: all mirrors failed" >&2
exit 1