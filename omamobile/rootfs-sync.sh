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

# Fast boot-time stamp check: if no profile file, runtime helper, patcher, system_ext substrate
# binary, or pacman package database changed since the last completed sync, skip redundant work.
SYNC_STAMP_FILE="$ROOTFS/var/lib/andy/.rootfs-sync.stamp"
SYNC_STAMP_VAL=""
if [[ "${ANDY_FORCE_SYNC:-0}" != "1" ]]; then
    SYNC_STAMP_VAL=$(
        printf 'uid=%s gid=%s dev=%s mode=%s inset=%s\n' \
            "$TARGET_UID" "$TARGET_GID" "${ANDY_DEVICE:-}" \
            "${ANDY_DISPLAY_MODE:-}" "${ANDY_BOTTOM_CORNER_INSET:-0}"
        for f in \
            "$PROFILE_DIR/rootfs-sync.sh" \
            "$PROFILE_DIR/patch_rootfs.py" \
            "$PROFILE_DIR"/bin/* \
            "$PROFILE_DIR/device.lua" \
            "$PROFILE_DIR/andy-autorotate.py" \
            "$PROFILE_DIR/andy-omamobile-autoconfig.py" \
            "$PROFILE_DIR/omamobile_varlink.py" \
            "$PROFILE_DIR/profile.sh" \
            "$PROFILE_DIR/screen-hook.sh" \
            "$PROFILE_DIR/shell.toml" \
            "$PROFILE_DIR/bar-cutout.json" \
            ${DEVICE_DIR:+"$DEVICE_DIR/display.conf"} \
            ${DEVICE_DIR:+"$DEVICE_DIR/display.lua"} \
            ${DEVICE_DIR:+"$DEVICE_DIR/bar-cutout.json"} \
            ${DEVICE_DIR:+"$DEVICE_DIR/screen-corners.json"} \
            ${DEVICE_DIR:+"$DEVICE_DIR/lenses.toml"} \
            "$PROFILE_DIR/overlay/hyprmorph.so" \
            "$PROFILE_DIR/overlay/omaphone" \
            "$PROFILE_DIR/overlay/Hyprland" \
            "$PROFILE_DIR/overlay/libQt6Quick.so.6.12.1" \
            /system_ext/etc/andy/libandy_kgsl_egl.so \
            /system_ext/etc/andy/andy_drv_video.so \
            /system_ext/etc/andy/hyprmorph.so \
            /system_ext/etc/andy/omaphone \
            /system_ext/etc/andy/Hyprland \
            /system_ext/etc/andy/libQt6Quick.so.6.12.1 \
            /system_ext/bin/andy \
            /system_ext/bin/andy-app-window \
            /system_ext/bin/andy-session \
            /system_ext/bin/andy-venus \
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
_overlay_src() {
    local name="$1"
    if [[ -f "$PROFILE_DIR/overlay/$name" ]]; then
        printf '%s\n' "$PROFILE_DIR/overlay/$name"
    elif [[ -f "/system_ext/etc/andy/$name" ]]; then
        printf '%s\n' "/system_ext/etc/andy/$name"
    fi
}
_OV_HYPRMORPH="$(_overlay_src hyprmorph.so)"
if [[ -n "$_OV_HYPRMORPH" ]]; then
    cp -f "$_OV_HYPRMORPH" "$ROOTFS/usr/local/lib/hyprmorph.so"
    chmod 0755 "$ROOTFS/usr/local/lib/hyprmorph.so"
fi
_OV_OMAPHONE="$(_overlay_src omaphone)"
if [[ -n "$_OV_OMAPHONE" ]]; then
    cp -f "$_OV_OMAPHONE" "$ROOTFS/usr/local/bin/omaphone.new"
    chmod 0755 "$ROOTFS/usr/local/bin/omaphone.new"
    mv -f "$ROOTFS/usr/local/bin/omaphone.new" "$ROOTFS/usr/local/bin/omaphone"
fi
_OV_HYPRLAND="$(_overlay_src Hyprland)"
if [[ -n "$_OV_HYPRLAND" && -x "$ROOTFS/usr/bin/Hyprland" ]]; then
    # Only overlay the patched Hyprland 0.57.0 binary when the installed package matches 0.57.0.
    if grep -q "0aa6745f705f2c4b0a5004eb019ef76e5bbdb426" "$ROOTFS/usr/bin/Hyprland" 2>/dev/null; then
        cp -f "$_OV_HYPRLAND" "$ROOTFS/usr/bin/Hyprland.new"
        chmod 0755 "$ROOTFS/usr/bin/Hyprland.new"
        mv -f "$ROOTFS/usr/bin/Hyprland.new" "$ROOTFS/usr/bin/Hyprland"
    fi
fi
_OV_QT6QUICK="$(_overlay_src libQt6Quick.so.6.12.1)"
if [[ -n "$_OV_QT6QUICK" && -f "$ROOTFS/usr/lib/libQt6Quick.so.6.12.1" ]]; then
    cp -f "$_OV_QT6QUICK" "$ROOTFS/usr/lib/libQt6Quick.so.6.12.1.new"
    chmod 0755 "$ROOTFS/usr/lib/libQt6Quick.so.6.12.1.new"
    mv -f "$ROOTFS/usr/lib/libQt6Quick.so.6.12.1.new" "$ROOTFS/usr/lib/libQt6Quick.so.6.12.1"
fi
for sys_bin in andy andy-app-window andy-session andy-venus; do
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

# Install standalone runtime helpers (`omamobile/bin/*`) into `/usr/local/bin/`.
if [[ -d "$PROFILE_DIR/bin" ]]; then
    for helper in "$PROFILE_DIR"/bin/*; do
        [[ -f "$helper" ]] || continue
        install -m 0755 "$helper" "$ROOTFS/usr/local/bin/$(basename "$helper")"
    done
fi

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
MALLOC_TRIM_THRESHOLD_=65536
MALLOC_CONF=narenas:1,tcache:false,dirty_decay_ms:0,muzzy_decay_ms:0
MESA_DISK_CACHE_SINGLE_FILE=1
QT_QUICK_FRAME_SYNCHRONOUS_HOVER_INTERVAL=-1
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
MALLOC_TRIM_THRESHOLD_=65536
MALLOC_CONF=narenas:1,tcache:false,dirty_decay_ms:0,muzzy_decay_ms:0
MESA_DISK_CACHE_SINGLE_FILE=1
QT_QUICK_FRAME_SYNCHRONOUS_HOVER_INTERVAL=-1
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
MALLOC_TRIM_THRESHOLD_=65536
MALLOC_CONF=narenas:1,tcache:false,dirty_decay_ms:0,muzzy_decay_ms:0
MESA_DISK_CACHE_SINGLE_FILE=1
QT_QUICK_FRAME_SYNCHRONOUS_HOVER_INTERVAL=-1
SHENV_EOF
fi
chmod 0644 "$ROOTFS/usr/lib/omamobile/shell-env.d/10-omamobile.conf"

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
if [[ -n "$DEVICE_DIR" && -f "$DEVICE_DIR/screen-corners.json" ]]; then
    cp -f "$DEVICE_DIR/screen-corners.json" "$ROOTFS/usr/share/omamobile/shell/screen-corners.json"
    chmod 0644 "$ROOTFS/usr/share/omamobile/shell/screen-corners.json"
fi
# Export upstream `omamobile-shell` rounded-corner env vars when panelWidthPx/cornerRadiusPx are present.
_SC_FILE="$ROOTFS/home/andy/.config/omamobile/screen-corners.json"
[[ -f "$_SC_FILE" ]] || _SC_FILE="$ROOTFS/usr/share/omamobile/shell/screen-corners.json"
if [[ -f "$_SC_FILE" ]]; then
    _SC_R=$(sed -n 's/.*"cornerRadiusPx"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p' "$_SC_FILE" | head -n1)
    _SC_W=$(sed -n 's/.*"panelWidthPx"[[:space:]]*:[[:space:]]*\([0-9][0-9]*\).*/\1/p' "$_SC_FILE" | head -n1)
    if [[ -n "$_SC_R" && "$_SC_R" -gt 0 && -n "$_SC_W" && "$_SC_W" -gt 0 ]]; then
        printf 'OMAMOBILE_SCREEN_CORNER_RADIUS=%s\nOMAMOBILE_SCREEN_PANEL_WIDTH=%s\n' "$_SC_R" "$_SC_W" \
            >> "$ROOTFS/usr/lib/omamobile/shell-env.d/10-omamobile.conf"
    fi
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

# 2b. Ensure sudo configuration is never group-writable (e.g. after tar/rsync extraction).
if [[ -f "$ROOTFS/etc/sudo.conf" ]]; then
    chmod 0644 "$ROOTFS/etc/sudo.conf" 2>/dev/null || true
    chown 0:0 "$ROOTFS/etc/sudo.conf" 2>/dev/null || true
fi
if [[ -d "$ROOTFS/etc/sudoers.d" ]]; then
    chmod 0750 "$ROOTFS/etc/sudoers.d" 2>/dev/null || true
    chmod 0440 "$ROOTFS/etc/sudoers.d"/* 2>/dev/null || true
    chown -R 0:0 "$ROOTFS/etc/sudoers.d" 2>/dev/null || true
fi

# 3. Run all idempotent QML, shell, Squeekboard, Firefox, and launcher adaptations in one Python pass.
# On Android hosts python3 is not in /system/bin; fall back to the container's python3 via chroot.
if [[ -f "$PROFILE_DIR/patch_rootfs.py" ]]; then
    if command -v python3 >/dev/null 2>&1; then
        ANDY_DISPLAY_MODE="${ANDY_DISPLAY_MODE:-}" \
        ANDY_BOTTOM_CORNER_INSET="${ANDY_BOTTOM_CORNER_INSET:-0}" \
            python3 "$PROFILE_DIR/patch_rootfs.py" "${ROOTFS:-/}" "$TARGET_UID" "$TARGET_GID"
    elif [[ -x "$ROOTFS/usr/bin/python3" ]]; then
        cp -f "$PROFILE_DIR/patch_rootfs.py" "$ROOTFS/tmp/.andy-patch-rootfs.py"
        ANDY_DISPLAY_MODE="${ANDY_DISPLAY_MODE:-}" \
        ANDY_BOTTOM_CORNER_INSET="${ANDY_BOTTOM_CORNER_INSET:-0}" \
            chroot "${ROOTFS:-/}" /usr/bin/python3 /tmp/.andy-patch-rootfs.py / "$TARGET_UID" "$TARGET_GID"
        rm -f "$ROOTFS/tmp/.andy-patch-rootfs.py"
    fi
fi

# 4. Seed user lockscreen toggles and optional per-device omacam lens table if provided.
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
