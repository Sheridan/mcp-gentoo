#!/usr/bin/env bash
# mcp-gentoo — shared helpers for the QEMU test harness (tests/qemu/).
#
# Sourced by the harness scripts; not executable on its own. Sourcing this
# file must not produce output or exit (design decision 8: scripts hard-fail
# with clear errors instead of degrading silently — this helper is the first
# such check).

# Fail fast when QEMU cannot use KVM acceleration.
#
# The harness never falls back to TCG emulation: a TCG run is 10-50x slower
# and would make the Gentoo install unbounded in time. QEMU itself is always
# invoked with an explicit -accel kvm so it exits with an error instead of
# silently degrading; this preflight turns that failure into an actionable
# message before any disk is touched.
#
# QEMU_KVM_DEV overrides the device path (testing hook: point it at a
# nonexistent path to exercise the failure branch).
require_kvm() {
    local dev="${QEMU_KVM_DEV:-/dev/kvm}"
    if [ ! -w "$dev" ]; then
        echo "error: QEMU cannot access $dev (KVM acceleration required)." >&2
        echo "hint:  add yourself to the kvm group (sudo gpasswd -a $USER kvm)" >&2
        echo "       and log in again, or run the command via: sg kvm -c '...'" >&2
        return 1
    fi
    return 0
}