#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# `omamobile` profile (`andy` + `omamobile`) screen power hook invoked by `andy-supervisor` inside the container
# mount namespace right before freezing (`lock`) and right after thawing (`wake`).
set -euo pipefail

EVENT="${1:-${ANDY_SCREEN_EVENT:-wake}}"
export OMARCHY_PATH="${OMARCHY_PATH:-/usr/share/omarchy}"
export HOME="${HOME:-/home/andy}"
export USER="${USER:-andy}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
export DBUS_SYSTEM_BUS_ADDRESS="$DBUS_SESSION_BUS_ADDRESS"
export PATH="/usr/local/bin:/usr/share/omarchy/bin:/usr/bin:/bin"

for s in "$XDG_RUNTIME_DIR"/wayland-[1-9]* "$XDG_RUNTIME_DIR"/wayland-0; do
    if [[ -S "$s" ]]; then
        export WAYLAND_DISPLAY="${s##*/}"
        break
    fi
done

if [[ -z "${HYPRLAND_INSTANCE_SIGNATURE:-}" && -d "$XDG_RUNTIME_DIR/hypr" ]]; then
    for d in "$XDG_RUNTIME_DIR"/hypr/*/; do
        if [[ -S "${d}.socket.sock" ]]; then
            export HYPRLAND_INSTANCE_SIGNATURE="$(basename "$d")"
            break
        fi
    done
fi

command -v omarchy-shell >/dev/null 2>&1 || exit 0

case "$EVENT" in
    lock)
        OMARCHY_SHELL_IPC_TIMEOUT=0.8s omarchy-shell -q lock lock || true
        for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
            if OMARCHY_SHELL_IPC_TIMEOUT=0.4s omarchy-shell lock status 2>/dev/null | grep -q '"secure":true'; then
                break
            fi
            sleep 0.05
        done
        OMARCHY_SHELL_IPC_TIMEOUT=0.8s omarchy-shell -q lock dark || true
        pkill -USR1 -f omamobile-call-watch >/dev/null 2>&1 || true
        ;;
    wake)
        OMARCHY_SHELL_IPC_TIMEOUT=0.8s omarchy-shell -q lock wake || true
        pkill -USR1 -f omamobile-call-watch >/dev/null 2>&1 || true
        ;;
esac
