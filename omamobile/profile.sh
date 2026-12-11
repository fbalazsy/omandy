#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# `omamobile` profile (`andy` + `omamobile`) user-session profile hook sourced by `/usr/local/bin/andy-session`
# when `ANDY_PROFILE=omamobile`. Keeps all Omarchy & omamobile-shell adaptations cleanly isolated
# from the DE/WM-agnostic `andy` core layer.

if [[ -r /usr/share/omarchy/default/uwsm/env.d/10-omarchy ]]; then
    set +u
    # shellcheck disable=SC1091
    source /usr/share/omarchy/default/uwsm/env.d/10-omarchy
    set -u
fi

export OMARCHY_PATH="${OMARCHY_PATH:-/usr/share/omarchy}"
export NO_AT_BRIDGE="${NO_AT_BRIDGE:-1}"
export QT_LINUX_ACCESSIBILITY_ALWAYS_ON="${QT_LINUX_ACCESSIBILITY_ALWAYS_ON:-0}"
export GIO_USE_VFS="${GIO_USE_VFS:-local}"
export MALLOC_ARENA_MAX="${MALLOC_ARENA_MAX:-2}"
export MALLOC_MMAP_THRESHOLD_="${MALLOC_MMAP_THRESHOLD_:-131072}"
export MALLOC_TRIM_THRESHOLD_="${MALLOC_TRIM_THRESHOLD_:-131072}"
export TERMINAL="${TERMINAL:-xdg-terminal-exec}"
export EDITOR="${EDITOR:-omarchy-launch-editor --inline}"
if [[ ! -e /dev/dri/renderD128 ]]; then
    export QS_DISABLE_DMABUF="${QS_DISABLE_DMABUF:-1}"
fi
case ":$PATH:" in
    *":/usr/share/omarchy/bin:"*) ;;
    *) export PATH="$HOME/.local/bin:/usr/local/bin:/usr/share/omarchy/bin:${PATH:-/usr/bin}" ;;
esac
if [[ "${ANDY_SESSION:-auto}" == "auto" ]]; then
    export ANDY_SESSION="hyprland"
fi

if [[ "${DRY_RUN:-0}" -eq 0 ]]; then
    # Auto-generate per-device display/cutout/camera configs from live AndyAgentCore hardware info.
    if [[ -S "${ANDY_MCP_SOCK:-/run/andy/mcp.sock}" ]] && command -v andy-omamobile-autoconfig >/dev/null 2>&1; then
        andy-omamobile-autoconfig >/dev/null 2>&1 || true
    fi

    # Keep Squeekboard keyboard.css + gtk-3.0 @import synchronized with the active Omarchy theme
    # before Hyprland launches squeekboard (prevents stale Tokyo Night CSS after headless theme switches).
    if command -v omamobile-keyboard-theme >/dev/null 2>&1; then
        omamobile-keyboard-theme --import >/dev/null 2>&1 || true
    fi

    # Ensure vanilla omamobile lockscreen (Glance + touch PIN pad) is active in user state.
    if [[ -d /usr/share/omarchy ]]; then
        mkdir -p "$HOME/.local/state/omarchy/toggles" 2>/dev/null || true
        [[ -f "$HOME/.local/state/omarchy/toggles/lock-keypad" ]] || touch "$HOME/.local/state/omarchy/toggles/lock-keypad" 2>/dev/null || true
        [[ -f "$HOME/.local/state/omarchy/toggles/lock-on-start" ]] || touch "$HOME/.local/state/omarchy/toggles/lock-on-start" 2>/dev/null || true
        if [[ -f "$HOME/.config/omarchy/shell.json" ]] && command -v jq >/dev/null 2>&1; then
            if [[ "$(jq -r '.idle.lock // 0' "$HOME/.config/omarchy/shell.json" 2>/dev/null)" == "0" ]]; then
                jq '.idle.lock = 60' "$HOME/.config/omarchy/shell.json" > "$HOME/.config/omarchy/shell.json.tmp" 2>/dev/null \
                    && mv -f "$HOME/.config/omarchy/shell.json.tmp" "$HOME/.config/omarchy/shell.json" 2>/dev/null || true
            fi
        fi
    fi

    # Android PowerManager + andy-linuxd cgroup.freeze own physical OLED power. Prevent
    # omarchy-shell's 5s desktop blank helper from issuing `hyprctl dispatch dpms disable`
    # while the physical OLED is awake.
    if [[ -x /usr/share/omarchy/bin/omarchy-brightness-display ]]; then
        cat > "$HOME/.local/bin/omarchy-brightness-display" <<'BRIGHT_EOF'
#!/usr/bin/env bash
if [[ "${1:-}" == "off" ]]; then
    exit 0
fi
if [[ "${1:-}" == "on" ]]; then
    hyprctl dispatch 'hl.dsp.dpms({ action = "enable" })' >/dev/null 2>&1 || true
    exit 0
fi
exec /usr/share/omarchy/bin/omarchy-brightness-display "$@"
BRIGHT_EOF
        chmod 0755 "$HOME/.local/bin/omarchy-brightness-display"
    fi
fi
