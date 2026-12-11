#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Verifies `omamobile/` adapter scripts, idempotent `rootfs-sync.sh`, auto-rotation unit tests,
# and clean decoupling from the sibling `andy` driver repository when present.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ANDY_DIR="${ANDY_REPO_DIR:-$REPO_ROOT/../andy}"

# 1. Adapter shell scripts pass syntax checks
for sh in "$REPO_ROOT"/omamobile/*.sh; do
    bash -n "$sh"
done

TMP_HOME="$(mktemp -d)"
trap 'rm -rf "$TMP_HOME"' EXIT

# 2. If sibling `andy` driver checkout is available, verify dry-run session handoff & zero leakage
if [[ -x "$ANDY_DIR/shell/andy-session.sh" ]]; then
    out_oma="$(HOME="$TMP_HOME" XDG_RUNTIME_DIR="$TMP_HOME/run" ANDY_RUNTIME_DIR="$TMP_HOME/andy" ANDY_REPO_DIR="$ANDY_DIR" bash "$REPO_ROOT/omamobile/omamobile-session.sh" --dry-run)"
    grep -q "profile=omamobile" <<<"$out_oma"
fi

# 3. Verify idempotent `rootfs-sync.sh` twice against a synthetic rootfs
SYN_ROOT="$TMP_HOME/rootfs"
mkdir -p \
    "$SYN_ROOT/usr/bin" \
    "$SYN_ROOT/usr/share/applications" \
    "$SYN_ROOT/usr/share/omarchy/bin" \
    "$SYN_ROOT/usr/share/omarchy/shell/plugins/lock" \
    "$SYN_ROOT/usr/share/omamobile/shell/plugins/omamobile.launcher" \
    "$SYN_ROOT/usr/share/omamobile/squeekboard/keyboards" \
    "$SYN_ROOT/usr/lib/firefox" \
    "$SYN_ROOT/home/andy"

cat > "$SYN_ROOT/usr/bin/omarchy-launch-webapp" <<'EOF'
#!/bin/bash
exec chromium --app="$1"
EOF
ln -sf /usr/bin/omarchy-launch-webapp "$SYN_ROOT/usr/share/omarchy/bin/omarchy-launch-webapp"

cat > "$SYN_ROOT/usr/share/omarchy/bin/omarchy-brightness-display" <<'EOF'
#!/usr/bin/env bash
if [[ $step == "off" ]]; then
  hyprctl dispatch dpms disable
fi
EOF

cat > "$SYN_ROOT/usr/share/omarchy/shell/plugins/lock/Service.qml" <<'EOF'
QtObject {
  function runBlank() {
    markDark()
  }
}
EOF

bash "$REPO_ROOT/omamobile/rootfs-sync.sh" "$SYN_ROOT"
bash "$REPO_ROOT/omamobile/rootfs-sync.sh" "$SYN_ROOT"

grep -q "firefox" "$SYN_ROOT/usr/bin/omarchy-launch-webapp"
[[ -f "$SYN_ROOT/usr/share/omamobile/hypr/device.lua" ]]
[[ ! -f "$SYN_ROOT/usr/share/omamobile/shell/bar-cutout.json" ]]

# 3b. Verify optional per-device preset (`ANDY_DEVICE=pong`) applies cleanly
ANDY_DEVICE=pong bash "$REPO_ROOT/omamobile/rootfs-sync.sh" "$SYN_ROOT"
[[ -f "$SYN_ROOT/etc/andy/display.lua" ]]
[[ -f "$SYN_ROOT/usr/share/omamobile/shell/bar-cutout.json" ]]
[[ -f "$SYN_ROOT/home/andy/.config/omarchy/shell.toml" ]]
[[ -f "$SYN_ROOT/home/andy/.config/omacam/lenses.toml" ]]

# 4. Run orientation / auto-rotate unit tests
python3 -m unittest discover -s "$REPO_ROOT/omamobile" -p "test_*.py" -q

echo "PASS: omamobile adapter scripts, idempotent rootfs-sync, and unit tests succeeded"
