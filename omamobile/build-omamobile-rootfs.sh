#!/usr/bin/env bash
# Assembles a pre-provisioned `omamobile` on `andy` Arch Linux ARM (aarch64) rootfs
# tarball on an ARM64 Linux host for zero-ADB extraction into /data/andy/arch:
#   - Base Arch Linux ARM + Mesa Turnip/Zink (`extra/mesa` + `extra/vulkan-freedreno` KGSL)
#   - Patched Aquamarine 0.16 (`CDMABufHeapAllocator` for `/dev/dma_heap/system` on GKI 5.10)
#   - Upstream Omarchy + `omamobile-omarchy` + `omamobile-shell` + `omamobile-owl-widgets` + `hyprland`
#   - Pre-provisioned user `andy` (10500:10500) with Omarchy theme/ricing + `omamobile/` adapter
#   - Static `andy` (`andyd`, `brightnessctl`) + `andy-session` + `ANDY_PROFILE=omamobile`
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
ANDY_REPO_DIR="${ANDY_REPO_DIR:-$(cd "$REPO_ROOT/../andy" && pwd)}"
OUT_DIR="${ANDY_ROOTFS_OUT:-${ANDY_CACHE_DIR:-/var/cache/andy}/rootfs}"
WORK_DIR="$OUT_DIR/work"
ROOTFS="$WORK_DIR/rootfs"
CACHEDIR="$OUT_DIR/pacman-cache"
TARBALL="$OUT_DIR/ArchLinuxARM-aarch64-latest.tar.gz"
ANDY_STATIC_BIN="${ANDY_STATIC_BIN:-${ANDY_CACHE_DIR:-/var/cache/andy}/bin/andy}"

cleanup_mounts() {
    for mp in dev/pts dev sys proc; do
        if mountpoint -q "$ROOTFS/$mp" 2>/dev/null; then
            sudo umount -lf "$ROOTFS/$mp" 2>/dev/null || true
        fi
    done
}
trap cleanup_mounts EXIT

mkdir -p "$OUT_DIR" "$CACHEDIR"
sudo rm -rf "$WORK_DIR"
mkdir -p "$WORK_DIR" "$ROOTFS"

echo "=== [1/6] Building patched Aquamarine 0.16 (CDMABufHeapAllocator for /dev/dma_heap/system) ==="
AQ_DEST="$OUT_DIR/aquamarine-dest"
if [[ ! -f "$AQ_DEST/usr/lib/libaquamarine.so.0.16.0" ]]; then
    AQ_SRC="$WORK_DIR/aquamarine"
    AQ_BUILD="$WORK_DIR/aquamarine-build"
    git clone --depth=1 --branch v0.16.0 https://github.com/hyprwm/aquamarine.git "$AQ_SRC"
    (
        cd "$AQ_SRC"
        git apply "$ANDY_REPO_DIR/patches/aquamarine/0001-dmabuf-heap-allocator-kgsl.patch"
    )
    cmake -S "$AQ_SRC" -B "$AQ_BUILD" -G Ninja \
        -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_INSTALL_PREFIX=/usr \
        -DOPENGL_gles3_LIBRARY=/usr/lib/libGLESv2.so
    cmake --build "$AQ_BUILD" -j"$(nproc)"
    rm -rf "$AQ_DEST"
    DESTDIR="$AQ_DEST" cmake --install "$AQ_BUILD"
fi
ls -lh "$AQ_DEST"/usr/lib/libaquamarine.so*

echo "=== [2/6] Preparing chroot FHS & temporary pacman config ==="
sudo mkdir -p \
    "$ROOTFS"/{dev,dev/pts,dev/shm,proc,sys,tmp,run,run/andy,etc/pacman.d,var/lib/pacman,var/cache/pacman/pkg,var/log} \
    "$ROOTFS/var/cache/mesa_shader_cache"
sudo chown 0:0 "$ROOTFS"
sudo chmod 0755 "$ROOTFS"
sudo chmod 1777 "$ROOTFS/tmp" "$ROOTFS/dev/shm"

