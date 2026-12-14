#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Idempotent container-hygiene helper for the `omamobile` profile.

Invoked once by `rootfs-sync.sh`. Touches only user-owned files under `/home/andy`
and `/usr/local/share/applications/` — never mutates pacman-owned files under
`/usr/share/`, `/usr/bin/`, `/usr/lib/`, or `/etc/xdg/`.
"""
from __future__ import annotations

import configparser
import io
import json
import os
import pathlib
import re
import sys

UUCTL_DESKTOP = (
    "[Desktop Entry]\n"
    "Type=Application\n"
    "Name=uuctl\n"
    "NoDisplay=true\n"
)

LOCALSEARCH_HIDDEN_DESKTOP = (
    "[Desktop Entry]\n"
    "Hidden=true\n"
)

LEGACY_DESKTOP_FILES = (
    "andy-android-uri.desktop",
)


def _chown(path: pathlib.Path, uid: int, gid: int) -> None:
    try:
        os.chown(path, uid, gid)
    except OSError:
        pass


def _chown_recursive(root: pathlib.Path, uid: int, gid: int) -> None:
    if not root.exists():
        return
    _chown(root, uid, gid)
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames:
            _chown(pathlib.Path(dirpath) / name, uid, gid)
        for name in filenames:
            _chown(pathlib.Path(dirpath) / name, uid, gid)


def _is_executable(path: pathlib.Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def _write_file(path: pathlib.Path, text: str, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if mode is None and path.is_file():
        try:
            mode = os.stat(path).st_mode & 0o7777
        except OSError:
            mode = None
    tmp = path.parent / f".{path.name}.tmp.{os.getpid()}"
    try:
        tmp.write_text(text, encoding="utf-8")
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def patch_monitors_lua(rootfs: pathlib.Path, uid: int, gid: int, display_mode: str = "") -> bool:
    """Apply optional `ANDY_DISPLAY_MODE` override and bind output to `WAYLAND-1`."""
    mon_lua = rootfs / "home/andy/.config/hypr/monitors.lua"
    if not mon_lua.is_file():
        return False
    orig = mon_lua.read_text(encoding="utf-8")
    text = orig
    if display_mode:
        text = re.sub(r'mode = "(preferred|highrr)"', f'mode = "{display_mode}"', text)
    text = text.replace('output = ""', 'output = "WAYLAND-1"')
    changed = text != orig
    if changed:
        _write_file(mon_lua, text)
    _chown(mon_lua, uid, gid)
    return changed


def patch_shell_json(rootfs: pathlib.Path, uid: int, gid: int) -> bool:
    """Disable `omamobile.fingerprint` in user `shell.json` when `omamobile-fp-chroot` is absent."""
    shell_json = rootfs / "home/andy/.config/omarchy/shell.json"
    if not shell_json.is_file():
        return False
    try:
        data = json.loads(shell_json.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False

    fp_chroot = rootfs / "usr/lib/omamobile-fp/omamobile-fp-chroot"
    dp = set(data.get("disabledPlugins", []))
    if _is_executable(fp_chroot) or "omamobile.fingerprint" in dp:
        return False

    dp.add("omamobile.fingerprint")
    data["disabledPlugins"] = sorted(dp)
    _write_file(shell_json, json.dumps(data, indent=2) + "\n")
    _chown(shell_json, uid, gid)
    return True


def hide_uuctl_desktop(rootfs: pathlib.Path) -> bool:
    """Shadow `uuctl.desktop` under `/usr/local/share/applications/` without touching `/usr/share/`."""
    if not (rootfs / "usr/share/applications/uuctl.desktop").is_file():
        return False
    override = rootfs / "usr/local/share/applications/uuctl.desktop"
    if override.is_file() and override.read_text(encoding="utf-8", errors="ignore") == UUCTL_DESKTOP:
        return False
    _write_file(override, UUCTL_DESKTOP, 0o644)
    return True


def hide_localsearch_autostart(rootfs: pathlib.Path, uid: int, gid: int) -> bool:
    """Disable `localsearch-3` autostart via `~/.config/autostart/` without touching `/etc/xdg/`."""
    home = rootfs / "home/andy"
    if not home.is_dir() or not (rootfs / "etc/xdg/autostart/localsearch-3.desktop").is_file():
        return False
    override = home / ".config/autostart/localsearch-3.desktop"
    if override.is_file() and override.read_text(encoding="utf-8", errors="ignore") == LOCALSEARCH_HIDDEN_DESKTOP:
        return False
    _write_file(override, LOCALSEARCH_HIDDEN_DESKTOP, 0o644)
    _chown_recursive(home / ".config/autostart", uid, gid)
    return True


def mark_first_run_done(rootfs: pathlib.Path, uid: int, gid: int) -> bool:
    """Mark desktop systemd/nm-online first-run complete in zero-systemd containers."""
    home = rootfs / "home/andy"
    marker = home / ".local/state/omarchy/done/first-run-user"
    if not home.is_dir() or marker.is_file():
        return False
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    _chown_recursive(home / ".local/state/omarchy", uid, gid)
    return True


def patch_mimeapps(rootfs: pathlib.Path, uid: int, gid: int) -> bool:
    """Set Linux-only `tel:`/`sms:` defaults and clean up legacy static Android desktop entries."""
    home = rootfs / "home/andy"
    if not home.is_dir():
        return False
    changed = False

    apps_dir = home / ".local/share/applications"
    for name in LEGACY_DESKTOP_FILES:
        legacy = apps_dir / name
        if legacy.exists() or legacy.is_symlink():
            legacy.unlink(missing_ok=True)
            changed = True

    mimeapps = home / ".config/mimeapps.list"
    mimeapps.parent.mkdir(parents=True, exist_ok=True)
    orig = mimeapps.read_text(encoding="utf-8") if mimeapps.is_file() else ""
    if (
        "x-scheme-handler/tel=org.omamobile.Phone.desktop" in orig
        and "x-scheme-handler/sms=org.omamobile.Messages.desktop" in orig
        and not any(name in orig for name in LEGACY_DESKTOP_FILES)
    ):
        return changed

    cp = configparser.RawConfigParser()
    cp.optionxform = str  # type: ignore[assignment]
    if mimeapps.is_file():
        cp.read(mimeapps, encoding="utf-8")
    if not cp.has_section("Default Applications"):
        cp.add_section("Default Applications")
    for k, v in list(cp.items("Default Applications")):
        if v.strip() in LEGACY_DESKTOP_FILES:
            cp.remove_option("Default Applications", k)
    cp.set("Default Applications", "x-scheme-handler/tel", "org.omamobile.Phone.desktop")
    cp.set("Default Applications", "x-scheme-handler/sms", "org.omamobile.Messages.desktop")
    buf = io.StringIO()
    cp.write(buf, space_around_delimiters=False)
    _write_file(mimeapps, buf.getvalue())
    _chown(mimeapps, uid, gid)
    return True


def patch_all(
    rootfs: pathlib.Path,
    uid: int = 10500,
    gid: int = 10500,
    display_mode: str = "",
) -> dict[str, bool]:
    """Run every container-hygiene adaptation in canonical order and return a map of changes."""
    return {
        "monitors_lua": patch_monitors_lua(rootfs, uid, gid, display_mode=display_mode),
        "shell_json": patch_shell_json(rootfs, uid, gid),
        "uuctl_desktop": hide_uuctl_desktop(rootfs),
        "localsearch_autostart": hide_localsearch_autostart(rootfs, uid, gid),
        "first_run_done": mark_first_run_done(rootfs, uid, gid),
        "mimeapps": patch_mimeapps(rootfs, uid, gid),
    }


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        print("Usage: patch_rootfs.py <rootfs_dir> [uid] [gid]", file=sys.stderr)
        return 2
    rootfs = pathlib.Path(args[0] or "/").resolve()
    uid = int(args[1]) if len(args) > 1 else 10500
    gid = int(args[2]) if len(args) > 2 else 10500
    display_mode = os.environ.get("ANDY_DISPLAY_MODE", "")
    patch_all(rootfs, uid=uid, gid=gid, display_mode=display_mode)
    return 0


if __name__ == "__main__":
    sys.exit(main())
