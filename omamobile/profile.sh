#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# `omamobile` profile (`andy` + `omamobile`) user-session profile hook sourced by `/usr/local/bin/andy-session`
# when `ANDY_PROFILE=omamobile`. Keeps all Omarchy & omamobile-shell adaptations cleanly isolated
# from the DE/WM-agnostic `andy` core layer.

for _env_file in /usr/share/omarchy/default/uwsm/env.d/10-omarchy /usr/share/omarchy/default/environment.d/10-omarchy.conf; do
    if [[ -r "$_env_file" ]]; then
        set +u
        # shellcheck disable=SC1090
        source "$_env_file"
        set -u
        break
    fi
done

export OMARCHY_PATH="${OMARCHY_PATH:-/usr/share/omarchy}"
export NO_AT_BRIDGE="${NO_AT_BRIDGE:-1}"
export QT_LINUX_ACCESSIBILITY_ALWAYS_ON="${QT_LINUX_ACCESSIBILITY_ALWAYS_ON:-0}"
export GIO_USE_VFS="${GIO_USE_VFS:-local}"
export MALLOC_ARENA_MAX="${MALLOC_ARENA_MAX:-2}"
export MALLOC_MMAP_THRESHOLD_="${MALLOC_MMAP_THRESHOLD_:-131072}"
export MALLOC_TRIM_THRESHOLD_="${MALLOC_TRIM_THRESHOLD_:-131072}"
export MESA_SHADER_CACHE_MAX_SIZE="${MESA_SHADER_CACHE_MAX_SIZE:-256M}"
export QT_QML_DISK_CACHE_PATH="${QT_QML_DISK_CACHE_PATH:-${XDG_CACHE_HOME:-$HOME/.cache}/qmlcache}"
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
    # Auto-generate per-device display/cutout/corner/camera configs once from live `org.andy.Display.GetInfo`
    # (skip Python startup on subsequent boots once generated).
    if [[ ! -f "$HOME/.config/andy/display.lua" || ! -f "$HOME/.config/omamobile/bar-cutout.json" || ! -f "$HOME/.config/omamobile/screen-corners.json" ]]; then
        if [[ -S /run/andy/org.andy.Framework ]] && command -v andy-omamobile-autoconfig >/dev/null 2>&1; then
            andy-omamobile-autoconfig >/dev/null 2>&1 || true
        fi
    fi

    # Keep Squeekboard keyboard.css + gtk-3.0 @import synchronized with the active Omarchy theme
    # only when missing or older than the active theme symlink (zero Python cost on steady boots).
    if command -v omamobile-keyboard-theme >/dev/null 2>&1; then
        _gtk_css="$HOME/.config/gtk-3.0/gtk.css"
        _cur_theme="$HOME/.config/omarchy/current/theme"
        if [[ ! -f "$_gtk_css" ]] || [[ -e "$_cur_theme" && "$_cur_theme" -nt "$_gtk_css" ]]; then
            omamobile-keyboard-theme --import >/dev/null 2>&1 || true
        fi
    fi

    # Ensure vanilla omamobile lockscreen (Glance + touch PIN pad) is active in user state.
    if [[ -d /usr/share/omarchy ]]; then
        [[ -d "$HOME/.local/state/omarchy/toggles" ]] || mkdir -p "$HOME/.local/state/omarchy/toggles" 2>/dev/null || true
        [[ -f "$HOME/.local/state/omarchy/toggles/lock-keypad" ]] || touch "$HOME/.local/state/omarchy/toggles/lock-keypad" 2>/dev/null || true
        [[ -f "$HOME/.local/state/omarchy/toggles/lock-on-start" ]] || touch "$HOME/.local/state/omarchy/toggles/lock-on-start" 2>/dev/null || true
        if [[ -f "$HOME/.config/omarchy/shell.json" ]] && ! grep -q '"idle"[[:space:]]*:' "$HOME/.config/omarchy/shell.json" 2>/dev/null; then
            if command -v jq >/dev/null 2>&1; then
                jq '. + {idle: {lock: 60, screensaver: 0}}' "$HOME/.config/omarchy/shell.json" > "$HOME/.config/omarchy/shell.json.tmp" 2>/dev/null \
                    && mv -f "$HOME/.config/omarchy/shell.json.tmp" "$HOME/.config/omarchy/shell.json" 2>/dev/null || true
            fi
        fi
    fi

    # Opt-in userspace Tailscale daemon (zero root/VPN-app prompt; runs on boot only after
    # the user opts in via `tailscale up` -> tailscaled.state or ~/.config/omamobile/tailscale.enabled).
    if command -v tailscaled >/dev/null 2>&1; then
        _ts_state="$HOME/.local/state/tailscale"
        _ts_sock="${XDG_RUNTIME_DIR:-/tmp}/tailscaled.sock"
        if [[ ! -x "$HOME/.local/bin/tailscale" ]] && command -v /usr/bin/tailscale >/dev/null 2>&1; then
            mkdir -p "$HOME/.local/bin" 2>/dev/null || true
            cat > "$HOME/.local/bin/tailscale" <<'TS_SHIM_EOF'
