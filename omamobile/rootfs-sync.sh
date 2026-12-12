#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# `omamobile` profile (`andy` + `omamobile`) idempotent rootfs adapter sync.
# Invoked by `andy-supervisor` (`uid=0`) before container privilege drop when `ANDY_PROFILE=omamobile`,
# and during offline rootfs build (`build-omamobile-rootfs.sh`).
#
# Keeps 100% of Omarchy / omamobile-shell / Squeekboard / Firefox / Camera profile adaptations
# inside `omamobile/` (proposed upstream as `derekross/omamobile` `device/andy/`),
# leaving `andy-supervisor` and `andy-session` completely DE/distro-agnostic.
set -euo pipefail

RAW_ROOTFS="${1:?Usage: rootfs-sync.sh <rootfs_dir> [uid] [gid]}"
ROOTFS="${RAW_ROOTFS%/}"
TARGET_UID="${2:-10500}"
TARGET_GID="${3:-10500}"
PROFILE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEVICE_DIR=""
if [[ -n "${ANDY_DEVICE:-}" && -d "$PROFILE_DIR/../devices/${ANDY_DEVICE}" ]]; then
    DEVICE_DIR="$PROFILE_DIR/../devices/${ANDY_DEVICE}"
elif [[ -d "$PROFILE_DIR" ]]; then
    DEVICE_DIR="$PROFILE_DIR"
fi
if [[ -n "$DEVICE_DIR" && -f "$DEVICE_DIR/display.conf" ]]; then
    # shellcheck disable=SC1091
    source "$DEVICE_DIR/display.conf"
fi

# Fast boot-time stamp check: if no profile file, system_ext substrate binary, or pacman
# package database changed since the last completed sync, skip redundant file rewrites (~1.5s saved).
SYNC_STAMP_FILE="$ROOTFS/var/lib/andy/.rootfs-sync.stamp"
SYNC_STAMP_VAL=""
if [[ "${ANDY_FORCE_SYNC:-0}" != "1" ]]; then
    SYNC_STAMP_VAL=$(
        printf 'uid=%s gid=%s dev=%s\n' "$TARGET_UID" "$TARGET_GID" "${ANDY_DEVICE:-}"
        for f in \
            "$PROFILE_DIR/rootfs-sync.sh" \
            "$PROFILE_DIR/device.lua" \
            "$PROFILE_DIR/andy-autorotate.py" \
            "$PROFILE_DIR/andy-omamobile-autoconfig.py" \
            "$PROFILE_DIR/omamobile_varlink.py" \
            "$PROFILE_DIR/profile.sh" \
            "$PROFILE_DIR/screen-hook.sh" \
            "$PROFILE_DIR/shell.toml" \
            "$PROFILE_DIR/bar-cutout.json" \
            /system_ext/etc/andy/libandy_kgsl_egl.so \
            /system_ext/etc/andy/andy_drv_video.so \
            /system_ext/bin/andy \
            /system_ext/bin/andy-app-window \
            /system_ext/bin/andy-session \
            /system_ext/bin/andy-universal \
            "$ROOTFS/var/lib/pacman/local"
        do
            if [[ -e "$f" ]]; then
                stat -c '%n:%s:%Y' "$f" 2>/dev/null || true
            fi
        done
    )
    if [[ -n "$SYNC_STAMP_VAL" && -f "$SYNC_STAMP_FILE" ]] && \
       [[ "$(cat "$SYNC_STAMP_FILE" 2>/dev/null || true)" == "$SYNC_STAMP_VAL" ]]; then
        exit 0
    fi
fi

mkdir -p \
    "$ROOTFS/etc/andy" \
    "$ROOTFS/etc/pam.d" \
    "$ROOTFS/usr/local/bin" \
    "$ROOTFS/usr/local/lib" \
    "$ROOTFS/usr/lib/omamobile/shell-env.d" \
    "$ROOTFS/usr/share/omamobile/hypr" \
    "$ROOTFS/usr/share/omamobile/shell"

# Keep container /usr/local/{bin,lib} substrate binaries in lockstep with /system_ext on boot.
if [[ -f /system_ext/etc/andy/libandy_kgsl_egl.so ]]; then
    cp -f /system_ext/etc/andy/libandy_kgsl_egl.so "$ROOTFS/usr/local/lib/libandy_kgsl_egl.so"
    chmod 0755 "$ROOTFS/usr/local/lib/libandy_kgsl_egl.so"
fi
if [[ -f /system_ext/etc/andy/andy_drv_video.so ]]; then
    mkdir -p "$ROOTFS/usr/lib/dri"
    cp -f /system_ext/etc/andy/andy_drv_video.so "$ROOTFS/usr/lib/dri/andy_drv_video.so"
    chmod 0755 "$ROOTFS/usr/lib/dri/andy_drv_video.so"
fi
for sys_bin in andy andy-app-window andy-session andy-universal; do
    if [[ -x "/system_ext/bin/$sys_bin" ]]; then
        cp -f "/system_ext/bin/$sys_bin" "$ROOTFS/usr/local/bin/$sys_bin"
        chmod 0755 "$ROOTFS/usr/local/bin/$sys_bin"
    fi
done
if [[ -x "$ROOTFS/usr/local/bin/andy" ]]; then
    ln -sf andy "$ROOTFS/usr/local/bin/andyd"
    ln -sf andy "$ROOTFS/usr/local/bin/nmcli"
    ln -sf andy "$ROOTFS/usr/local/bin/brightnessctl"
    ln -sf andy "$ROOTFS/usr/local/bin/andy-pam-auth"
fi

# Remove legacy pre-rename PipeWire drop-in (which duplicated protocol-native and broke pipewire startup).
rm -f "$ROOTFS/etc/pipewire/pipewire.conf.d/10-omandy-aaudio.conf"

# Disable PipeWire client module-rt on Android KGSL kernels where
# libpipewire-module-rt triggers SIGKILL in direct-KGSL Vulkan clients
# (keeps full PipeWire audio, volume, and stream routing intact).
mkdir -p "$ROOTFS/etc/pipewire/client.conf.d"
cat > "$ROOTFS/etc/pipewire/client.conf.d/10-andy-no-rt.conf" <<'PW_EOF'
context.properties = {
    module.rt = false
}
PW_EOF
chmod 0644 "$ROOTFS/etc/pipewire/client.conf.d/10-andy-no-rt.conf"

# Route hardware volume keys, QuickSettings sliders, ringer mode and vibration to the
# Android audio policy (`org.andy.Audio` over Varlink) and display the Omarchy OSD.
cat > "$ROOTFS/usr/local/bin/omarchy-audio-output-volume" <<'VOL_EOF'
#!/usr/bin/env bash
action="${1:-get}"
arg2="${2:-}"
arg3="${3:-}"
sock=/run/andy/org.andy.Framework

sync_feedbackd() {
    local mode="$1"
    command -v gsettings >/dev/null 2>&1 || return 0
    case "$mode" in
        silent)  gsettings set org.sigxcpu.feedbackd profile silent 2>/dev/null || true ;;
        vibrate) gsettings set org.sigxcpu.feedbackd profile quiet 2>/dev/null || true ;;
        normal)  gsettings set org.sigxcpu.feedbackd profile full 2>/dev/null || true ;;
    esac
}

# omarchy/omamobile stream name -> `org.andy.Audio.Stream` JSON member (with trailing comma);
# empty for `auto`, which lets Android pick the active stream.
stream_member() {
    case "${1:-auto}" in
        media|music)      printf '"stream":"music",' ;;
        ring)             printf '"stream":"ring",' ;;
        call|voice_call)  printf '"stream":"voice_call",' ;;
        notification)     printf '"stream":"notification",' ;;
        alarm)            printf '"stream":"alarm",' ;;
    esac
}

audio_py() {
    python3 - "$@" <<'PY' 2>/dev/null
import json, sys
sys.path.insert(0, "/usr/lib/omamobile")
from omamobile_varlink import Connection

STREAMS = {"media": "music", "music": "music", "ring": "ring", "call": "voice_call",
           "voice_call": "voice_call", "notification": "notification", "alarm": "alarm"}
MODES = ("normal", "vibrate", "silent")
ACTIVE_CALL = {"dialing", "ringing_out", "active", "held", "waiting"}


def ringer(c):
    r = c.call("org.andy.Audio.GetRinger").get("ringer") or {}
    return {
        "ringerMode": r.get("mode", "normal"),
        "dnd": bool(r.get("doNotDisturb", False)),
        "vibrateOnRing": bool(r.get("vibrateOnRing", True)),
        "haptics": bool(r.get("haptics", True)),
    }


cmd = sys.argv[1]
with Connection() as c:
    if cmd == "state":
        media = c.call("org.andy.Audio.GetVolume", {"stream": "music"})
        ring = c.call("org.andy.Audio.GetVolume", {"stream": "ring"})
        voice = c.call("org.andy.Audio.GetVolume", {"stream": "voice_call"})
        rg = ringer(c)
        try:
            calls = (c.call("org.andy.Telephony.GetState").get("state") or {}).get("calls") or []
        except Exception:
            calls = []
        states = {str(x.get("state")) for x in calls}
        print(json.dumps({
            "mediaPercent": int(media.get("percent", 0)),
            "ringPercent": int(ring.get("percent", 0)),
            "callPercent": int(voice.get("percent", 50)),
            "ringerMode": rg["ringerMode"],
            "vibrateOnRing": rg["vibrateOnRing"],
            "haptics": rg["haptics"],
            "inCall": bool(states & ACTIVE_CALL),
            "ringing": "ringing_in" in states,
            "muted": bool(media.get("muted", False)),
        }))
    elif cmd == "set":
        params = {"percent": max(0, min(100, int(float(sys.argv[2]))))}
        if sys.argv[3] in STREAMS:
            params["stream"] = STREAMS[sys.argv[3]]
        print(json.dumps(c.call("org.andy.Audio.SetVolume", params)))
    elif cmd == "ringer":
        if sys.argv[2] in MODES:
            c.call("org.andy.Audio.SetRinger", {"mode": sys.argv[2]})
        print(json.dumps(ringer(c)))
    elif cmd == "set-ringer":
        c.call("org.andy.Audio.SetRinger", json.loads(sys.argv[2]))
        print(json.dumps(ringer(c)))
PY
}