sudo mount --bind /proc "$ROOTFS/proc"
sudo mount --bind /sys "$ROOTFS/sys"
sudo mount --bind /dev "$ROOTFS/dev"
sudo mount --bind /dev/pts "$ROOTFS/dev/pts"
sudo cp -L /etc/resolv.conf "$ROOTFS/etc/resolv.conf"
sudo cp /etc/pacman.d/mirrorlist "$ROOTFS/etc/pacman.d/mirrorlist"

PACCONF="$WORK_DIR/pacman-build.conf"
cat >"$PACCONF" <<'EOF'
[options]
Architecture = aarch64
ParallelDownloads = 8
DisableSandbox
SigLevel = Never
IgnorePkg = vulkan-panfrost linux-omamobile

[omamobile]
Server = https://pkgs.omamobile.org/development/$arch

[omarchy]
Server = https://pkgs.omarchy.org/edge/$arch

[core]
Include = /etc/pacman.d/mirrorlist

[extra]
Include = /etc/pacman.d/mirrorlist

[alarm]
Include = /etc/pacman.d/mirrorlist

[aur]
Include = /etc/pacman.d/mirrorlist
EOF

echo "=== [3/6] Installing Arch Linux ARM + Adreno Turnip + Omarchy + omamobile-shell stack ==="
PKGS=(
    base
    base-devel
    archlinuxarm-keyring
    omarchy-keyring
    omamobile/omamobile-keyring
    fakeroot-tcp
    sudo
    openssh
    tailscale
    git
    python
    python-gobject
    dbus
    polkit
    tzdata
    curl
    wget
    jq
    ripgrep
    fd
    fzf
    bat
    eza
    zoxide
    starship
    fastfetch
    lazygit
    btop
    neovim
    tmux
    less
    unzip
    zip
    zstd
    socat
    inotify-tools
    qrencode
    zbar
    gum
    lua51
    mise-bin
    extra/mesa
    extra/vulkan-freedreno
    extra/vulkan-virtio
    virglrenderer
    vulkan-icd-loader
    vulkan-tools
    wayland
    wayland-protocols
    xorg-xwayland
    xorg-xsetroot
    pipewire
    pipewire-pulse
    wireplumber
    pamixer
    qt6-base
    qt6-declarative
    qt6-multimedia
    qt6-svg
    qt6-wayland
    qt6-imageformats
    quickshell
    fontconfig
    noto-fonts
    noto-fonts-emoji
    ttf-jetbrains-mono-nerd-basic
    ttf-ia-writer
    woff2-font-awesome
    yaru-icon-theme
    gnome-themes-extra
    wl-clipboard
    wtype
    grim
    slurp
    imagemagick
    ffmpeg
    ffmpegthumbnailer
    xdg-desktop-portal-hyprland
    xdg-desktop-portal-gtk
    xdg-terminal-exec
    foot
    nautilus
    imv
    mpv
    squeekboard
    firefox
    omamobile/omarchy
    omamobile/omarchy-settings
    omarchy-nvim
    aether
    hype
    omacalc
    omawrite
    omasnap
    hyprland-guiutils
    hyprpicker
    hyprsunset
    omamobile/hyprland
    omamobile/wlrctl
    omamobile/omamobile-omarchy
    omamobile/omamobile-owl-widgets
    omamobile/omamobile-shell
    omamobile/omatel-agent
    omamobile/omaphone
    omamobile/omamessages
    omamobile/omacam
)

# Filter out any optional package that might be temporarily absent in edge/stable repos
INSTALL_PKGS=()
sudo pacman -r "$ROOTFS" --config "$PACCONF" --cachedir "$CACHEDIR" -Sy
for pkg in "${PKGS[@]}"; do
    if sudo pacman -r "$ROOTFS" --config "$PACCONF" --cachedir "$CACHEDIR" -Sp "$pkg" >/dev/null 2>&1; then
        INSTALL_PKGS+=("$pkg")
    else
        echo "  note: optional package '$pkg' not in repo, skipping"
    fi
