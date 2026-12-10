#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Verifies `profiles/omandy/` scripts, idempotent `rootfs-sync.sh`, auto-rotation unit tests,
# and clean decoupling from the sibling `andy` driver repository when present.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ANDY_DIR="${ANDY_REPO_DIR:-$REPO_ROOT/../andy}"

# 1. Profile shell scripts pass syntax checks
for sh in "$REPO_ROOT"/profiles/omandy/*.sh; do
    bash -n "$sh"
done

TMP_HOME="$(mktemp -d)"
trap 'rm -rf "$TMP_HOME"' EXIT

# 2. If sibling `andy` driver checkout is available, verify dry-run session handoff & zero leakage
if [[ -x "$ANDY_DIR/shell/andy-session.sh" ]]; then
    out_oma="$(HOME="$TMP_HOME" XDG_RUNTIME_DIR="$TMP_HOME/run" ANDY_RUNTIME_DIR="$TMP_HOME/andy" ANDY_REPO_DIR="$ANDY_DIR" bash "$REPO_ROOT/profiles/omandy/omandy-session.sh" --dry-run)"
    grep -q "profile=omandy" <<<"$out_oma"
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

bash "$REPO_ROOT/profiles/omandy/rootfs-sync.sh" "$SYN_ROOT"
bash "$REPO_ROOT/profiles/omandy/rootfs-sync.sh" "$SYN_ROOT"

grep -q "firefox" "$SYN_ROOT/usr/bin/omarchy-launch-webapp"
[[ -f "$SYN_ROOT/usr/share/omamobile/hypr/device.lua" ]]

# 4. Run orientation / auto-rotate unit tests
python3 -m unittest discover -s "$REPO_ROOT/profiles/omandy" -p "test_*.py" -q

echo "PASS: omandy profile scripts, idempotent rootfs-sync, and unit tests succeeded"