if [[ -S "$sock" ]]; then
    case "$action" in
        state|get-json)
            audio_py state
            exit $?
            ;;
        set)
            audio_py set "${arg2:-0}" "${arg3:-media}"
            exit $?
            ;;
        ringer)
            out=$(audio_py ringer "${arg2:-get}")
            rmode=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1]).get("ringerMode","normal"))' "$out" 2>/dev/null || echo "normal")
            sync_feedbackd "$rmode"
            printf '%s\n' "$out"
            exit 0
            ;;
        vibrate)
            val="true"
            [[ "$arg2" == "off" || "$arg2" == "0" || "$arg2" == "false" ]] && val="false"
            audio_py set-ringer "{\"vibrateOnRing\":$val,\"haptics\":$val}"
            exit $?
            ;;
        dnd)
            cache_dir="${XDG_CACHE_HOME:-$HOME/.cache}"
            mkdir -p "$cache_dir"
            save_file="$cache_dir/andy-pre-dnd-ringer"
            if [[ "$arg2" == "on" || "$arg2" == "1" || "$arg2" == "true" ]]; then
                cur=$("$0" ringer get 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin).get("ringerMode","normal"))' 2>/dev/null || echo "normal")
                [[ "$cur" != "silent" ]] && printf '%s\n' "$cur" > "$save_file"
                sync_feedbackd silent
                audio_py set-ringer '{"mode":"silent","vibrateOnRing":false,"doNotDisturb":true}' >/dev/null
            else
                prev="normal"
                [[ -f "$save_file" ]] && prev=$(tr -d '\r\n' < "$save_file")
                [[ "$prev" != "normal" && "$prev" != "vibrate" ]] && prev="normal"
                sync_feedbackd "$prev"
                audio_py set-ringer "{\"mode\":\"$prev\",\"doNotDisturb\":false}" >/dev/null
            fi
            exit 0
            ;;
    esac

    # Hardware Volume Up/Down/Mute keys: one `andy call` (static binary, no Python startup).
    member="$(stream_member "${arg2:-auto}")"
    params=""
    case "$action" in
        raise|lower|mute|unmute) params="{${member}\"step\":\"$action\"}" ;;
        mute-toggle)             params="{${member}\"step\":\"toggle_mute\"}" ;;
        [+-][0-9]*)
            cur_out=$(andy call org.andy.Audio.GetVolume "{${member%,}}" 2>/dev/null || true)
            if [[ "$cur_out" =~ \"percent\"[[:space:]]*:[[:space:]]*([0-9]+) ]]; then
                new=$(( BASH_REMATCH[1] + action ))
                (( new < 0 )) && new=0
                (( new > 100 )) && new=100
                params="{${member}\"percent\":$new}"
            fi
            ;;
    esac
    if [[ -n "$params" ]]; then
        resp=$(andy call org.andy.Audio.SetVolume "$params" 2>/dev/null || true)
        if [[ "$resp" =~ \"percent\"[[:space:]]*:[[:space:]]*([0-9]+) ]]; then
            pct="${BASH_REMATCH[1]}"
            icon="volume-high"
            if [[ "$resp" =~ \"muted\"[[:space:]]*:[[:space:]]*true || "$pct" -eq 0 ]]; then
                icon="volume-muted"
            fi
            exec omarchy-osd -i "$icon" -p "$pct"
        fi
    fi
fi
exec /usr/share/omarchy/bin/omarchy-audio-output-volume "$@"
VOL_EOF
chmod 0755 "$ROOTFS/usr/local/bin/omarchy-audio-output-volume"

if [[ -c /dev/kgsl-3d0 && -f "$ROOTFS/usr/share/vulkan/icd.d/freedreno_icd.json" ]]; then
    # Run multi-surface layer-shell (`quickshell`) directly on hardware Adreno Turnip
    # Vulkan 1.4 (`QSG_RENDER_LOOP=threaded`: keeps the GUI/touch thread non-blocking even
    # under heavy Zink/Firefox GPU load and avoids Wayland lock-surface teardown crashes;
    # `QT_QPA_PLATFORMTHEME=` avoids loading GTK3 + 4 xdg-desktop-portal daemons inside QML).
    cat > "$ROOTFS/usr/lib/omamobile/shell-env.d/10-omamobile.conf" <<SHENV_EOF
PATH=/home/andy/.local/bin:/usr/local/bin:/usr/share/omarchy/bin:/usr/bin:/bin
LD_PRELOAD=/usr/local/lib/libandy_kgsl_egl.so
VK_ICD_FILENAMES=/usr/share/vulkan/icd.d/freedreno_icd.json
QSG_RHI_BACKEND=vulkan
QSG_RENDER_LOOP=threaded
QT_QPA_PLATFORMTHEME=
QS_DISABLE_CRASH_HANDLER=1
QS_DISABLE_DMABUF=1
NO_AT_BRIDGE=1
QT_LINUX_ACCESSIBILITY_ALWAYS_ON=0
QT_NO_XDG_DESKTOP_PORTAL=1
GIO_USE_VFS=local
GTK_USE_PORTAL=0
MALLOC_ARENA_MAX=2
MALLOC_MMAP_THRESHOLD_=131072
MALLOC_TRIM_THRESHOLD_=131072
SHENV_EOF
elif [[ ( -c /dev/kgsl-3d0 || -f /system_ext/etc/andy/virtio_icd.aarch64.json ) && ( -f "$ROOTFS/usr/share/vulkan/icd.d/virtio_icd.aarch64.json" || -f /system_ext/etc/andy/virtio_icd.aarch64.json ) ]]; then
    cat > "$ROOTFS/usr/lib/omamobile/shell-env.d/10-omamobile.conf" <<SHENV_EOF
PATH=/home/andy/.local/bin:/usr/local/bin:/usr/share/omarchy/bin:/usr/bin:/bin
LD_PRELOAD=
VK_ICD_FILENAMES=/usr/share/vulkan/icd.d/virtio_icd.aarch64.json
NODEVICE_SELECT=1
VK_LOADER_LAYERS_DISABLE=~implicit~
VN_DEBUG=vtest
VTEST_SOCKET_NAME=/run/user/${TARGET_UID}/venus.sock
QSG_RHI_BACKEND=vulkan
QSG_RENDER_LOOP=threaded
QV4_FORCE_INTERPRETER=1
QT_QPA_PLATFORMTHEME=
QS_DISABLE_CRASH_HANDLER=1
QS_DISABLE_DMABUF=1
NO_AT_BRIDGE=1
QT_LINUX_ACCESSIBILITY_ALWAYS_ON=0
QT_NO_XDG_DESKTOP_PORTAL=1
GIO_USE_VFS=local
GTK_USE_PORTAL=0
MALLOC_ARENA_MAX=2
MALLOC_MMAP_THRESHOLD_=131072
MALLOC_TRIM_THRESHOLD_=131072
SHENV_EOF
else
    cat > "$ROOTFS/usr/lib/omamobile/shell-env.d/10-omamobile.conf" <<'SHENV_EOF'
PATH=/home/andy/.local/bin:/usr/local/bin:/usr/share/omarchy/bin:/usr/bin:/bin
QSG_RHI_BACKEND=vulkan
QSG_RENDER_LOOP=threaded
QV4_FORCE_INTERPRETER=1
QT_QPA_PLATFORMTHEME=
QS_DISABLE_CRASH_HANDLER=1
QS_DISABLE_DMABUF=1
NO_AT_BRIDGE=1
QT_LINUX_ACCESSIBILITY_ALWAYS_ON=0
QT_NO_XDG_DESKTOP_PORTAL=1
GIO_USE_VFS=local
GTK_USE_PORTAL=0
MALLOC_ARENA_MAX=2
MALLOC_MMAP_THRESHOLD_=131072
MALLOC_TRIM_THRESHOLD_=131072
SHENV_EOF
fi
chmod 0644 "$ROOTFS/usr/lib/omamobile/shell-env.d/10-omamobile.conf"

# Optional per-device display mode override (`ANDY_DISPLAY_MODE`, e.g. "1080x2400@120")
# when `monitors.lua` loads after `device.lua`.
MON_LUA="$ROOTFS/home/andy/.config/hypr/monitors.lua"
if [[ -f "$MON_LUA" ]]; then
    if [[ -n "${ANDY_DISPLAY_MODE:-}" ]]; then
        sed -i -E "s/mode = \"(preferred|highrr)\"/mode = \"${ANDY_DISPLAY_MODE}\"/g; s/output = \"\"/output = \"WAYLAND-1\"/g" "$MON_LUA"
    else
        sed -i -E 's/output = ""/output = "WAYLAND-1"/g' "$MON_LUA"
    fi
    chown "$TARGET_UID:$TARGET_GID" "$MON_LUA" 2>/dev/null || true
fi

# 1. Install `omamobile` Hyprland device hook, optional per-device cutout/geometry files, and screen hook.
if [[ -f "$PROFILE_DIR/device.lua" ]]; then
    cp -f "$PROFILE_DIR/device.lua" "$ROOTFS/usr/share/omamobile/hypr/device.lua"
    chmod 0644 "$ROOTFS/usr/share/omamobile/hypr/device.lua"
fi
if [[ -n "$DEVICE_DIR" && -f "$DEVICE_DIR/display.lua" ]]; then
    cp -f "$DEVICE_DIR/display.lua" "$ROOTFS/etc/andy/display.lua"
    chmod 0644 "$ROOTFS/etc/andy/display.lua"
fi
if [[ -n "$DEVICE_DIR" && -f "$DEVICE_DIR/bar-cutout.json" ]]; then
    cp -f "$DEVICE_DIR/bar-cutout.json" "$ROOTFS/usr/share/omamobile/shell/bar-cutout.json"
    chmod 0644 "$ROOTFS/usr/share/omamobile/shell/bar-cutout.json"
fi
if [[ -n "$DEVICE_DIR" && -f "$DEVICE_DIR/shell.toml" && -d "$ROOTFS/home/andy" ]]; then
    mkdir -p "$ROOTFS/home/andy/.config/omarchy"
    cp -f "$DEVICE_DIR/shell.toml" "$ROOTFS/home/andy/.config/omarchy/shell.toml"
    chmod 0644 "$ROOTFS/home/andy/.config/omarchy/shell.toml"
    chown "$TARGET_UID:$TARGET_GID" "$ROOTFS/home/andy/.config" "$ROOTFS/home/andy/.config/omarchy" "$ROOTFS/home/andy/.config/omarchy/shell.toml" 2>/dev/null || true
fi
if [[ -f "$PROFILE_DIR/screen-hook.sh" ]]; then
    cp -f "$PROFILE_DIR/screen-hook.sh" "$ROOTFS/etc/andy/screen-hook.sh"
    chmod 0755 "$ROOTFS/etc/andy/screen-hook.sh"
fi
if [[ -f "$PROFILE_DIR/andy-autorotate.py" ]]; then
    cp -f "$PROFILE_DIR/andy-autorotate.py" "$ROOTFS/usr/local/bin/andy-autorotate.py"
    chmod 0755 "$ROOTFS/usr/local/bin/andy-autorotate.py"
    cat > "$ROOTFS/usr/local/bin/andy-apply-transform" <<'ROT_SET_EOF'
#!/bin/sh
# Apply display transform (0..3) and sync touch transform in Hyprland.
t="${1:-0}"
mon=$(hyprctl monitors -j 2>/dev/null | jq -r '.[0].name // empty')
[ -n "$mon" ] || exit 1
mode=$(hyprctl monitors -j 2>/dev/null | jq -r '.[0] | "\(.width)x\(.height)@\(.refreshRate | floor)"')
scale=$(hyprctl monitors -j 2>/dev/null | jq -r '.[0].scale // "auto"')
hyprctl --batch "keyword monitor ${mon},${mode},0x0,${scale},transform,${t} ; keyword input:touchdevice:transform ${t}" >/dev/null 2>&1
ROT_SET_EOF
    chmod 0755 "$ROOTFS/usr/local/bin/andy-apply-transform"
    cat > "$ROOTFS/usr/local/bin/andy-is-locked" <<'ROT_LCK_EOF'
#!/bin/sh
omarchy-shell lock isLocked 2>/dev/null || echo false
ROT_LCK_EOF
    chmod 0755 "$ROOTFS/usr/local/bin/andy-is-locked"
    cat > "$ROOTFS/usr/local/bin/andy-autorotate" <<'ROT_EOF'
#!/bin/sh
# andy-autorotate-rust-v1: zero-Python event-driven orientation daemon (~2.8 MiB RSS vs ~20.5 MiB Python+dbus-monitor+inotifywait)
if [ $# -eq 0 ] && command -v andy >/dev/null 2>&1; then
    state_dir="${XDG_STATE_HOME:-$HOME/.local/state}"
    rdir="${XDG_RUNTIME_DIR:-/tmp}"
    sock=""
    if [ -n "${HYPRLAND_INSTANCE_SIGNATURE:-}" ]; then
        sock="$rdir/hypr/$HYPRLAND_INSTANCE_SIGNATURE/.socket2.sock"
    fi
    if [ -n "$sock" ]; then
        exec andy orient-daemon \
            --lock-file "$state_dir/omamobile/rotation-lock" \
            --hint-dir "$rdir/andy-orient" \
            --window-socket "$sock" \
            --set-cmd /usr/local/bin/andy-apply-transform \
            --is-locked-cmd /usr/local/bin/andy-is-locked
    else
        exec andy orient-daemon \
            --lock-file "$state_dir/omamobile/rotation-lock" \
            --hint-dir "$rdir/andy-orient" \
            --set-cmd /usr/local/bin/andy-apply-transform \
            --is-locked-cmd /usr/local/bin/andy-is-locked
    fi
fi
exec /usr/local/bin/andy-autorotate.py "$@"
ROT_EOF
    chmod 0755 "$ROOTFS/usr/local/bin/andy-autorotate"
fi
if [[ -f "$PROFILE_DIR/omamobile_varlink.py" ]]; then
    install -m 0644 "$PROFILE_DIR/omamobile_varlink.py" "$ROOTFS/usr/lib/omamobile/omamobile_varlink.py"
fi
if [[ -f "$PROFILE_DIR/andy-omamobile-autoconfig.py" ]]; then
    cp -f "$PROFILE_DIR/andy-omamobile-autoconfig.py" "$ROOTFS/usr/local/bin/andy-omamobile-autoconfig"
    chmod 0755 "$ROOTFS/usr/local/bin/andy-omamobile-autoconfig"
fi
rm -f "$ROOTFS/usr/local/bin/andy-camera" "$ROOTFS/usr/local/bin/omacam"

# 2. Wire vanilla `omamobile-shell` PAM service (`omarchy-lock-password`) to generic `pam_andy.so`.
if ! grep -q "pam_andy.so" "$ROOTFS/etc/pam.d/omarchy-lock-password" 2>/dev/null; then
    cat > "$ROOTFS/etc/pam.d/omarchy-lock-password" <<'PAM_EOF'
#%PAM-1.0
auth       required    pam_andy.so
account    required    pam_permit.so
PAM_EOF
    chmod 0644 "$ROOTFS/etc/pam.d/omarchy-lock-password"
fi

# 2b. Purge any stale desktop Chromium web-app warning toast from notification state early on boot.
NOTIF_DIR="$ROOTFS/home/andy/.local/state/omarchy/notifications"
for njson in "$NOTIF_DIR/live.json" "$NOTIF_DIR/history.json"; do
    if [[ -f "$njson" ]] && grep -q "Chromium-based browser" "$njson" 2>/dev/null; then
        printf '[]\n' > "$njson"
        chown "$TARGET_UID:$TARGET_GID" "$njson" 2>/dev/null || true
    fi
done
if [[ -d "$NOTIF_DIR" ]]; then
    for nf in "$NOTIF_DIR"/*.json "$NOTIF_DIR"/history/*.json; do
        [[ -f "$nf" && "${nf##*/}" != "history.json" && "${nf##*/}" != "live.json" ]] || continue
        if grep -q "Chromium-based browser" "$nf" 2>/dev/null; then
            rm -f "$nf"
        fi
    done
fi

# 3. Guard desktop DPMS blanking (`omarchy-brightness-display` & `lock/Service.qml`) when Android
#    PowerManager + `andy-supervisor` own physical OLED power (`ANDY_RUNTIME_DIR`).
BRIGHT_BIN="$ROOTFS/usr/share/omarchy/bin/omarchy-brightness-display"
if [[ -f "$BRIGHT_BIN" ]] && ! grep -q "ANDY_RUNTIME_DIR" "$BRIGHT_BIN"; then
    python3 - "$BRIGHT_BIN" <<'PY' 2>/dev/null || sed -i 's/^if \[\[ \$step == "off" \]\]; then$/if [[ $step == "off" ]]; then\n  [[ -n "${ANDY_RUNTIME_DIR:-}" ]] \&\& exit 0/' "$BRIGHT_BIN"
import pathlib, sys
p = pathlib.Path(sys.argv[1])
t = p.read_text()
needle = 'if [[ $step == "off" ]]; then\n'
if needle in t and "ANDY_RUNTIME_DIR" not in t:
    p.write_text(t.replace(needle, needle + '  [[ -n "${ANDY_RUNTIME_DIR:-}" ]] && exit 0\n', 1))
PY
    chmod 0755 "$BRIGHT_BIN"
fi

LOCK_SVC="$ROOTFS/usr/share/omarchy/shell/plugins/lock/Service.qml"
if [[ -f "$LOCK_SVC" ]] && ! grep -q "ANDY_RUNTIME_DIR" "$LOCK_SVC"; then
    sed -i 's/^  function runBlank() {$/  function runBlank() {\n    if (Quickshell.env("ANDY_RUNTIME_DIR") !== "") return/' "$LOCK_SVC"
    chmod 0644 "$LOCK_SVC"
fi

# 3b. Neutralize quickshell 0.3.2 IdleMonitor.enabled 50ms pulse (`idleRearming`) null-pointer dereference,
#     avoid transient startup PanelWindow/VkSwapchainKHR creation+teardown (`bootIntro`, desktop `defaultBarLoader`
#     before `omamobile.bar` binds), and prevent desktop `omarchy.dock` from overlapping `omamobile-dock`.
IDLE_SVC="$ROOTFS/usr/share/omarchy/shell/plugins/services/idle/Service.qml"
if [[ -f "$IDLE_SVC" ]] && grep -q "!root\.idleRearming" "$IDLE_SVC"; then
    sed -i \
        -e 's/ && !root\.idleRearming//' \
        -e 's/onFirstIdleTimeoutSecondsChanged: { idleRearming = true; idleRearmTimer\.restart() }/onFirstIdleTimeoutSecondsChanged: {}/' \
        "$IDLE_SVC"
    chmod 0644 "$IDLE_SVC"
fi

SHELL_QML="$ROOTFS/usr/share/omarchy/shell/shell.qml"
if [[ -f "$SHELL_QML" ]]; then
    sed -i \
        -e 's/property BackgroundIntro bootIntro: BackgroundIntro { host: shell }/property var bootIntro: QtObject { property bool active: false }/' \
        -e 's/active: shell\.activeBarId === shell\.defaultBarId$/active: shell.activeBarId === shell.defaultBarId \&\& (shell.selectedBarId === shell.defaultBarId || shell.failedBarId !== "")/' \
        "$SHELL_QML"
    chmod 0644 "$SHELL_QML"
fi

# 3c. Use hardware GPU SDF Rectangle borders (`usesOverlayBorder: false`) instead of QtQuick.Shapes
#     Loop-Blinn `Shape.CurveRenderer` (`BorderOverlay.qml` / `Background.qml`), which triggers an
#     in-kernel KGSL `SIGKILL` on Qualcomm GKI 5.10 multi-surface Vulkan clients.
BORDER_SURF="$ROOTFS/usr/share/omarchy/shell/Ui/BorderSurface.qml"
BORDER_OVL="$ROOTFS/usr/share/omarchy/shell/Ui/BorderOverlay.qml"
if [[ -f "$BORDER_SURF" ]] && grep -q "Border\.needsOverlay" "$BORDER_SURF"; then
    cat > "$BORDER_SURF" <<'BS_EOF'
import QtQuick
import qs.Commons

Rectangle {
  id: root

  property var borderSpec: Border.none()
  property real padding: 0
  property real topPadding: padding
  property real rightPadding: padding
  property real bottomPadding: padding
  property real leftPadding: padding

  readonly property real borderTop: Border.top(borderSpec)
  readonly property real borderRight: Border.right(borderSpec)
  readonly property real borderBottom: Border.bottom(borderSpec)
  readonly property real borderLeft: Border.left(borderSpec)
  readonly property real contentTopInset: borderTop + topPadding
  readonly property real contentRightInset: borderRight + rightPadding
  readonly property real contentBottomInset: borderBottom + bottomPadding
  readonly property real contentLeftInset: borderLeft + leftPadding
  readonly property bool usesOverlayBorder: false

  border.color: Border.color(borderSpec)
  border.width: Math.max(borderTop, borderRight, borderBottom, borderLeft)
}
BS_EOF
    chmod 0644 "$BORDER_SURF"
    if [[ -f "$BORDER_OVL" ]]; then
        cat > "$BORDER_OVL" <<'BO_EOF'
import QtQuick
import qs.Commons

Item {
  property var borderSpec: Border.none()
  property real radius: 0
}
BO_EOF
        chmod 0644 "$BORDER_OVL"
    fi
    rm -rf "$ROOTFS/home/andy/.cache/quickshell" "$ROOTFS/home/andy/.cache/qmlcache" 2>/dev/null || true
fi

if [[ -d "$ROOTFS/usr/share/omarchy/shell" ]]; then
    while IFS= read -r qf; do
        [[ -n "$qf" ]] || continue
        sed -i 's/Shape\.CurveRenderer/Shape.GeometryRenderer/g' "$qf"
        rm -rf "$ROOTFS/home/andy/.cache/quickshell" "$ROOTFS/home/andy/.cache/qmlcache" 2>/dev/null || true
    done < <(grep -rl 'Shape\.CurveRenderer' "$ROOTFS/usr/share/omarchy/shell" --include='*.qml' 2>/dev/null || true)
fi

SHELL_JSON="$ROOTFS/home/andy/.config/omarchy/shell.json"
if [[ -f "$SHELL_JSON" ]] && { ! grep -q '"omarchy\.dev-gallery"' "$SHELL_JSON" || grep -q '"omarchy\.menu"' "$SHELL_JSON"; }; then
    python3 - "$SHELL_JSON" "$ROOTFS" <<'PY' 2>/dev/null || true
import glob, json, os, pathlib, sys
p = pathlib.Path(sys.argv[1])
rootfs = sys.argv[2]
data = json.loads(p.read_text())
all_ids = []
for pat in [
    os.path.join(rootfs, "usr/share/omarchy/shell/plugins/*/manifest.json"),
    os.path.join(rootfs, "usr/share/omarchy/shell/plugins/*/*/manifest.json"),
    os.path.join(rootfs, "usr/share/omamobile/shell/plugins/*/manifest.json"),
    os.path.join(rootfs, "home/andy/.config/omarchy/plugins/*/manifest.json"),
]:
    for mp in sorted(glob.glob(pat)):
        try:
            pid = json.loads(pathlib.Path(mp).read_text()).get("id")
            if pid and pid not in all_ids:
                all_ids.append(pid)
        except Exception:
            pass
keep_mobile = {x for x in all_ids if x.startswith("omamobile.")} | {
    "omarchy.background", "omarchy.lock", "omarchy.notifications", "omarchy.osd",
    "omarchy.battery", "omarchy.idle", "omarchy.nightlight", "omarchy.media",
    "omarchy.menu",
}
dp = set(data.get("disabledPlugins", []))
dp.discard("omarchy.menu")
for x in all_ids:
    if x not in keep_mobile:
        dp.add(x)
for x in ("omarchy.remote-session", "omarchy.dock", "omarchy.dev-gallery", "omarchy.bar"):
    dp.add(x)
data["disabledPlugins"] = sorted(dp)
p.write_text(json.dumps(data, indent=2) + "\n")
PY
    chown "$TARGET_UID:$TARGET_GID" "$SHELL_JSON" 2>/dev/null || true
fi

# Mark desktop systemd/nm-online first-run complete in zero-systemd `andy` containers so
# desktop-only `systemctl --user` failure does not re-trigger `Setup Wi-Fi` / `Setup Git` toasts every boot.
if [[ -d "$ROOTFS/home/andy" && ! -f "$ROOTFS/home/andy/.local/state/omarchy/done/first-run-user" ]]; then
    rm -f "$ROOTFS/home/andy/.local/state/omarchy/notifications"/*.json 2>/dev/null || true
    mkdir -p "$ROOTFS/home/andy/.local/state/omarchy/done"
    touch "$ROOTFS/home/andy/.local/state/omarchy/done/first-run-user"
    chown -R "$TARGET_UID:$TARGET_GID" "$ROOTFS/home/andy/.local/state/omarchy" 2>/dev/null || true
fi

# 4. Keep Glance wallpaper razor-sharp at native resolution, add a theme-matched translucent
#    backdrop behind the Glance clock/date header so time is always legible over bright wallpapers,
#    and smoothly crossfade (`opacity: root.pinOpacity`) to a native full-resolution GPU blur behind the PIN pad.
LOCK_VIEW="$ROOTFS/usr/share/omarchy/shell/plugins/lock/LockView.qml"
if [[ -f "$LOCK_VIEW" ]]; then
    if ! grep -q "opacity: root.pinOpacity" "$LOCK_VIEW"; then
        sed -i '/blurMax: 32/{N;s/blurMax: 32\n *blurMultiplier: 1\.0/opacity: root.pinOpacity\n      blurMax: 64\n      blurMultiplier: 1.0/}' "$LOCK_VIEW" || true
        sed -i '/blurMax: 128/{N;s/blurMax: 128\n *blurMultiplier: 1\.25/opacity: root.pinOpacity\n      blurMax: 64\n      blurMultiplier: 1.0/}' "$LOCK_VIEW" || true
    fi
    sed -i \
        -e '/^ *layer\.enabled: true$/d' \
        -e '/^ *layer\.smooth: true$/d' \
        -e '/^ *layer\.textureSize: Qt\.size(/d' \
        -e 's/blurMax: 48/blurMax: 64/' \
        "$LOCK_VIEW" || true
    chmod 0644 "$LOCK_VIEW"
fi

LOCK_GLANCE="$ROOTFS/usr/share/omarchy/shell/plugins/lock/LockGlance.qml"
if [[ -f "$LOCK_GLANCE" ]] && ! grep -q "andy-glance-clock-scrim-v1" "$LOCK_GLANCE"; then
    python3 - "$LOCK_GLANCE" <<'PY' 2>/dev/null || true
import pathlib, sys
p = pathlib.Path(sys.argv[1])
t = p.read_text()
anchor = '        id: header\n        anchors.horizontalCenter: parent.horizontalCenter'
scrim = '''        Rectangle {
          // andy-glance-clock-scrim-v1: subtle theme-matched card behind lockscreen clock/date
          anchors.centerIn: header
          width: header.width + Style.space(28)
          height: header.height + Style.space(24)
          radius: Style.cornerRadius
          color: Util.alpha(Commons.Color.background, 0.62)
          border.width: 1
          border.color: Util.alpha(Commons.Color.lock.text, 0.18)
          visible: header.visible
        }

'''
idx = t.find(anchor)
if idx > 0:
    col_start = t.rfind("Column {", 0, idx)
    if col_start > 0:
        line_start = t.rfind("\n", 0, col_start) + 1
        p.write_text(t[:line_start] + scrim + t[line_start:])
PY
    rm -rf "$ROOTFS/home/andy/.cache/quickshell" "$ROOTFS/home/andy/.cache/qmlcache" 2>/dev/null || true
    chmod 0644 "$LOCK_GLANCE"
fi

# 4c. Universal native-quality notification routing for BOTH Lockscreen (`LockGlance.qml`)
#     and Notification Shade (`QuickSettings.qml`):
#     1) `notifications/Service.qml` exposes `activateKey(key)` over `IpcRegistry` so tapping
#        a live notification (e.g. `omatel-agent` Missed Call / SMS or Android `andyd`) runs its
#        exact Freedesktop `ActionInvoked("default")` / `omarchy-exec-argv` and dismisses it.
#     2) `/usr/local/bin/omamobile-open-notification` resolves history notifications (when the
#        live D-Bus sender is gone) by focusing or launching the target `omamobile`, Linux, or
#        Android (`andy-android-*.desktop`) app cleanly.
#     3) `LockGlance.js` / `LockGlance.qml` / `lock/Service.qml` parse JSON-string `execArgv`
#        properly (Omarchy 4.5 stores `execArgv` as a JSON string, not a JS array), slide straight
#        to the PIN keypad, and route immediately upon unlock.
cat > "$ROOTFS/usr/local/bin/omamobile-open-notification" <<'NOTIF_OPEN_EOF'
#!/usr/bin/env bash
# Focus or launch the target app for a notification (omamobile native, Linux, or Android).
set -u
APP="${1:-}"
SUMMARY="${2:-}"
[[ -n "$APP" ]] || exit 0

app_lc="${APP,,}"
app_clean="${APP% \[Android\]}"
app_clean_lc="${app_clean,,}"

launch_id() {
    local id="$1"
    if [[ -x /usr/bin/omamobile-launch ]]; then
        exec /usr/bin/omamobile-launch app "$id"
    fi
    exec gtk-launch "$id"
}

# 1. Direct native telephony / core omamobile apps (exact upstream .desktop IDs)
case "$app_clean_lc" in
    phone|omaphone|org.omamobile.phone|calls|call)
        launch_id "org.omamobile.Phone"
        ;;
    messages|omamessages|org.omamobile.messages|sms|omatel|omatel-agent)
        launch_id "org.omamobile.Messages"
        ;;
    contacts|org.omamobile.contacts)
        launch_id "org.omamobile.Contacts"
        ;;
    camera|omacam|org.omamobile.camera)
        launch_id "omacam"
        ;;
    settings|omamobile-settings|org.omamobile.settings)
        launch_id "org.omamobile.Settings"
        ;;
    "mozilla firefox"|firefox|org.mozilla.firefox)
        app_clean="firefox"
        app_clean_lc="firefox"
        ;;
esac

# 2. If a matching window is already open in Hyprland, focus it immediately
if command -v hyprctl >/dev/null 2>&1 && command -v omarchy-hyprland-focus-app >/dev/null 2>&1; then
    if hyprctl clients 2>/dev/null | grep -qiF "$app_clean"; then
        omarchy-hyprland-focus-app "$app_clean" && exit 0
    fi
fi

# 3. Resolve a .desktop entry by exact ID, Name=, or StartupWMClass= and launch via omamobile-launch
for dir in "$HOME/.local/share/applications" /usr/local/share/applications /usr/share/applications; do
    [[ -d "$dir" ]] || continue
    if [[ -f "$dir/$app_clean.desktop" ]]; then
        launch_id "$app_clean"
    fi
    if [[ -f "$dir/$app_clean_lc.desktop" ]]; then
        launch_id "$app_clean_lc"
    fi
    if [[ -f "$dir/andy-android-$app_clean.desktop" ]]; then
        launch_id "andy-android-$app_clean"
    fi
done

for dir in "$HOME/.local/share/applications" /usr/local/share/applications /usr/share/applications; do
    [[ -d "$dir" ]] || continue
    for f in "$dir"/*.desktop; do
        [[ -f "$f" ]] || continue
        name_line=$(grep -m1 '^Name=' "$f" 2>/dev/null | cut -d= -f2- || true)
        wm_line=$(grep -m1 '^StartupWMClass=' "$f" 2>/dev/null | cut -d= -f2- || true)
        if [[ "${name_line,,}" == "$app_clean_lc" || "${name_line,,}" == "$app_lc" || "${wm_line,,}" == "$app_clean_lc" ]]; then
            base="$(basename "$f" .desktop)"
            launch_id "$base"
        fi
    done
done

# 4. Last resort: omarchy-hyprland-focus-app
if command -v omarchy-hyprland-focus-app >/dev/null 2>&1; then
    exec omarchy-hyprland-focus-app "$app_clean"
fi
NOTIF_OPEN_EOF
chmod 0755 "$ROOTFS/usr/local/bin/omamobile-open-notification"

# Ensure x-scheme-handler/tel and x-scheme-handler/sms default to omaphone / omamessages
# so Android Telecom/SMS backend notifications also route natively to omamobile apps.
MIMEAPPS="$ROOTFS/home/andy/.config/mimeapps.list"
mkdir -p "$(dirname "$MIMEAPPS")"
if [[ ! -f "$MIMEAPPS" ]] || ! grep -q "x-scheme-handler/tel=org.omamobile.Phone.desktop" "$MIMEAPPS" 2>/dev/null; then
    python3 - "$MIMEAPPS" <<'PY' 2>/dev/null || true
import configparser, pathlib, sys
p = pathlib.Path(sys.argv[1])
cp = configparser.RawConfigParser()
cp.optionxform = str
if p.exists():
    cp.read(p)
if not cp.has_section("Default Applications"):
    cp.add_section("Default Applications")
cp.set("Default Applications", "x-scheme-handler/tel", "org.omamobile.Phone.desktop")
cp.set("Default Applications", "x-scheme-handler/sms", "org.omamobile.Messages.desktop")
with p.open("w") as f:
    cp.write(f, space_around_delimiters=False)
PY
    chown 1000:1000 "$MIMEAPPS" 2>/dev/null || true
fi

NOTIF_SVC="$ROOTFS/usr/share/omarchy/shell/plugins/notifications/Service.qml"
if [[ -f "$NOTIF_SVC" ]] && ! grep -q "andy-notif-activate-key-v1" "$NOTIF_SVC"; then
    python3 - "$NOTIF_SVC" <<'PY' 2>/dev/null || true
import pathlib, sys
p = pathlib.Path(sys.argv[1])
t = p.read_text()
anchor = """    function invokeLast(): string {
      var key = service.newestLive()
      if (!key) return "none"
      service.activate(key, true)
      return "ok"
    }"""
add = anchor + """

    // andy-notif-activate-key-v1
    function activateKey(key: string): string {
      var k = String(key || "").replace(/\\.json$/, "")
      if (!k || service.rowIndexFor(k) < 0) return "miss"
      service.activate(k, true)
      return "ok"
    }"""
if anchor in t:
    p.write_text(t.replace(anchor, add, 1))
PY
    rm -rf "$ROOTFS/home/andy/.cache/quickshell" "$ROOTFS/home/andy/.cache/qmlcache" 2>/dev/null || true
    chmod 0644 "$NOTIF_SVC"
fi

LOCK_DIR="$ROOTFS/usr/share/omarchy/shell/plugins/lock"
if [[ -f "$LOCK_DIR/LockGlance.js" && -f "$LOCK_DIR/LockGlance.qml" && -f "$LOCK_DIR/LockView.qml" && -f "$LOCK_DIR/Service.qml" ]] \
   && (! grep -q "andy-lock-notif-open-v3" "$LOCK_DIR/Service.qml" || ! grep -q "andy-lock-media-and-back-v1" "$LOCK_DIR/LockGlance.qml"); then
    python3 - "$LOCK_DIR" <<'PY' 2>/dev/null || true
import pathlib, sys
d = pathlib.Path(sys.argv[1])

# 1) LockGlance.js: preserve key, parsed execArgv (JSON string or array), rawApp, and summary
p_js = d / "LockGlance.js"
t_js = p_js.read_text()
new_fields = (
    '      file: NotificationLogic.popupFileName(e),\n'
    '      key: String(e.key || ""),\n'
    '      execArgv: (function(v) { if (Array.isArray(v) && v.length > 0) return v; '
    'if (typeof v === "string" && v.trim().charAt(0) === "[") { try { var a = JSON.parse(v); '
    'if (Array.isArray(a) && a.length > 0) return a } catch (_e) {} } return null })(e.execArgv),\n'
    '      rawApp: String(e.app || ""),\n'
    '      rawSummary: String(e.summary || "")\n'
    '    })'
)
old_js_v1 = (
    '      file: NotificationLogic.popupFileName(e),\n'
    '      execArgv: Array.isArray(e.execArgv) && e.execArgv.length > 0 ? e.execArgv : null,\n'
    '      rawApp: String(e.app || "")\n'
    '    })'
)
old_js_orig = '      file: NotificationLogic.popupFileName(e)\n    })'
if old_js_v1 in t_js:
    p_js.write_text(t_js.replace(old_js_v1, new_fields, 1))
elif old_js_orig in t_js:
    p_js.write_text(t_js.replace(old_js_orig, new_fields, 1))

# 2) LockView.qml: expose pendingNotifRequested(var req) signal
p_lv = d / "LockView.qml"
t_lv = p_lv.read_text()
if "signal pendingNotifRequested" not in t_lv:
    anchor_lv = "  signal wakeRequested()"
    if anchor_lv in t_lv:
        p_lv.write_text(t_lv.replace(anchor_lv, anchor_lv + "\n  signal pendingNotifRequested(var argv)", 1))

# 3) LockGlance.qml: tap on card queues full notification descriptor and slides to PIN keypad
p_lg = d / "LockGlance.qml"
t_lg = p_lg.read_text()
new_fn = """  function openCardAfterUnlock(data) {
    var req = null
    if (data) {
      req = {
        key: String(data.key || data.file || ""),
        argv: Array.isArray(data.execArgv) && data.execArgv.length > 0 ? data.execArgv : null,
        app: String(data.rawApp || data.app || ""),
        summary: String(data.rawSummary || data.summary || "")
      }
    }
    if (lock && typeof lock.pendingNotifRequested === "function") lock.pendingNotifRequested(req)
    reveal()
  }"""
old_fn_v1 = """  function openCardAfterUnlock(data) {
    var argv = null
    if (data && Array.isArray(data.execArgv) && data.execArgv.length > 0) {
      argv = data.execArgv
    } else if (data && (data.rawApp || data.app)) {
      argv = ["omarchy-hyprland-focus-app", String(data.rawApp || data.app)]
    }
    if (lock && typeof lock.pendingNotifRequested === "function") lock.pendingNotifRequested(argv)
    reveal()
  }"""
if old_fn_v1 in t_lg:
    t_lg = t_lg.replace(old_fn_v1, new_fn, 1)
elif "function openCardAfterUnlock" not in t_lg:
    t_lg = t_lg.replace(
        "    expanded = ({})\n",
        "    expanded = ({})\n    if (lock && typeof lock.pendingNotifRequested === \"function\") lock.pendingNotifRequested(null)\n",
        1,
    )
    t_lg = t_lg.replace("  function toggleCard(file) {", new_fn + "\n\n  function toggleCard(file) {", 1)
    t_lg = t_lg.replace("onCardClicked: glance.toggleCard(modelData.file)", "onCardClicked: glance.openCardAfterUnlock(modelData)")
    t_lg = t_lg.replace("if (card) glance.toggleCard(card.modelData.file)", "if (card) glance.openCardAfterUnlock(card.modelData)")
# 3b) LockGlance.qml: tapping media card (outside transport buttons) queues app open & slides to PIN keypad;
#     edge back-swipe from left or right edge while on PIN keypad slides cleanly back to lockscreen glance.
if "andy-lock-media-and-back-v1" not in t_lg:
    media_tap_anchor = """          var control = glanceMedia.visible ? glanceMedia.buttonAt(swipe, mouse.x, mouse.y) : null
          if (control) {
            glanceMedia.run(control.action)
            return
          }"""
    media_tap_repl = """          // andy-lock-media-and-back-v1
          var control = glanceMedia.visible ? glanceMedia.buttonAt(swipe, mouse.x, mouse.y) : null
          if (control) {
            glanceMedia.run(control.action)
            return
          }
          if (glanceMedia.visible && glanceMedia.player) {
            var mp = swipe.mapToItem(glanceMedia, mouse.x, mouse.y)
            if (mp.x >= 0 && mp.x <= glanceMedia.width && mp.y >= 0 && mp.y <= glanceMedia.height) {
              var _p = glanceMedia.player
              var _mApp = String(_p.desktopEntry || _p.identity || "").trim()
              if (!_mApp && _p.dbusName) {
                _mApp = String(_p.dbusName).replace(/^org\\.mpris\\.MediaPlayer2\\./, "").replace(/\\.instance[0-9_]+$/, "")
              }
              if (_mApp) {
                glance.openCardAfterUnlock({ app: _mApp, summary: String(_p.trackTitle || "") })
                return
              }
            }
          }"""
    if media_tap_anchor in t_lg:
        t_lg = t_lg.replace(media_tap_anchor, media_tap_repl, 1)
    edge_back_qml = """
  // Edge back-swipe from left or right screen edge on the PIN keypad returns to lockscreen glance.
  Repeater {
    model: [true, false]
    delegate: MouseArea {
      required property bool modelData
      readonly property bool isLeft: modelData
      anchors.top: parent.top
      anchors.bottom: parent.bottom
      anchors.left: isLeft ? parent.left : undefined
      anchors.right: isLeft ? undefined : parent.right
      width: Style.space(28)
      z: 20
      visible: glance.active && !glance.shown && glance.lock && !glance.lock.authenticatingPassword
      property real sx: 0
      property real sy: 0
      property double st: 0
      onPressed: function(m) { sx = m.x; sy = m.y; st = Date.now(); if (glance.lock) glance.lock.wakeRequested() }
      onReleased: function(m) {
        var dx = m.x - sx
        var dy = m.y - sy
        var inward = isLeft ? dx : -dx
        var quick = (Date.now() - st) < 350 && inward > Style.space(18)
        if ((inward > Style.space(34) || quick) && Math.abs(dx) > Math.abs(dy)) {
          glance.show()
        }
      }
    }
  }
"""
    if t_lg.rstrip().endswith("}"):
        idx = t_lg.rfind("}")
        t_lg = t_lg[:idx] + edge_back_qml + "}\n"
p_lg.write_text(t_lg)

# 4) Service.qml: store pendingNotifArgv and route natively right after sessionLock.locked = false
p_sv = d / "Service.qml"
t_sv = p_sv.read_text()
if "andy-lock-notif-open-v3" not in t_sv:
    if "andy-lock-notif-open-v2" in t_sv:
        t_sv = t_sv.replace("// andy-lock-notif-open-v2", "// andy-lock-notif-open-v3", 1)
    elif "andy-lock-notif-open-v1" in t_sv:
        t_sv = t_sv.replace("// andy-lock-notif-open-v1", "// andy-lock-notif-open-v3", 1)
    else:
        t_sv = t_sv.replace(
            "  property int backgroundVersion: 0",
            "  // andy-lock-notif-open-v3\n  property int backgroundVersion: 0\n  property var pendingNotifArgv: null",
            1,
        )
        t_sv = t_sv.replace(
            "        keypad: root.keypad",
            "        keypad: root.keypad\n        onPendingNotifRequested: function(argv) { root.pendingNotifArgv = argv }",
            1,
        )
    dispatch_v3 = (
        '    sessionLock.locked = false\n'
        '    logEvent("unlocked")\n'
        '    var _req = root.pendingNotifArgv\n'
        '    root.pendingNotifArgv = null\n'
        '    if (_req) {\n'
        '      var _done = false\n'
        '      var _k = typeof _req === "object" && !Array.isArray(_req) ? String(_req.key || "") : ""\n'
        '      if (_k) {\n'
        '        var _ar = Commons.IpcRegistry.call("notifications", "activateKey", [_k])\n'
        '        _done = !!(_ar && _ar.ran && String(_ar.output || "").trim() === "ok")\n'
        '      }\n'
        '      var _app = typeof _req === "object" && !Array.isArray(_req) ? String(_req.app || "") : ""\n'
        '      var _sum = typeof _req === "object" && !Array.isArray(_req) ? String(_req.summary || "") : ""\n'
        '      var _argv = Array.isArray(_req) ? _req : (_req.argv && Array.isArray(_req.argv) ? _req.argv : null)\n'
        '      var _isTel = /^(messages|omamessages|sms|phone|omaphone|calls?|omatel)/i.test(_app)\n'
        '      if (!_done || _isTel) {\n'
        '        if (_argv && _argv.length > 0 && !_isTel) Quickshell.execDetached(_argv)\n'
        '        else if (_app) Quickshell.execDetached(["sh", "-c", "sleep 0.15; exec /usr/local/bin/omamobile-open-notification \\"$1\\" \\"$2\\"", "_", _app, _sum])\n'
        '      }\n'
        '    }'
    )
    old_dispatch_v2 = (
        '    sessionLock.locked = false\n'
        '    logEvent("unlocked")\n'
        '    var _req = root.pendingNotifArgv\n'
        '    root.pendingNotifArgv = null\n'
        '    if (_req) {\n'
        '      var _done = false\n'
        '      var _k = typeof _req === "object" && !Array.isArray(_req) ? String(_req.key || "") : ""\n'
        '      if (_k) {\n'
        '        var _ar = Commons.IpcRegistry.call("notifications", "activateKey", [_k])\n'
        '        _done = !!(_ar && _ar.ran && String(_ar.output || "").trim() === "ok")\n'
        '      }\n'
        '      if (!_done) {\n'
        '        var _argv = Array.isArray(_req) ? _req : (_req.argv && Array.isArray(_req.argv) ? _req.argv : null)\n'
        '        if (_argv && _argv.length > 0) Quickshell.execDetached(_argv)\n'
        '        else if (_req.app) Quickshell.execDetached(["/usr/local/bin/omamobile-open-notification", String(_req.app), String(_req.summary || "")])\n'
        '      }\n'
        '    }'
    )
    old_dispatch_v1 = (
        '    sessionLock.locked = false\n'
        '    logEvent("unlocked")\n'
        '    var _openArgv = root.pendingNotifArgv\n'
        '    root.pendingNotifArgv = null\n'
        '    if (Array.isArray(_openArgv) && _openArgv.length > 0) Quickshell.execDetached(_openArgv)'
    )
    old_dispatch_orig = '    sessionLock.locked = false\n    logEvent("unlocked")'
    if old_dispatch_v2 in t_sv:
        t_sv = t_sv.replace(old_dispatch_v2, dispatch_v3, 1)
    elif old_dispatch_v1 in t_sv:
        t_sv = t_sv.replace(old_dispatch_v1, dispatch_v3, 1)
    elif old_dispatch_orig in t_sv:
        t_sv = t_sv.replace(old_dispatch_orig, dispatch_v3, 1)
    p_sv.write_text(t_sv)
PY
    rm -rf "$ROOTFS/home/andy/.cache/quickshell" "$ROOTFS/home/andy/.cache/qmlcache" 2>/dev/null || true
    chmod 0644 "$LOCK_DIR/LockGlance.js" "$LOCK_DIR/LockGlance.qml" "$LOCK_DIR/LockView.qml" "$LOCK_DIR/Service.qml"
fi

# 4b. Ensure container `systemd-cat` shim mirrors logs to ~/Phone/Download/ when `.andy-debug-log` is present.
cat > "$ROOTFS/usr/local/bin/systemd-cat" <<'SYSCAT_EOF'
#!/usr/bin/env bash
if [[ -S /run/systemd/journal/stdout && -x /usr/bin/systemd-cat ]]; then
    exec /usr/bin/systemd-cat "$@"
fi
tag="systemd-cat"
while [[ $# -gt 0 ]]; do
    case "$1" in
        -t) tag="${2:-systemd-cat}"; shift 2 ;;
        -t*) tag="${1#-t}"; shift ;;
        --identifier=*) tag="${1#*=}"; shift ;;
        --identifier) tag="${2:-systemd-cat}"; shift 2 ;;
        -p|--priority|--stderr-priority) shift 2 ;;
        -p*|--priority=*|--stderr-priority=*|--level-prefix=*) shift ;;
        --) shift; break ;;
        -*) shift ;;
        *) break ;;
    esac
done
log_dir="${XDG_STATE_HOME:-${HOME:-/tmp}/.local/state}/andy"
mkdir -p "$log_dir" 2>/dev/null || log_dir="/tmp"
log_file="$log_dir/${tag}.log"
if [[ -f "${HOME:-/home/andy}/Phone/Download/.andy-debug-log" ]]; then
    log_file="${HOME:-/home/andy}/Phone/Download/andy-${tag}.log"
fi
if [[ "$tag" == "omarchy-startup-cover" ]]; then
    # Avoid spawning a second concurrent quickshell instance over the mobile lock/home shell at boot.
    exit 0
fi
if [[ "$tag" == "omarchy-shell" ]]; then
    export PATH="/home/andy/.local/bin:/usr/local/bin:/usr/share/omarchy/bin:/usr/bin:/bin"
    unset GALLIUM_DRIVER VTEST_SOCKET_NAME QS_DISABLE_DMABUF ANDY_SHARE_QTRHI ANDY_VK_SHARE_DEVICE QSG_RENDER_LOOP VN_DEBUG LD_PRELOAD
    for env_conf in /usr/lib/omamobile/shell-env.d/*.conf; do
        [[ -f "$env_conf" ]] || continue
        while IFS= read -r line || [[ -n "$line" ]]; do
            if [[ "$line" =~ ^[A-Za-z_][A-Za-z0-9_]*= ]]; then
                export "${line?}"
            fi
        done < "$env_conf"
    done
    if [[ $# -gt 0 ]]; then
        while true; do
            "$@" >>"$log_file" 2>&1
            rc=$?
            echo "[andy-shell] exited rc=$rc at $(date +%H:%M:%S)" >>"$log_file"
            sleep 0.3
        done
    fi
fi
if [[ $# -eq 0 ]]; then
    cat >>"$log_file"
    exit 0
fi
exec "$@" >>"$log_file" 2>&1
SYSCAT_EOF
chmod 0755 "$ROOTFS/usr/local/bin/systemd-cat"

# 5. Optional bottom rounded-corner inset (`ANDY_BOTTOM_CORNER_INSET`, default 0 = unmodified upstream)
#    and App Library GridView delegate pre-cache (`cacheBuffer: 4000`) for zero-stutter scrolling.
BOTTOM_INSET="${ANDY_BOTTOM_CORNER_INSET:-0}"
for rel in \
    "usr/share/omamobile/shell/plugins/omamobile.launcher/Launcher.qml" \
    "usr/share/omarchy/shell/plugins/omamobile.launcher/Launcher.qml" \
    "home/andy/.config/omarchy/plugins/omamobile.launcher/Launcher.qml"; do
    lp="$ROOTFS/$rel"
    if [[ "$BOTTOM_INSET" =~ ^[1-9][0-9]*$ && -f "$lp" ]] && ! grep -q "bottomCornerInset" "$lp"; then
        sed -i "s/readonly property int dockHeight: inputHeight + Style\\.spacing\\.xxl \\* 2/readonly property int bottomCornerInset: ${BOTTOM_INSET}\\n  readonly property int dockHeight: inputHeight + Style.spacing.xxl * 2 + bottomCornerInset/" "$lp"
        sed -i '/SearchPill {/{N;N;s/SearchPill {\n *anchors\.fill: parent\n *anchors\.margins: Style\.spacing\.xxl/SearchPill {\n          anchors.fill: parent\n          anchors.margins: Style.spacing.xxl\n          anchors.bottomMargin: Style.spacing.xxl + root.bottomCornerInset/}' "$lp"
        sed -i '/id: input$/{N;N;s/id: input\n *anchors\.fill: parent\n *anchors\.margins: Style\.spacing\.xxl/id: input\n          anchors.fill: parent\n          anchors.margins: Style.spacing.xxl\n          anchors.bottomMargin: Style.spacing.xxl + root.bottomCornerInset/}' "$lp"
    fi
    if [[ -f "$lp" ]] && ! grep -q "cacheBuffer: 4000" "$lp"; then
        if grep -q "cacheBuffer: 1600" "$lp"; then
            sed -i 's/cacheBuffer: 1600/cacheBuffer: 4000/' "$lp"
        else
            sed -i 's/objectName: "drawerGrid"/objectName: "drawerGrid"\n        cacheBuffer: 4000/' "$lp"
        fi
        rm -rf "$ROOTFS/home/andy/.cache/quickshell" "$ROOTFS/home/andy/.cache/qmlcache" 2>/dev/null || true
    fi
    # Prevent `gesturePrepare()` (`root.warm = true` for 600ms on every Home screen touch) from ticking
    # the off-screen `omamobile-launcher` PanelWindow (`root.progress === 0`) during horizontal
    # HomePager app scrolling, eliminating 10 MB/frame redundant VirGL readbacks and scroll stalls.
    if [[ -f "$lp" ]] && grep -q "running: root\.warm || root\.fingerOnDrawer || settle\.running" "$lp"; then
        sed -i 's/running: root\.warm || root\.fingerOnDrawer || settle\.running/running: (root.fingerOnDrawer \&\& root.progress > 0) || settle.running/' "$lp"
        rm -rf "$ROOTFS/home/andy/.cache/quickshell" "$ROOTFS/home/andy/.cache/qmlcache" 2>/dev/null || true
    fi
    # Ensure bottom-edge upward swipe on `omamobile-home-indicator` dismisses an open `omamobile.quicksettings`
    # shade first instead of opening App Switcher / App Library behind the open top-bar shade.
    if [[ -f "$lp" ]] && ! grep -q 'isPluginOpen("omamobile.quicksettings")' "$lp"; then
        python3 - "$lp" <<'PY' 2>/dev/null || true
import pathlib, sys
p = pathlib.Path(sys.argv[1])
t = p.read_text()
old1 = "if (recents || root.opened) return"
new1 = 'if (recents || root.opened || (root.shell && typeof root.shell.isPluginOpen === "function" && root.shell.isPluginOpen("omamobile.quicksettings"))) return'
old2 = 'if (!recents && swipeY < -24 && root.opened) {'
new2 = 'if (!recents && swipeY < -20 && root.shell && typeof root.shell.isPluginOpen === "function" && root.shell.isPluginOpen("omamobile.quicksettings")) {\n          root.shell.hide("omamobile.quicksettings")\n        } else if (!recents && swipeY < -24 && root.opened) {'
if old1 in t and old2 in t:
    p.write_text(t.replace(old1, new1, 1).replace(old2, new2, 1))
PY
        rm -rf "$ROOTFS/home/andy/.cache/quickshell" "$ROOTFS/home/andy/.cache/qmlcache" 2>/dev/null || true
    fi
done

# 5a-0. In App Switcher (`Switcher.qml`), capture a crisp static snapshot on open (`live: false`)
#       instead of continuous `live: true` 10 MB/frame CPU screencopy readbacks during swipe-up.
for swrel in \
    "usr/share/omamobile/shell/plugins/omamobile.switcher/Switcher.qml" \
    "usr/share/omarchy/shell/plugins/omamobile.switcher/Switcher.qml" \
    "home/andy/.config/omarchy/plugins/omamobile.switcher/Switcher.qml"; do
    swp="$ROOTFS/$swrel"
    if [[ -f "$swp" ]] && grep -q "live: true" "$swp"; then
        sed -i 's/live: true/live: false/' "$swp"
        rm -rf "$ROOTFS/home/andy/.cache/quickshell" "$ROOTFS/home/andy/.cache/qmlcache" 2>/dev/null || true
    fi
done

# 5a-0b. Make notification Toast close button (`×`) touch-friendly (`enabled: true`, `opacity: 1`,
#        mobile hit target + explicit top-right guard on card MouseArea) so tapping `×` always
#        dismisses cleanly and can never fall through to `card.activated()`.
toast_qml="$ROOTFS/usr/share/omarchy/shell/plugins/notifications/Toast.qml"
if [[ -f "$toast_qml" ]] && ! grep -q "andy-toast-dismiss-v2" "$toast_qml"; then
    python3 - "$toast_qml" <<'PY'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
t = p.read_text()
t = t.replace("enabled: card.hovered\n                opacity: card.hovered ? 1 : 0", "enabled: true\n                opacity: 1", 1)
t = t.replace("anchors.margins: -Style.space(3)\n                  cursorShape: Qt.PointingHandCursor\n                  onClicked: card.dismissed()",
              "anchors.margins: -Style.space(14)\n                  z: 50\n                  preventStealing: true\n                  cursorShape: Qt.PointingHandCursor\n                  onClicked: card.dismissed()", 1)
t = t.replace("if (mouse.button === Qt.LeftButton) card.activated()\n        else card.dismissed()",
              "// andy-toast-dismiss-v2\n        if (mouse.button !== Qt.LeftButton || (mouse.x >= width - Style.space(52) && mouse.y <= Style.space(56))) card.dismissed()\n        else card.activated()", 1)
p.write_text(t)
PY
    rm -rf "$ROOTFS/home/andy/.cache/quickshell" "$ROOTFS/home/andy/.cache/qmlcache" 2>/dev/null || true
fi

# 5a-0c. Replace ~500 ms `omarchy-shell` / `qs ipc` subprocess spawns across ALL `omamobile.*`
#        QML plugins with 0.05 ms in-process `Commons.IpcRegistry.call(...)`, and tune `HomeSwipe`
#        so swipe-up App Switcher responds immediately without 120 Hz touch jitter resetting `hold`.
for qrel in \
    "usr/share/omamobile/shell/plugins/omamobile.launcher/Launcher.qml" \
    "home/andy/.config/omarchy/plugins/omamobile.launcher/Launcher.qml" \
    "usr/share/omamobile/shell/plugins/omamobile.switcher/Switcher.qml" \
    "home/andy/.config/omarchy/plugins/omamobile.switcher/Switcher.qml" \
    "usr/share/omamobile/shell/plugins/omamobile.home/Home.qml" \
    "home/andy/.config/omarchy/plugins/omamobile.home/Home.qml" \
    "usr/share/omamobile/shell/plugins/omamobile.home/TogglesWidget.qml" \
    "home/andy/.config/omarchy/plugins/omamobile.home/TogglesWidget.qml" \
    "usr/share/omamobile/shell/plugins/omamobile.quicksettings/QuickSettings.qml" \
    "usr/share/omarchy/shell/plugins/omamobile.quicksettings/QuickSettings.qml" \
    "home/andy/.config/omarchy/plugins/omamobile.quicksettings/QuickSettings.qml" \
    "usr/share/omamobile/shell/plugins/omamobile.mobilenetwork/MobileNetwork.qml" \
    "home/andy/.config/omarchy/plugins/omamobile.mobilenetwork/MobileNetwork.qml" \
    "usr/share/omamobile/shell/plugins/omamobile.update/Update.qml" \
    "home/andy/.config/omarchy/plugins/omamobile.update/Update.qml" \
    "usr/share/omamobile/shell/plugins/omamobile.call/Call.qml" \
    "home/andy/.config/omarchy/plugins/omamobile.call/Call.qml"; do
    qp="$ROOTFS/$qrel"
    if [[ -f "$qp" ]] && ! grep -q "andy-ipc-inproc-v15" "$qp"; then
        python3 - "$qp" <<'PY'
import pathlib, re, sys
p = pathlib.Path(sys.argv[1])
t = p.read_text()
orig = t

# 1. Direct `omarchy-shell shell summon <plugin> <json>`
t = re.sub(
    r'Quickshell\.execDetached\(\["omarchy-shell",\s*"shell",\s*"summon",\s*"([^"]+)",\s*"((?:\\.|[^"\\])*)"\]\)',
    r'Commons.IpcRegistry.call("shell", "summon", ["\1", "\2"])',
    t,
)

# 2. Direct `qs ipc -p Quickshell.shellDir call shell call <plugin> <method> <arg>` (single or multi-line)
t = re.sub(
    r'Quickshell\.execDetached\(\["qs",\s*"ipc",\s*"-p",\s*Quickshell\.shellDir,\s*"call",\s*"shell",\s*"call",\s*"([^"]+)",\s*([^,\]]+),\s*([^\]]+)\]\)',
    r'Commons.IpcRegistry.call("shell", "call", ["\1", \2, \3])',
    t,
    flags=re.S,
)

# Repair v167 single-line handler if already present on userdata
t = t.replace(
    'onTriggered: var _lr = Commons.IpcRegistry.call("lock", "isLocked", []); root.sessionLocked = !!(_lr && _lr.ran && String(_lr.output).trim() === "true")',
    'onTriggered: { var _lr = Commons.IpcRegistry.call("lock", "isLocked", []); root.sessionLocked = !!(_lr && _lr.ran && String(_lr.output).trim() === "true") }',
)
# 3. Launcher.qml: synchronous in-process `lockCheck` + `Hyprland.dispatch` + instant App Switcher swipe
if p.name == "Launcher.qml":
    t = t.replace(
        'Quickshell.execDetached(["hyprctl", "dispatch", "hl.dsp.focus({ workspace = \\"empty\\" })"])',
        'Hyprland.dispatch("hl.dsp.focus({ workspace = \\"empty\\" })")',
    )
    t = t.replace(
        'if (!lockCheck.running) lockCheck.running = true',
        '{ var _lr = Commons.IpcRegistry.call("lock", "isLocked", []); root.sessionLocked = !!(_lr && _lr.ran && String(_lr.output).trim() === "true") }',
    )
    # Home dock swipe-up: zero-deadzone dragThreshold=4 and immediate Switcher summon at -14 dp
    old_dock_swipe = '''          property real swipeY: 0
          onActiveTranslationChanged: swipeY = activeTranslation.y
          onActiveChanged: {
            if (active) swipeY = 0
            // Through the CLI, like Omarchy's background does: a plugin may
            // only summon panels it owns, and the switcher is its own plugin.
            else if (swipeY < -24)
              Commons.IpcRegistry.call("shell", "summon", ["omamobile.switcher", "{}"])
          }'''
    new_dock_swipe = '''          dragThreshold: 4
          property real swipeY: 0
          property bool fired: false
          onActiveTranslationChanged: {
            swipeY = activeTranslation.y
            if (!fired && swipeY < -14) {
              fired = true
              Commons.IpcRegistry.call("shell", "summon", ["omamobile.switcher", "{}"])
            }
          }
          onActiveChanged: {
            if (active) { swipeY = 0; fired = false }
          }'''
    t = t.replace(old_dock_swipe, new_dock_swipe, 1)
    t = t.replace('if (!fired && swipeY < -24) {', 'if (!fired && swipeY < -14) {')
    if 'dragThreshold: 4\n          property real swipeY: 0\n          property bool fired: false' not in t:
        t = t.replace('          property real swipeY: 0\n          property bool fired: false', '          dragThreshold: 4\n          property real swipeY: 0\n          property bool fired: false', 1)
    # In-app bottom pill swipe-up: dragThreshold=4 (guarded + deduplicated!), instant trigger at -18 dp, 30 ms hold at -10 dp
    if '      id: swipe\n      target: null\n      xAxis.enabled: false\n      dragThreshold: 4' not in t:
        t = t.replace('      id: swipe\n      target: null\n      xAxis.enabled: false', '      id: swipe\n      target: null\n      xAxis.enabled: false\n      dragThreshold: 4')
    # Repair any duplicate `dragThreshold: 4` bindings from earlier v11-v14 runs on userdata
    t = re.sub(r'(\n[ \t]*dragThreshold: 4){2,}', r'\1', t)
    t = t.replace('if (swipeY < -120) {', 'if (swipeY < -18) {')
    t = t.replace('if (swipeY < -85) {', 'if (swipeY < -18) {')
    t = t.replace('if (swipeY < -55) {', 'if (swipeY < -18) {')
    t = t.replace('if (swipeY < -36) {', 'if (swipeY < -18) {')
    t = t.replace(
        '} else if (swipeY < -24) {\n          hold.restart()',
        '} else if (swipeY < -10) {\n          if (!hold.running) hold.start()',
    )
    t = t.replace(
        '} else if (swipeY < -24) {\n          if (!hold.running) hold.start()',
        '} else if (swipeY < -10) {\n          if (!hold.running) hold.start()',
    )
    t = t.replace('    Timer {\n      id: hold\n      interval: 350', '    Timer {\n      id: hold\n      interval: 30')
    t = t.replace('    Timer {\n      id: hold\n      interval: 180', '    Timer {\n      id: hold\n      interval: 30')
    t = t.replace('    Timer {\n      id: hold\n      interval: 90', '    Timer {\n      id: hold\n      interval: 30')
    t = t.replace('    Timer {\n      id: hold\n      interval: 60', '    Timer {\n      id: hold\n      interval: 30')
    # Post-call swipe-up reliability: bind appOnScreen strictly to focusedWorkspace + hyprRevision
    # (never Hyprland.activeToplevel, which stays non-null on an empty home workspace and hides the dock),
    # refresh immediately when overlay layers (e.g. omamobile-call) close, and keep
    # omamobile-home-strip on WlrLayer.Top when OSK is closed so no app surface can cover it.
    t = t.replace(
        'readonly property bool appOnScreen: {\n    var _rev = hyprRevision\n    return (!!Hyprland.focusedWorkspace && Hyprland.focusedWorkspace.toplevels.values.length > 0) || !!Hyprland.activeToplevel\n  }',
        'readonly property bool appOnScreen: {\n    var _rev = hyprRevision\n    return !!Hyprland.focusedWorkspace && Hyprland.focusedWorkspace.toplevels.values.length > 0\n  }',
    )
    t = t.replace(
        'readonly property bool appOnScreen: !!Hyprland.focusedWorkspace && Hyprland.focusedWorkspace.toplevels.values.length > 0',
        'readonly property bool appOnScreen: {\n    var _rev = hyprRevision\n    return !!Hyprland.focusedWorkspace && Hyprland.focusedWorkspace.toplevels.values.length > 0\n  }',
    )
    t = t.replace(
        '      case "activewindowv2": case "workspacev2": case "focusedmonv2": case "changefloatingmode":\n        hyprRefresh.restart()',
        '      case "activewindowv2": case "workspacev2": case "focusedmonv2": case "changefloatingmode": case "closelayer":\n        Hyprland.refreshToplevels(); root.hyprRevision++; hyprRefresh.restart()',
    )
    t = t.replace(
        '      case "activewindowv2": case "workspacev2": case "focusedmonv2": case "changefloatingmode": case "closelayer":\n        hyprRefresh.restart()',
        '      case "activewindowv2": case "workspacev2": case "focusedmonv2": case "changefloatingmode": case "closelayer":\n        Hyprland.refreshToplevels(); root.hyprRevision++; hyprRefresh.restart()',
    )
    t = t.replace(
        'WlrLayershell.namespace: "omamobile-home-strip"\n      // Top when OSK is closed so no app/post-call surface can cover the pill; Bottom under OSK.\n      WlrLayershell.layer: root.oskOpen ? WlrLayer.Bottom : WlrLayer.Top',
        'WlrLayershell.namespace: "omamobile-home-strip"\n      // Bottom, under the keyboard\'s Top: see the comment above.\n      WlrLayershell.layer: WlrLayer.Bottom',
    )

# 3b. Switcher.qml: in-process `Hyprland.dispatch` + zero-blocking frame 1 (only capture visible card + neighbor)
if p.name == "Switcher.qml":
    t = t.replace(
        'Quickshell.execDetached(["hyprctl", "dispatch", "hl.dsp.focus({ workspace = \\"empty\\" })"])',
        'Hyprland.dispatch("hl.dsp.focus({ workspace = \\"empty\\" })")',
    )
    t = t.replace(
        'Quickshell.execDetached(["hyprctl", "dispatch", "hl.dsp.window.close({ window = \\"address:" + left[i].address + "\\" })"])',
        'Hyprland.dispatch("hl.dsp.window.close({ window = \\"address:" + left[i].address + "\\" })")',
    )
    t = t.replace('highlightMoveDuration: 180', 'highlightMoveDuration: 100\n      cacheBuffer: 0')
    t = t.replace('cacheBuffer: Math.max(400, width * 2)', 'cacheBuffer: 0')
    t = t.replace(
        'captureSource: root.opened && !root.closingAll && !card.closing ? slot.modelData : null',
        'captureSource: root.opened && !root.closingAll && !card.closing && Math.abs(slot.index - cards.currentIndex) <= 1 ? slot.modelData : null',
    )
    t = t.replace('NumberAnimation { duration: 220; easing.type: Easing.OutCubic }', 'NumberAnimation { duration: 120; easing.type: Easing.OutCubic }')

# 3c. Home.qml: disable 2s `/sys/class/backlight/*/bl_power` polling timer when Android owns OLED power
if p.name == "Home.qml":
    t = t.replace(
        '    running: root.owlBacklight !== ""\n    onTriggered: blPower.reload()',
        '    running: root.owlBacklight !== "" && Quickshell.env("ANDY_RUNTIME_DIR") === ""\n    onTriggered: blPower.reload()',
    )

# 4. Call.qml: synchronous in-process `lockCheck.check()`
if p.name == "Call.qml":
    t = t.replace(
        'function check() { if (!running) running = true }',
        'function check() { var r = Commons.IpcRegistry.call("lock", "isLocked", []); if (r && r.ran) root.locked = String(r.output).trim() === "true" }',
    )

# 5. QuickSettings.qml: in-process DND toggle/refresh + in-process Clear All notifications
if p.name == "QuickSettings.qml":
    t = t.replace(
        'Quickshell.execDetached(["omarchy-theme-switcher"])',
        'Commons.IpcRegistry.call("shell", "summon", ["omarchy.image-picker", "{\\"source\\":\\"themes\\"}"])',
    )
    t = t.replace(
        'Commons.IpcRegistry.call("shell", "summon", ["omamobile.fingerprint", "{\\"page\\":\\"enroll\\"}"])',
        'Quickshell.execDetached(["andy-app-window", "com.android.settings"])',
    )
    t = t.replace('["rfkill",', '["/usr/local/bin/rfkill",')
    t = t.replace(
        '      dndProc.command = ["qs", "ipc", "-p", Quickshell.shellDir, "call", "notifications", "setDnd", enabled ? "on" : "off"]\n      dndProc.running = true',
        '      Commons.IpcRegistry.call("notifications", "setDnd", [enabled ? "on" : "off"])',
    )
    t = t.replace(
        '  function refreshDnd() {\n    if (dndProc.running) return\n    // Omarchy 4.5 calls the read isDnd; 4.0 called it dndState, and each\n    // answers "Function not found" to the other\'s name. Ask 4.5\'s first.\n    dndProc.command = ["sh", "-c", "for m in isDnd dndState; do v=$(qs ipc -p \\"$1\\" call notifications $m 2>/dev/null); case $v in on|off) echo $v; exit 0;; esac; done", "sh", Quickshell.shellDir]\n    dndProc.running = true\n  }',
        '  function refreshDnd() {\n    var r = Commons.IpcRegistry.call("notifications", "isDnd", [])\n    if (!r || !r.ran) r = Commons.IpcRegistry.call("notifications", "dndState", [])\n    var v = r && r.ran ? String(r.output || "").trim() : ""\n    if (v === "on" || v === "off") dnd.enabled = v === "on"\n  }',
    )
    old_clear = """  function clearAllNotifications() {
    notifications = []
    if (clearProc.running) return
    clearProc.command = ["sh", "-c",
      "if [ -e \\"$2/history.json\\" ]; then shell=$1; shift 2; qs ipc -p \\"$shell\\" call notifications dismissAll; "
      + "for name; do qs ipc -p \\"$shell\\" call notifications forget \\"$name\\"; done; "
      + "else qs ipc -p \\"$1\\" call notifications dismissAll; qs ipc -p \\"$1\\" call notifications clear; fi; exit 0",
      "sh", Quickshell.shellDir, root.notificationsDir].concat(notificationFiles)
    clearProc.running = true
  }"""
    new_clear = """  function clearAllNotifications() {
    var files = notificationFiles
    notifications = []
    Commons.IpcRegistry.call("notifications", "dismissAll", [])
    var r = Commons.IpcRegistry.call("notifications", "clear", [])
    if (!r || !r.ran) {
      for (var i = 0; i < files.length; i++)
        Commons.IpcRegistry.call("notifications", "forget", [String(files[i])])
    }
    notificationsLater.restart()
  }"""
    t = t.replace(old_clear, new_clear, 1)
    old_open_notif = """  function openNotification(entry) {
    var argv = NotificationsModel.tapArgv(entry)
    if (!argv) return
    root.dismiss()
    Quickshell.execDetached(argv)
  }"""
    new_open_notif = """  function openNotification(entry) {
    if (!entry) return
    root.dismiss()
    var k = String(entry.key || entry.file || "")
    if (k) {
      var ar = Commons.IpcRegistry.call("notifications", "activateKey", [k])
      if (ar && ar.ran && String(ar.output || "").trim() === "ok") return
    }
    var argv = NotificationsModel.execArgv(entry.execArgv)
    if (argv && argv.length > 0) { Quickshell.execDetached(argv); return }
    if (entry.app) Quickshell.execDetached(["/usr/local/bin/omamobile-open-notification", String(entry.app), String(entry.summary || "")])
  }"""
    t = t.replace(old_open_notif, new_open_notif, 1)

# 6. TogglesWidget.qml: in-process tap + DND read
if p.name == "TogglesWidget.qml":
    t = t.replace(
        '      Quickshell.execDetached(ipc(["shell", "summon", "omamobile.quicksettings", "{}"]))',
        '      Commons.IpcRegistry.call("shell", "summon", ["omamobile.quicksettings", "{}"])',
    )
    t = t.replace(
        '    toggleProc.command = ipc(["shell", "call", "omamobile.quicksettings", "toggleTile", name])\n    toggleProc.running = true',
        '    Commons.IpcRegistry.call("shell", "call", ["omamobile.quicksettings", "toggleTile", name])\n    dndRead.restart()',
    )
    t = t.replace(
        'Timer { id: dndRead; interval: 400; onTriggered: if (!dndProc.running) dndProc.running = true }',
        'Timer { id: dndRead; interval: 100; onTriggered: { var r = Commons.IpcRegistry.call("notifications", "isDnd", []); if (!r || !r.ran) r = Commons.IpcRegistry.call("notifications", "dndState", []); if (r && r.ran) { var v = String(r.output || "").trim().toLowerCase(); widget.dnd = v === "on" || v === "true" || v === "1" } } }',
    )

if t != orig:
    p.write_text("// andy-ipc-inproc-v15\n" + t)
PY
        rm -rf "$ROOTFS/home/andy/.cache/quickshell" "$ROOTFS/home/andy/.cache/qmlcache" 2>/dev/null || true
    fi
done

# 5a-0d. Replace heavy ~29 MiB Python3+PyGObject `omamobile-osk-watch` (spawned 2-3x by shell plugins)
#        with an event-driven `dbus-monitor` script (~2 MiB RSS, zero polling), and disable background
#        `localsearch-3` GNOME file indexer (~35 MiB RAM + continuous background CPU).
OSK_WATCH="$ROOTFS/usr/bin/omamobile-osk-watch"
if [[ -f "$OSK_WATCH" ]] && ! grep -q "andy-osk-watch-light-v2" "$OSK_WATCH"; then
    cat > "$OSK_WATCH" <<'OSK_EOF'
#!/bin/sh
# andy-osk-watch-light-v2: single-process event-driven sm.puri.OSK0 Visible monitor
# (uses `andy dbus watch-prop` sharing the static binary page cache: 1 process vs 3, zero polling).
if command -v andy >/dev/null 2>&1; then
    exec andy dbus watch-prop --session sm.puri.OSK0 /sm/puri/OSK0 sm.puri.OSK0 Visible --prefix "visible " --default false
fi
emit() {
    if [ "$1" != "$LAST" ]; then
        LAST="$1"
        printf 'visible %s\n' "$1" || exit 0
    fi
}
query() {
    case "$(dbus-send --session --print-reply=literal --dest=sm.puri.OSK0 /sm/puri/OSK0 org.freedesktop.DBus.Properties.Get string:sm.puri.OSK0 string:Visible 2>/dev/null)" in
        *true*) emit true ;;
        *) emit false ;;
    esac
}
LAST=""
query
dbus-monitor --session "type='signal',interface='org.freedesktop.DBus.Properties',member='PropertiesChanged',path='/sm/puri/OSK0'" "type='signal',interface='org.freedesktop.DBus',member='NameOwnerChanged',arg0='sm.puri.OSK0'" 2>/dev/null | \
while IFS= read -r line; do
    case "$line" in
        *'string "Visible"'*) seen_vis=1 ;;
        *'boolean true'*) [ "$seen_vis" = 1 ] && { seen_vis=0; emit true; } ;;
        *'boolean false'*) [ "$seen_vis" = 1 ] && { seen_vis=0; emit false; } ;;
        *'member=NameOwnerChanged'*) seen_vis=0; query ;;
    esac
done
OSK_EOF
    chmod 0755 "$OSK_WATCH"
fi

if [[ -f "$ROOTFS/etc/xdg/autostart/localsearch-3.desktop" ]] && ! grep -q "^Hidden=true" "$ROOTFS/etc/xdg/autostart/localsearch-3.desktop"; then
    printf '\nHidden=true\n' >> "$ROOTFS/etc/xdg/autostart/localsearch-3.desktop"
fi
if [[ -f "$SHELL_JSON" && ! -x "$ROOTFS/usr/lib/omamobile-fp/omamobile-fp-chroot" ]] && ! grep -q '"omamobile\.fingerprint"' "$SHELL_JSON"; then
    python3 - "$SHELL_JSON" <<'PY' 2>/dev/null || true
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
d = json.loads(p.read_text())
dp = set(d.get("disabledPlugins", []))
dp.add("omamobile.fingerprint")
d["disabledPlugins"] = sorted(dp)
p.write_text(json.dumps(d, indent=2) + "\n")
PY
    chown "$TARGET_UID:$TARGET_GID" "$SHELL_JSON" 2>/dev/null || true
fi

# 5a-0d2. Replace heavy ~29.5 MiB Python3+PyGObject `omamobile-cell-watch` and `--observe` mode
#         of `omamobile-call-watch` (status bar call chip) with event-driven `dbus-monitor` +
#         `busctl -j` + `jq` scripts (~3 MiB RSS each, saving ~55 MiB RAM, zero periodic polling).
CELL_WATCH="$ROOTFS/usr/bin/omamobile-cell-watch"
if [[ -f "$CELL_WATCH" ]] && ! grep -q "andy-cell-watch-light-v3" "$CELL_WATCH"; then
    cat > "$CELL_WATCH" <<'CELL_EOF'
#!/bin/sh
# andy-cell-watch-light-v3: single-process Rust ModemManager1 watcher (~2.7 MiB RSS, 0 wakeups/5s)
if command -v andy >/dev/null 2>&1; then
    exec andy dbus watch-mm "$@"
fi
BUS_FLAG="--system"
MON_FLAG="--system"
for arg in "$@"; do
    if [ "$arg" = "--session" ]; then
        BUS_FLAG="--user"
        MON_FLAG="--session"
    fi
done

LAST=""
emit() {
    if [ "$1" != "$LAST" ]; then
        LAST="$1"
        printf '%s\n' "$1" || exit 0
    fi
}

query() {
    raw=$(busctl "$BUS_FLAG" -j call org.freedesktop.ModemManager1 /org/freedesktop/ModemManager1 org.freedesktop.DBus.ObjectManager GetManagedObjects 2>/dev/null)
    if [ -z "$raw" ]; then
        emit '{"modem":false,"state":"none","strength":-1,"tech":"","roaming":false}'
        return
    fi
    out=$(printf '%s' "$raw" | jq -c '
(.data[0] // {}) as $objs
| ([ $objs | to_entries | sort_by(.key)[] | select(.value["org.freedesktop.ModemManager1.Modem"] != null) ][0] // null) as $entry
| if $entry == null then
    {modem:false,state:"none",strength:-1,tech:"",roaming:false}
  else
    ($entry.value["org.freedesktop.ModemManager1.Modem"]) as $m
    | ($entry.value["org.freedesktop.ModemManager1.Modem.Modem3gpp"] // {}) as $g
    | (($m.State.data // 0) | tonumber) as $raw
    | (($m.StateFailedReason.data // 0) | tonumber) as $fail
    | (if $raw == -1 and ($fail == 2 or $fail == 3) then "no-sim"
       elif $raw == -1 then "failed"
       elif $raw == 2 then "locked"
       elif $raw == 3 or $raw == 4 then "off"
       elif $raw == 8 or $raw == 9 or $raw == 10 then "registered"
       elif $raw == 11 then "connected"
       else "searching" end) as $state
    | ($state == "registered" or $state == "connected") as $reg
    | ($m.SignalQuality.data // [0, false]) as $sq
    | (($sq[0] // 0) | tonumber) as $pct
    | (($sq[1] // false) == true) as $rec
    | (($m.AccessTechnologies.data // 0) | tonumber) as $bits
    | (if ($bits / 32768 | floor % 2) == 1 then "5G"
       elif (($bits / 16384 | floor % 2) == 1) or (($bits / 65536 | floor % 2) == 1) or (($bits / 131072 | floor % 2) == 1) then "LTE"
       elif ($bits / 512 | floor % 2) == 1 then "H+"
       elif (($bits / 64 | floor % 2) == 1) or (($bits / 128 | floor % 2) == 1) or (($bits / 256 | floor % 2) == 1) then "H"
       elif ($bits / 32 | floor % 2) == 1 then "3G"
       elif ($bits / 16 | floor % 2) == 1 then "E"
       elif ($bits / 8 | floor % 2) == 1 then "G"
       elif (($bits / 2 | floor % 2) == 1) or (($bits / 4 | floor % 2) == 1) then "2G"
       else "" end) as $tech
    | (($g.RegistrationState.data // 0) | tonumber) as $regst
    | {
        modem: true,
        state: $state,
        strength: (if ($rec and $reg) then (if $pct < 0 then 0 elif $pct > 100 then 100 else $pct end) else -1 end),
        tech: (if $reg then $tech else "" end),
        roaming: ($reg and ($regst == 5 or $regst == 7 or $regst == 10)),
        data: ($state == "connected")
      }
  end
' 2>/dev/null)
    if [ -n "$out" ]; then
        emit "$out"
    fi
}

query
dbus-monitor "$MON_FLAG" \
    "type='signal',interface='org.freedesktop.DBus.Properties',member='PropertiesChanged',path_namespace='/org/freedesktop/ModemManager1'" \
    "type='signal',interface='org.freedesktop.DBus.ObjectManager',member='InterfacesAdded',path_namespace='/org/freedesktop/ModemManager1'" \
    "type='signal',interface='org.freedesktop.DBus.ObjectManager',member='InterfacesRemoved',path_namespace='/org/freedesktop/ModemManager1'" \
    "type='signal',interface='org.freedesktop.DBus',member='NameOwnerChanged',arg0='org.freedesktop.ModemManager1'" \
    2>/dev/null | \
while IFS= read -r line; do
    case "$line" in
        signal\ *) query ;;
    esac
done
CELL_EOF
    chmod 0755 "$CELL_WATCH"
fi

CALL_WATCH="$ROOTFS/usr/bin/omamobile-call-watch"
CALL_WATCH_ORIG="$ROOTFS/usr/bin/omamobile-call-watch.py"
if [[ -f "$CALL_WATCH" ]] && ! grep -q "andy-call-watch-light-v3" "$CALL_WATCH"; then
    if [[ ! -f "$CALL_WATCH_ORIG" ]]; then
        cp -a "$CALL_WATCH" "$CALL_WATCH_ORIG"
    fi
    cat > "$CALL_WATCH" <<'CALL_EOF'
#!/bin/sh
# andy-call-watch-light-v3: single-process event-driven omatel Phone1 watcher
# (uses `andy dbus watch-exec` sharing the static binary page cache: 1 process vs 4, zero polling).
if [ "${1:-}" = "--_query" ]; then
    DO_WAKE="${2:-0}"
    MEMBER="${3:-}"
    calls=$(busctl --user -j call org.omamobile.Phone1 /org/omamobile/Phone1 org.omamobile.Phone1 ListCalls 2>/dev/null)
    props=$(busctl --user -j call org.omamobile.Phone1 /org/omamobile/Phone1 org.freedesktop.DBus.Properties GetAll s org.omamobile.Phone1 2>/dev/null)
    if [ -z "$calls" ] || [ -z "$props" ]; then
        printf '%s\n' '{"agent":false,"calls":[],"muted":false,"route":"earpiece","audioRouting":false,"replies":["Can'\''t talk now. Call you later?","I'\''ll call you back.","I'\''m on my way.","Can you text me instead?"]}'
        exit 0
    fi
    out=$(jq -nc --argjson calls "$calls" --argjson props "$props" '
($props.data[0] // {}) as $p
| ($p.SilencedCalls.data // []) as $sil
| ($calls.data[0] // []) as $cs
| {
    agent: true,
    calls: [ $cs[] | {
      id: (.[0] | tostring),
      number: (.[1] | tostring),
      name: (.[2] | tostring),
      direction: (.[3] | tostring),
      state: (.[4] | tostring),
      startedMs: (.[5] | tonumber),
      answeredMs: (.[6] | tonumber),
      silenced: ((.[0] | tostring) as $id | ($sil | index($id) != null))
    }],
    muted: ($p.Muted.data // false),
    route: (if (($p.Route.data // "") | length) > 0 then $p.Route.data else "earpiece" end),
    audioRouting: ($p.AudioRouting.data // false),
    replies: ["Can\u0027t talk now. Call you later?","I\u0027ll call you back.","I\u0027m on my way.","Can you text me instead?"]
  }
' 2>/dev/null)
    if [ -n "$out" ]; then
        printf '%s\n' "$out"
        if [ "$MEMBER" = "IncomingCall" ] && [ "$DO_WAKE" = 1 ]; then
            if printf '%s' "$out" | jq -e '.calls | any((.state == "ringing-in" or .state == "waiting") and (.silenced | not))' >/dev/null 2>&1; then
                (
                    w=$(omarchy-shell lock wake 2>/dev/null | tr -d '\r\n')
                    [ "$w" = "ok" ] || omarchy-brightness-display on >/dev/null 2>&1 || true
                ) >/dev/null 2>&1 &
            fi
        fi
    fi
    exit 0
fi

OBSERVE=0
DO_WAKE=1
for arg in "$@"; do
    case "$arg" in
        --observe) OBSERVE=1; DO_WAKE=0 ;;
        --no-wake) DO_WAKE=0 ;;
    esac
done

if command -v andy >/dev/null 2>&1; then
    if [ "$OBSERVE" = 1 ]; then
        exec andy dbus watch-exec --session \
            --match "type='signal',interface='org.omamobile.Phone1',path='/org/omamobile/Phone1'" \
            --match "type='signal',interface='org.freedesktop.DBus.Properties',member='PropertiesChanged',path='/org/omamobile/Phone1'" \
            --match "type='signal',interface='org.freedesktop.DBus',member='NameOwnerChanged',arg0='org.omamobile.Phone1'" \
            -- /usr/bin/omamobile-call-watch --_query 0
    else
        exec andy dbus watch-exec --session --hold org.omamobile.CallCard \
            --match "type='signal',interface='org.omamobile.Phone1',path='/org/omamobile/Phone1'" \
            --match "type='signal',interface='org.freedesktop.DBus.Properties',member='PropertiesChanged',path='/org/omamobile/Phone1'" \
            --match "type='signal',interface='org.freedesktop.DBus',member='NameOwnerChanged',arg0='org.omamobile.Phone1'" \
            -- /usr/bin/omamobile-call-watch --_query "$DO_WAKE"
    fi
fi

if [ "$OBSERVE" != 1 ] && [ -x /usr/bin/omamobile-call-watch.py ]; then
    exec /usr/bin/omamobile-call-watch.py "$@"
fi
CALL_EOF
    chmod 0755 "$CALL_WATCH"
fi

# 5a-0d3. Ensure /usr/local/bin/systemd-cat uses direct `exec` (no lingering bash wrapper process).
SYSCAT="$ROOTFS/usr/local/bin/systemd-cat"
if [[ -f "$SYSCAT" ]] && ! grep -q "andy-systemd-cat-exec-v1" "$SYSCAT"; then
    cat > "$SYSCAT" <<'SC_EOF'
#!/usr/bin/env bash
# andy-systemd-cat-exec-v1
if [[ -S /run/systemd/journal/stdout && -x /usr/bin/systemd-cat ]]; then
    exec /usr/bin/systemd-cat "$@"
fi
tag="systemd-cat"
while [[ $# -gt 0 ]]; do
    case "$1" in
        -t) tag="${2:-systemd-cat}"; shift 2 ;;
        -t*) tag="${1#-t}"; shift ;;
        --identifier=*) tag="${1#*=}"; shift ;;
        --identifier) tag="${2:-systemd-cat}"; shift 2 ;;
        -p|--priority|--stderr-priority) shift 2 ;;
        -p*|--priority=*|--stderr-priority=*|--level-prefix=*) shift ;;
        --) shift; break ;;
        -*) shift ;;
        *) break ;;
    esac
done
log_dir="${XDG_STATE_HOME:-${HOME:-/tmp}/.local/state}/andy"
mkdir -p "$log_dir" 2>/dev/null || log_dir="/tmp"
if [[ $# -eq 0 ]]; then
    exec cat >>"$log_dir/${tag}.log"
fi
exec "$@" >>"$log_dir/${tag}.log" 2>&1
SC_EOF
    chmod 0755 "$SYSCAT"
fi

# 5a-0d4. Load rarely-used omamobile sheets on demand (`keepLoaded: false`) instead of
#         pinning their QML trees and per-window Vulkan devices in RAM from boot.
for _lazy_plug in omamobile.update omamobile.mobilenetwork omamobile.access omamobile.voice; do
    if [[ "$_lazy_plug" == "omamobile.voice" && -x "$ROOTFS/usr/bin/voxtype" ]]; then
        continue
    fi
    for _mdir in "$ROOTFS/home/andy/.config/omarchy/plugins/$_lazy_plug" "$ROOTFS/usr/share/omamobile/shell/plugins/$_lazy_plug"; do
        _mf="$_mdir/manifest.json"
        if [[ -f "$_mf" ]] && grep -q '"keepLoaded":[[:space:]]*true' "$_mf"; then
            sed -i 's/"keepLoaded":[[:space:]]*true/"keepLoaded": false/' "$_mf"
        fi
    done
done

# 5a-0e. Back the QuickSettings Location (GPS), NFC, fingerprint and power-profile tiles with
#        `org.andy.Location`, `org.andy.Auth` and `org.andy.Power` (Varlink) when running on
#        `andy`, so Android GNSS, NFC, the fingerprint sensor and battery saver are used directly.
cat > "$ROOTFS/usr/local/bin/omamobile-gnss" <<'GNSS_EOF'
#!/usr/bin/env python3
import json, sys
sys.path.insert(0, "/usr/lib/omamobile")
from omamobile_varlink import call

cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
try:
    if cmd == "on":
        call("org.andy.Location.SetEnabled", {"enabled": True})
    elif cmd == "off":
        call("org.andy.Location.SetEnabled", {"enabled": False})
    else:
        st = call("org.andy.Location.GetState").get("state") or {}
        avail = bool(st.get("available"))
        on = bool(st.get("enabled"))
        print(json.dumps({
            "installed": avail,
            "location": "on" if on else "off",
            "running": "yes" if (avail and on) else "no",
        }))
except Exception:
    print(json.dumps({"installed": False, "location": "off", "running": "no"}))
GNSS_EOF
chmod 0755 "$ROOTFS/usr/local/bin/omamobile-gnss"

cat > "$ROOTFS/usr/local/bin/omamobile-fp-enroll" <<'FP_EOF'
#!/usr/bin/env python3
import json, sys
sys.path.insert(0, "/usr/lib/omamobile")
from omamobile_varlink import call

try:
    bio = call("org.andy.Auth.GetBiometrics").get("biometrics") or {}
    if bio.get("available"):
        n = int(bio.get("enrolled") or 0)
        print(json.dumps({"event": "fingers", "fingers": [f"finger-{i+1}" for i in range(n)]}))
        sys.exit(0)
except Exception:
    pass
sys.exit(1)
FP_EOF
chmod 0755 "$ROOTFS/usr/local/bin/omamobile-fp-enroll"

cat > "$ROOTFS/usr/local/bin/powerprofilesctl" <<'PP_EOF'
#!/usr/bin/env python3
import sys
sys.path.insert(0, "/usr/lib/omamobile")
from omamobile_varlink import call

cmd = sys.argv[1] if len(sys.argv) > 1 else "get"
try:
    if cmd == "set" and len(sys.argv) > 2:
        call("org.andy.Power.SetPowerSave", {"enabled": sys.argv[2] == "power-saver"})
    else:
        st = call("org.andy.Power.GetPowerSave")
        print("power-saver" if st.get("enabled") else "balanced")
except Exception:
    sys.exit(1)
PP_EOF
chmod 0755 "$ROOTFS/usr/local/bin/powerprofilesctl"

# 5a-1b. Flush one extra QSG swap after PanelWindow orientation resize (`virpipe` EGL reallocates
#        the wl_egl_window backbuffer on the next swap; static bars/docks would otherwise stay at
#        the previous landscape width until their next repaint). Zero idle CPU (runs 2 ticks only on turn).
for qmlrel in \
    "usr/share/omamobile/shell/plugins/omamobile.bar/Bar.qml" \
    "usr/share/omarchy/shell/plugins/omamobile.bar/Bar.qml" \
    "home/andy/.config/omarchy/plugins/omamobile.bar/Bar.qml" \
    "usr/share/omamobile/shell/plugins/omamobile.launcher/Launcher.qml" \
    "usr/share/omarchy/shell/plugins/omamobile.launcher/Launcher.qml" \
    "home/andy/.config/omarchy/plugins/omamobile.launcher/Launcher.qml"; do
    qp="$ROOTFS/$qmlrel"
    if [[ -f "$qp" ]] && grep -q "requestUpdate()" "$qp"; then
        sed -i '/requestUpdate()/d' "$qp"
        rm -rf "$ROOTFS/home/andy/.cache/quickshell" "$ROOTFS/home/andy/.cache/qmlcache" 2>/dev/null || true
    fi
    if [[ -f "$qp" ]] && ! grep -q "andyResizeFlushV2" "$qp"; then
        python3 - "$qp" <<'PY' 2>/dev/null || true
import pathlib, re, sys
p = pathlib.Path(sys.argv[1])
t = p.read_text()
# Clean up earlier v1 snippet if present
t = re.sub(
    r'\n      onWidthChanged: \{ andyResizeFlush(?:Bar|Dock|Strip)\.pass = 0;.*?\n      \}',
    '',
    t,
    flags=re.S,
)
changed = False
for ns, tid in [
    ('WlrLayershell.namespace: "omarchy-bar"', 'andyResizeFlushV2Bar'),
    ('WlrLayershell.namespace: "omamobile-dock"', 'andyResizeFlushV2Dock'),
    ('WlrLayershell.namespace: "omamobile-home-strip"', 'andyResizeFlushV2Strip'),
]:
    if ns in t and tid not in t:
        snippet = (
            f'{ns}\n'
            f'      property int {tid}Pass: 0\n'
            f'      onWidthChanged: {{ {tid}Pass = 0; {tid}.restart() }}\n'
            f'      onHeightChanged: {{ {tid}Pass = 0; {tid}.restart() }}\n'
            f'      Rectangle {{ width: 1; height: 1; opacity: ({tid}Pass % 2 === 1) ? 0.01 : 0.0; color: "#000000" }}\n'
            f'      Timer {{\n'
            f'        id: {tid}\n'
            f'        interval: 80\n'
            f'        repeat: true\n'
            f'        onTriggered: {{\n'
            f'          {tid}Pass += 1\n'
            f'          if ({tid}Pass >= 3) {{ {tid}Pass = 0; stop() }}\n'
            f'        }}\n'
            f'      }}'
        )
        t = t.replace(ns, snippet, 1)
        changed = True
if changed:
    p.write_text(t)
PY
        rm -rf "$ROOTFS/home/andy/.cache/quickshell" "$ROOTFS/home/andy/.cache/qmlcache" 2>/dev/null || true
    fi
done

# 5a-2. Allow upward swipe anywhere on the QuickSettings bottom scrim or notification shade card
#       to smoothly slide and dismiss the pulled-down top-bar shade (`omamobile.quicksettings`).
for qsrel in \
    "usr/share/omamobile/shell/plugins/omamobile.quicksettings/QuickSettings.qml" \
    "usr/share/omarchy/shell/plugins/omamobile.quicksettings/QuickSettings.qml" \
    "home/andy/.config/omarchy/plugins/omamobile.quicksettings/QuickSettings.qml"; do
    qsp="$ROOTFS/$qsrel"
    if [[ -f "$qsp" ]] && ! grep -q "andy-bottom-swipe-dismiss" "$qsp"; then
        python3 - "$qsp" <<'PY' 2>/dev/null || true
import pathlib, sys
p = pathlib.Path(sys.argv[1])
t = p.read_text()
old_scrim = """    MouseArea {
      anchors.fill: parent
      onClicked: root.dismiss()
    }"""
new_scrim = """    MouseArea {
      // andy-bottom-swipe-dismiss
      anchors.fill: parent
      property real startY: 0
      onPressed: function(mouse) { startY = mouse.y; drag.offset = 0 }
      onPositionChanged: function(mouse) { drag.offset = Math.min(0, mouse.y - startY) }
      onReleased: function(mouse) {
        if (drag.offset < -Style.space(36) || Math.abs(mouse.y - startY) < Style.space(12)) root.dismiss()
        drag.offset = 0
      }
      onCanceled: drag.offset = 0
    }"""
old_shade = "      MouseArea { anchors.fill: parent }"
new_shade = """      MouseArea {
        anchors.fill: parent
        property real startY: 0
        onPressed: function(mouse) { startY = mouse.y; drag.offset = 0 }
        onPositionChanged: function(mouse) { drag.offset = Math.min(0, mouse.y - startY) }
        onReleased: {
          if (drag.offset < -Style.space(36)) root.dismiss()
          drag.offset = 0
        }
        onCanceled: drag.offset = 0
      }"""
old_list = """        Flickable {
          id: shadeList
          visible: root.notifications.length > 0"""
new_list = """        Flickable {
          id: shadeList
          visible: root.notifications.length > 0
          interactive: contentHeight > height + 1"""
if old_scrim in t:
    t = t.replace(old_scrim, new_scrim, 1)
if old_shade in t:
    t = t.replace(old_shade, new_shade, 1)
if old_list in t and "interactive: contentHeight > height + 1" not in t.split("id: shadeList", 1)[1][:180]:
    t = t.replace(old_list, new_list, 1)
p.write_text(t)
PY
        rm -rf "$ROOTFS/home/andy/.cache/quickshell" "$ROOTFS/home/andy/.cache/qmlcache" 2>/dev/null || true
    fi
done

# 5a-2b. Add an always-on-top bottom-edge swipe-up dismiss strip to QuickSettings `PanelWindow`
#        so swiping up from the bottom edge always dismisses the notification shade even when
#        `shadeList` has 10+ scrollable notifications filling the screen.
for qsrel in \
    "usr/share/omamobile/shell/plugins/omamobile.quicksettings/QuickSettings.qml" \
    "usr/share/omarchy/shell/plugins/omamobile.quicksettings/QuickSettings.qml" \
    "home/andy/.config/omarchy/plugins/omamobile.quicksettings/QuickSettings.qml"; do
    qsp="$ROOTFS/$qsrel"
    if [[ -f "$qsp" ]] && ! grep -q "andy-bottom-edge-dismiss-v1" "$qsp"; then
        python3 - "$qsp" <<'PY' 2>/dev/null || true
import pathlib, sys
p = pathlib.Path(sys.argv[1])
t = p.read_text()
# Inject right before the closing brace of PanelWindow { id: window ... }
# (the second-to-last '}' in QuickSettings.qml).
last = t.rfind("}")
win_end = t.rfind("}", 0, last)
if win_end > 0:
    pill = """
    // andy-bottom-edge-dismiss-v1: always-reachable Android-style bottom swipe-up dismiss strip
    Item {
      id: bottomDismissStrip
      visible: root.opened && !root.editing
      z: 200
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.bottom: parent.bottom
      height: Math.max(48, Style.space(52))

      Rectangle {
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: Math.max(8, Style.space(10))
        width: Style.space(96)
        height: Math.max(4, Style.space(4))
        radius: height / 2
        color: Util.alpha(root.foreground, 0.45)
      }

      MouseArea {
        anchors.fill: parent
        property real startY: 0
        onPressed: function(mouse) { startY = mouse.y; drag.offset = 0 }
        onPositionChanged: function(mouse) { drag.offset = Math.min(0, mouse.y - startY) }
        onReleased: {
          if (drag.offset < -Style.space(28)) root.dismiss()
          drag.offset = 0
        }
        onCanceled: drag.offset = 0
      }
    }
"""
    p.write_text(t[:win_end] + pill + t[win_end:])
PY
        rm -rf "$ROOTFS/home/andy/.cache/quickshell" "$ROOTFS/home/andy/.cache/qmlcache" 2>/dev/null || true
    fi
done

# 5a-3. Wire QuickSettings Media, Ring/Vibrate, and Call volume sliders + DND ringer silence
#       directly to Android AudioManager via `/usr/local/bin/omarchy-audio-output-volume`
#       (event-driven on sheet open / user action; zero background polling).
for qsrel in \
    "usr/share/omamobile/shell/plugins/omamobile.quicksettings/QuickSettings.qml" \
    "usr/share/omarchy/shell/plugins/omamobile.quicksettings/QuickSettings.qml" \
    "home/andy/.config/omarchy/plugins/omamobile.quicksettings/QuickSettings.qml"; do
    qsp="$ROOTFS/$qsrel"
    if [[ -f "$qsp" ]] && ! grep -q "andy-audio-ringer-v1" "$qsp"; then
        python3 - "$qsp" <<'PY' 2>/dev/null || true
import pathlib, sys
p = pathlib.Path(sys.argv[1])
t = p.read_text()
orig = t

t = t.replace(
    '      case 2: brightness.refresh(); break',
    '      case 2: brightness.refresh(); audio.refresh(); break',
    1,
)

t = t.replace(
    '      Commons.IpcRegistry.call("notifications", "setDnd", [enabled ? "on" : "off"])',
    '      Commons.IpcRegistry.call("notifications", "setDnd", [enabled ? "on" : "off"])\n'
    '      Quickshell.execDetached(["/usr/local/bin/omarchy-audio-output-volume", "dnd", enabled ? "on" : "off"])\n'
    '      audioRefreshSoon.restart()',
    1,
)

old_audio = """  QtObject {
    id: audio

    // PipeWire names no default sink until something uses one (a volume key
    // through wpctl did), which left the row "No audio output" after boot.
    // Fall back to the first audio sink until it does.
    readonly property var sink: Pipewire.defaultAudioSink || firstSink()

    function firstSink() {
      var nodes = Pipewire.nodes ? Pipewire.nodes.values : []
      for (var i = 0; i < nodes.length; i++) {
        var node = nodes[i]
        if (node && node.isSink && !node.isStream && node.audio) return node
      }
      return null
    }
    readonly property bool available: !!sink && !!sink.audio
    readonly property real volume: available ? Math.min(1, sink.audio.volume) : 0
    readonly property bool muted: available ? sink.audio.muted : false
    readonly property string icon: {
      if (!available) return "󰖁"
      if (muted) return "󰖁"
      if (volume >= 0.67) return "󰕾"
      if (volume >= 0.34) return "󰖀"
      return "󰕿"
    }

    function setVolume(value) {
      if (!available) return
      sink.audio.volume = Math.max(0, Math.min(1, value))
      if (sink.audio.muted && value > 0) sink.audio.muted = false
    }

    function toggleMute() {
      if (available) sink.audio.muted = !sink.audio.muted
    }
  }"""

new_audio = """  // andy-audio-ringer-v1
  QtObject {
    id: audio

    readonly property var sink: Pipewire.defaultAudioSink || firstSink()

    function firstSink() {
      var nodes = Pipewire.nodes ? Pipewire.nodes.values : []
      for (var i = 0; i < nodes.length; i++) {
        var node = nodes[i]
        if (node && node.isSink && !node.isStream && node.audio) return node
      }
      return null
    }

    property bool andyBacked: false
    property real andyMedia: 0.5
    property bool andyMuted: false
    property real ringVolume: 0.5
    property real callVolume: 0.5
    property string ringerMode: "normal"
    property bool vibrateOnRing: true
    property var pendingWrite: null

    readonly property bool hasPw: !!sink && !!sink.audio
    readonly property bool available: hasPw || andyBacked
    readonly property real volume: hasPw ? Math.min(1, sink.audio.volume) : andyMedia
    readonly property bool muted: hasPw ? sink.audio.muted : andyMuted
    readonly property string icon: {
      if (!available) return "󰖁"
      if (muted || volume <= 0.001) return "󰖁"
      if (volume >= 0.67) return "󰕾"
      if (volume >= 0.34) return "󰖀"
      return "󰕿"
    }
    readonly property string ringIcon: {
      if (ringerMode === "silent") return "󰂛"
      if (ringerMode === "vibrate" || ringVolume <= 0.001) return "󰕳"
      return "󰂚"
    }
    readonly property string callIcon: "󰏲"

    function refresh() {
      if (!audioRead.running) audioRead.running = true
    }

    function applyStateJson(raw) {
      try {
        var d = JSON.parse(String(raw || "").trim())
        if (!d || typeof d !== "object") return
        andyBacked = true
        if (isFinite(d.mediaPercent)) andyMedia = Math.max(0, Math.min(1, d.mediaPercent / 100))
        if (d.muted !== undefined) andyMuted = !!d.muted
        if (isFinite(d.ringPercent)) ringVolume = Math.max(0, Math.min(1, d.ringPercent / 100))
        if (isFinite(d.callPercent)) callVolume = Math.max(0, Math.min(1, d.callPercent / 100))
        if (typeof d.ringerMode === "string" && d.ringerMode.length > 0) ringerMode = d.ringerMode
        if (d.vibrateOnRing !== undefined) vibrateOnRing = !!d.vibrateOnRing
      } catch (e) {}
    }

    function queueWrite(cmd) {
      pendingWrite = cmd
      if (!audioWrite.running) flush()
    }

    function flush() {
      if (!pendingWrite) return
      audioWrite.command = pendingWrite
      pendingWrite = null
      audioWrite.running = true
    }

    function setVolume(value) {
      var v = Math.max(0, Math.min(1, value))
      if (hasPw) {
        sink.audio.volume = v
        if (sink.audio.muted && v > 0) sink.audio.muted = false
        return
      }
      if (!andyBacked) return
      andyMedia = v
      andyMuted = (v <= 0.001)
      queueWrite(["/usr/local/bin/omarchy-audio-output-volume", "set", String(Math.round(v * 100)), "media"])
    }

    function toggleMute() {
      if (hasPw) {
        sink.audio.muted = !sink.audio.muted
        return
      }
      if (!andyBacked) return
      var nextPct = (andyMuted || andyMedia <= 0.001) ? 50 : 0
      andyMedia = nextPct / 100
      andyMuted = (nextPct === 0)
      queueWrite(["/usr/local/bin/omarchy-audio-output-volume", "set", String(nextPct), "media"])
    }

    function setRingVolume(value) {
      if (!andyBacked) return
      var v = Math.max(0, Math.min(1, value))
      ringVolume = v
      if (v > 0.001) ringerMode = "normal"
      else if (ringerMode === "normal") ringerMode = "vibrate"
      queueWrite(["/usr/local/bin/omarchy-audio-output-volume", "set", String(Math.round(v * 100)), "ring"])
    }

    function cycleRinger() {
      if (!andyBacked) return
      if (ringerMode === "normal") {
        ringerMode = "vibrate"
        ringVolume = 0
      } else if (ringerMode === "vibrate") {
        ringerMode = "silent"
        ringVolume = 0
        vibrateOnRing = false
      } else {
        ringerMode = "normal"
        vibrateOnRing = true
        if (ringVolume <= 0.001) ringVolume = 0.5
      }
      queueWrite(["/usr/local/bin/omarchy-audio-output-volume", "ringer", ringerMode])
    }

    function setCallVolume(value) {
      if (!andyBacked) return
      var v = Math.max(0, Math.min(1, value))
      callVolume = v
      queueWrite(["/usr/local/bin/omarchy-audio-output-volume", "set", String(Math.round(v * 100)), "call"])
    }

    function toggleCallMute() {
      if (!andyBacked) return
      var nextPct = (callVolume <= 0.08) ? 60 : 0
      callVolume = nextPct / 100
      queueWrite(["/usr/local/bin/omarchy-audio-output-volume", "set", String(nextPct), "call"])
    }
  }

  Process {
    id: audioRead
    command: ["/usr/local/bin/omarchy-audio-output-volume", "state"]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: audio.applyStateJson(text)
    }
  }

  Process {
    id: audioWrite
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        if (!audio.pendingWrite) audio.applyStateJson(text)
      }
    }
    onExited: audio.flush()
  }

  Timer {
    id: audioRefreshSoon
    interval: 180
    onTriggered: audio.refresh()
  }"""

old_slider = """            SliderRow {
              visible: root.expanded
              width: parent.width
              icon: audio.icon
              value: audio.volume
              available: audio.available
              unavailableText: "No audio output"
              onMoved: function(value) { audio.setVolume(value) }
              onIconClicked: audio.toggleMute()
            }"""

new_slider = """            SliderRow {
              visible: root.expanded
              width: parent.width
              icon: audio.icon
              value: audio.volume
              available: audio.available
              unavailableText: "No audio output"
              onMoved: function(value) { audio.setVolume(value) }
              onIconClicked: audio.toggleMute()
            }

            SliderRow {
              visible: root.expanded && audio.andyBacked
              width: parent.width
              icon: audio.ringIcon
              value: audio.ringVolume
              available: audio.andyBacked
              onMoved: function(value) { audio.setRingVolume(value) }
              onIconClicked: audio.cycleRinger()
            }

            SliderRow {
              visible: root.expanded && audio.andyBacked
              width: parent.width
              icon: audio.callIcon
              value: audio.callVolume
              available: audio.andyBacked
              onMoved: function(value) { audio.setCallVolume(value) }
              onIconClicked: audio.toggleCallMute()
            }"""

if old_audio in t:
    t = t.replace(old_audio, new_audio, 1)
if old_slider in t:
    t = t.replace(old_slider, new_slider, 1)

if t != orig:
    p.write_text(t)
PY
        rm -rf "$ROOTFS/home/andy/.cache/quickshell" "$ROOTFS/home/andy/.cache/qmlcache" 2>/dev/null || true
    fi
done

# 5a. Convert App Switcher (`Switcher.qml`) `ScreencopyView` from continuous 120 Hz `live: true`
#     to instant RAM-cached (`tmpfs`) thumbnails under one-shot `ScreencopyView` (`live: false`).
#     Because `PanelWindow.visible = false` releases Qt SceneGraph GPU textures on hide, keeping a
#     lightweight `grabToImage` JPEG in `$XDG_RUNTIME_DIR` (`tmpfs`) lets every card render its real
#     window screenshot at 0 ms on swipe-up (with an app-icon fallback for brand-new windows), while
#     `ScreencopyView` refreshes cleanly on top once `hasContent` arrives.
for srel in \
    "usr/share/omamobile/shell/plugins/omamobile.switcher/Switcher.qml" \
    "usr/share/omarchy/shell/plugins/omamobile.switcher/Switcher.qml" \
    "home/andy/.config/omarchy/plugins/omamobile.switcher/Switcher.qml"; do
    sp="$ROOTFS/$srel"
    if [[ -f "$sp" ]] && ! grep -q "andy-switcher-instant-v3" "$sp"; then
        python3 - "$sp" <<'PY' 2>/dev/null || true
import pathlib, re, sys
p = pathlib.Path(sys.argv[1])
t = p.read_text()
replacement = """          // andy-switcher-instant-v3
          property int thumbVersion: 0
          readonly property string thumbKey: (root.addressOf(slot.modelData) || String(slot.modelData ? slot.modelData.appId : "win")).replace(/[^A-Za-z0-9._-]/g, "_")
          readonly property string thumbFile: (Quickshell.env("XDG_RUNTIME_DIR") || "/tmp") + "/omamobile-switcher-" + thumbKey + ".jpg"
          readonly property string fallbackIconSource: {
            var id = slot.modelData ? String(slot.modelData.appId || "") : ""
            if (!id) return ""
            var e = typeof DesktopEntries.heuristicLookup === "function" ? DesktopEntries.heuristicLookup(id) : DesktopEntries.byId(id)
            var icon = e && e.icon ? String(e.icon) : ""
            if (!icon) return ""
            if (icon.charAt(0) === "/") return "file://" + icon
            return "image://icon/" + icon
          }

          Image {
            anchors.centerIn: parent
            width: Style.space(64)
            height: Style.space(64)
            sourceSize: Qt.size(width, height)
            source: card.fallbackIconSource
            visible: source !== "" && thumbImg.status !== Image.Ready && !preview.hasContent
            opacity: 0.7
          }

          Image {
            id: thumbImg
            anchors.fill: parent
            anchors.margins: card.border.width
            fillMode: Image.PreserveAspectCrop
            asynchronous: false
            cache: false
            source: card.thumbFile ? ("file://" + card.thumbFile + (card.thumbVersion > 0 ? ("?v=" + card.thumbVersion) : "")) : ""
            visible: status === Image.Ready
          }

          ScreencopyView {
            id: preview
            anchors.fill: parent
            anchors.margins: card.border.width
            captureSource: root.opened && !root.closingAll && !card.closing ? slot.modelData : null
            live: false
            opacity: hasContent ? 1 : 0
            Component.onCompleted: if (captureSource) Qt.callLater(captureFrame)
            onCaptureSourceChanged: if (captureSource) Qt.callLater(captureFrame)
            onHasContentChanged: if (hasContent && root.opened) saveThumb.restart()
          }

          Timer {
            id: saveThumb
            interval: 80
            onTriggered: {
              if (!root.opened || !preview.hasContent || !card.thumbFile) return
              var w = Math.max(120, Math.round(card.width))
              var h = Math.max(120, Math.round(card.height))
              preview.grabToImage(function(res) {
                if (res && card.thumbFile) {
                  res.saveToFile(card.thumbFile)
                  card.thumbVersion += 1
                }
              }, Qt.size(w, h))
            }
          }"""
# Replace the entire ScreencopyView { ... } block (balanced braces, works for vanilla, v1, or v2)
m = re.search(r'[ \t]*ScreencopyView\s*\{', t)
if m:
    start = m.start()
    brace = t.find('{', start)
    depth = 0
    end = -1
    for i in range(brace, len(t)):
        if t[i] == '{':
            depth += 1
        elif t[i] == '}':
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    if end > start:
        p.write_text(t[:start] + replacement + t[end:])
PY
        rm -rf "$ROOTFS/home/andy/.cache/quickshell" "$ROOTFS/home/andy/.cache/qmlcache" 2>/dev/null || true
    fi
done

# 5b. Wire omamobile QuickSettings tiles (Mobile Data, Hotspot, Airplane mode) and the Mobile Network
#     settings page (`omamobile.mobilenetwork`) to `org.andy.Telephony` / `org.andy.Nfc` (Varlink via
#     `andy call` and `omamobile_varlink`) and `nmcli`.
cat > "$ROOTFS/usr/local/bin/omamobile-sit" <<'SIT_EOF'
#!/usr/bin/env bash
set -euo pipefail
bool() { [[ "${1:-on}" == "off" || "${1:-on}" == "0" || "${1:-on}" == "false" ]] && echo false || echo true; }
case "${1:-}" in
    data)
        exec andy call org.andy.Telephony.SetMobileData "{\"enabled\":$(bool "${2:-on}")}" >/dev/null
        ;;
    roaming)
        exec andy call org.andy.Telephony.SetDataRoaming "{\"enabled\":$(bool "${2:-on}")}" >/dev/null
        ;;
    *)
        exit 0
        ;;
esac
SIT_EOF
chmod 0755 "$ROOTFS/usr/local/bin/omamobile-sit"

cat > "$ROOTFS/usr/local/bin/omamobile-mobile-network" <<'MNET_EOF'
#!/usr/bin/env bash
set -euo pipefail
bool() { [[ "${1:-on}" == "off" || "${1:-on}" == "0" || "${1:-on}" == "false" ]] && echo false || echo true; }
cmd="${1:-status}"
case "$cmd" in
    data)
        exec andy call org.andy.Telephony.SetMobileData "{\"enabled\":$(bool "${2:-on}")}" >/dev/null
        ;;
    roaming)
        exec andy call org.andy.Telephony.SetDataRoaming "{\"enabled\":$(bool "${2:-on}")}" >/dev/null
        ;;
    modem)
        # On andy, the cellular modem runs on stock Android RIL; toggling maps to airplane mode inverse.
        if [[ "$(bool "${2:-on}")" == "false" ]]; then
            exec andy call org.andy.Telephony.SetAirplaneMode '{"enabled":true}' >/dev/null
        else
            exec andy call org.andy.Telephony.SetAirplaneMode '{"enabled":false}' >/dev/null
        fi
        ;;
    apn|attach-apn)
        exit 0
        ;;
    status|*)
        python3 - <<'PY'
import json, sys
sys.path.insert(0, "/usr/lib/omamobile")
try:
    from omamobile_varlink import call
    m = call("org.andy.Telephony.GetState").get("state") or {}
except Exception:
    m = {}
present = bool(m.get("present", False))
sim_ready = bool(m.get("simReady"))
reg_state = str(m.get("registration") or "unknown")
registered = reg_state in ("home", "roaming")
roam_now = reg_state == "roaming"
data_en = bool(m.get("mobileData"))
roam_allow = bool(m.get("dataRoaming", True))
airplane = bool(m.get("airplaneMode", False))
op = str(m.get("operatorName") or "")
tech = str(m.get("accessTechnology") or "")
sig = int(m.get("signalQuality") or 0)
reg = "roaming" if roam_now else ("home" if registered else ("not-registered" if airplane else "searching"))
sim_state = "ready" if sim_ready else ("absent" if m and not present else "unknown")
out = {
    "installed": True,
    "running": not airplane,
    "stage": "running",
    "carrier": op,
    "tech": tech,
    "registration": reg,
    "signal": sig if registered else -1,
    "sim": {"state": sim_state, "pin_lock": "off"},
    "data": {"available": True, "enabled": data_en, "up": data_en and registered},
    "roaming": {"allowed": roam_allow, "now": roam_now},
    "apn": {"in_use": "carrier-default", "source": "carrier-database", "configured": "auto", "attach_source": "same"},
    "modem": {"available": True, "enabled": not airplane, "running": not airplane, "started": True, "provisioned": True, "restart_needed": False, "sleep_blocked": False},
}
print(json.dumps(out))
PY
        ;;
esac
MNET_EOF
chmod 0755 "$ROOTFS/usr/local/bin/omamobile-mobile-network"

cat > "$ROOTFS/usr/local/bin/rfkill" <<'RFK_EOF'
#!/usr/bin/env bash
# Generic `rfkill` adapter for `omamobile.quicksettings` Airplane mode + NFC tiles backed by `andy`.
set -euo pipefail
case "${1:-}" in
    block)
        [[ "${2:-}" == "wlan" ]] && exec andy call org.andy.Telephony.SetAirplaneMode '{"enabled":true}' >/dev/null
        [[ "${2:-}" == "nfc" ]] && { andy call org.andy.Nfc.SetEnabled '{"enabled":false}' >/dev/null 2>&1 || true; exit 0; }
        exit 0
        ;;
    unblock)
        [[ "${2:-}" == "wlan" ]] && exec andy call org.andy.Telephony.SetAirplaneMode '{"enabled":false}' >/dev/null
        [[ "${2:-}" == "nfc" ]] && { andy call org.andy.Nfc.SetEnabled '{"enabled":true}' >/dev/null 2>&1 || true; exit 0; }
        exit 0
        ;;
    *)
        python3 - <<'PY' 2>/dev/null || printf 'wlan unblocked\nbluetooth unblocked\nwwan unblocked\n'
import sys
sys.path.insert(0, "/usr/lib/omamobile")
from omamobile_varlink import Connection
with Connection() as c:
    try:
        airplane = bool((c.call("org.andy.Telephony.GetState").get("state") or {}).get("airplaneMode"))
    except Exception:
        airplane = False
    state = "blocked" if airplane else "unblocked"
    print(f"wlan {state}\nbluetooth {state}\nwwan {state}")
    try:
        nfc = c.call("org.andy.Nfc.GetState")
        if nfc.get("available"):
            print("nfc " + ("unblocked" if nfc.get("enabled") else "blocked"))
    except Exception:
        pass
PY
        ;;
esac
RFK_EOF
chmod 0755 "$ROOTFS/usr/local/bin/rfkill"

# Patch `tile-state.sh` cleanly so Mobile Data tile reads live `omamobile-mobile-network status`
# when `/run/omamobile-sit/state.json` is absent (zero-systemd Andy container).
for rel in \
    "usr/share/omamobile/shell/plugins/omamobile.quicksettings/tile-state.sh" \
    "home/andy/.config/omarchy/plugins/omamobile.quicksettings/tile-state.sh"; do
    ts="$ROOTFS/$rel"
    if [[ -f "$ts" ]] && ! grep -q "omamobile-mobile-network status" "$ts"; then
        python3 - "$ts" <<'PY' 2>/dev/null || true
import pathlib, sys
p = pathlib.Path(sys.argv[1])
t = p.read_text()
needle = 'state=${OMAMOBILE_SIT_STATE:-/run/omamobile-sit/state.json}\nif have omamobile-sit && [ -r "$state" ] && have python3; then'
inject = '''state=${OMAMOBILE_SIT_STATE:-/run/omamobile-sit/state.json}
if have omamobile-mobile-network && [ ! -r "$state" ] && have python3; then
  t omamobile-mobile-network status | python3 -I -c '
import json, sys
try:
    s = json.load(sys.stdin)
except Exception:
    print("data=none"); sys.exit(0)
d = s.get("data") or {}
print("data=" + ("on" if d.get("enabled") else "off"))
sig = int(s.get("signal", -1))
print("data_signal=%d" % sig)
words = [w for w in (str(s.get("carrier") or "").strip(), str(s.get("tech") or "").strip()) if w]
print("data_status=" + (" ".join(words) if words else "No signal"))
'
elif have omamobile-sit && [ -r "$state" ] && have python3; then'''
if needle in t:
    p.write_text(t.replace(needle, inject, 1))
PY
        chmod 0755 "$ts"
    fi
done

# Ensure QuickSettings default tile layout includes Hotspot right on page 1 alongside Mobile data & Airplane!
for rel in \
    "usr/share/omamobile/shell/plugins/omamobile.quicksettings/TilesModel.js" \
    "home/andy/.config/omarchy/plugins/omamobile.quicksettings/TilesModel.js"; do
    tm="$ROOTFS/$rel"
    if [[ -f "$tm" ]] && ! grep -q '"mobile-data", "hotspot"' "$tm"; then
        sed -i 's/"mobile-data", "rotation-lock", "airplane", "location",/"mobile-data", "hotspot", "airplane", "location",/' "$tm"
    fi
done


# 6. Replace GTK symbolic icon names in Squeekboard YAML layouts with crisp Nerd Font `label:` glyphs,
#    and ship clean Nerd Font overrides for built-in numeric/phone/PIN layouts (no literal "icon" keys).
for kb_dir in \
    "$ROOTFS/usr/share/omamobile/squeekboard/keyboards" \
    "$ROOTFS/home/andy/.local/share/squeekboard/keyboards"; do
    if [[ -d "$kb_dir" ]]; then
        find "$kb_dir" -type f -name '*.yaml' | while IFS= read -r yf; do
            if grep -q 'icon: "' "$yf" 2>/dev/null; then
                sed -i \
                    -e 's/icon: "key-shift"/label: "󰘶"/g' \
                    -e 's/icon: "edit-clear-symbolic"/label: "󰁮"/g' \
                    -e 's/icon: "keyboard-mode-symbolic"/label: "󰖟"/g' \
                    -e 's/icon: "key-enter"/label: "󰌑"/g' \
                    -e 's/icon: "go-up-symbolic"/label: "󰘶"/g' \
                    "$yf"
            fi
        done
    fi
done
if [[ -d "$ROOTFS/home/andy" ]]; then
    mkdir -p "$ROOTFS/home/andy/.local/share/squeekboard/keyboards/number" \
             "$ROOTFS/home/andy/.local/share/squeekboard/keyboards/pin"
    cat > "$ROOTFS/home/andy/.local/share/squeekboard/keyboards/number/us.yaml" <<'SQ_NUM_EOF'
---
outlines:
    default: { width: 72, height: 50 }
    action:  { width: 72, height: 50 }
    wide:    { width: 144, height: 50 }
    strip:   { width: 90, height: 34 }

views:
    base:
        - "Mic Paste Emoji Hide"
        - "( 1 2 3 )"
        - "# 4 5 6 +"
        - "* 7 8 9 -"
        - "BackSpace 0 space Return"

buttons:
    Mic:
        outline: "strip"
        label: "󰍬 Mic"
        keysym: "XF86Dictate"
    Paste:
        outline: "strip"
        label: "󰅌 Paste"
        keysym: "XF86Paste"
    Emoji:
        outline: "strip"
        label: "󰞅 Emoji"
        keysym: "XF86EmojiPicker"
    Hide:
        outline: "strip"
        label: "󰌐 Hide"
        keysym: "XF86Keyboard"
    BackSpace:
        outline: "action"
        label: "󰁮"
        keysym: "BackSpace"
    space:
        outline: "wide"
        label: "␣"
        text: " "
    Return:
        outline: "action"
        label: "󰌑"
        keysym: "Return"
SQ_NUM_EOF
    cp -f "$ROOTFS/home/andy/.local/share/squeekboard/keyboards/number/us.yaml" \
          "$ROOTFS/home/andy/.local/share/squeekboard/keyboards/number/us_wide.yaml"
    cp -f "$ROOTFS/home/andy/.local/share/squeekboard/keyboards/number/us.yaml" \
          "$ROOTFS/home/andy/.local/share/squeekboard/keyboards/pin/us.yaml"
    cp -f "$ROOTFS/home/andy/.local/share/squeekboard/keyboards/number/us.yaml" \
          "$ROOTFS/home/andy/.local/share/squeekboard/keyboards/pin/us_wide.yaml"
    chmod 0644 "$ROOTFS/home/andy/.local/share/squeekboard/keyboards/number/"*.yaml \
               "$ROOTFS/home/andy/.local/share/squeekboard/keyboards/pin/"*.yaml
    chown -R "$TARGET_UID:$TARGET_GID" "$ROOTFS/home/andy/.local/share/squeekboard" 2>/dev/null || true
fi

# 6b. Fix live Omarchy theme switching (`quickshell` + Squeekboard):
#     1) Wrap `/usr/local/bin/omarchy-shell` so `omarchy-theme-set` IPC always finds the active
#        nested Hyprland `omarchy-shell-*.sock` (even when outer `WAYLAND_DISPLAY=wayland-0` is set).
#     2) Add kernel-inotify `FileView` watchers on `theme.name` / `theme.generation` in `Color.qml`
#        (zero polling, 0% CPU) so `Commons.Color` + `Style` always reload immediately on theme change.
#     3) Ensure `~/.config/omarchy/hooks/theme-set.d/50-omamobile-keyboard` always runs
#        `omamobile-keyboard-theme --import --restart` (with direct `setsid -f squeekboard` fallback)
#        and sync `keyboard.css` + `gtk-3.0/gtk.css` `@import` at boot from the active theme.
if [[ -x "$ROOTFS/usr/share/omarchy/bin/omarchy-shell" ]]; then
    cat > "$ROOTFS/usr/local/bin/omarchy-shell" <<'OMSH_EOF'
#!/usr/bin/env bash
export OMARCHY_PATH="${OMARCHY_PATH:-/usr/share/omarchy}"
runtime_dir="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
cur_id=$(printf '%s\n%s' "$OMARCHY_PATH/shell" "${WAYLAND_DISPLAY:-}" | md5sum | cut -c1-16)
if [[ ! -S "$runtime_dir/omarchy-shell-$cur_id.sock" ]]; then
    for wl in "$runtime_dir"/wayland-[0-9]*; do
        [[ -S "$wl" ]] || continue
        wl_name="${wl##*/}"
        cand_id=$(printf '%s\n%s' "$OMARCHY_PATH/shell" "$wl_name" | md5sum | cut -c1-16)
        if [[ -S "$runtime_dir/omarchy-shell-$cand_id.sock" ]]; then
            export WAYLAND_DISPLAY="$wl_name"
            break
        fi
    done
fi
exec /usr/share/omarchy/bin/omarchy-shell "$@"
OMSH_EOF
    chmod 0755 "$ROOTFS/usr/local/bin/omarchy-shell"
fi

# Prevent spurious "Theme not applied everywhere: omarchy-theme-set-browser failed" toasts
# in unprivileged MS_NOSUID containers when Chromium/Chrome/Edge/Brave are not installed.
if [[ ! -x "$ROOTFS/usr/bin/chromium" && ! -x "$ROOTFS/usr/bin/google-chrome-stable" && ! -x "$ROOTFS/usr/bin/brave" ]]; then
    cat > "$ROOTFS/usr/local/bin/omarchy-theme-set-browser" <<'BR_EOF'
#!/usr/bin/env bash
exit 0
BR_EOF
    chmod 0755 "$ROOTFS/usr/local/bin/omarchy-theme-set-browser"
fi

COLOR_QML="$ROOTFS/usr/share/omarchy/shell/Commons/Color.qml"
if [[ -f "$COLOR_QML" ]] && ! grep -q "andy-theme-watch-v2" "$COLOR_QML"; then
    python3 - "$COLOR_QML" <<'PY' 2>/dev/null || true
import pathlib, re, sys
p = pathlib.Path(sys.argv[1])
t = p.read_text()
# Strip any previous v1 block cleanly
t = re.sub(r'\n  // andy-theme-watch-v1:.*?property FileView themeGenFile: FileView \{.*?\n  \}\n', '\n', t, flags=re.S)
idx = t.rfind("}")
if idx > 0:
    snippet = """
  // andy-theme-watch-v2: kernel-inotify fallback so theme switches always reload
  // colors.toml + shell.toml from the new directory inode immediately.
  function reloadCurrentTheme() {
    colorsFile.path = ""
    colorsFile.path = root.currentThemePath + "/colors.toml"
    shellFile.path = ""
    shellFile.path = root.currentThemePath + "/shell.toml"
    Style.scheduleRefresh()
  }
  property FileView themeNameFile: FileView {
    id: themeNameFile
    path: root.stateHome + "/omarchy/current/theme.name"
    watchChanges: true
    printErrors: false
    onFileChanged: root.reloadCurrentTheme()
  }
  property FileView themeGenFile: FileView {
    id: themeGenFile
    path: root.stateHome + "/omarchy/current/theme.generation"
    watchChanges: true
    printErrors: false
    onFileChanged: root.reloadCurrentTheme()
  }
"""
    p.write_text(t[:idx] + snippet + t[idx:])
PY
    rm -rf "$ROOTFS/home/andy/.cache/quickshell" "$ROOTFS/home/andy/.cache/qmlcache" 2>/dev/null || true
fi

if [[ -d "$ROOTFS/home/andy" ]]; then
    mkdir -p "$ROOTFS/home/andy/.config/omarchy/hooks/theme-set.d" \
             "$ROOTFS/home/andy/.config/gtk-3.0" \
             "$ROOTFS/home/andy/.local/state/omamobile"
    rm -f "$ROOTFS/home/andy/.config/omarchy/hooks/theme-set.d/50-omamobile-keyboard"
    cat > "$ROOTFS/home/andy/.config/omarchy/hooks/theme-set.d/50-omamobile-keyboard" <<'KBHOOK_EOF'
#!/usr/bin/env bash
# Push the new palette to the running omarchy-shell immediately, regenerate
# Squeekboard CSS from the active Omarchy theme, guarantee gtk.css @import,
# and restart Squeekboard cleanly in zero-systemd containers.
theme_dir="${XDG_STATE_HOME:-$HOME/.local/state}/omarchy/current/theme"
if [[ -f "$theme_dir/colors.toml" && -x /usr/local/bin/omarchy-shell ]]; then
    colors_b64=$(base64 -w 0 "$theme_dir/colors.toml" 2>/dev/null || true)
    shell_b64=""
    [[ -f "$theme_dir/shell.toml" ]] && shell_b64=$(base64 -w 0 "$theme_dir/shell.toml" 2>/dev/null || true)
    /usr/local/bin/omarchy-shell -q shell applyTheme "$colors_b64" "$shell_b64" || true
fi
if command -v omamobile-keyboard-theme >/dev/null 2>&1; then
    omamobile-keyboard-theme --import --restart || true
    sleep 0.4
    if ! pgrep -x squeekboard >/dev/null 2>&1; then
        setsid -f squeekboard >/dev/null 2>&1 </dev/null || true
    fi
fi
KBHOOK_EOF
    chmod 0755 "$ROOTFS/home/andy/.config/omarchy/hooks/theme-set.d/50-omamobile-keyboard"

    # Also regenerate keyboard.css + gtk.css @import immediately at boot from active theme colors.toml
    # so Squeekboard never boots with a stale Tokyo Night stylesheet.
    if [[ -f "$ROOTFS/usr/bin/omamobile-keyboard-theme" && -f "$ROOTFS/home/andy/.local/state/omarchy/current/theme/colors.toml" ]]; then
        OMAMOBILE_KEYBOARD_COLORS="$ROOTFS/home/andy/.local/state/omarchy/current/theme/colors.toml" \
        OMAMOBILE_KEYBOARD_FONT="" \
        python3 "$ROOTFS/usr/bin/omamobile-keyboard-theme" --print \
            > "$ROOTFS/home/andy/.local/state/omamobile/keyboard.css.tmp" 2>/dev/null \
            && mv -f "$ROOTFS/home/andy/.local/state/omamobile/keyboard.css.tmp" \
                     "$ROOTFS/home/andy/.local/state/omamobile/keyboard.css" || rm -f "$ROOTFS/home/andy/.local/state/omamobile/keyboard.css.tmp"
        python3 - "$ROOTFS/home/andy/.config/gtk-3.0/gtk.css" <<'PY' 2>/dev/null || true
import pathlib, sys
p = pathlib.Path(sys.argv[1])
mark = "/* omamobile-keyboard-theme */"
line = '@import url("file:///home/andy/.local/state/omamobile/keyboard.css"); ' + mark
lines = p.read_text().splitlines() if p.exists() else []
kept = [l for l in lines if mark not in l]
new = [line] + kept
if new != lines:
    p.write_text("\n".join(new) + "\n")
PY
    fi
    chown -R "$TARGET_UID:$TARGET_GID" \
        "$ROOTFS/home/andy/.config/omarchy/hooks" \
        "$ROOTFS/home/andy/.config/gtk-3.0" \
        "$ROOTFS/home/andy/.local/state/omamobile" 2>/dev/null || true
fi

# 7. Firefox AutoConfig mobile viewport fit + Wayland OSK (`text-input-v3` / `ui.osk.enabled`).
FF_PREF_DIR="$ROOTFS/usr/lib/firefox/defaults/pref"
FF_CFG="$ROOTFS/usr/lib/firefox/andy.cfg"
if [[ -d "$ROOTFS/usr/lib/firefox" ]] && ! grep -q "andy-ff-v3" "$FF_CFG" 2>/dev/null; then
    mkdir -p "$FF_PREF_DIR"
    cat > "$FF_PREF_DIR/autoconfig.js" <<'FF_AC'
pref("general.config.filename", "andy.cfg");
pref("general.config.obscure_value", 0);
FF_AC
    cat > "$FF_CFG" <<'FF_CFG_EOF'
// andy-ff-v3: mobile layout fit (~584 CSS px on 1080px display) + Wayland touch & OSK
defaultPref("layout.css.devPixelsPerPx", "1.85");
defaultPref("browser.uidensity", 1);
defaultPref("browser.tabs.inTitlebar", 0);
defaultPref("apz.allow_zooming", true);
defaultPref("dom.w3c_touch_events.enabled", 1);
defaultPref("ui.touch.enabled", true);
defaultPref("ui.osk.enabled", true);
defaultPref("widget.wayland.vsync.enabled", true);
FF_CFG_EOF
    chmod 0644 "$FF_PREF_DIR/autoconfig.js" "$FF_CFG"
    rm -f "$ROOTFS/usr/lib/firefox/distribution/policies.json"
fi

# 7b. Allow `omarchy-launch-webapp` (both `/usr/bin/omarchy-launch-webapp` and `/usr/share/omarchy/bin/omarchy-launch-webapp`)
#     and `uwsm-app` GPU env isolation to fall back cleanly to hardware-accelerated Firefox
#     on mobile ARM64 where Chromium is omitted. Never follow symlinks outside `$ROOTFS`.
for WEBAPP_BIN in \
    "$ROOTFS/usr/bin/omarchy-launch-webapp" \
    "$ROOTFS/usr/share/omarchy/bin/omarchy-launch-webapp"; do
    if [[ -f "$WEBAPP_BIN" && ! -L "$WEBAPP_BIN" ]] && ! grep -q "andy-firefox-webapp-fallback-v3" "$WEBAPP_BIN"; then
        TMP_WB="${WEBAPP_BIN}.andy.tmp"
        {
            head -n 1 "$WEBAPP_BIN"
            cat <<'WB_EOF'
# andy-firefox-webapp-fallback-v3
if ! command -v chromium >/dev/null 2>&1 && ! command -v google-chrome-stable >/dev/null 2>&1 && ! command -v brave >/dev/null 2>&1 && [ -x /usr/bin/firefox ]; then
  unset GALLIUM_DRIVER VTEST_SOCKET_NAME QS_DISABLE_DMABUF
  if [ -c /dev/kgsl-3d0 ]; then
    export VK_ICD_FILENAMES="/usr/share/vulkan/icd.d/freedreno_icd.json"
    export MESA_LOADER_DRIVER_OVERRIDE="zink"
    export LD_PRELOAD="/usr/local/lib/libandy_kgsl_egl.so"
  fi
  export MOZ_ENABLE_WAYLAND=1
  for _arg in "$@"; do
    case "$_arg" in
      --app=http://*| --app=https://*) _url="${_arg#--app=}"; exec setsid -f /usr/bin/firefox --new-window "$_url" >/dev/null 2>&1 < /dev/null ;;
      http://*|https://*) exec setsid -f /usr/bin/firefox --new-window "$_arg" >/dev/null 2>&1 < /dev/null ;;
    esac
  done
  [ -n "${1:-}" ] && exec setsid -f /usr/bin/firefox --new-window "${1#--app=}" >/dev/null 2>&1 < /dev/null
fi
WB_EOF
            tail -n +2 "$WEBAPP_BIN"
        } > "$TMP_WB"
        mv -f "$TMP_WB" "$WEBAPP_BIN"
        chmod 0755 "$WEBAPP_BIN"
    fi
done
if [[ -f "$ROOTFS/usr/bin/omarchy-launch-webapp" && ! -L "$ROOTFS/usr/bin/omarchy-launch-webapp" && -d "$ROOTFS/usr/share/omarchy/bin" ]]; then
    ln -sfn /usr/bin/omarchy-launch-webapp "$ROOTFS/usr/share/omarchy/bin/omarchy-launch-webapp"
fi

# Hide desktop systemd-only `uuctl.desktop` (`uwsm` rofi unit picker) in zero-systemd `andy` containers.
UUCTL_DESKTOP="$ROOTFS/usr/share/applications/uuctl.desktop"
if [[ -f "$UUCTL_DESKTOP" && ! -L "$UUCTL_DESKTOP" ]] && ! grep -q "^NoDisplay=" "$UUCTL_DESKTOP"; then
    printf 'NoDisplay=true\n' >> "$UUCTL_DESKTOP"
fi

# Prevent `omamobile-launch` from cross-focusing Linux apps (e.g. `firefox`, `discord`, `chrome`)
# when launching an Android `.desktop` entry (`andy-android-<pkg>`) whose reverse-DNS suffix matches.
OM_LAUNCH="$ROOTFS/usr/bin/omamobile-launch"
if [[ -f "$OM_LAUNCH" && ! -L "$OM_LAUNCH" ]] && ! grep -q "andy-android-matcher-v1" "$OM_LAUNCH"; then
    python3 - "$OM_LAUNCH" <<'PY' 2>/dev/null || true
import pathlib, sys
p = pathlib.Path(sys.argv[1])
t = p.read_text()
needle = 'def matchers(app_id, entry):\n    """(window classes, web-app host) that mean this app is already open."""\n'
inject = needle + (
    '    # andy-android-matcher-v1: match embedded Android windows strictly by StartupWMClass\n'
    '    if str(app_id or "").startswith("andy-android-") or entry.get("X-Andy-Android-Package"):\n'
    '        wm = (entry.get("StartupWMClass") or str(app_id or "")).lower()\n'
    '        return ({wm} if wm else set()), None\n'
)
if needle in t:
    p.write_text(t.replace(needle, inject, 1))
PY
    chmod 0755 "$OM_LAUNCH"
fi

UWSM_SHIM="$ROOTFS/usr/local/bin/uwsm-app"
if [[ -f "$UWSM_SHIM" ]] && ! grep -q "andy-uwsm-env-v2" "$UWSM_SHIM"; then
    TMP_UW="${UWSM_SHIM}.andy.tmp"
    {
        head -n 1 "$UWSM_SHIM"
        cat <<'UW_EOF'
# andy-uwsm-env-v2: prevent child apps spawned from quickshell from inheriting shell-only env vars
# and guarantee native Wayland IME (`GTK_IM_MODULE=wayland`, `MOZ_ENABLE_WAYLAND=1`) for OSK.
unset GALLIUM_DRIVER VTEST_SOCKET_NAME QS_DISABLE_DMABUF ANDY_SHARE_QTRHI ANDY_VK_SHARE_DEVICE QSG_RENDER_LOOP VN_DEBUG QT_QPA_PLATFORMTHEME QT_NO_XDG_DESKTOP_PORTAL GTK_USE_PORTAL
export GTK_IM_MODULE=wayland
export QT_IM_MODULE=wayland
export INPUT_METHOD=none
export XMODIFIERS=@im=none
export MOZ_ENABLE_WAYLAND=1
export GDK_BACKEND=wayland,x11
if [ -c /dev/kgsl-3d0 ]; then
  export VK_ICD_FILENAMES="/usr/share/vulkan/icd.d/freedreno_icd.json"
  export MESA_LOADER_DRIVER_OVERRIDE="zink"
  export LD_PRELOAD="/usr/local/lib/libandy_kgsl_egl.so"
fi
UW_EOF
        tail -n +2 "$UWSM_SHIM"
    } > "$TMP_UW"
    mv -f "$TMP_UW" "$UWSM_SHIM"
    chmod 0755 "$UWSM_SHIM"
fi
# Remove legacy ~/.local/bin/uwsm-app shadow so /usr/local/bin/uwsm-app (with Wayland IME env) always wins.
rm -f "$ROOTFS/home/andy/.local/bin/uwsm-app" 2>/dev/null || true

# 8. Seed user lockscreen toggles and optional per-device omacam lens table if provided.
TOGGLES_DIR="$ROOTFS/home/andy/.local/state/omarchy/toggles"
if [[ -d "$ROOTFS/home/andy" ]]; then
    mkdir -p "$TOGGLES_DIR"
    for t in lock-keypad lock-on-start; do
        if [[ ! -e "$TOGGLES_DIR/$t" ]]; then
            : > "$TOGGLES_DIR/$t"
            chown "$TARGET_UID:$TARGET_GID" "$TOGGLES_DIR/$t" 2>/dev/null || true
        fi
    done
    chown "$TARGET_UID:$TARGET_GID" "$ROOTFS/home/andy/.local" "$ROOTFS/home/andy/.local/state" "$ROOTFS/home/andy/.local/state/omarchy" "$TOGGLES_DIR" 2>/dev/null || true

    if [[ -n "$DEVICE_DIR" && -f "$DEVICE_DIR/lenses.toml" ]]; then
        OMACAM_CFG_DIR="$ROOTFS/home/andy/.config/omacam"
        mkdir -p "$OMACAM_CFG_DIR"
        cp -f "$DEVICE_DIR/lenses.toml" "$OMACAM_CFG_DIR/lenses.toml"
        chmod 0644 "$OMACAM_CFG_DIR/lenses.toml"
        chown "$TARGET_UID:$TARGET_GID" "$ROOTFS/home/andy/.config" "$OMACAM_CFG_DIR" "$OMACAM_CFG_DIR/lenses.toml" 2>/dev/null || true
    fi
fi

if [[ -n "${SYNC_STAMP_VAL:-}" ]]; then
    mkdir -p "$(dirname "$SYNC_STAMP_FILE")" 2>/dev/null || true
    printf '%s\n' "$SYNC_STAMP_VAL" > "$SYNC_STAMP_FILE" 2>/dev/null || true
fi
