#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Omarchy-on-Android (`omandy`) session launcher over the WM/DE-agnostic `andy-session` driver.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export ANDY_PROFILE="omandy"
export ANDY_SESSION="${ANDY_SESSION:-hyprland}"

for candidate in \
    "$(command -v andy-session 2>/dev/null || true)" \
    "/usr/local/bin/andy-session" \
    "/system_ext/bin/andy-session" \
    "${ANDY_REPO_DIR:-$SCRIPT_DIR/../../../andy}/shell/andy-session.sh" \
    "$SCRIPT_DIR/andy-session.sh"; do
    if [[ -n "$candidate" && -x "$candidate" ]]; then
        exec "$candidate" "$@"
    fi
done

echo "omandy-session: could not locate executable andy-session (install andy or set ANDY_REPO_DIR)" >&2
exit 1