#!/usr/bin/env bash
exec /usr/bin/tailscale --socket="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/tailscaled.sock" "$@"
TS_SHIM_EOF
            chmod 0755 "$HOME/.local/bin/tailscale"
        fi
        if [[ -f "$_ts_state/tailscaled.state" || -f "$_ts_state/tailscale.enabled" || -f "$HOME/.config/omamobile/tailscale.enabled" || "${ANDY_TAILSCALE:-0}" == "1" ]]; then
            mkdir -p "$_ts_state" 2>/dev/null || true
            if [[ ! -S "$_ts_sock" ]]; then
                _ts_launched=0
                if command -v andy >/dev/null 2>&1 && [[ -S "${ANDY_RUNTIME_DIR:-/run/andy}/org.andy.Supervisor" ]]; then
                    if andy call --socket "${ANDY_RUNTIME_DIR:-/run/andy}/org.andy.Supervisor" \
                        org.andy.Supervisor.Launch \
                        "{\"spec\":{\"program\":\"$(command -v tailscaled)\",\"args\":[\"--tun=userspace-networking\",\"--statedir=$_ts_state\",\"--socket=$_ts_sock\",\"--port=0\"],\"class\":\"background\",\"name\":\"tailscaled\",\"env\":{\"HOME\":\"$HOME\",\"USER\":\"${USER:-andy}\",\"XDG_RUNTIME_DIR\":\"${XDG_RUNTIME_DIR:-/tmp}\"}}}" \
                        >/dev/null 2>&1; then
                        _ts_launched=1
                    fi
                fi
                if [[ "$_ts_launched" -eq 0 ]]; then
                    if declare -F supervise_bg >/dev/null 2>&1; then
                        supervise_bg tailscaled \
                            --tun=userspace-networking \
                            --statedir="$_ts_state" \
                            --socket="$_ts_sock" \
                            --port=0
                    else
                        tailscaled \
                            --tun=userspace-networking \
                            --statedir="$_ts_state" \
                            --socket="$_ts_sock" \
                            --port=0 >/dev/null 2>&1 &
                    fi
                fi
            fi
        fi
    fi

    # Opt-in Breezeway continuity Varlink daemon (runs on boot only when ~/.config/breezeway/config.toml
    # or ~/.config/breezeway/enabled exists, or ANDY_BREEZEWAY=1). Placed in the background cgroup so
    # continuity stays reachable during screen-off deep sleep.
    if command -v breezeway >/dev/null 2>&1; then
        if [[ -f "$HOME/.config/breezeway/config.toml" || -f "$HOME/.config/breezeway/enabled" || "${ANDY_BREEZEWAY:-0}" == "1" ]]; then
            _bw_sock="${XDG_RUNTIME_DIR:-/tmp}/breezeway/org.breezeway.Peer"
            if [[ ! -S "$_bw_sock" ]]; then
                _bw_launched=0
                if command -v andy >/dev/null 2>&1 && [[ -S "${ANDY_RUNTIME_DIR:-/run/andy}/org.andy.Supervisor" ]]; then
                    if andy call --socket "${ANDY_RUNTIME_DIR:-/run/andy}/org.andy.Supervisor" \
                        org.andy.Supervisor.Launch \
                        "{\"spec\":{\"program\":\"$(command -v breezeway)\",\"args\":[\"daemon\"],\"class\":\"background\",\"name\":\"breezeway\",\"env\":{\"HOME\":\"$HOME\",\"USER\":\"${USER:-andy}\",\"XDG_RUNTIME_DIR\":\"${XDG_RUNTIME_DIR:-/tmp}\"}}}" \
                        >/dev/null 2>&1; then
                        _bw_launched=1
                    fi
                fi
                if [[ "$_bw_launched" -eq 0 ]]; then
                    if declare -F supervise_bg >/dev/null 2>&1; then
                        supervise_bg breezeway daemon
                    else
                        breezeway daemon >/dev/null 2>&1 &
                    fi
                fi
            fi
        fi
    fi

    # Opt-in non-root OpenSSH daemon on port 2222 (runs in background cgroup so SSH over
    # Tailscale/LAN stays reachable during screen-off deep sleep; enabled only when
    # ~/.config/andy/sshd.enabled and ~/.ssh/authorized_keys exist, or ANDY_SSHD=1).
    if command -v sshd >/dev/null 2>&1; then
        if [[ ( -f "$HOME/.config/andy/sshd.enabled" || "${ANDY_SSHD:-0}" == "1" ) && -s "$HOME/.ssh/authorized_keys" ]]; then
            _ssh_dir="$HOME/.config/andy/ssh"
            _ssh_cfg="$_ssh_dir/sshd_config"
            _ssh_key="$_ssh_dir/ssh_host_ed25519_key"
            _ssh_pid="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/sshd.pid"
            mkdir -p "$_ssh_dir" 2>/dev/null || true
            chmod 700 "$_ssh_dir" 2>/dev/null || true
            if [[ ! -f "$_ssh_key" ]] && command -v ssh-keygen >/dev/null 2>&1; then
                ssh-keygen -t ed25519 -N "" -f "$_ssh_key" >/dev/null 2>&1 || true
            fi
            if [[ ! -f "$_ssh_cfg" ]]; then
                cat > "$_ssh_cfg" <<SSHD_EOF