done

sudo pacman -r "$ROOTFS" --config "$PACCONF" --cachedir "$CACHEDIR" -S --noconfirm --needed "${INSTALL_PKGS[@]}"

echo "=== [4/6] Installing patched Aquamarine (CDMABufHeapAllocator) & applying Omarchy mobile patches ==="
sudo cp -a "$AQ_DEST"/usr/lib/libaquamarine.so* "$ROOTFS/usr/lib/"
grep -qa "AQ_DMABUF_HEAP" "$ROOTFS/usr/lib/libaquamarine.so"

sudo chroot "$ROOTFS" /bin/bash -e <<'CHROOT_PATCH_EOF'
export PATH="/usr/share/omarchy/bin:/usr/local/sbin:/usr/local/bin:/usr/bin:/usr/sbin"
echo "LANG=C.UTF-8" > /etc/locale.conf
ln -sfn /usr/share/zoneinfo/UTC /etc/localtime
echo "andy" > /etc/hostname

if [[ -x /usr/bin/omamobile-omarchy-patches ]]; then
    omamobile-omarchy-patches apply --quiet
    omamobile-omarchy-patches status
fi
if [[ -x /usr/lib/omamobile-omarchy/lock-pam ]]; then
    /usr/lib/omamobile-omarchy/lock-pam
fi
ln -sfn /usr/bin/fakeroot-tcp /usr/local/bin/fakeroot
CHROOT_PATCH_EOF

if [[ "${ANDY_APPLY_UPSTREAM_PRS:-1}" == "1" && -f "$SCRIPT_DIR/upstream-prs.json" ]]; then
    echo "=== [4b/6] Staging active upstream PRs (upstream-prs.json) ==="
    sudo -E python3 "$SCRIPT_DIR/apply-upstream-prs.py" \
        --manifest "$SCRIPT_DIR/upstream-prs.json" \
        --rootfs "$ROOTFS" \
        --cache-dir "$OUT_DIR/upstream-prs"
fi

echo "=== [5/6] Provisioning user 'andy' (10500:10500), Omarchy theme & omamobile-shell ricing ==="
sudo chroot "$ROOTFS" /bin/bash -e <<'CHROOT_USER_EOF'
export PATH="/usr/share/omarchy/bin:/usr/local/sbin:/usr/local/bin:/usr/bin:/usr/sbin"

for entry in "aid_graphics:1003" "aid_media_rw:1023" "aid_inet:3003" "aid_net_raw:3004"; do
    gname="${entry%%:*}"
    gid="${entry##*:}"
    getent group "$gname" >/dev/null 2>&1 || groupadd -g "$gid" "$gname"
done

getent group 10500 >/dev/null 2>&1 || groupadd -g 10500 andy
if ! id -u andy >/dev/null 2>&1; then
    useradd -m -u 10500 -g 10500 -G wheel,audio,video,input,aid_graphics,aid_media_rw,aid_inet,aid_net_raw -s /bin/bash -c "Andy" andy
fi
mkdir -p /home/andy/Phone /etc/sudoers.d /run/user/10500
chown 10500:10500 /home/andy /home/andy/Phone /run/user/10500
chmod 0700 /run/user/10500
echo "%wheel ALL=(ALL:ALL) NOPASSWD: ALL" > /etc/sudoers.d/00-andy-wheel
chmod 0440 /etc/sudoers.d/00-andy-wheel

# Provision Omarchy user config & mobile shell profile under a transient session D-Bus
runuser -u andy -- env -i \
    HOME=/home/andy \
    USER=andy \
    LOGNAME=andy \
    SHELL=/bin/bash \
    LANG=C.UTF-8 \
    PATH="/usr/share/omarchy/bin:/usr/local/bin:/usr/bin" \
    XDG_RUNTIME_DIR=/run/user/10500 \
    OMARCHY_PATH=/usr/share/omarchy \
    OMARCHY_INSTALL=/usr/share/omarchy/install \
    OMARCHY_SETUP_CONTEXT=provision-owner \
    OMARCHY_LOG_TO_STDOUT=1 \
    /bin/bash -e <<'USER_EOF'
