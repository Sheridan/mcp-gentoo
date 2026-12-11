#!/bin/bash
# mcp-gentoo — container entrypoint: first-run assembly (docs/adr/0011).
#
# Runs before every service command and assembles, idempotently, whatever
# the persistent mount and the container image do not already provide:
#
#   1. the Portage tree    — emerge-webrsync when the tree mount is empty;
#   2. the project venv    — uv venv --system-site-packages (the ADR 0001
#                            pattern: the system portage must stay
#                            importable), then uv sync from the committed
#                            lockfile;
#   3. git                 — binpkg emerge, but only for the testing role
#                            (the repository-sync tests need it; the server
#                            does not);
#   4. ownership           — chown the persistent state back to the host
#                            user, after assembly and again after the
#                            service command exits, so `make clean`
#                            (rm -rf trash) can always wipe it.
#
# Every check is content- or command-based, and each successful assembly
# drops a marker in the persistent mount. A marker alone is never trusted:
# a wiped tree re-syncs and a fresh container re-installs git even if old
# markers survive. Then the service command runs — as a managed child, so
# ownership can be normalized once more after it exits (step 5).
set -euo pipefail

SRC=/src
STATE=/testing
TREE=/var/db/repos/gentoo
VENV="$STATE/venv"
MARKERS="$STATE/markers"

mkdir -p "$STATE" "$MARKERS"

# The host ids to normalize ownership to. The Makefile targets pass the
# real ones; for bare compose use the default is the mount point's
# existing owner (the targets create it as the invoking user), so the
# fallback self-heals instead of blindly assuming 1000.
HOST_UID="${HOST_UID:-$(stat -c '%u' "$STATE" 2>/dev/null || echo 1000)}"
HOST_GID="${HOST_GID:-$(stat -c '%g' "$STATE" 2>/dev/null || echo 1000)}"

# Assembly output goes to stderr: the server's stdout stays empty per the
# stderr-only logging convention (docs/logging.md), and the entrypoint
# logs must not pollute it either.
log() { echo "entrypoint: $*" >&2; }

export UV_PROJECT_ENVIRONMENT="$VENV"
export UV_CACHE_DIR="$STATE/cache"
export PYTHONDONTWRITEBYTECODE=1

# 1. The Portage tree.
if [ ! -e "$MARKERS/tree" ] || [ -z "$(ls -A "$TREE" 2>/dev/null)" ]; then
    log "no tree at $TREE — running emerge-webrsync (first run after a clean takes tens of seconds up to minutes, network-dependent)"
    emerge-webrsync
    touch "$MARKERS/tree"
else
    log "tree present — skipping webrsync"
fi

# 2. The project venv and dependencies. The venv is created once (the
#    marker-free existence check keeps a wiped mount re-creating it);
#    uv sync is a fast no-op when the environment is already current.
if [ ! -x "$VENV/bin/python" ]; then
    log "creating venv at $VENV with --system-site-packages"
    uv venv --system-site-packages "$VENV"
fi
log "syncing dependencies from $SRC/uv.lock"
cd "$SRC"
uv sync --frozen

# 3. git — testing role only. Installed into the container filesystem, so
#    every fresh container pays for it once (binpkg install; the wall time
#    is recorded in the change's tasks).
if [ "${MCP_GENTOO_CONTAINER_ROLE:-testing}" = "testing" ] && ! command -v git >/dev/null 2>&1; then
    log "git missing — installing via emerge --getbinpkg (can take a while on a cold container)"
    emerge --getbinpkg dev-vcs/git
    touch "$MARKERS/git"
fi

# 4. Ownership. The container runs as root; everything it writes into the
#    persistent mounts would otherwise be root-owned — and the host user's
#    `make clean` (rm -rf trash) cannot recurse into root-owned
#    directories, so the clean contract would break after the first run.
#    Chown the whole persistent state back to the invoking user on every
#    run (measured: ~0.3 s for tree + venv + cache; negligible). A second
#    pass runs after the service command exits — see step 5.
log "normalizing ownership of persistent state to $HOST_UID:$HOST_GID"
chown -R "$HOST_UID:$HOST_GID" "$STATE" "$TREE"

# 5. Run the service command — as a child, not via exec, so this script can
#    normalize ownership once more after it exits: services write into the
#    persistent mounts while they run (bytecode caches and the like), and
#    those writes must not outlive the run as root-owned files. TERM/INT
#    are forwarded to the child; its exit status is preserved.
"$@" &
child=$!
trap 'kill -TERM "$child" 2>/dev/null || true' TERM INT
wait "$child"
rc=$?
trap - TERM INT

log "normalizing ownership after service exit"
chown -R "$HOST_UID:$HOST_GID" "$STATE" "$TREE"

exit "$rc"