Port 2222
HostKey $_ssh_key
AuthorizedKeysFile $HOME/.ssh/authorized_keys
PasswordAuthentication no
KbdInteractiveAuthentication no
PubkeyAuthentication yes
UsePAM no
StrictModes no
PrintMotd no
PidFile $_ssh_pid
Subsystem sftp /usr/lib/ssh/sftp-server
SSHD_EOF
            fi
            if [[ -f "$_ssh_key" && -f "$_ssh_cfg" ]] && ! pgrep -f "$_ssh_cfg" >/dev/null 2>&1; then
                _ssh_launched=0
                if command -v andy >/dev/null 2>&1 && [[ -S "${ANDY_RUNTIME_DIR:-/run/andy}/org.andy.Supervisor" ]]; then
                    if andy call --socket "${ANDY_RUNTIME_DIR:-/run/andy}/org.andy.Supervisor" \
                        org.andy.Supervisor.Launch \
                        "{\"spec\":{\"program\":\"$(command -v sshd)\",\"args\":[\"-D\",\"-f\",\"$_ssh_cfg\"],\"class\":\"background\",\"name\":\"sshd\",\"env\":{\"HOME\":\"$HOME\",\"USER\":\"${USER:-andy}\",\"XDG_RUNTIME_DIR\":\"${XDG_RUNTIME_DIR:-/run/user/$(id -u)}\"}}}" \
                        >/dev/null 2>&1; then
                        _ssh_launched=1
                    fi
                fi
                if [[ "$_ssh_launched" -eq 0 ]]; then
                    "$(command -v sshd)" -D -f "$_ssh_cfg" >/dev/null 2>&1 &
                fi
            fi
        fi
    fi
fi

# Runs after D-Bus and `andyd` are live in `andy/background`. Places `omatel-agent` in the
# unfrozen `andy/background` cgroup so incoming calls, speaker ringing, SMS, and Recents call
# log entries are always processed even while `andy/gui` is frozen during screen-off deep sleep.
andy_profile_post_init() {
    [[ "${DRY_RUN:-0}" -eq 0 ]] || return 0
    local _omatel_bin
    _omatel_bin="$(command -v omatel-agent 2>/dev/null || true)"
    [[ -n "$_omatel_bin" ]] || return 0
    local _launched=0
    if command -v andy >/dev/null 2>&1 && [[ -S "${ANDY_RUNTIME_DIR:-/run/andy}/org.andy.Supervisor" ]]; then
        if andy call --socket "${ANDY_RUNTIME_DIR:-/run/andy}/org.andy.Supervisor" \
            org.andy.Supervisor.EnsureSession \
            "{\"spec\":{\"program\":\"$_omatel_bin\",\"args\":[],\"class\":\"background\",\"name\":\"omatel-agent\",\"env\":{\"HOME\":\"$HOME\",\"USER\":\"${USER:-andy}\",\"PATH\":\"$PATH\",\"LANG\":\"${LANG:-C.UTF-8}\",\"XDG_RUNTIME_DIR\":\"${XDG_RUNTIME_DIR:-/run/user/$(id -u)}\",\"XDG_DATA_HOME\":\"${XDG_DATA_HOME:-$HOME/.local/share}\",\"XDG_CONFIG_HOME\":\"${XDG_CONFIG_HOME:-$HOME/.config}\",\"WAYLAND_DISPLAY\":\"wayland-1\",\"GSK_RENDERER\":\"${GSK_RENDERER:-vulkan}\",\"DBUS_SESSION_BUS_ADDRESS\":\"${DBUS_SESSION_BUS_ADDRESS:-}\",\"DBUS_SYSTEM_BUS_ADDRESS\":\"${DBUS_SYSTEM_BUS_ADDRESS:-}\"}}}" \
            >/dev/null 2>&1; then
            _launched=1
        fi
    fi
    if [[ "$_launched" -eq 0 ]]; then
        if declare -F supervise_bg >/dev/null 2>&1; then
            supervise_bg "$_omatel_bin"
        else
            "$_omatel_bin" >/dev/null 2>&1 &
        fi
    fi
}