DBUS_SOCK="/run/user/10500/bus"
dbus-daemon --session --address="unix:path=$DBUS_SOCK" --nofork --nopidfile &
DBUS_PID=$!
trap 'kill $DBUS_PID 2>/dev/null || true' EXIT
for _ in $(seq 1 50); do
    [[ -S "$DBUS_SOCK" ]] && break
    sleep 0.05
done
export DBUS_SESSION_BUS_ADDRESS="unix:path=$DBUS_SOCK"

if command -v omarchy-provision-user >/dev/null 2>&1; then
    omarchy-provision-user --force --first-install || echo "warn: omarchy-provision-user returned non-zero, continuing"
fi
if command -v omamobile-setup-user >/dev/null 2>&1; then
    omamobile-setup-user || echo "warn: omamobile-setup-user returned non-zero, continuing"
fi

# Apply default Kanagawa theme when available and regenerate Squeekboard CSS for it
OMARCHY_THEME_HEADLESS=1 omarchy-theme-set "Kanagawa" || true
if command -v omamobile-keyboard-theme >/dev/null 2>&1; then
    omamobile-keyboard-theme --import || true
fi
if [[ -f /home/andy/.config/hypr/monitors.lua ]]; then
    sed -i 's/^local omarchy_monitor_scale = .*/local omarchy_monitor_scale = 2.25/' /home/andy/.config/hypr/monitors.lua
    sed -i 's/^local omarchy_gdk_scale = .*/local omarchy_gdk_scale = 2/' /home/andy/.config/hypr/monitors.lua
fi

# Enable vanilla omamobile lockscreen (Glance + PIN pad, MS_NOSUID PAM via andy-pam-auth)
touch /home/andy/.local/state/omarchy/toggles/lock-keypad
touch /home/andy/.local/state/omarchy/toggles/lock-on-start
if [[ -f /home/andy/.config/omarchy/shell.json ]]; then
    jq '.idle.lock = 60 | .idle.screensaver = 0' /home/andy/.config/omarchy/shell.json > /home/andy/.config/omarchy/shell.json.tmp
    mv -f /home/andy/.config/omarchy/shell.json.tmp /home/andy/.config/omarchy/shell.json
fi
USER_EOF
CHROOT_USER_EOF

echo "=== [6/6] Installing andy + omamobile profile runtime glue & packing tarball ==="
sudo mkdir -p \
    "$ROOTFS/usr/local/bin" \
    "$ROOTFS/usr/local/lib" \
    "$ROOTFS/etc/andy" \
    "$ROOTFS/etc/pipewire/pipewire.conf.d" \
    "$ROOTFS/usr/share/omamobile/hypr" \
    "$ROOTFS/usr/share/omamobile/shell"

gcc -shared -fPIC -O2 -Wall -Wextra -Werror \
    -I/usr/include/libdrm \
    "$ANDY_REPO_DIR/supervisor/gpu/kgsl_egl_shim.c" \
    -o "$WORK_DIR/libandy_kgsl_egl.so" \
    -lEGL -ldl
sudo install -m 0755 "$WORK_DIR/libandy_kgsl_egl.so" "$ROOTFS/usr/local/lib/libandy_kgsl_egl.so"

