#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Verifies `omamobile/` adapter scripts, idempotent `rootfs-sync.sh`, auto-rotation unit tests,
# and clean decoupling from the sibling `andy` driver repository when present.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ANDY_DIR="${ANDY_REPO_DIR:-$REPO_ROOT/../andy}"

# 1. Adapter shell scripts & runtime helpers pass syntax checks
for sh in "$REPO_ROOT"/omamobile/*.sh; do
    bash -n "$sh"
done
for bin_script in "$REPO_ROOT"/omamobile/bin/*; do
    [[ -f "$bin_script" ]] || continue
    if [[ "$(head -n1 "$bin_script")" == "#!/bin/sh" ]]; then
        sh -n "$bin_script"
    else
        bash -n "$bin_script"
    fi
done

# 1b. Zero Python startup in UI/QuickSettings runtime helpers
for helper in \
    omarchy-audio-output-volume \
    omarchy-brightness-display \
    omarchy-shell \
    omarchy-theme-set-browser \
    omamobile-gnss \
    powerprofilesctl \
    omamobile-mobile-network \
    rfkill; do
    [[ -x "$REPO_ROOT/omamobile/bin/$helper" ]]
    if grep -q "python3" "$REPO_ROOT/omamobile/bin/$helper"; then
        echo "FAIL: unexpected python3 reference in omamobile/bin/$helper" >&2
        exit 1
    fi
done

TMP_HOME="$(mktemp -d)"
trap 'rm -rf "$TMP_HOME"' EXIT

# 2. If sibling `andy` driver checkout is available, verify dry-run session handoff & zero leakage
if [[ -x "$ANDY_DIR/session/andy-session.sh" ]]; then
    out_oma="$(HOME="$TMP_HOME" XDG_RUNTIME_DIR="$TMP_HOME/run" ANDY_RUNTIME_DIR="$TMP_HOME/andy" ANDY_REPO_DIR="$ANDY_DIR" bash "$REPO_ROOT/omamobile/omamobile-session.sh" --dry-run)"
    grep -q "profile=omamobile" <<<"$out_oma"
fi

# 2b. If the sibling `andy` checkout carries the spec, no retired andy identifier may remain here
#     (`replaces:` in spec/naming.yaml and the `phone.*` names replaced by spec/interfaces methods).
if [[ -f "$ANDY_DIR/spec/naming.yaml" ]] && python3 -c 'import yaml' 2>/dev/null; then
    python3 - "$ANDY_DIR/spec" "$REPO_ROOT" <<'PY'
import pathlib, re, subprocess, sys
import yaml

spec, repo = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
retired = set()

def collect(node):
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "replaces":
                retired.update([v] if isinstance(v, str) else v)
            else:
                collect(v)
    elif isinstance(node, list):
        for v in node:
            collect(v)

collect(yaml.safe_load((spec / "naming.yaml").read_text()))
for f in sorted((spec / "interfaces").glob("*.yaml")):
    for m in (yaml.safe_load(f.read_text()).get("methods") or {}).values():
        r = m.get("replaces")
        if isinstance(r, str) and r.startswith("phone."):
            retired.add(r)
pats = [(n, re.compile(r"(?<![\w.-])" + re.escape(n) + (r"(?![\w-])" if n[-1].isalnum() else ""))) for n in retired]
files = subprocess.run(["git", "-C", str(repo), "ls-files", "-co", "--exclude-standard"],
                       capture_output=True, text=True, check=True).stdout.split()
bad = []
for rel in files:
    if rel == "tools/test-profile-separation.sh":
        continue
    try:
        lines = (repo / rel).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        continue
    for no, line in enumerate(lines, 1):
        for name, pat in pats:
            if pat.search(line):
                bad.append(f"{rel}:{no}: retired identifier {name}")
if bad:
    print("\n".join(bad), file=sys.stderr)
    sys.exit(1)
PY
fi

# 3. Verify idempotent `rootfs-sync.sh` twice against a synthetic rootfs without mutating packaged files
SYN_ROOT="$TMP_HOME/rootfs"
mkdir -p \
    "$SYN_ROOT/etc/xdg/autostart" \
    "$SYN_ROOT/usr/share/applications" \
    "$SYN_ROOT/usr/share/omarchy/bin" \
    "$SYN_ROOT/home/andy/.config/hypr" \
    "$SYN_ROOT/home/andy/.config/omarchy"

cat > "$SYN_ROOT/usr/share/omarchy/bin/omarchy-brightness-display" <<'EOF'
#!/usr/bin/env bash
echo "upstream:$*"
EOF
chmod 0755 "$SYN_ROOT/usr/share/omarchy/bin/omarchy-brightness-display"

cat > "$SYN_ROOT/usr/share/applications/uuctl.desktop" <<'EOF'
[Desktop Entry]
Name=uuctl
EOF

cat > "$SYN_ROOT/etc/xdg/autostart/localsearch-3.desktop" <<'EOF'
[Desktop Entry]
Name=LocalSearch
EOF

cat > "$SYN_ROOT/home/andy/.config/hypr/monitors.lua" <<'EOF'
output = ""
mode = "preferred"
EOF

echo '{"disabledPlugins":[]}' > "$SYN_ROOT/home/andy/.config/omarchy/shell.json"

bash "$REPO_ROOT/omamobile/rootfs-sync.sh" "$SYN_ROOT"
bash "$REPO_ROOT/omamobile/rootfs-sync.sh" "$SYN_ROOT"

# Packaged system files remain untouched
grep -qFx 'echo "upstream:$*"' "$SYN_ROOT/usr/share/omarchy/bin/omarchy-brightness-display"
! grep -q "NoDisplay=" "$SYN_ROOT/usr/share/applications/uuctl.desktop"
! grep -q "Hidden=true" "$SYN_ROOT/etc/xdg/autostart/localsearch-3.desktop"

# Clean overrides & adapters are installed
grep -q "NoDisplay=true" "$SYN_ROOT/usr/local/share/applications/uuctl.desktop"
grep -q "Hidden=true" "$SYN_ROOT/home/andy/.config/autostart/localsearch-3.desktop"
grep -q 'output = "WAYLAND-1"' "$SYN_ROOT/home/andy/.config/hypr/monitors.lua"
grep -q "omamobile.fingerprint" "$SYN_ROOT/home/andy/.config/omarchy/shell.json"
[[ -f "$SYN_ROOT/usr/share/omamobile/hypr/device.lua" ]]
[[ ! -f "$SYN_ROOT/usr/share/omamobile/shell/bar-cutout.json" ]]
for bin_script in "$REPO_ROOT"/omamobile/bin/*; do
    [[ -f "$bin_script" ]] || continue
    [[ -x "$SYN_ROOT/usr/local/bin/$(basename "$bin_script")" ]]
done

# 3b. Verify optional per-device preset (`ANDY_DEVICE=pong`) applies cleanly
ANDY_DEVICE=pong bash "$REPO_ROOT/omamobile/rootfs-sync.sh" "$SYN_ROOT"
[[ -f "$SYN_ROOT/etc/andy/display.lua" ]]
[[ -f "$SYN_ROOT/usr/share/omamobile/shell/bar-cutout.json" ]]
[[ -f "$SYN_ROOT/usr/share/omamobile/shell/screen-corners.json" ]]
[[ -f "$SYN_ROOT/home/andy/.config/omarchy/shell.toml" ]]
[[ -f "$SYN_ROOT/home/andy/.config/omacam/lenses.toml" ]]

# 4. Run orientation / auto-rotate unit tests
python3 -m unittest discover -s "$REPO_ROOT/omamobile" -p "test_*.py" -q

echo "PASS: omamobile adapter scripts, idempotent rootfs-sync, and unit tests succeeded"
