#!/usr/bin/env bash
# mcp-gentoo — harness directory bootstrap (openspec change add-qemu-testing,
# design decision 2).
#
# Creates the durable state directory (.qemu/, by analogy with .venv) and the
# scratch directories under trash/qemu/ (wiped by `make clean`), and generates
# the host->VM SSH keypair once. Fully idempotent: every step is skipped when
# its target already exists, so running it any number of times is safe.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo_root"

mkdir -p .qemu trash/qemu/iso trash/qemu/disks trash/qemu/logs

# Host->VM SSH keypair (design decision 4). The public key is injected into
# the VM during the ISO-phase bootstrap (iso-bootstrap.sh) and the installed
# system; the private key never leaves .qemu/ssh/. Generated once — a wiped
# keypair would strand every VM that already holds the old public key.
if [ ! -f .qemu/ssh/id_ed25519 ]; then
    mkdir -p .qemu/ssh
    chmod 700 .qemu/ssh
    ssh-keygen -q -t ed25519 -N '' -C mcp-gentoo-qemu-harness \
        -f .qemu/ssh/id_ed25519
fi

echo "bootstrap: OK (.qemu/ and trash/qemu/ ready)"