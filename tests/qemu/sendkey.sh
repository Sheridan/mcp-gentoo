#!/usr/bin/env bash
# shellcheck disable=SC2018,SC2019,SC1003
# File-level: the char map is deliberately US-layout-only (SC2018/SC2019) and
# the case patterns quote a literal backslash and apostrophe (SC1003).
# mcp-gentoo — QEMU monitor `sendkey` helper for the QEMU test harness.
#
# The Gentoo minimal install ISO boots with its kernel console on the VGA
# console only (no `console=ttyS0` in its cmdline) and auto-logs-in root on
# that console. The serial socket is therefore silent, and the ISO-phase
# bootstrap (design decision 4) types into the live root shell through the
# QEMU monitor's `sendkey` command instead. After sshd is started and the
# harness key is injected, everything continues over ssh and sendkey is no
# longer needed.
#
# Usage:
#   MONITOR_SOCK=/path/to/monitor.sock source tests/qemu/sendkey.sh
#   send_keys 'echo root:P@ssw0rd | chpasswd'   # types the text
#   send_key_ret                                # presses Enter
#
# Key names follow QEMU's QKeyCode table (US layout); shifted characters are
# emitted as `shift-<base>` sequences.

# Map one character to its sendkey argument (US layout).
_sendkey_char() {
    case "$1" in
        [a-z0-9]) printf '%s' "$1" ;;
        # US layout only: accented uppercase must NOT map to shift-<base>.
        [A-Z])    printf 'shift-%s' "$(printf '%s' "$1" | tr 'A-Z' 'a-z')" ;;
        ' ')      printf 'spc' ;;
        '!')      printf 'shift-1' ;;
        '@')      printf 'shift-2' ;;
        '#')      printf 'shift-3' ;;
        '$')      printf 'shift-4' ;;
        '%')      printf 'shift-5' ;;
        '^')      printf 'shift-6' ;;
        '&')      printf 'shift-7' ;;
        '*')      printf 'shift-8' ;;
        '(')      printf 'shift-9' ;;
        ')')      printf 'shift-0' ;;
        '-')      printf 'minus' ;;
        '=')      printf 'equal' ;;
        '+')      printf 'shift-equal' ;;
        '[')      printf 'bracket_left' ;;
        ']')      printf 'bracket_right' ;;
        # case pattern for a literal backslash
        '\\')     printf 'backslash' ;;
        ';')      printf 'semicolon' ;;
        ':')      printf 'shift-semicolon' ;;
        "'")      printf 'apostrophe' ;;
        '"')      printf 'shift-apostrophe' ;;
        ',')      printf 'comma' ;;
        '.')      printf 'dot' ;;
        '/')      printf 'slash' ;;
        '|')      printf 'shift-backslash' ;;
        '<')      printf 'shift-comma' ;;
        '>')      printf 'shift-dot' ;;
        '`')      printf 'grave_accent' ;;
        '~')      printf 'shift-grave_accent' ;;
        '?')      printf 'shift-slash' ;;
        '_')      printf 'shift-minus' ;;
        *)        return 1 ;;
    esac
}

# Type a text string into the VM console (no trailing Enter).
# Requires MONITOR_SOCK to point at the QEMU monitor unix socket.
#
# One monitor command per key: multi-key `sendkey` commands are silently
# dropped by QEMU 10.2.3 (the monitor echoes the line but types nothing),
# while single-key commands land reliably. Slower, but the only channel
# that works; measured ~0.25 s per key.
send_keys() {
    local text="$1" ch i
    for ((i = 0; i < ${#text}; i++)); do
        ch="${text:i:1}"
        _sendkey_char "$ch" || {
            echo "send_keys: unmappable character: $ch" >&2
            return 1
        }
        _monitor_cmd "sendkey $(_sendkey_char "$ch")"
    done
    return 0
}

# Press Enter.
send_key_ret() { _monitor_cmd "sendkey ret"; }

# Type a text string followed by Enter (the usual case).
send_line() { send_keys "$1" && send_key_ret; }

_monitor_cmd() {
    local sock="${MONITOR_SOCK:?MONITOR_SOCK must point at the QEMU monitor socket}"
    # The monitor echoes every keystroke it receives; keep stdin open long
    # enough for the echo and any reply to arrive before disconnecting.
    { printf '%s\n' "$1"; sleep 0.2; } | socat - "UNIX-CONNECT:${sock}" >/dev/null 2>&1
}