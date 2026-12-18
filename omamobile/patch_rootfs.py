#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Idempotent container-hygiene helper for the `omamobile` profile.

Invoked once by `rootfs-sync.sh`. Touches only user-owned files under `/home/andy`
and `/usr/local/share/applications/` — never mutates pacman-owned files under
`/usr/share/`, `/usr/bin/`, `/usr/lib/`, or `/etc/xdg/`.
"""
from __future__ import annotations

import configparser
import contextlib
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

FIREFOX_MARKER_START = "/* andy-firefox-phone-width-v1:start */"
FIREFOX_MARKER_END = "/* andy-firefox-phone-width-v1:end */"

FIREFOX_POLICY_PREFS: dict[str, dict[str, object]] = {
    "toolkit.legacyUserProfileCustomizations.stylesheets": {"Value": True, "Status": "default"},
    "browser.uidensity": {"Value": 1, "Status": "default"},
    "browser.tabs.inTitlebar": {"Value": 0, "Status": "default"},
    "apz.allow_zooming": {"Value": True, "Status": "default"},
    "apz.gtk.kinetic_scroll.enabled": {"Value": True, "Status": "default"},
    "ui.osk.enabled": {"Value": True, "Status": "default"},
    "widget.wayland.vsync.enabled": {"Value": True, "Status": "default"},
}

FIREFOX_USER_JS_BLOCK = (
    f"{FIREFOX_MARKER_START}\n"
    'user_pref("toolkit.legacyUserProfileCustomizations.stylesheets", true);\n'
    'user_pref("browser.uidensity", 1);\n'
    'user_pref("browser.tabs.inTitlebar", 0);\n'
    'user_pref("apz.allow_zooming", true);\n'
    'user_pref("apz.gtk.kinetic_scroll.enabled", true);\n'
    'user_pref("ui.osk.enabled", true);\n'
    'user_pref("widget.wayland.vsync.enabled", true);\n'
    f"{FIREFOX_MARKER_END}\n"
)

FIREFOX_USERCHROME_BLOCK = (
    f"{FIREFOX_MARKER_START}\n"
    '@-moz-document url("chrome://browser/content/browser.xhtml") {\n'
    "  :root,\n"
    "  #main-window,\n"
    "  #navigator-toolbox,\n"
    "  #TabsToolbar,\n"
    "  #nav-bar,\n"
    "  #nav-bar-customization-target,\n"
    "  #urlbar-container,\n"
    "  #wrapper-urlbar-container,\n"
    "  #urlbar,\n"
    "  .urlbar-input-box {\n"
    "    min-width: 0 !important;\n"
    "  }\n"
    "  #urlbar-container,\n"
    "  #wrapper-urlbar-container {\n"
    "    flex: 400 1 0 !important;\n"
    "    width: auto !important;\n"
    "    max-width: none !important;\n"
    "    margin-inline: 2px !important;\n"
    "  }\n"
    '  #nav-bar [id^="customizableui-special-spring"],\n'
    "  #nav-bar toolbarspring,\n"
    "  #vertical-spacer,\n"
    "  #sidebar-button,\n"
    "  #fxa-toolbar-menu-button,\n"
    "  #ipprotection-button,\n"
    "  #unified-extensions-button,\n"
    "  .titlebar-spacer,\n"
    "  .titlebar-buttonbox-container {\n"
    "    display: none !important;\n"
    "  }\n"
    "}\n"
    f"{FIREFOX_MARKER_END}\n"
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


@contextlib.contextmanager
def _as_user(uid: int, gid: int):
    """Temporarily switch effective UID/GID so 0700 user directories work without CAP_DAC_OVERRIDE."""
    orig_uid, orig_gid = os.geteuid(), os.getegid()
    if orig_uid != 0 or (orig_uid == uid and orig_gid == gid):
        yield
        return
    os.setegid(gid)
    try:
        os.seteuid(uid)
        try:
            yield
        finally:
            os.seteuid(orig_uid)
    finally:
        os.setegid(orig_gid)


def _upsert_marked_block(existing: str, start: str, end: str, block: str) -> str:
    if start in existing and end in existing:
        i = existing.index(start)
        j = existing.index(end, i) + len(end)
        if j < len(existing) and existing[j] == "\n":
            j += 1
        return existing[:i] + block + existing[j:]
    if existing and not existing.endswith("\n"):
        existing += "\n"
    return existing + block


def patch_firefox_mobile(rootfs: pathlib.Path, uid: int, gid: int) -> bool:
    """Fit desktop Linux Firefox cleanly inside phone-width outputs without disabling AutoConfig sandbox.

    Writes `/etc/firefox/policies/policies.json` (merge-safe, default-status prefs) and updates
    managed marker blocks in `user.js` and `chrome/userChrome.css` for every Firefox profile under
    both XDG (`~/.config/mozilla/firefox`) and legacy (`~/.mozilla/firefox`) directories.
    """
    if not (rootfs / "usr/lib/firefox").is_dir():
        return False
    changed = False

    policies_path = rootfs / "etc/firefox/policies/policies.json"
    policies_data: dict[str, object] = {}
    if policies_path.is_file():
        try:
            loaded = json.loads(policies_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                policies_data = loaded
        except (OSError, ValueError):
            policies_data = {}
    inner = policies_data.get("policies")
    if not isinstance(inner, dict):
        inner = {}
    prefs = inner.get("Preferences")
    if not isinstance(prefs, dict):
        prefs = {}
    prefs_before = dict(prefs)
    for k, v in FIREFOX_POLICY_PREFS.items():
        if k not in prefs or prefs[k] != v:
            prefs[k] = v
    if prefs != prefs_before or not policies_path.is_file():
        inner["Preferences"] = prefs
        policies_data["policies"] = inner
        _write_file(policies_path, json.dumps(policies_data, indent=2) + "\n", 0o644)
        changed = True

    home = rootfs / "home/andy"
    if not home.is_dir():
        return changed
    for base in (home / ".config/mozilla/firefox", home / ".mozilla/firefox"):
        if not base.is_dir():
            continue
        orig_cwd = os.getcwd()
        try:
            os.chdir(base)
            for name in sorted(os.listdir(".")):
                entry = pathlib.Path(name)
                try:
                    st = entry.stat()
                except OSError:
                    continue
                if not entry.is_dir():
                    continue
                drop = os.geteuid() == 0 and st.st_uid == uid
                ctx = _as_user(uid, gid) if drop else contextlib.nullcontext()
                with ctx:
                    is_profile = (
                        ".default" in name
                        or (entry / "prefs.js").is_file()
                        or (entry / "times.json").is_file()
                    )
                    if not is_profile:
                        continue
                    user_js = entry / "user.js"
                    orig_js = user_js.read_text(encoding="utf-8", errors="ignore") if user_js.is_file() else ""
                    new_js = _upsert_marked_block(orig_js, FIREFOX_MARKER_START, FIREFOX_MARKER_END, FIREFOX_USER_JS_BLOCK)
                    if new_js != orig_js:
                        _write_file(user_js, new_js, 0o644)
                        if not drop:
                            _chown(user_js, uid, gid)
                        changed = True
                    chrome_dir = entry / "chrome"
                    css_path = chrome_dir / "userChrome.css"
                    orig_css = css_path.read_text(encoding="utf-8", errors="ignore") if css_path.is_file() else ""
                    new_css = _upsert_marked_block(orig_css, FIREFOX_MARKER_START, FIREFOX_MARKER_END, FIREFOX_USERCHROME_BLOCK)
                    if new_css != orig_css:
                        chrome_dir.mkdir(parents=True, exist_ok=True)
                        _write_file(css_path, new_css, 0o644)
                        if not drop:
                            _chown(chrome_dir, uid, gid)
                            _chown(css_path, uid, gid)
                        changed = True
        finally:
            os.chdir(orig_cwd)
    return changed


def sanitize_agent_mcp_configs(rootfs: pathlib.Path, uid: int, gid: int) -> bool:
    """Drop MCP servers whose absolute-path command binary does not exist in `rootfs`.

    Prevents on-phone CLI harnesses (`agy` / `gemini`) from stalling on synced
    desktop-only MCP servers (e.g. host-only developer tools or browser bridges).
    Leaves empty or malformed files untouched.
    """
    home = rootfs / "home/andy"
    if not home.is_dir():
        return False
    changed = False
    for rel in (".gemini/config/mcp_config.json", ".gemini/settings.json"):
        cfg = home / rel
        if not cfg.is_file():
            continue
        try:
            raw = cfg.read_text(encoding="utf-8")
        except OSError:
            continue
        if not raw.strip():
            continue
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        servers = data.get("mcpServers")
        if not isinstance(servers, dict):
            continue
        removed = []
        for name, entry in list(servers.items()):
            if not isinstance(entry, dict):
                continue
            cmd = entry.get("command")
            if isinstance(cmd, str) and cmd.startswith("/"):
                target = rootfs / cmd.lstrip("/")
                if not target.exists():
                    removed.append(name)
                    servers.pop(name, None)
        if removed:
            _write_file(cfg, json.dumps(data, indent=2) + "\n")
            _chown(cfg, uid, gid)
            changed = True
    return changed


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
        "firefox_mobile": patch_firefox_mobile(rootfs, uid, gid),
        "agent_mcp_configs": sanitize_agent_mcp_configs(rootfs, uid, gid),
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