# Systemd-less container shims for `systemd-cat` (used by `omarchy-launch-shell`)
# and `uwsm-app` (used by `o.launch` / `omamobile-launch` / `AppLibrary.qml`).
# Both defer to /usr/bin/* automatically if systemd/uwsm ever runs in the namespace.
sudo tee "$ROOTFS/usr/local/bin/systemd-cat" >/dev/null <<'EOF'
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
if [[ $# -eq 0 ]]; then
    cat >>"$log_dir/${tag}.log"
    exit 0
fi
exec "$@" >>"$log_dir/${tag}.log" 2>&1
EOF
sudo chmod 0755 "$ROOTFS/usr/local/bin/systemd-cat"

sudo tee "$ROOTFS/usr/local/bin/uwsm-app" >/dev/null <<'EOF'
#!/usr/bin/env bash
if [[ -d /run/systemd/system && -p "${XDG_RUNTIME_DIR:-}/uwsm-app-daemon-in" && -x /usr/bin/uwsm-app ]]; then
    exec /usr/bin/uwsm-app "$@"
fi
if [[ $# -eq 0 ]]; then
    exit 1
fi
if [[ $# -eq 1 ]]; then
    case "$1" in
        ping) echo "pong"; exit 0 ;;
        stop) exit 0 ;;
    esac
fi
is_term=0
case "${0##*/}" in
    uwsm-terminal*) is_term=1 ;;
esac
while [[ $# -gt 0 ]]; do
    case "$1" in
        -s|-t|-a|-d|-u) shift 2 ;;
        -s*|-t*|-a*|-d*|-u*|--*=*) shift ;;
        -T) is_term=1; shift ;;
        -S|-E) shift ;;
        --) shift; break ;;
        -*) shift ;;
        *) break ;;
    esac
done
if [[ "$is_term" -eq 1 ]]; then
    exec xdg-terminal-exec "$@"
fi
if [[ $# -eq 0 ]]; then
    exit 0
fi
if [[ $# -eq 1 && "$1" == *.desktop ]]; then
    exec gtk-launch "${1%.desktop}"
fi
exec "$@"
EOF
sudo chmod 0755 "$ROOTFS/usr/local/bin/uwsm-app"
sudo ln -sfn uwsm-app "$ROOTFS/usr/local/bin/uwsm-terminal"
sudo ln -sfn uwsm-app "$ROOTFS/usr/local/bin/uwsm-terminal-service"
sudo ln -sfn uwsm-app "$ROOTFS/usr/local/bin/uwsm-terminal-scope"

if [[ -f "$ANDY_STATIC_BIN" ]]; then
    sudo install -m 0755 "$ANDY_STATIC_BIN" "$ROOTFS/usr/local/bin/andy"
    sudo ln -sfn andy "$ROOTFS/usr/local/bin/andyd"
    sudo ln -sfn andy "$ROOTFS/usr/local/bin/brightnessctl"
    sudo ln -sfn andy "$ROOTFS/usr/local/bin/nmcli"
    sudo ln -sfn andy "$ROOTFS/usr/local/bin/andy-pam-auth"
fi
BREEZEWAY_BIN="${BREEZEWAY_BIN:-/usr/local/bin/breezeway}"
if [[ "${ANDY_INSTALL_BREEZEWAY:-1}" == "1" && -f "$BREEZEWAY_BIN" ]]; then
    sudo install -m 0755 "$BREEZEWAY_BIN" "$ROOTFS/usr/local/bin/breezeway"
    sudo mkdir -p "$ROOTFS/home/andy/.config/breezeway"
    sudo touch "$ROOTFS/home/andy/.config/breezeway/enabled"
fi
gcc -shared -fPIC -O2 -Wall -Wextra -Werror \
    "$ANDY_REPO_DIR/supervisor/pam/pam_andy.c" \
    -o "$WORK_DIR/pam_andy.so" \
    -lpam
sudo mkdir -p "$ROOTFS/usr/lib/security" "$ROOTFS/etc/pam.d" "$ROOTFS/etc/andy/profiles/omamobile"
sudo install -m 0755 "$WORK_DIR/pam_andy.so" "$ROOTFS/usr/lib/security/pam_andy.so"
sudo tee "$ROOTFS/etc/pam.d/andy-auth" >/dev/null <<'EOF'
#%PAM-1.0
auth       required    pam_andy.so
account    required    pam_permit.so
EOF
sudo chmod 0644 "$ROOTFS/etc/pam.d/andy-auth"

sudo install -m 0755 "$ANDY_REPO_DIR/session/andy-session.sh" "$ROOTFS/usr/local/bin/andy-session"
sudo install -m 0755 "$SCRIPT_DIR/omamobile-session.sh" "$ROOTFS/usr/local/bin/omamobile-session"
sudo install -m 0644 "$SCRIPT_DIR/device.lua" "$ROOTFS/etc/andy/profiles/omamobile/device.lua"
sudo install -m 0644 "$SCRIPT_DIR/lenses.example.toml" "$ROOTFS/etc/andy/profiles/omamobile/lenses.example.toml"
for opt_cfg in display.conf display.lua bar-cutout.json shell.toml lenses.toml; do
    if [[ -n "${ANDY_DEVICE:-}" && -f "$REPO_ROOT/devices/${ANDY_DEVICE}/$opt_cfg" ]]; then
        sudo install -m 0644 "$REPO_ROOT/devices/${ANDY_DEVICE}/$opt_cfg" "$ROOTFS/etc/andy/profiles/omamobile/$opt_cfg"
    elif [[ -f "$SCRIPT_DIR/$opt_cfg" ]]; then
        sudo install -m 0644 "$SCRIPT_DIR/$opt_cfg" "$ROOTFS/etc/andy/profiles/omamobile/$opt_cfg"
    fi
done
sudo install -m 0755 "$SCRIPT_DIR/profile.sh" "$ROOTFS/etc/andy/profiles/omamobile/profile.sh"
sudo install -m 0755 "$SCRIPT_DIR/screen-hook.sh" "$ROOTFS/etc/andy/profiles/omamobile/screen-hook.sh"
sudo install -m 0755 "$SCRIPT_DIR/rootfs-sync.sh" "$ROOTFS/etc/andy/profiles/omamobile/rootfs-sync.sh"
sudo install -m 0755 "$SCRIPT_DIR/patch_rootfs.py" "$ROOTFS/etc/andy/profiles/omamobile/patch_rootfs.py"
sudo mkdir -p "$ROOTFS/etc/andy/profiles/omamobile/bin"
for helper in "$SCRIPT_DIR"/bin/*; do
    [[ -f "$helper" ]] || continue
    sudo install -m 0755 "$helper" "$ROOTFS/etc/andy/profiles/omamobile/bin/$(basename "$helper")"
done
if [[ -d "$SCRIPT_DIR/agents" ]]; then
    sudo install -d -m 0755 "$ROOTFS/etc/andy/profiles/omamobile/agents/skills/andy-phone"
    sudo install -m 0644 "$SCRIPT_DIR/agents/phone-agent-guide.md" "$ROOTFS/etc/andy/profiles/omamobile/agents/phone-agent-guide.md"
    sudo install -m 0644 "$SCRIPT_DIR/agents/skills/andy-phone/SKILL.md" \
        "$ROOTFS/etc/andy/profiles/omamobile/agents/skills/andy-phone/SKILL.md"
fi
sudo install -m 0644 "$SCRIPT_DIR/omamobile_varlink.py" "$ROOTFS/etc/andy/profiles/omamobile/omamobile_varlink.py"
sudo install -m 0755 "$SCRIPT_DIR/andy-omamobile-autoconfig.py" "$ROOTFS/etc/andy/profiles/omamobile/andy-omamobile-autoconfig.py"
sudo install -m 0755 "$SCRIPT_DIR/andy-autorotate.py" "$ROOTFS/etc/andy/profiles/omamobile/andy-autorotate.py"
sudo bash "$ROOTFS/etc/andy/profiles/omamobile/rootfs-sync.sh" "$ROOTFS" 10500 10500

sudo install -m 0644 "$ANDY_REPO_DIR/supervisor/config/makepkg-andy.conf" "$ROOTFS/etc/makepkg-andy.conf"
sudo install -m 0644 "$ANDY_REPO_DIR/supervisor/config/pipewire-aaudio.conf" "$ROOTFS/etc/pipewire/pipewire.conf.d/10-andy-aaudio.conf"

sudo tee "$ROOTFS/etc/andy/session.conf" >/dev/null <<'EOF'
# Full-fledged andy Linux-on-Android substrate profile (andy + omamobile)
ANDY_PROFILE=omamobile
ANDY_SESSION=hyprland
EOF

sudo tee "$ROOTFS/etc/pacman.d/omamobile-mirrorlist" >/dev/null <<'EOF'
Server = https://pkgs.omamobile.org/development/$arch
EOF

sudo tee "$ROOTFS/etc/pacman.conf" >/dev/null <<'EOF'
[options]
HoldPkg = pacman glibc
IgnorePkg = aquamarine mesa vulkan-panfrost linux-omamobile
Architecture = aarch64
Color
ParallelDownloads = 5
# Stock Android 5.10 GKI lacks Landlock/PID_NS sandboxing used by pacman 7.
DisableSandbox
SigLevel = Required DatabaseOptional
LocalFileSigLevel = Optional

[omamobile]
Include = /etc/pacman.d/omamobile-mirrorlist

[omarchy]
Server = https://pkgs.omarchy.org/edge/$arch

[core]
Include = /etc/pacman.d/mirrorlist

[extra]
Include = /etc/pacman.d/mirrorlist

[alarm]
Include = /etc/pacman.d/mirrorlist

[aur]
Include = /etc/pacman.d/mirrorlist
EOF

sudo chown -R 10500:10500 "$ROOTFS/home/andy" "$ROOTFS/var/cache/mesa_shader_cache"
sudo chown 0:0 "$ROOTFS/usr/lib/libaquamarine.so"*

# Normalize directory ownership/modes so Android toybox `tar -xzf` inside `andy-supervisor`
# (uid=0, supplementary gid=10500, NO CAP_DAC_OVERRIDE per AOSP domain.te neverallow)
# can extract every directory and bind-mount ~/Phone without EACCES:
#   - /home/andy (and subdirs) + /var/cache/mesa_shader_cache: 10500:10500 with group rwx (0770/0775)
#   - FHS system dirs (including `.` which Arch `filesystem` sets to 0555): 0:0 with owner rwx (0755)
sudo chmod 0770 "$ROOTFS/home/andy"
sudo find "$ROOTFS/home/andy" -mindepth 1 -type d -exec chmod u+rwx,g+rwx {} +
sudo chmod 0775 "$ROOTFS/var/cache/mesa_shader_cache"

# Clean transient build caches & unmount virtual filesystems before archiving
cleanup_mounts
sudo rm -rf "$ROOTFS/var/cache/pacman/pkg"/* "$ROOTFS/tmp"/* "$ROOTFS/run"/*
sudo mkdir -p "$ROOTFS/run/andy"

sudo find "$ROOTFS" -type d ! -uid 10500 -exec chown 0:0 {} +
sudo find "$ROOTFS" -type d -uid 0 -exec chmod u+rwx {} +
sudo chown 0:0 "$ROOTFS"
sudo chmod 0755 "$ROOTFS"

# Hard assertions: verify Hyprland, omamobile-shell, KGSL Turnip, patched Aquamarine, and riced ~/.config/omarchy
sudo test -x "$ROOTFS/usr/bin/Hyprland"
sudo test -f "$ROOTFS/usr/share/omamobile/shell/hypr/phone.lua"
sudo test -f "$ROOTFS/usr/share/omamobile/hypr/device.lua"
sudo test -f "$ROOTFS/usr/lib/libvulkan_freedreno.so"
sudo test -d "$ROOTFS/home/andy/.config/omarchy"
sudo test -f "$ROOTFS/home/andy/.config/omarchy/shell.json"

echo "Packing $TARBALL ..."
sudo sh -c "tar -C '$ROOTFS' --numeric-owner --hard-dereference -cf - . | gzip -1 > '$TARBALL.tmp'"
sudo chown "$(id -u):$(id -g)" "$TARBALL.tmp"
mv -f "$TARBALL.tmp" "$TARBALL"
sha256sum "$TARBALL" | tee "$TARBALL.sha256"
ls -lh "$TARBALL"
echo "OMAMOBILE_ROOTFS_READY: $TARBALL"
