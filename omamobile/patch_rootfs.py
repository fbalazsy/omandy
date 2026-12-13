#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Consolidated, idempotent QML/config/launcher rootfs patcher for the `omamobile` profile.

Invoked once by `rootfs-sync.sh` instead of spawning ~20 sequential Python/sed subprocesses.
Every `patch_*` function is safe to run repeatedly on both fresh and already-patched rootfses.
"""
from __future__ import annotations

import configparser
import glob
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys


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


def _clear_qml_cache(rootfs: pathlib.Path) -> None:
    for rel in ("home/andy/.cache/quickshell", "home/andy/.cache/qmlcache"):
        shutil.rmtree(rootfs / rel, ignore_errors=True)


def _is_executable(path: pathlib.Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def _is_regular_file(path: pathlib.Path) -> bool:
    return path.is_file() and not path.is_symlink()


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


def purge_chromium_notifications(rootfs: pathlib.Path, uid: int, gid: int) -> bool:
    """Purge stale desktop Chromium web-app warning toasts from notification state."""
    notif_dir = rootfs / "home/andy/.local/state/omarchy/notifications"
    changed = False
    for name in ("live.json", "history.json"):
        p = notif_dir / name
        if p.is_file():
            try:
                if "Chromium-based browser" in p.read_text(encoding="utf-8", errors="ignore"):
                    _write_file(p, "[]\n")
                    _chown(p, uid, gid)
                    changed = True
            except OSError:
                pass
    if notif_dir.is_dir():
        for pattern in ("*.json", "history/*.json"):
            for p in notif_dir.glob(pattern):
                if not p.is_file() or p.name in ("history.json", "live.json"):
                    continue
                try:
                    if "Chromium-based browser" in p.read_text(encoding="utf-8", errors="ignore"):
                        p.unlink(missing_ok=True)
                        changed = True
                except OSError:
                    pass
    return changed


def patch_dpms_guards(rootfs: pathlib.Path) -> bool:
    """Guard desktop DPMS blanking when Android PowerManager owns physical OLED power."""
    changed = False
    bright_bin = rootfs / "usr/share/omarchy/bin/omarchy-brightness-display"
    if bright_bin.is_file():
        t = bright_bin.read_text(encoding="utf-8")
        needle = 'if [[ $step == "off" ]]; then\n'
        if "ANDY_RUNTIME_DIR" not in t and needle in t:
            _write_file(bright_bin, t.replace(needle, needle + '  [[ -n "${ANDY_RUNTIME_DIR:-}" ]] && exit 0\n', 1))
            os.chmod(bright_bin, 0o755)
            changed = True

    lock_svc = rootfs / "usr/share/omarchy/shell/plugins/lock/Service.qml"
    if lock_svc.is_file():
        t = lock_svc.read_text(encoding="utf-8")
        if "ANDY_RUNTIME_DIR" not in t:
            new_t = re.sub(
                r"^  function runBlank\(\) \{$",
                '  function runBlank() {\n    if (Quickshell.env("ANDY_RUNTIME_DIR") !== "") return',
                t,
                flags=re.M,
            )
            if new_t != t:
                _write_file(lock_svc, new_t)
                os.chmod(lock_svc, 0o644)
                changed = True
    return changed


def patch_idle_and_shell_qml(rootfs: pathlib.Path) -> bool:
    """Neutralize IdleMonitor rearm pulse, bootIntro, and desktop bar race on startup."""
    changed = False
    idle_svc = rootfs / "usr/share/omarchy/shell/plugins/services/idle/Service.qml"
    if idle_svc.is_file():
        t = idle_svc.read_text(encoding="utf-8")
        if "!root.idleRearming" in t:
            new_t = t.replace(" && !root.idleRearming", "").replace(
                "onFirstIdleTimeoutSecondsChanged: { idleRearming = true; idleRearmTimer.restart() }",
                "onFirstIdleTimeoutSecondsChanged: {}",
            )
            _write_file(idle_svc, new_t)
            os.chmod(idle_svc, 0o644)
            changed = True

    shell_qml = rootfs / "usr/share/omarchy/shell/shell.qml"
    if shell_qml.is_file():
        t = shell_qml.read_text(encoding="utf-8")
        new_t = t.replace(
            "property BackgroundIntro bootIntro: BackgroundIntro { host: shell }",
            "property var bootIntro: QtObject { property bool active: false }",
        )
        new_t = re.sub(
            r"active: shell\.activeBarId === shell\.defaultBarId$",
            'active: shell.activeBarId === shell.defaultBarId && (shell.selectedBarId === shell.defaultBarId || shell.failedBarId !== "")',
            new_t,
            flags=re.M,
        )
        if new_t != t:
            _write_file(shell_qml, new_t)
            os.chmod(shell_qml, 0o644)
            changed = True
    return changed


BORDER_SURFACE_QML = """import QtQuick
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
"""

BORDER_OVERLAY_QML = """import QtQuick
import qs.Commons

Item {
  property var borderSpec: Border.none()
  property real radius: 0
}
"""


def patch_border_sdf(rootfs: pathlib.Path) -> bool:
    """Use hardware SDF Rectangle borders and GeometryRenderer instead of CurveRenderer."""
    changed = False
    border_surf = rootfs / "usr/share/omarchy/shell/Ui/BorderSurface.qml"
    border_ovl = rootfs / "usr/share/omarchy/shell/Ui/BorderOverlay.qml"
    if border_surf.is_file() and "Border.needsOverlay" in border_surf.read_text(encoding="utf-8"):
        _write_file(border_surf, BORDER_SURFACE_QML, 0o644)
        if border_ovl.is_file():
            _write_file(border_ovl, BORDER_OVERLAY_QML, 0o644)
        _clear_qml_cache(rootfs)
        changed = True

    shell_dir = rootfs / "usr/share/omarchy/shell"
    if shell_dir.is_dir():
        for qf in shell_dir.rglob("*.qml"):
            if not qf.is_file():
                continue
            try:
                t = qf.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if "Shape.CurveRenderer" in t:
                _write_file(qf, t.replace("Shape.CurveRenderer", "Shape.GeometryRenderer"))
                _clear_qml_cache(rootfs)
                changed = True
    return changed


def patch_shell_json(rootfs: pathlib.Path, uid: int, gid: int) -> bool:
    """Disable desktop-only plugins and fingerprint chroot plugin when absent."""
    shell_json = rootfs / "home/andy/.config/omarchy/shell.json"
    if not shell_json.is_file():
        return False
    try:
        raw = shell_json.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return False

    modified = False
    if (
        '"omarchy.dev-gallery"' not in raw
        or '"omarchy.menu"' in raw
        or '"omarchy.agents"' in raw
        or '"omarchy.image-picker"' in raw
        or '"omarchy.clipboard"' in raw
        or '"omarchy.emojis"' in raw
    ):
        all_ids: list[str] = []
        for pat in (
            str(rootfs / "usr/share/omarchy/shell/plugins/*/manifest.json"),
            str(rootfs / "usr/share/omarchy/shell/plugins/*/*/manifest.json"),
            str(rootfs / "usr/share/omamobile/shell/plugins/*/manifest.json"),
            str(rootfs / "home/andy/.config/omarchy/plugins/*/manifest.json"),
        ):
            for mp in sorted(glob.glob(pat)):
                try:
                    pid = json.loads(pathlib.Path(mp).read_text(encoding="utf-8")).get("id")
                    if pid and pid not in all_ids:
                        all_ids.append(pid)
                except Exception:
                    pass
        keep_mobile = {x for x in all_ids if x.startswith("omamobile.")} | {
            "omarchy.background",
            "omarchy.lock",
            "omarchy.notifications",
            "omarchy.osd",
            "omarchy.battery",
            "omarchy.idle",
            "omarchy.nightlight",
            "omarchy.media",
            "omarchy.menu",
            "omarchy.agents",
            "omarchy.image-picker",
            "omarchy.clipboard",
            "omarchy.emojis",
        }
        dp = set(data.get("disabledPlugins", []))
        dp.discard("omarchy.menu")
        dp.discard("omarchy.agents")
        dp.discard("omarchy.image-picker")
        dp.discard("omarchy.clipboard")
        dp.discard("omarchy.emojis")
        for x in all_ids:
            if x not in keep_mobile:
                dp.add(x)
        for x in ("omarchy.remote-session", "omarchy.dock", "omarchy.dev-gallery", "omarchy.bar"):
            dp.add(x)
        data["disabledPlugins"] = sorted(dp)
        modified = True

    fp_chroot = rootfs / "usr/lib/omamobile-fp/omamobile-fp-chroot"
    dp = set(data.get("disabledPlugins", []))
    if not _is_executable(fp_chroot) and "omamobile.fingerprint" not in dp:
        dp.add("omamobile.fingerprint")
        data["disabledPlugins"] = sorted(dp)
        modified = True

    if modified:
        _write_file(shell_json, json.dumps(data, indent=2) + "\n")
        _chown(shell_json, uid, gid)
    return modified


def mark_first_run_done(rootfs: pathlib.Path, uid: int, gid: int) -> bool:
    """Mark desktop systemd/nm-online first-run complete in zero-systemd containers."""
    home = rootfs / "home/andy"
    marker = home / ".local/state/omarchy/done/first-run-user"
    if not home.is_dir() or marker.is_file():
        return False
    notif_dir = home / ".local/state/omarchy/notifications"
    if notif_dir.is_dir():
        for nf in notif_dir.glob("*.json"):
            nf.unlink(missing_ok=True)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    _chown_recursive(home / ".local/state/omarchy", uid, gid)
    return True


def patch_lock_view_and_glance(rootfs: pathlib.Path) -> bool:
    """Keep Glance wallpaper native-res, smooth PIN blur crossfade, and add clock scrim."""
    changed = False
    lock_view = rootfs / "usr/share/omarchy/shell/plugins/lock/LockView.qml"
    if lock_view.is_file():
        t = lock_view.read_text(encoding="utf-8")
        orig = t
        if "opacity: root.pinOpacity" not in t:
            t = re.sub(
                r"blurMax: 32\n *blurMultiplier: 1\.0",
                "opacity: root.pinOpacity\n      blurMax: 64\n      blurMultiplier: 1.0",
                t,
            )
            t = re.sub(
                r"blurMax: 128\n *blurMultiplier: 1\.25",
                "opacity: root.pinOpacity\n      blurMax: 64\n      blurMultiplier: 1.0",
                t,
            )
        t = re.sub(r"^ *layer\.enabled: true\n?", "", t, flags=re.M)
        t = re.sub(r"^ *layer\.smooth: true\n?", "", t, flags=re.M)
        t = re.sub(r"^ *layer\.textureSize: Qt\.size\(.*\n?", "", t, flags=re.M)
        t = t.replace("blurMax: 48", "blurMax: 64")
        if t != orig:
            _write_file(lock_view, t)
            os.chmod(lock_view, 0o644)
            changed = True

    lock_glance = rootfs / "usr/share/omarchy/shell/plugins/lock/LockGlance.qml"
    if lock_glance.is_file():
        t = lock_glance.read_text(encoding="utf-8")
        if "andy-glance-clock-scrim-v1" not in t:
            anchor = "        id: header\n        anchors.horizontalCenter: parent.horizontalCenter"
            scrim = """        Rectangle {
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

"""
            idx = t.find(anchor)
            if idx > 0:
                col_start = t.rfind("Column {", 0, idx)
                if col_start > 0:
                    line_start = t.rfind("\n", 0, col_start) + 1
                    _write_file(lock_glance, t[:line_start] + scrim + t[line_start:])
                    _clear_qml_cache(rootfs)
                    os.chmod(lock_glance, 0o644)
                    changed = True
    return changed


def patch_mimeapps(rootfs: pathlib.Path, uid: int, gid: int) -> bool:
    """Default tel:/sms: to omaphone/omamessages; Android app URI schemes are discovered dynamically by `andyd`."""
    changed = False
    # Clean up any legacy static URI handler desktop file; `andyd` emits per-app `MimeType=x-scheme-handler/*`
    # dynamically from each installed Android app's manifest `<intent-filter>`.
    legacy_uri_desktop = rootfs / "home/andy/.local/share/applications/andy-android-uri.desktop"
    if legacy_uri_desktop.exists():
        legacy_uri_desktop.unlink(missing_ok=True)
        changed = True

    mimeapps = rootfs / "home/andy/.config/mimeapps.list"
    mimeapps.parent.mkdir(parents=True, exist_ok=True)
    orig = mimeapps.read_text(encoding="utf-8") if mimeapps.is_file() else ""
    if (
        "x-scheme-handler/tel=org.omamobile.Phone.desktop" in orig
        and "andy-android-uri.desktop" not in orig
    ):
        return changed
    cp = configparser.RawConfigParser()
    cp.optionxform = str  # type: ignore[assignment]
    if mimeapps.is_file():
        cp.read(mimeapps, encoding="utf-8")
    if not cp.has_section("Default Applications"):
        cp.add_section("Default Applications")
    for k, v in list(cp.items("Default Applications")):
        if v.strip() == "andy-android-uri.desktop":
            cp.remove_option("Default Applications", k)
    cp.set("Default Applications", "x-scheme-handler/tel", "org.omamobile.Phone.desktop")
    cp.set("Default Applications", "x-scheme-handler/sms", "org.omamobile.Messages.desktop")
    buf = io.StringIO()
    cp.write(buf, space_around_delimiters=False)
    _write_file(mimeapps, buf.getvalue())
    _chown(mimeapps, uid, gid)
    return True


def patch_notifications_service(rootfs: pathlib.Path) -> bool:
    """Expose `activateKey(key)` on `notifications/Service.qml` over `IpcRegistry`."""
    notif_svc = rootfs / "usr/share/omarchy/shell/plugins/notifications/Service.qml"
    if not notif_svc.is_file():
        return False
    t = notif_svc.read_text(encoding="utf-8")
    if "andy-notif-activate-key-v1" in t:
        return False
    anchor = """    function invokeLast(): string {
      var key = service.newestLive()
      if (!key) return "none"
      service.activate(key, true)
      return "ok"
    }"""
    add = (
        anchor
        + """

    // andy-notif-activate-key-v1
    function activateKey(key: string): string {
      var k = String(key || "").replace(/\\.json$/, "")
      if (!k || service.rowIndexFor(k) < 0) return "miss"
      service.activate(k, true)
      return "ok"
    }"""
    )
    if anchor not in t:
        return False
    _write_file(notif_svc, t.replace(anchor, add, 1))
    _clear_qml_cache(rootfs)
    os.chmod(notif_svc, 0o644)
    return True


def patch_lock_notification_routing(rootfs: pathlib.Path) -> bool:
    """Route tapped lockscreen notification/media cards after unlock + PIN keypad edge back-swipe."""
    lock_dir = rootfs / "usr/share/omarchy/shell/plugins/lock"
    p_js = lock_dir / "LockGlance.js"
    p_lg = lock_dir / "LockGlance.qml"
    p_lv = lock_dir / "LockView.qml"
    p_sv = lock_dir / "Service.qml"
    if not (p_js.is_file() and p_lg.is_file() and p_lv.is_file() and p_sv.is_file()):
        return False

    t_sv_init = p_sv.read_text(encoding="utf-8")
    t_lg_init = p_lg.read_text(encoding="utf-8")
    if "andy-lock-notif-open-v3" in t_sv_init and "andy-lock-media-and-back-v1" in t_lg_init:
        return False

    # 1) LockGlance.js
    t_js = p_js.read_text(encoding="utf-8")
    new_fields = (
        "      file: NotificationLogic.popupFileName(e),\n"
        '      key: String(e.key || ""),\n'
        "      execArgv: (function(v) { if (Array.isArray(v) && v.length > 0) return v; "
        'if (typeof v === "string" && v.trim().charAt(0) === "[") { try { var a = JSON.parse(v); '
        "if (Array.isArray(a) && a.length > 0) return a } catch (_e) {} } return null })(e.execArgv),\n"
        '      rawApp: String(e.app || ""),\n'
        '      rawSummary: String(e.summary || "")\n'
        "    })"
    )
    old_js_v1 = (
        "      file: NotificationLogic.popupFileName(e),\n"
        "      execArgv: Array.isArray(e.execArgv) && e.execArgv.length > 0 ? e.execArgv : null,\n"
        '      rawApp: String(e.app || "")\n'
        "    })"
    )
    old_js_orig = "      file: NotificationLogic.popupFileName(e)\n    })"
    if old_js_v1 in t_js:
        _write_file(p_js, t_js.replace(old_js_v1, new_fields, 1))
    elif old_js_orig in t_js:
        _write_file(p_js, t_js.replace(old_js_orig, new_fields, 1))

    # 2) LockView.qml
    t_lv = p_lv.read_text(encoding="utf-8")
    if "signal pendingNotifRequested" not in t_lv:
        anchor_lv = "  signal wakeRequested()"
        if anchor_lv in t_lv:
            _write_file(p_lv, t_lv.replace(anchor_lv, anchor_lv + "\n  signal pendingNotifRequested(var argv)", 1))

    # 3) LockGlance.qml
    t_lg = t_lg_init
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
            '    expanded = ({})\n    if (lock && typeof lock.pendingNotifRequested === "function") lock.pendingNotifRequested(null)\n',
            1,
        )
        t_lg = t_lg.replace("  function toggleCard(file) {", new_fn + "\n\n  function toggleCard(file) {", 1)
        t_lg = t_lg.replace("onCardClicked: glance.toggleCard(modelData.file)", "onCardClicked: glance.openCardAfterUnlock(modelData)")
        t_lg = t_lg.replace("if (card) glance.toggleCard(card.modelData.file)", "if (card) glance.openCardAfterUnlock(card.modelData)")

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
    _write_file(p_lg, t_lg)

    # 4) Service.qml
    t_sv = t_sv_init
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
            "    sessionLock.locked = false\n"
            '    logEvent("unlocked")\n'
            "    var _req = root.pendingNotifArgv\n"
            "    root.pendingNotifArgv = null\n"
            "    if (_req) {\n"
            "      var _done = false\n"
            '      var _k = typeof _req === "object" && !Array.isArray(_req) ? String(_req.key || "") : ""\n'
            "      if (_k) {\n"
            '        var _ar = Commons.IpcRegistry.call("notifications", "activateKey", [_k])\n'
            '        _done = !!(_ar && _ar.ran && String(_ar.output || "").trim() === "ok")\n'
            "      }\n"
            '      var _app = typeof _req === "object" && !Array.isArray(_req) ? String(_req.app || "") : ""\n'
            '      var _sum = typeof _req === "object" && !Array.isArray(_req) ? String(_req.summary || "") : ""\n'
            "      var _argv = Array.isArray(_req) ? _req : (_req.argv && Array.isArray(_req.argv) ? _req.argv : null)\n"
            "      var _isTel = /^(messages|omamessages|sms|phone|omaphone|calls?|omatel)/i.test(_app)\n"
            "      if (!_done || _isTel) {\n"
            "        if (_argv && _argv.length > 0 && !_isTel) Quickshell.execDetached(_argv)\n"
            '        else if (_app) Quickshell.execDetached(["sh", "-c", "sleep 0.15; exec /usr/local/bin/omamobile-open-notification \\"$1\\" \\"$2\\"", "_", _app, _sum])\n'
            "      }\n"
            "    }"
        )
        old_dispatch_v2 = (
            "    sessionLock.locked = false\n"
            '    logEvent("unlocked")\n'
            "    var _req = root.pendingNotifArgv\n"
            "    root.pendingNotifArgv = null\n"
            "    if (_req) {\n"
            "      var _done = false\n"
            '      var _k = typeof _req === "object" && !Array.isArray(_req) ? String(_req.key || "") : ""\n'
            "      if (_k) {\n"
            '        var _ar = Commons.IpcRegistry.call("notifications", "activateKey", [_k])\n'
            '        _done = !!(_ar && _ar.ran && String(_ar.output || "").trim() === "ok")\n'
            "      }\n"
            "      if (!_done) {\n"
            "        var _argv = Array.isArray(_req) ? _req : (_req.argv && Array.isArray(_req.argv) ? _req.argv : null)\n"
            "        if (_argv && _argv.length > 0) Quickshell.execDetached(_argv)\n"
            '        else if (_req.app) Quickshell.execDetached(["/usr/local/bin/omamobile-open-notification", String(_req.app), String(_req.summary || "")])\n'
            "      }\n"
            "    }"
        )
        old_dispatch_v1 = (
            "    sessionLock.locked = false\n"
            '    logEvent("unlocked")\n'
            "    var _openArgv = root.pendingNotifArgv\n"
            "    root.pendingNotifArgv = null\n"
            "    if (Array.isArray(_openArgv) && _openArgv.length > 0) Quickshell.execDetached(_openArgv)"
        )
        old_dispatch_orig = '    sessionLock.locked = false\n    logEvent("unlocked")'
        if old_dispatch_v2 in t_sv:
            t_sv = t_sv.replace(old_dispatch_v2, dispatch_v3, 1)
        elif old_dispatch_v1 in t_sv:
            t_sv = t_sv.replace(old_dispatch_v1, dispatch_v3, 1)
        elif old_dispatch_orig in t_sv:
            t_sv = t_sv.replace(old_dispatch_orig, dispatch_v3, 1)
        _write_file(p_sv, t_sv)

    _clear_qml_cache(rootfs)
    for p in (p_js, p_lg, p_lv, p_sv):
        os.chmod(p, 0o644)
    return True


LAUNCHER_PATHS = (
    "usr/share/omamobile/shell/plugins/omamobile.launcher/Launcher.qml",
    "usr/share/omarchy/shell/plugins/omamobile.launcher/Launcher.qml",
    "home/andy/.config/omarchy/plugins/omamobile.launcher/Launcher.qml",
)

SWITCHER_PATHS = (
    "usr/share/omamobile/shell/plugins/omamobile.switcher/Switcher.qml",
    "usr/share/omarchy/shell/plugins/omamobile.switcher/Switcher.qml",
    "home/andy/.config/omarchy/plugins/omamobile.switcher/Switcher.qml",
)

QUICKSETTINGS_PATHS = (
    "usr/share/omamobile/shell/plugins/omamobile.quicksettings/QuickSettings.qml",
    "usr/share/omarchy/shell/plugins/omamobile.quicksettings/QuickSettings.qml",
    "home/andy/.config/omarchy/plugins/omamobile.quicksettings/QuickSettings.qml",
)

BAR_PATHS = (
    "usr/share/omamobile/shell/plugins/omamobile.bar/Bar.qml",
    "usr/share/omarchy/shell/plugins/omamobile.bar/Bar.qml",
    "home/andy/.config/omarchy/plugins/omamobile.bar/Bar.qml",
)


def patch_launcher_qml(rootfs: pathlib.Path, bottom_inset: int = 0) -> bool:
    """Apply optional bottom corner inset, drawer cacheBuffer, warm-tick fix, and QS dismiss."""
    changed = False
    for rel in LAUNCHER_PATHS:
        lp = rootfs / rel
        if not lp.is_file():
            continue
        t = lp.read_text(encoding="utf-8")
        orig = t
        if bottom_inset > 0 and "bottomCornerInset" not in t:
            t = t.replace(
                "readonly property int dockHeight: inputHeight + Style.spacing.xxl * 2",
                f"readonly property int bottomCornerInset: {bottom_inset}\n  readonly property int dockHeight: inputHeight + Style.spacing.xxl * 2 + bottomCornerInset",
            )
            t = re.sub(
                r"SearchPill \{\n *anchors\.fill: parent\n *anchors\.margins: Style\.spacing\.xxl",
                "SearchPill {\n          anchors.fill: parent\n          anchors.margins: Style.spacing.xxl\n          anchors.bottomMargin: Style.spacing.xxl + root.bottomCornerInset",
                t,
            )
            t = re.sub(
                r"id: input\n *anchors\.fill: parent\n *anchors\.margins: Style\.spacing\.xxl",
                "id: input\n          anchors.fill: parent\n          anchors.margins: Style.spacing.xxl\n          anchors.bottomMargin: Style.spacing.xxl + root.bottomCornerInset",
                t,
            )
        if "cacheBuffer: 4000" not in t:
            if "cacheBuffer: 1600" in t:
                t = t.replace("cacheBuffer: 1600", "cacheBuffer: 4000")
            else:
                t = t.replace('objectName: "drawerGrid"', 'objectName: "drawerGrid"\n        cacheBuffer: 4000')
        if "running: root.warm || root.fingerOnDrawer || settle.running" in t:
            t = t.replace(
                "running: root.warm || root.fingerOnDrawer || settle.running",
                "running: (root.fingerOnDrawer && root.progress > 0) || settle.running",
            )
        if 'isPluginOpen("omamobile.quicksettings")' not in t:
            old1 = "if (recents || root.opened) return"
            new1 = 'if (recents || root.opened || (root.shell && typeof root.shell.isPluginOpen === "function" && root.shell.isPluginOpen("omamobile.quicksettings"))) return'
            old2 = "if (!recents && swipeY < -24 && root.opened) {"
            new2 = 'if (!recents && swipeY < -20 && root.shell && typeof root.shell.isPluginOpen === "function" && root.shell.isPluginOpen("omamobile.quicksettings")) {\n          root.shell.hide("omamobile.quicksettings")\n        } else if (!recents && swipeY < -24 && root.opened) {'
            if old1 in t and old2 in t:
                t = t.replace(old1, new1, 1).replace(old2, new2, 1)
        if t != orig:
            _write_file(lp, t)
            _clear_qml_cache(rootfs)
            changed = True
    return changed


def patch_switcher_live_false(rootfs: pathlib.Path) -> bool:
    """Switch App Switcher ScreencopyView from live: true to static live: false."""
    changed = False
    for rel in SWITCHER_PATHS:
        swp = rootfs / rel
        if not swp.is_file():
            continue
        t = swp.read_text(encoding="utf-8")
        if "live: true" in t:
            _write_file(swp, t.replace("live: true", "live: false"))
            _clear_qml_cache(rootfs)
            changed = True
    return changed


def patch_toast_qml(rootfs: pathlib.Path) -> bool:
    """Make notification Toast close button touch-friendly with top-right guard."""
    toast_qml = rootfs / "usr/share/omarchy/shell/plugins/notifications/Toast.qml"
    if not toast_qml.is_file():
        return False
    t = toast_qml.read_text(encoding="utf-8")
    if "andy-toast-dismiss-v2" in t:
        return False
    orig = t
    t = t.replace(
        "enabled: card.hovered\n                opacity: card.hovered ? 1 : 0",
        "enabled: true\n                opacity: 1",
        1,
    )
    t = t.replace(
        "anchors.margins: -Style.space(3)\n                  cursorShape: Qt.PointingHandCursor\n                  onClicked: card.dismissed()",
        "anchors.margins: -Style.space(14)\n                  z: 50\n                  preventStealing: true\n                  cursorShape: Qt.PointingHandCursor\n                  onClicked: card.dismissed()",
        1,
    )
    t = t.replace(
        "if (mouse.button === Qt.LeftButton) card.activated()\n        else card.dismissed()",
        "// andy-toast-dismiss-v2\n        if (mouse.button !== Qt.LeftButton || (mouse.x >= width - Style.space(52) && mouse.y <= Style.space(56))) card.dismissed()\n        else card.activated()",
        1,
    )
    if t != orig:
        _write_file(toast_qml, t)
        _clear_qml_cache(rootfs)
        return True
    return False


INPROC_IPC_PATHS = (
    "usr/share/omamobile/shell/plugins/omamobile.launcher/Launcher.qml",
    "home/andy/.config/omarchy/plugins/omamobile.launcher/Launcher.qml",
    "usr/share/omamobile/shell/plugins/omamobile.switcher/Switcher.qml",
    "home/andy/.config/omarchy/plugins/omamobile.switcher/Switcher.qml",
    "usr/share/omamobile/shell/plugins/omamobile.home/Home.qml",
    "home/andy/.config/omarchy/plugins/omamobile.home/Home.qml",
    "usr/share/omamobile/shell/plugins/omamobile.home/TogglesWidget.qml",
    "home/andy/.config/omarchy/plugins/omamobile.home/TogglesWidget.qml",
    "usr/share/omamobile/shell/plugins/omamobile.quicksettings/QuickSettings.qml",
    "usr/share/omarchy/shell/plugins/omamobile.quicksettings/QuickSettings.qml",
    "home/andy/.config/omarchy/plugins/omamobile.quicksettings/QuickSettings.qml",
    "usr/share/omamobile/shell/plugins/omamobile.mobilenetwork/MobileNetwork.qml",
    "home/andy/.config/omarchy/plugins/omamobile.mobilenetwork/MobileNetwork.qml",
    "usr/share/omamobile/shell/plugins/omamobile.update/Update.qml",
    "home/andy/.config/omarchy/plugins/omamobile.update/Update.qml",
    "usr/share/omamobile/shell/plugins/omamobile.call/Call.qml",
    "home/andy/.config/omarchy/plugins/omamobile.call/Call.qml",
)


def patch_inproc_ipc(rootfs: pathlib.Path) -> bool:
    """Replace subprocess `omarchy-shell`/`qs ipc` calls across plugins with in-process IPC."""
    changed = False
    for rel in INPROC_IPC_PATHS:
        qp = rootfs / rel
        if not qp.is_file():
            continue
        t = qp.read_text(encoding="utf-8")
        if "andy-ipc-inproc-v15" in t:
            continue
        orig = t

        # 1. Direct `omarchy-shell shell summon <plugin> <json>`
        t = re.sub(
            r'Quickshell\.execDetached\(\["omarchy-shell",\s*"shell",\s*"summon",\s*"([^"]+)",\s*"((?:\\.|[^"\\])*)"\]\)',
            r'Commons.IpcRegistry.call("shell", "summon", ["\1", "\2"])',
            t,
        )

        # 2. Direct `qs ipc -p Quickshell.shellDir call shell call <plugin> <method> <arg>`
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

        # 3. Launcher.qml
        if qp.name == "Launcher.qml":
            t = t.replace(
                'Quickshell.execDetached(["hyprctl", "dispatch", "hl.dsp.focus({ workspace = \\"empty\\" })"])',
                'Hyprland.dispatch("hl.dsp.focus({ workspace = \\"empty\\" })")',
            )
            t = t.replace(
                "if (!lockCheck.running) lockCheck.running = true",
                '{ var _lr = Commons.IpcRegistry.call("lock", "isLocked", []); root.sessionLocked = !!(_lr && _lr.ran && String(_lr.output).trim() === "true") }',
            )
            t = t.replace(
                "readonly property bool appOnScreen: {\n    var _rev = hyprRevision\n    return (!!Hyprland.focusedWorkspace && Hyprland.focusedWorkspace.toplevels.values.length > 0) || !!Hyprland.activeToplevel\n  }",
                "readonly property bool appOnScreen: {\n    var _rev = hyprRevision\n    return !!Hyprland.focusedWorkspace && Hyprland.focusedWorkspace.toplevels.values.length > 0\n  }",
            )
            t = t.replace(
                "readonly property bool appOnScreen: !!Hyprland.focusedWorkspace && Hyprland.focusedWorkspace.toplevels.values.length > 0",
                "readonly property bool appOnScreen: {\n    var _rev = hyprRevision\n    return !!Hyprland.focusedWorkspace && Hyprland.focusedWorkspace.toplevels.values.length > 0\n  }",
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

        # 3b. Switcher.qml
        if qp.name == "Switcher.qml":
            t = t.replace(
                'Quickshell.execDetached(["hyprctl", "dispatch", "hl.dsp.focus({ workspace = \\"empty\\" })"])',
                'Hyprland.dispatch("hl.dsp.focus({ workspace = \\"empty\\" })")',
            )
            t = t.replace(
                'Quickshell.execDetached(["hyprctl", "dispatch", "hl.dsp.window.close({ window = \\"address:" + left[i].address + "\\" })"])',
                'Hyprland.dispatch("hl.dsp.window.close({ window = \\"address:" + left[i].address + "\\" })")',
            )
            t = t.replace("highlightMoveDuration: 180", "highlightMoveDuration: 100\n      cacheBuffer: Math.max(4000, width * 8)")
            t = t.replace("cacheBuffer: Math.max(400, width * 2)", "cacheBuffer: Math.max(4000, width * 8)")
            t = t.replace(
                "captureSource: root.opened && !root.closingAll && !card.closing ? slot.modelData : null",
                "captureSource: root.opened && !root.closingAll && !card.closing && Math.abs(slot.index - cards.currentIndex) <= 1 ? slot.modelData : null",
            )
            t = t.replace(
                "NumberAnimation { duration: 220; easing.type: Easing.OutCubic }",
                "NumberAnimation { duration: 120; easing.type: Easing.OutCubic }",
            )

        # 3c. Home.qml
        if qp.name == "Home.qml":
            t = t.replace(
                '    running: root.owlBacklight !== ""\n    onTriggered: blPower.reload()',
                '    running: root.owlBacklight !== "" && Quickshell.env("ANDY_RUNTIME_DIR") === ""\n    onTriggered: blPower.reload()',
            )

        # 4. Call.qml
        if qp.name == "Call.qml":
            t = t.replace(
                "function check() { if (!running) running = true }",
                'function check() { var r = Commons.IpcRegistry.call("lock", "isLocked", []); if (r && r.ran) root.locked = String(r.output).trim() === "true" }',
            )

        # 5. QuickSettings.qml
        if qp.name == "QuickSettings.qml":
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

        # 6. TogglesWidget.qml
        if qp.name == "TogglesWidget.qml":
            t = t.replace(
                '      Quickshell.execDetached(ipc(["shell", "summon", "omamobile.quicksettings", "{}"]))',
                '      Commons.IpcRegistry.call("shell", "summon", ["omamobile.quicksettings", "{}"])',
            )
            t = t.replace(
                '    toggleProc.command = ipc(["shell", "call", "omamobile.quicksettings", "toggleTile", name])\n    toggleProc.running = true',
                '    Commons.IpcRegistry.call("shell", "call", ["omamobile.quicksettings", "toggleTile", name])\n    dndRead.restart()',
            )
            t = t.replace(
                "Timer { id: dndRead; interval: 400; onTriggered: if (!dndProc.running) dndProc.running = true }",
                'Timer { id: dndRead; interval: 100; onTriggered: { var r = Commons.IpcRegistry.call("notifications", "isDnd", []); if (!r || !r.ran) r = Commons.IpcRegistry.call("notifications", "dndState", []); if (r && r.ran) { var v = String(r.output || "").trim().toLowerCase(); widget.dnd = v === "on" || v === "true" || v === "1" } } }',
            )

        if t != orig:
            _write_file(qp, "// andy-ipc-inproc-v15\n" + t)
            _clear_qml_cache(rootfs)
            changed = True
    return changed


OSK_WATCH_SCRIPT = """#!/bin/sh
# andy-osk-watch-light-v2: single-process event-driven sm.puri.OSK0 Visible monitor
# (uses `andy dbus watch-prop` sharing the static binary page cache: 1 process vs 3, zero polling).
if command -v andy >/dev/null 2>&1; then
    exec andy dbus watch-prop --session sm.puri.OSK0 /sm/puri/OSK0 sm.puri.OSK0 Visible --prefix "visible " --default false
fi
emit() {
    if [ "$1" != "$LAST" ]; then
        LAST="$1"
        printf 'visible %s\\n' "$1" || exit 0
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
dbus-monitor --session "type='signal',interface='org.freedesktop.DBus.Properties',member='PropertiesChanged',path='/sm/puri/OSK0'" "type='signal',interface='org.freedesktop.DBus',member='NameOwnerChanged',arg0='sm.puri.OSK0'" 2>/dev/null | \\
while IFS= read -r line; do
    case "$line" in
        *'string "Visible"'*) seen_vis=1 ;;
        *'boolean true'*) [ "$seen_vis" = 1 ] && { seen_vis=0; emit true; } ;;
        *'boolean false'*) [ "$seen_vis" = 1 ] && { seen_vis=0; emit false; } ;;
        *'member=NameOwnerChanged'*) seen_vis=0; query ;;
    esac
done
"""

CELL_WATCH_SCRIPT = r"""#!/bin/sh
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
"""

CALL_WATCH_SCRIPT = r"""#!/bin/sh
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
"""


def patch_lightweight_watchers(rootfs: pathlib.Path) -> bool:
    """Replace heavy PyGObject watchers with `andy dbus` shims and hide localsearch-3."""
    changed = False
    osk_watch = rootfs / "usr/bin/omamobile-osk-watch"
    if osk_watch.is_file() and "andy-osk-watch-light-v2" not in osk_watch.read_text(encoding="utf-8", errors="ignore"):
        _write_file(osk_watch, OSK_WATCH_SCRIPT, 0o755)
        changed = True

    localsearch = rootfs / "etc/xdg/autostart/localsearch-3.desktop"
    if localsearch.is_file():
        t = localsearch.read_text(encoding="utf-8", errors="ignore")
        if not re.search(r"^Hidden=true$", t, flags=re.M):
            _write_file(localsearch, t + "\nHidden=true\n")
            changed = True

    cell_watch = rootfs / "usr/bin/omamobile-cell-watch"
    if cell_watch.is_file() and "andy-cell-watch-light-v3" not in cell_watch.read_text(encoding="utf-8", errors="ignore"):
        _write_file(cell_watch, CELL_WATCH_SCRIPT, 0o755)
        changed = True

    call_watch = rootfs / "usr/bin/omamobile-call-watch"
    call_watch_orig = rootfs / "usr/bin/omamobile-call-watch.py"
    if call_watch.is_file() and "andy-call-watch-light-v3" not in call_watch.read_text(encoding="utf-8", errors="ignore"):
        if not call_watch_orig.exists():
            shutil.copy2(call_watch, call_watch_orig)
        _write_file(call_watch, CALL_WATCH_SCRIPT, 0o755)
        changed = True
    return changed


def patch_lazy_manifests(rootfs: pathlib.Path) -> bool:
    """Set `keepLoaded: false` on rarely-used sheets so they load on demand."""
    changed = False
    has_voxtype = _is_executable(rootfs / "usr/bin/voxtype")
    for plug in ("omamobile.update", "omamobile.mobilenetwork", "omamobile.access", "omamobile.voice"):
        if plug == "omamobile.voice" and has_voxtype:
            continue
        for base in (
            rootfs / f"home/andy/.config/omarchy/plugins/{plug}",
            rootfs / f"usr/share/omamobile/shell/plugins/{plug}",
        ):
            mf = base / "manifest.json"
            if not mf.is_file():
                continue
            t = mf.read_text(encoding="utf-8")
            new_t = re.sub(r'"keepLoaded":[ \t]*true', '"keepLoaded": false', t)
            if new_t != t:
                _write_file(mf, new_t)
                changed = True
    return changed


RESIZE_FLUSH_PATHS = (
    "usr/share/omamobile/shell/plugins/omamobile.bar/Bar.qml",
    "usr/share/omarchy/shell/plugins/omamobile.bar/Bar.qml",
    "home/andy/.config/omarchy/plugins/omamobile.bar/Bar.qml",
    "usr/share/omamobile/shell/plugins/omamobile.launcher/Launcher.qml",
    "usr/share/omarchy/shell/plugins/omamobile.launcher/Launcher.qml",
    "home/andy/.config/omarchy/plugins/omamobile.launcher/Launcher.qml",
)


def patch_resize_flush(rootfs: pathlib.Path) -> bool:
    """Flush extra QSG swaps after PanelWindow orientation resize on Bar/Launcher."""
    changed = False
    for rel in RESIZE_FLUSH_PATHS:
        qp = rootfs / rel
        if not qp.is_file():
            continue
        t = qp.read_text(encoding="utf-8")
        orig = t
        if "requestUpdate()" in t:
            t = "".join(line for line in t.splitlines(keepends=True) if "requestUpdate()" not in line)
        if "andyResizeFlushV2" not in t:
            t = re.sub(
                r"\n      onWidthChanged: \{ andyResizeFlush(?:Bar|Dock|Strip)\.pass = 0;.*?\n      \}",
                "",
                t,
                flags=re.S,
            )
            for ns, tid in (
                ('WlrLayershell.namespace: "omarchy-bar"', "andyResizeFlushV2Bar"),
                ('WlrLayershell.namespace: "omamobile-dock"', "andyResizeFlushV2Dock"),
                ('WlrLayershell.namespace: "omamobile-home-strip"', "andyResizeFlushV2Strip"),
            ):
                if ns in t and tid not in t:
                    snippet = (
                        f"{ns}\n"
                        f"      property int {tid}Pass: 0\n"
                        f"      onWidthChanged: {{ {tid}Pass = 0; {tid}.restart() }}\n"
                        f"      onHeightChanged: {{ {tid}Pass = 0; {tid}.restart() }}\n"
                        f'      Rectangle {{ width: 1; height: 1; opacity: ({tid}Pass % 2 === 1) ? 0.01 : 0.0; color: "#000000" }}\n'
                        f"      Timer {{\n"
                        f"        id: {tid}\n"
                        f"        interval: 80\n"
                        f"        repeat: true\n"
                        f"        onTriggered: {{\n"
                        f"          {tid}Pass += 1\n"
                        f"          if ({tid}Pass >= 3) {{ {tid}Pass = 0; stop() }}\n"
                        f"        }}\n"
                        f"      }}"
                    )
                    t = t.replace(ns, snippet, 1)
        if t != orig:
            _write_file(qp, t)
            _clear_qml_cache(rootfs)
            changed = True
    return changed


def _strip_bottom_dismiss_blocks(text: str) -> str:
    """Remove any full or partially-truncated bottomDismissStrip QML block by brace depth."""
    while True:
        idx = text.find("id: bottomDismissStrip")
        if idx < 0:
            break
        item_start = text.rfind("Item {", 0, idx)
        if item_start < 0:
            break
        line_start = text.rfind("\n", 0, item_start)
        block_start = line_start + 1 if line_start >= 0 else 0
        prev_nl = text.rfind("\n", 0, max(0, block_start - 1))
        prev_line = text[(prev_nl + 1 if prev_nl >= 0 else 0):block_start]
        if "andy-bottom-edge-dismiss-" in prev_line:
            block_start = prev_nl + 1 if prev_nl >= 0 else 0
        brace_pos = text.find("{", item_start)
        depth = 0
        end = brace_pos
        while end < len(text):
            ch = text[end]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end += 1
                    break
            end += 1
        if end < len(text) and text[end] == "\n":
            end += 1
        text = text[:block_start] + text[end:]

    text = re.sub(
        r"\n?[ \t]*MouseArea\s*\{\s*anchors\.fill:\s*parent\s*property real startY:\s*0.*?drag\.offset\s*=\s*0\s*\}\s*\}\s*\n?",
        "\n",
        text,
        flags=re.S,
    )
    return text


def patch_quicksettings_qml(rootfs: pathlib.Path) -> bool:
    """Apply QuickSettings swipe-up dismiss, bottom dismiss strip, and Media/Ring/Call sliders."""
    changed = False
    for rel in QUICKSETTINGS_PATHS:
        qsp = rootfs / rel
        if not qsp.is_file():
            continue
        t = qsp.read_text(encoding="utf-8")
        orig = t

        # 5a-2: upward swipe on scrim / shade card
        if "andy-bottom-swipe-dismiss" not in t:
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

        # 5a-2b: bottom-edge swipe-up dismiss strip (inside PanelWindow, NEVER inside component BoundTile!)
        # Always repair any previously mis-injected or truncated strip inside `component BoundTile`.
        bound_idx = t.find("component BoundTile:")
        if bound_idx > 0 and (
            "bottomDismissStrip" in t[bound_idx:]
            or "andy-bottom-edge-dismiss-" in t[bound_idx:]
            or "drag.offset < -Style.space(28)" in t[bound_idx:]
        ):
            t = t[:bound_idx] + _strip_bottom_dismiss_blocks(t[bound_idx:])

        if "andy-bottom-edge-dismiss-v3" not in t:
            t = _strip_bottom_dismiss_blocks(t)
            # Find the closing `}` of PanelWindow right before `component BoundTile:`
            marker = t.find("component BoundTile:")
            if marker < 0:
                marker = t.rfind("}")
            win_end = t.rfind("}", 0, marker) if marker > 0 else -1
            if win_end > 0:
                pill = """
    // andy-bottom-edge-dismiss-v3: always-reachable Android-style bottom swipe-up dismiss strip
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
                t = t[:win_end] + pill + t[win_end:]

        # 5a-2c: replace 3s notification subprocess polling timer with event-driven FileView watchers
        old_notif_timer = """  Timer {
    interval: 3000
    repeat: true
    running: root.opened
    onTriggered: root.refreshNotifications()
  }"""
        old_notif_timer_v2 = """  Timer {
    interval: 3000
    repeat: true
    running: root.opened && !root.openRefreshMoving
    onTriggered: root.refreshNotifications()
  }"""
        new_notif_watcher = """  // andy-notif-event-driven: zero-polling FileView triggers instead of 3 s subprocess Timer
  FileView {
    path: root.notificationsDir + "/live.json"
    watchChanges: root.opened
    printErrors: false
    onFileChanged: if (root.opened && !root.openRefreshMoving) root.refreshNotifications()
  }
  FileView {
    path: root.notificationsDir + "/history.json"
    watchChanges: root.opened
    printErrors: false
    onFileChanged: if (root.opened && !root.openRefreshMoving) root.refreshNotifications()
  }"""
        if old_notif_timer in t:
            t = t.replace(old_notif_timer, new_notif_watcher, 1)
        elif old_notif_timer_v2 in t:
            t = t.replace(old_notif_timer_v2, new_notif_watcher, 1)

        # 5a-3: Media, Ring/Vibrate, Call sliders + DND ringer silence
        if "andy-audio-ringer-v1" not in t:
            t = t.replace(
                "      case 2: brightness.refresh(); break",
                "      case 2: brightness.refresh(); audio.refresh(); break",
                1,
            )
            t = t.replace(
                '      Commons.IpcRegistry.call("notifications", "setDnd", [enabled ? "on" : "off"])',
                '      Commons.IpcRegistry.call("notifications", "setDnd", [enabled ? "on" : "off"])\n'
                '      Quickshell.execDetached(["/usr/local/bin/omarchy-audio-output-volume", "dnd", enabled ? "on" : "off"])\n'
                "      audioRefreshSoon.restart()",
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
            _write_file(qsp, t)
            _clear_qml_cache(rootfs)
            changed = True
    return changed


def _make_switcher_panel_resident(text: str) -> str:
    """Keep Switcher PanelWindow mapped off-screen with empty input mask when closed (0 ms open, resident GPU textures)."""
    if "andy-switcher-resident-v3" in text:
        return text
    if "andy-switcher-resident-v2" in text:
        t_up = text.replace("andy-switcher-resident-v2", "andy-switcher-resident-v3")
        t_up = t_up.replace(
            "      id: switcherSheet\n",
            '      id: switcherSheet\n',
        )
        nudge_anchor = "    Item {\n      id: switcherSheet\n"
        nudge_rect = (
            "    // 1x1 sub-perceptible compositor nudge: commits 1 frame when a background capture\n"
            "    // is armed so Hyprland runs onOutputCommit() even for 100% static apps (0 FPS idle).\n"
            "    Rectangle {\n"
            "      width: 1\n"
            "      height: 1\n"
            '      color: "#000000"\n'
            "      opacity: (root.captureNudge % 2 === 1) ? 0.004 : 0.0\n"
            "    }\n\n"
        )
        if nudge_anchor in t_up and "root.captureNudge" not in t_up:
            t_up = t_up.replace(nudge_anchor, nudge_rect + nudge_anchor, 1)
        return t_up
    if "andy-switcher-resident-v1" in text:
        t_up = text.replace("andy-switcher-resident-v1", "andy-switcher-resident-v3")
        t_up = t_up.replace(
            "  anchors.fill: parent\n      opacity: root.opened ? 1 : 0",
            "  width: parent.width\n      height: parent.height\n      y: root.opened ? 0 : parent.height + 4",
        )
        t_up = t_up.replace(
            "  anchors.fill: parent\n  opacity: root.opened ? 1 : 0",
            "  width: parent.width\n  height: parent.height\n  y: root.opened ? 0 : parent.height + 4",
        )
        nudge_anchor = "    Item {\n      id: switcherSheet\n"
        nudge_rect = (
            "    Rectangle {\n"
            "      width: 1\n"
            "      height: 1\n"
            '      color: "#000000"\n'
            "      opacity: (root.captureNudge % 2 === 1) ? 0.004 : 0.0\n"
            "    }\n\n"
        )
        if nudge_anchor in t_up and "root.captureNudge" not in t_up:
            t_up = t_up.replace(nudge_anchor, nudge_rect + nudge_anchor, 1)
        return t_up
    m = re.search(
        r"([ \t]*PanelWindow\s*\{\s*\n\s*id:\s*overlay\s*\n\s*\n\s*)visible:\s*root\.opened\n(.*?\n)([ \t]*)onVisibleChanged:\s*if\s*\(visible\)\s*cards\.centreOn\(0\)\s*\n",
        text,
        flags=re.S,
    )
    if not m:
        return text
    pw_brace = text.find("{", m.start())
    if pw_brace < 0:
        return text
    depth = 0
    pw_end = -1
    for i in range(pw_brace, len(text)):
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                pw_end = i
                break
    if pw_end <= m.end():
        return text

    indent = m.group(3)
    new_header = (
        m.group(1)
        + "// andy-switcher-resident-v3: keep layer surface + Vulkan swapchain + ScreencopyView\n"
        + f"{indent}// GPU textures mapped off-screen (identical to Launcher.qml) so pre-capture runs at opacity 1.\n"
        + f"{indent}visible: true\n"
        + f"{indent}mask: Region {{ item: root.opened ? switcherSheet : null }}\n"
        + m.group(2)
        + f"{indent}Connections {{\n"
        + f"{indent}  target: root\n"
        + f"{indent}  function onOpenedChanged() {{ if (root.opened) cards.centreOn(0) }}\n"
        + f"{indent}}}\n\n"
        + f"{indent}Rectangle {{\n"
        + f"{indent}  width: 1\n"
        + f"{indent}  height: 1\n"
        + f'{indent}  color: "#000000"\n'
        + f"{indent}  opacity: (root.captureNudge % 2 === 1) ? 0.004 : 0.0\n"
        + f"{indent}}}\n\n"
        + f"{indent}Item {{\n"
        + f"{indent}  id: switcherSheet\n"
        + f"{indent}  width: parent.width\n"
        + f"{indent}  height: parent.height\n"
        + f"{indent}  y: root.opened ? 0 : parent.height + 4\n"
        + f"{indent}  enabled: root.opened\n"
    )
    body = text[m.end() : pw_end]
    closing = f"\n{indent}}}\n"
    return text[: m.start()] + new_header + body + closing + text[pw_end:]


def _stabilize_switcher_model(text: str) -> str:
    """Back Switcher ListView with an incremental ListModel so opening/closing apps keeps existing GPU textures."""
    t = text.replace("cacheBuffer: 0", "cacheBuffer: Math.max(4000, width * 8)")
    if "property int captureNudge: 0" not in t and "  property bool opened: false\n" in t:
        t = t.replace(
            "  property bool opened: false\n",
            "  property bool opened: false\n  property int captureNudge: 0\n",
            1,
        )
    if "andy-switcher-stable-model-v1" in t:
        return t
    windows_anchor = (
        "  readonly property var windows: {\n"
        "    var list = ToplevelManager.toplevels.values.slice()\n"
        "    list.reverse()\n"
        "    return list\n"
        "  }"
    )
    model_block = (
        windows_anchor
        + """

  // andy-switcher-stable-model-v1: incremental ListModel so opening/closing another window
  // never destroys existing card delegates or their pre-captured ScreencopyView GPU textures.
  property int _winSeq: 0
  property var _winById: ({})
  property var _winKeys: []
  property var _winObjs: []
  ListModel { id: windowModel }

  function _idForToplevel(tl) {
    if (!tl) return 0
    var idx = _winObjs.indexOf(tl)
    if (idx >= 0) return _winKeys[idx]
    var id = ++_winSeq
    _winObjs.push(tl)
    _winKeys.push(id)
    _winById[id] = tl
    return id
  }

  function toplevelForId(id) {
    return _winById[id] || null
  }

  function syncWindowModel() {
    var list = root.windows || []
    var desiredIds = []
    for (var i = 0; i < list.length; i++) desiredIds.push(_idForToplevel(list[i]))

    for (var r = windowModel.count - 1; r >= 0; r--) {
      var curId = windowModel.get(r).winId
      if (desiredIds.indexOf(curId) < 0) windowModel.remove(r)
    }

    for (var j = 0; j < desiredIds.length; j++) {
      var wantId = desiredIds[j]
      var found = -1
      for (var k = j; k < windowModel.count; k++) {
        if (windowModel.get(k).winId === wantId) { found = k; break }
      }
      if (found < 0) windowModel.insert(j, { winId: wantId })
      else if (found !== j) windowModel.move(found, j, 1)
    }

    for (var p = _winObjs.length - 1; p >= 0; p--) {
      if (desiredIds.indexOf(_winKeys[p]) < 0) {
        delete _winById[_winKeys[p]]
        _winObjs.splice(p, 1)
        _winKeys.splice(p, 1)
      }
    }
  }

  onWindowsChanged: syncWindowModel()
  Component.onCompleted: syncWindowModel()"""
    )
    if (
        windows_anchor in t
        and "      model: root.windows\n" in t
        and "        required property var modelData\n" in t
    ):
        t = t.replace(windows_anchor, model_block, 1)
        t = t.replace("      model: root.windows\n", "      model: windowModel\n", 1)
        t = t.replace(
            "        required property var modelData\n",
            "        required property int winId\n        readonly property var modelData: root.toplevelForId(winId)\n",
            1,
        )
    return t


def patch_switcher_thumbnails(rootfs: pathlib.Path) -> bool:
    """Keep resident PanelWindow + ping-pong self-recovering ScreencopyView GPU textures in Switcher.qml."""
    changed = False
    replacement = """          // andy-switcher-instant-v8
          // Ping-pong double ScreencopyView (`live: false`, 0 FPS idle):
          // - `activeSlot` (0 = A, 1 = B) keeps the previous captured GPU texture visible on frame 0
          //   while the inactive slot creates a brand-new HyprlandScreencopyContext (`null` -> toplevel).
          // - A fresh context forces `ignore_damage = 1` on its first frame (immediate ~8 ms copy even
          //   for static/inactive-workspace apps) AND automatically recovers when Hyprland rejects an
          //   early capture during window launch/resize (which otherwise kills ScreencopyView forever).
          // - `nudgeCommit` commits 1 single 1x1 frame on `overlay` after arming a background capture so
          //   Hyprland runs `onOutputCommit()` immediately even for 100% static apps (e.g. `foot`).
          property int activeSlot: 0
          property var sourceA: null
          property var sourceB: null
          property int pendingSlot: -1
          property int retryCount: 0
          readonly property bool hasAnyPreview: previewA.hasContent || previewB.hasContent
          readonly property string fallbackIconSource: {
            var id = slot.modelData ? String(slot.modelData.appId || "") : ""
            if (!id) return ""
            var e = typeof DesktopEntries.heuristicLookup === "function" ? DesktopEntries.heuristicLookup(id) : DesktopEntries.byId(id)
            var icon = e && e.icon ? String(e.icon) : ""
            if (!icon) return ""
            if (icon.charAt(0) === "/") return "file://" + icon
            return "image://icon/" + icon
          }

          function requestFreshCapture(isRetry) {
            if (root.closingAll || card.closing || !slot.modelData) return
            if (root.captureBlocked) {
              if (root.opened) openRefresh.restart()
              return
            }
            if (!isRetry) retryCount = 0
            var back = (activeSlot === 0 && previewA.hasContent) ? 1
                     : (activeSlot === 1 && previewB.hasContent) ? 0
                     : (pendingSlot === 0 ? 1 : 0)
            pendingSlot = back
            if (back === 0) {
              sourceA = null
              Qt.callLater(function() {
                if (!root.closingAll && !card.closing && slot.modelData && card.pendingSlot === 0) {
                  card.sourceA = slot.modelData
                  if (!root.opened) nudgeCommit.restart()
                }
              })
            } else {
              sourceB = null
              Qt.callLater(function() {
                if (!root.closingAll && !card.closing && slot.modelData && card.pendingSlot === 1) {
                  card.sourceB = slot.modelData
                  if (!root.opened) nudgeCommit.restart()
                }
              })
            }
            if (!hasAnyPreview && retryCount < 4) captureRetry.restart()
          }

          function onSlotCaptured(which) {
            captureRetry.stop()
            nudgeCommit.stop()
            retryCount = 0
            activeSlot = which
            if (pendingSlot === which) pendingSlot = -1
            Qt.callLater(function() {
              if (card.activeSlot === 0 && previewA.hasContent) card.sourceB = null
              else if (card.activeSlot === 1 && previewB.hasContent) card.sourceA = null
            })
          }

          function releaseAll() {
            initialWarmup.stop()
            settleCapture.stop()
            titleRefresh.stop()
            activateRefresh.stop()
            nudgeCommit.stop()
            captureRetry.stop()
            pendingSlot = -1
            sourceA = null
            sourceB = null
          }

          Component.onCompleted: {
            if (slot.modelData) {
              if (root.opened) requestFreshCapture(false)
              else { initialWarmup.restart(); settleCapture.restart() }
            }
          }
          onClosingChanged: if (closing) releaseAll()

          Image {
            anchors.centerIn: parent
            width: Style.space(64)
            height: Style.space(64)
            sourceSize: Qt.size(width, height)
            source: card.fallbackIconSource
            visible: source !== "" && !card.hasAnyPreview
            opacity: 0.7
          }

          ScreencopyView {
            id: previewA
            anchors.fill: parent
            anchors.margins: card.border.width
            captureSource: !root.closingAll && !card.closing ? card.sourceA : null
            live: false
            z: card.activeSlot === 0 ? 2 : 1
            opacity: hasContent && (card.activeSlot === 0 || !previewB.hasContent) ? 1 : 0
            onHasContentChanged: if (hasContent) card.onSlotCaptured(0)
          }

          ScreencopyView {
            id: previewB
            anchors.fill: parent
            anchors.margins: card.border.width
            captureSource: !root.closingAll && !card.closing ? card.sourceB : null
            live: false
            z: card.activeSlot === 1 ? 2 : 1
            opacity: hasContent && (card.activeSlot === 1 || !previewA.hasContent) ? 1 : 0
            onHasContentChanged: if (hasContent) card.onSlotCaptured(1)
          }

          // One-shot post-launch warmup (avoids 0x0/unmapped/OSK-resize race) + single settle capture
          // so slower-starting Android apps replace any initial placeholder frame in VRAM.
          Timer {
            id: initialWarmup
            interval: 350
            onTriggered: card.requestFreshCapture(false)
          }

          Timer {
            id: settleCapture
            interval: 1400
            onTriggered: if (!root.opened) card.requestFreshCapture(false)
          }

          Timer {
            id: titleRefresh
            interval: 400
            onTriggered: if (!root.opened) card.requestFreshCapture(false)
          }

          Timer {
            id: activateRefresh
            interval: 150
            onTriggered: if (!root.opened) card.requestFreshCapture(false)
          }

          // One-shot compositor commit nudge after arming a background capture so Hyprland's
          // `onOutputCommit()` runs immediately even for 100% static apps (zero idle wakeups).
          Timer {
            id: nudgeCommit
            interval: 50
            onTriggered: if (!root.opened && card.pendingSlot >= 0) root.captureNudge += 1
          }

          // Bounded recovery backoff ONLY while `!hasAnyPreview` (stops immediately once captured).
          Timer {
            id: captureRetry
            interval: 600 * Math.pow(2, card.retryCount)
            onTriggered: {
              if (card.hasAnyPreview || card.retryCount >= 4) return
              card.retryCount += 1
              card.requestFreshCapture(true)
            }
          }

          Connections {
            target: slot.modelData
            ignoreUnknownSignals: true
            function onActivatedChanged() {
              if (!root.opened && !initialWarmup.running) activateRefresh.restart()
            }
            function onTitleChanged() {
              if (!root.opened) titleRefresh.restart()
            }
          }

          Connections {
            target: Hyprland
            function onActiveToplevelChanged() {
              // Self-heal any card whose earlier capture was rejected while session-locked
              // as soon as Hyprland restores window focus after unlock.
              if (!root.opened && !card.hasAnyPreview && slot.modelData) {
                card.requestFreshCapture(false)
              }
            }
          }

          // Deferred post-open refresh so opening App Switcher never triggers a synchronous
          // ScreencopyView capture storm on frame 0 (warm VRAM textures render at 120 Hz immediately).
          Timer {
            id: openRefresh
            interval: card.hasAnyPreview ? 480 : (200 + Math.min(slot.index, 4) * 50)
            onTriggered: {
              if (root.opened && !root.closingAll && !card.closing) {
                if (root.captureBlocked) openRefresh.restart()
                else card.requestFreshCapture(false)
              }
            }
          }

          Connections {
            id: switcherOpenConn
            target: root
            function onClosingAllChanged() {
              if (root.closingAll) { openRefresh.stop(); card.releaseAll() }
            }
            function onOpenedChanged() {
              if (!root.opened) { openRefresh.stop(); return }
              if (!root.closingAll && !card.closing) {
                if (!card.hasAnyPreview || slot.index === cards.currentIndex) {
                  openRefresh.restart()
                }
              }
            }
          }"""
    for rel in SWITCHER_PATHS:
        sp = rootfs / rel
        if not sp.is_file():
            continue
        t = sp.read_text(encoding="utf-8")
        t_new = _make_switcher_panel_resident(t)
        t_new = _stabilize_switcher_model(t_new)
        if "andy-switcher-instant-v8" not in t_new:
            m_old = re.search(r"[ \t]*// andy-switcher-instant-v[34567]\b", t_new)
            if m_old:
                m_st = re.search(
                    r"(?:Timer\s*\{\s*\n\s*id:\s*saveThumb\b|Connections\s*\{\s*\n\s*id:\s*switcherOpenConn\b)",
                    t_new[m_old.start():],
                )
                if m_st:
                    brace = t_new.find("{", m_old.start() + m_st.start())
                    depth = 0
                    end = -1
                    for i in range(brace, len(t_new)):
                        if t_new[i] == "{":
                            depth += 1
                        elif t_new[i] == "}":
                            depth -= 1
                            if depth == 0:
                                end = i + 1
                                break
                    if end > m_old.start():
                        t_new = t_new[: m_old.start()] + replacement + t_new[end:]
            else:
                m = re.search(r"[ \t]*ScreencopyView\s*\{", t_new)
                if m:
                    start = m.start()
                    brace = t_new.find("{", start)
                    depth = 0
                    end = -1
                    for i in range(brace, len(t_new)):
                        if t_new[i] == "{":
                            depth += 1
                        elif t_new[i] == "}":
                            depth -= 1
                            if depth == 0:
                                end = i + 1
                                break
                    if end > start:
                        t_new = t_new[:start] + replacement + t_new[end:]
        if t_new != t:
            _write_file(sp, t_new)
            _clear_qml_cache(rootfs)
            changed = True
    return changed


def patch_tile_state_and_tiles_model(rootfs: pathlib.Path) -> bool:
    """Wire `tile-state.sh` Mobile Data probe via `jq` (zero Python) and add Hotspot tile."""
    changed = False
    needle_upstream = 'state=${OMAMOBILE_SIT_STATE:-/run/omamobile-sit/state.json}\nif have omamobile-sit && [ -r "$state" ] && have python3; then'
    legacy_py_block = '''state=${OMAMOBILE_SIT_STATE:-/run/omamobile-sit/state.json}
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
    inject_jq = '''state=${OMAMOBILE_SIT_STATE:-/run/omamobile-sit/state.json}
# andy-tile-state-jq-v1
if have omamobile-mobile-network && [ ! -r "$state" ] && have jq; then
  _mnet=$(t omamobile-mobile-network status)
  if [ -n "$_mnet" ]; then
    printf '%s' "$_mnet" | jq -r '
      "data=" + (if (.data.enabled // false) then "on" else "off" end),
      "data_signal=" + ((.signal // -1) | floor | tostring),
      "data_status=" + (
        [(.carrier // "" | tostring | gsub("^\\\\s+|\\\\s+$"; "")),
         (.tech // "" | tostring | gsub("^\\\\s+|\\\\s+$"; ""))]
        | map(select(length > 0))
        | if length > 0 then join(" ") else "No signal" end
      )
    ' 2>/dev/null || echo "data=none"
  else
    echo "data=none"
  fi
elif have omamobile-sit && [ -r "$state" ] && have python3; then'''

    for rel in (
        "usr/share/omamobile/shell/plugins/omamobile.quicksettings/tile-state.sh",
        "home/andy/.config/omarchy/plugins/omamobile.quicksettings/tile-state.sh",
    ):
        ts = rootfs / rel
        if not ts.is_file():
            continue
        t = ts.read_text(encoding="utf-8")
        if "andy-tile-state-jq-v1" in t:
            continue
        if legacy_py_block in t:
            _write_file(ts, t.replace(legacy_py_block, inject_jq, 1))
            os.chmod(ts, 0o755)
            changed = True
        elif needle_upstream in t:
            _write_file(ts, t.replace(needle_upstream, inject_jq, 1))
            os.chmod(ts, 0o755)
            changed = True

    for rel in (
        "usr/share/omamobile/shell/plugins/omamobile.quicksettings/TilesModel.js",
        "home/andy/.config/omarchy/plugins/omamobile.quicksettings/TilesModel.js",
    ):
        tm = rootfs / rel
        if not tm.is_file():
            continue
        t = tm.read_text(encoding="utf-8")
        if '"mobile-data", "hotspot"' not in t and '"mobile-data", "rotation-lock", "airplane", "location",' in t:
            _write_file(tm, t.replace(
                    '"mobile-data", "rotation-lock", "airplane", "location",',
                    '"mobile-data", "hotspot", "airplane", "location",',
                ))
            changed = True
    return changed


SQUEEKBOARD_NUM_YAML = """---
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
"""


def patch_squeekboard(rootfs: pathlib.Path, uid: int, gid: int) -> bool:
    """Replace GTK symbolic icons in Squeekboard YAMLs with Nerd Font glyphs and ship num/PIN layouts."""
    changed = False
    repls = (
        ('icon: "key-shift"', 'label: "󰘶"'),
        ('icon: "edit-clear-symbolic"', 'label: "󰁮"'),
        ('icon: "keyboard-mode-symbolic"', 'label: "󰖟"'),
        ('icon: "key-enter"', 'label: "󰌑"'),
        ('icon: "go-up-symbolic"', 'label: "󰘶"'),
    )
    for rel in (
        "usr/share/omamobile/squeekboard/keyboards",
        "home/andy/.local/share/squeekboard/keyboards",
    ):
        kb_dir = rootfs / rel
        if not kb_dir.is_dir():
            continue
        for yf in kb_dir.rglob("*.yaml"):
            if not yf.is_file():
                continue
            try:
                t = yf.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if 'icon: "' not in t:
                continue
            new_t = t
            for old, new in repls:
                new_t = new_t.replace(old, new)
            if new_t != t:
                _write_file(yf, new_t)
                changed = True

    home = rootfs / "home/andy"
    if home.is_dir():
        sq_root = home / ".local/share/squeekboard"
        for sub in ("keyboards/number/us.yaml", "keyboards/number/us_wide.yaml", "keyboards/pin/us.yaml", "keyboards/pin/us_wide.yaml"):
            target = sq_root / sub
            if not target.is_file() or target.read_text(encoding="utf-8") != SQUEEKBOARD_NUM_YAML:
                _write_file(target, SQUEEKBOARD_NUM_YAML, 0o644)
                changed = True
        _chown_recursive(sq_root, uid, gid)
    return changed


OMARCHY_SHELL_WRAPPER = """#!/usr/bin/env bash
export OMARCHY_PATH="${OMARCHY_PATH:-/usr/share/omarchy}"
runtime_dir="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
cur_id=$(printf '%s\\n%s' "$OMARCHY_PATH/shell" "${WAYLAND_DISPLAY:-}" | md5sum | cut -c1-16)
if [[ ! -S "$runtime_dir/omarchy-shell-$cur_id.sock" ]]; then
    for wl in "$runtime_dir"/wayland-[0-9]*; do
        [[ -S "$wl" ]] || continue
        wl_name="${wl##*/}"
        cand_id=$(printf '%s\\n%s' "$OMARCHY_PATH/shell" "$wl_name" | md5sum | cut -c1-16)
        if [[ -S "$runtime_dir/omarchy-shell-$cand_id.sock" ]]; then
            export WAYLAND_DISPLAY="$wl_name"
            break
        fi
    done
fi
exec /usr/share/omarchy/bin/omarchy-shell "$@"
"""

THEME_SET_BROWSER_NOOP = """#!/usr/bin/env bash
exit 0
"""

KEYBOARD_THEME_HOOK = """#!/usr/bin/env bash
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
"""


def patch_theme_switching(rootfs: pathlib.Path, uid: int, gid: int) -> bool:
    """Install theme-switch helpers, Color.qml inotify watchers, and Squeekboard CSS hook."""
    changed = False
    if _is_executable(rootfs / "usr/share/omarchy/bin/omarchy-shell"):
        target = rootfs / "usr/local/bin/omarchy-shell"
        if not target.is_file() or target.read_text(encoding="utf-8") != OMARCHY_SHELL_WRAPPER:
            _write_file(target, OMARCHY_SHELL_WRAPPER, 0o755)
            changed = True

    if not any(_is_executable(rootfs / f"usr/bin/{b}") for b in ("chromium", "google-chrome-stable", "brave")):
        target = rootfs / "usr/local/bin/omarchy-theme-set-browser"
        if not target.is_file() or target.read_text(encoding="utf-8") != THEME_SET_BROWSER_NOOP:
            _write_file(target, THEME_SET_BROWSER_NOOP, 0o755)
            changed = True

    color_qml = rootfs / "usr/share/omarchy/shell/Commons/Color.qml"
    if color_qml.is_file():
        t = color_qml.read_text(encoding="utf-8")
        if "andy-theme-watch-v2" not in t:
            t = re.sub(
                r"\n  // andy-theme-watch-v1:.*?property FileView themeGenFile: FileView \{.*?\n  \}\n",
                "\n",
                t,
                flags=re.S,
            )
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
                _write_file(color_qml, t[:idx] + snippet + t[idx:])
                _clear_qml_cache(rootfs)
                changed = True

    home = rootfs / "home/andy"
    if home.is_dir():
        hooks_dir = home / ".config/omarchy/hooks/theme-set.d"
        gtk_dir = home / ".config/gtk-3.0"
        state_dir = home / ".local/state/omamobile"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        gtk_dir.mkdir(parents=True, exist_ok=True)
        state_dir.mkdir(parents=True, exist_ok=True)

        hook_file = hooks_dir / "50-omamobile-keyboard"
        if hook_file.is_symlink() or not hook_file.is_file() or hook_file.read_text(encoding="utf-8") != KEYBOARD_THEME_HOOK:
            hook_file.unlink(missing_ok=True)
            _write_file(hook_file, KEYBOARD_THEME_HOOK, 0o755)
            changed = True

        kb_theme = rootfs / "usr/bin/omamobile-keyboard-theme"
        colors_toml = home / ".local/state/omarchy/current/theme/colors.toml"
        if kb_theme.is_file() and colors_toml.is_file():
            env = os.environ.copy()
            env["OMAMOBILE_KEYBOARD_COLORS"] = str(colors_toml)
            env["OMAMOBILE_KEYBOARD_FONT"] = ""
            css_tmp = state_dir / "keyboard.css.tmp"
            css_out = state_dir / "keyboard.css"
            try:
                res = subprocess.run(
                    [sys.executable, str(kb_theme), "--print"],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if res.returncode == 0 and res.stdout:
                    css_tmp.write_text(res.stdout, encoding="utf-8")
                    css_tmp.replace(css_out)
                else:
                    css_tmp.unlink(missing_ok=True)
            except OSError:
                css_tmp.unlink(missing_ok=True)

            gtk_css = gtk_dir / "gtk.css"
            mark = "/* omamobile-keyboard-theme */"
            line = '@import url("file:///home/andy/.local/state/omamobile/keyboard.css"); ' + mark
            lines = gtk_css.read_text(encoding="utf-8").splitlines() if gtk_css.is_file() else []
            kept = [ln for ln in lines if mark not in ln]
            new_lines = [line] + kept
            if new_lines != lines:
                _write_file(gtk_css, "\n".join(new_lines) + "\n")

        for d in (home / ".config/omarchy/hooks", gtk_dir, state_dir):
            _chown_recursive(d, uid, gid)
    return changed


FIREFOX_AUTOCONFIG_JS = """pref("general.config.filename", "andy.cfg");
pref("general.config.obscure_value", 0);
pref("general.config.sandbox_enabled", false);
"""

FIREFOX_ANDY_CFG = """// andy-ff-v4: mobile layout fit (~584 CSS px on 1080px display), Wayland touch/OSK, and phone power/memory defaults
defaultPref("layout.css.devPixelsPerPx", "1.85");
defaultPref("browser.uidensity", 1);
defaultPref("browser.tabs.inTitlebar", 0);
defaultPref("apz.allow_zooming", true);
defaultPref("apz.gtk.kinetic_scroll.enabled", true);
defaultPref("dom.w3c_touch_events.enabled", 1);
defaultPref("ui.touch.enabled", true);
defaultPref("ui.osk.enabled", true);
defaultPref("widget.wayland.vsync.enabled", true);
defaultPref("browser.tabs.unloadOnLowMemory", true);
defaultPref("browser.tabs.min_inactive_duration_before_unload", 60000);
defaultPref("dom.ipc.processPrelaunch.enabled", false);
defaultPref("browser.newtab.preload", false);
defaultPref("network.dns.disablePrefetch", true);
defaultPref("network.predictor.enabled", false);
defaultPref("network.prefetch-next", false);
defaultPref("browser.sessionstore.interval", 60000);
try {
  if (typeof Components !== "undefined" && Components.classes && Components.interfaces) {
    const sss = Components.classes["@mozilla.org/content/style-sheet-service;1"].getService(Components.interfaces.nsIStyleSheetService);
    const ios = Components.classes["@mozilla.org/network/io-service;1"].getService(Components.interfaces.nsIIOService);
    const css = '@-moz-document url("chrome://browser/content/browser.xhtml") { #navigator-toolbox, #nav-bar, #TabsToolbar, #urlbar-container, #urlbar { min-width: 0 !important; } }';
    const uri = ios.newURI("data:text/css;charset=utf-8," + encodeURIComponent(css));
    if (!sss.sheetRegistered(uri, sss.USER_SHEET)) {
      sss.loadAndRegisterSheet(uri, sss.USER_SHEET);
    }
  }
} catch (_err) {}
"""

WEBAPP_FALLBACK_SNIPPET = """# andy-firefox-webapp-fallback-v3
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
"""

UWSM_ENV_SNIPPET = """# andy-uwsm-env-v2: prevent child apps spawned from quickshell from inheriting shell-only env vars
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
"""


def _inject_after_shebang(path: pathlib.Path, marker: str, snippet: str) -> bool:
    t = path.read_text(encoding="utf-8")
    if marker in t:
        return False
    lines = t.splitlines(keepends=True)
    if lines:
        head = lines[0]
        if not head.endswith("\n"):
            head += "\n"
        rest = "".join(lines[1:])
    else:
        head = ""
        rest = ""
    _write_file(path, head + snippet + rest)
    os.chmod(path, 0o755)
    return True


def patch_firefox_and_launchers(rootfs: pathlib.Path) -> bool:
    """Configure Firefox mobile AutoConfig, webapp fallback, uuctl hide, launcher matcher, and uwsm-app."""
    changed = False
    ff_dir = rootfs / "usr/lib/firefox"
    ff_cfg = ff_dir / "andy.cfg"
    if ff_dir.is_dir() and (not ff_cfg.is_file() or "andy-ff-v4" not in ff_cfg.read_text(encoding="utf-8", errors="ignore")):
        _write_file(ff_dir / "defaults/pref/autoconfig.js", FIREFOX_AUTOCONFIG_JS, 0o644)
        _write_file(ff_cfg, FIREFOX_ANDY_CFG, 0o644)
        (ff_dir / "distribution/policies.json").unlink(missing_ok=True)
        changed = True

    for rel in ("usr/bin/omarchy-launch-webapp", "usr/share/omarchy/bin/omarchy-launch-webapp"):
        wb = rootfs / rel
        if _is_regular_file(wb):
            if _inject_after_shebang(wb, "andy-firefox-webapp-fallback-v3", WEBAPP_FALLBACK_SNIPPET):
                changed = True

    usr_bin_wb = rootfs / "usr/bin/omarchy-launch-webapp"
    share_bin_dir = rootfs / "usr/share/omarchy/bin"
    if _is_regular_file(usr_bin_wb) and share_bin_dir.is_dir():
        link = share_bin_dir / "omarchy-launch-webapp"
        if not link.is_symlink() or os.readlink(link) != "/usr/bin/omarchy-launch-webapp":
            if link.exists() or link.is_symlink():
                link.unlink()
            link.symlink_to("/usr/bin/omarchy-launch-webapp")
            changed = True

    uuctl = rootfs / "usr/share/applications/uuctl.desktop"
    if _is_regular_file(uuctl):
        t = uuctl.read_text(encoding="utf-8", errors="ignore")
        if not re.search(r"^NoDisplay=", t, flags=re.M):
            _write_file(uuctl, t + "NoDisplay=true\n")
            changed = True

    om_launch = rootfs / "usr/bin/omamobile-launch"
    if _is_regular_file(om_launch):
        t = om_launch.read_text(encoding="utf-8")
        if "andy-android-matcher-v1" not in t:
            needle = 'def matchers(app_id, entry):\n    """(window classes, web-app host) that mean this app is already open."""\n'
            inject = needle + (
                "    # andy-android-matcher-v1: match embedded Android windows strictly by StartupWMClass\n"
                '    if str(app_id or "").startswith("andy-android-") or entry.get("X-Andy-Android-Package"):\n'
                '        wm = (entry.get("StartupWMClass") or str(app_id or "")).lower()\n'
                "        return ({wm} if wm else set()), None\n"
            )
            if needle in t:
                _write_file(om_launch, t.replace(needle, inject, 1))
                os.chmod(om_launch, 0o755)
                changed = True

    uwsm_shim = rootfs / "usr/local/bin/uwsm-app"
    if uwsm_shim.is_file():
        if _inject_after_shebang(uwsm_shim, "andy-uwsm-env-v2", UWSM_ENV_SNIPPET):
            changed = True

    legacy_uwsm = rootfs / "home/andy/.local/bin/uwsm-app"
    if legacy_uwsm.exists() or legacy_uwsm.is_symlink():
        legacy_uwsm.unlink(missing_ok=True)
        changed = True

    # Ensure `omarchy-agent --pick` also opens the agent picker when the configured
    # default agent is not installed yet (instead of exiting 1 silently from the launcher).
    om_agent = rootfs / "usr/bin/omarchy-agent"
    if _is_regular_file(om_agent):
        t = om_agent.read_text(encoding="utf-8")
        old_missing = (
            'if omarchy-cmd-missing "$agent" && ! { [[ $agent == "openclaw" ]] && omarchy-pkg-present openclaw; }; then\n'
            '  echo "$agent is not installed. Choose an installed agent with: omarchy default agent <name>" >&2\n'
            '  exit 1\n'
            'fi'
        )
        new_missing = (
            'if omarchy-cmd-missing "$agent" && ! { [[ $agent == "openclaw" ]] && omarchy-pkg-present openclaw; }; then\n'
            '  [[ $pick == "true" ]] && exec omarchy-menu summon setup.default.agent\n'
            '  echo "$agent is not installed. Choose an installed agent with: omarchy default agent <name>" >&2\n'
            '  exit 1\n'
            'fi'
        )
        if old_missing in t:
            _write_file(om_agent, t.replace(old_missing, new_missing, 1))
            os.chmod(om_agent, 0o755)
            changed = True
    return changed


def patch_fingerprint_idle_poll(rootfs: pathlib.Path) -> bool:
    """Stop omamobile.fingerprint's 2s polling timer when no Linux /dev/fpc sensor exists.

    On `andy`, hardware UDFPS is owned by Android BiometricPrompt/KeyMint, so `root.sensor`
    stays null while `stackInstalled` is true; polling every 2s keeps quickshell waking in idle.
    """
    changed = False
    for rel in (
        "usr/share/omamobile/shell/plugins/omamobile.fingerprint/Fingerprint.qml",
        "usr/share/omarchy/shell/plugins/omamobile.fingerprint/Fingerprint.qml",
        "home/andy/.config/omarchy/plugins/omamobile.fingerprint/Fingerprint.qml",
    ):
        p = rootfs / rel
        if not p.is_file():
            continue
        t = p.read_text(encoding="utf-8", errors="ignore")
        old = "running: root.shown || root.screenOpen || (root.sensor === null && root.stackInstalled)"
        new = "running: root.shown || root.screenOpen"
        if old in t:
            _write_file(p, t.replace(old, new, 1))
            changed = True
    if changed:
        _clear_qml_cache(rootfs)
    return changed


def patch_idle_timers(rootfs: pathlib.Path) -> bool:
    """Eliminate unconditional idle polling timers in TimePanel and LockView on `andy`.

    - `omamobile.bar/TimePanel.qml`: gate `SystemClock { precision: SystemClock.Seconds }`
      on `enabled: root.opened` so it does not wake `quickshell` at 1 Hz while closed.
    - `plugins/lock/LockView.qml`: gate `lockSensorRetry` (2 s retry for `/run/omamobile-fp-ui/state.json`)
      off when `ANDY_RUNTIME_DIR` is set (Android BiometricPrompt/KeyMint owns UDFPS).
    """
    changed = False
    for rel in (
        "usr/share/omamobile/shell/plugins/omamobile.bar/TimePanel.qml",
        "usr/share/omarchy/shell/plugins/omamobile.bar/TimePanel.qml",
        "home/andy/.config/omarchy/plugins/omamobile.bar/TimePanel.qml",
    ):
        p = rootfs / rel
        if not p.is_file():
            continue
        t = p.read_text(encoding="utf-8", errors="ignore")
        old = "SystemClock { id: clock; precision: SystemClock.Seconds }"
        new = "SystemClock { id: clock; precision: SystemClock.Seconds; enabled: root.opened }"
        if old in t:
            _write_file(p, t.replace(old, new, 1))
            changed = True

    lock_view = rootfs / "usr/share/omarchy/shell/plugins/lock/LockView.qml"
    if lock_view.is_file():
        t = lock_view.read_text(encoding="utf-8", errors="ignore")
        old = 'running: sensorFile.path !== "" && root.loadBackground && root.sensorTopFraction < 0'
        new = 'running: sensorFile.path !== "" && root.loadBackground && root.sensorTopFraction < 0 && Quickshell.env("ANDY_RUNTIME_DIR") === ""'
        if old in t and 'Quickshell.env("ANDY_RUNTIME_DIR") === ""' not in t.split(old, 1)[1].splitlines()[0]:
            _write_file(lock_view, t.replace(old, new, 1))
            changed = True

    # Disable LockBattery's redundant process-spawning poll on `andy`
    # (onLitChanged refreshes immediately on wake; UPower D-Bus is 100% event-driven).
    for rel in (
        "usr/share/omarchy/shell/plugins/lock/LockBattery.qml",
        "usr/share/omarchy/shell/plugins/lock/Battery.qml",
    ):
        p = rootfs / rel
        if not p.is_file():
            continue
        t = p.read_text(encoding="utf-8", errors="ignore")
        orig_lb = t
        old1 = "    interval: 15000\n    repeat: true\n    running: battery.lit"
        old2 = "    interval: 60000\n    repeat: true\n    running: battery.lit"
        new = '    interval: 60000\n    repeat: true\n    running: battery.lit && Quickshell.env("ANDY_RUNTIME_DIR") === ""'
        if old1 in t and 'ANDY_RUNTIME_DIR' not in t:
            t = t.replace(old1, new, 1)
        elif old2 in t and 'ANDY_RUNTIME_DIR' not in t:
            t = t.replace(old2, new, 1)
        if 'Quickshell.env(' in t and not re.search(r'^import Quickshell$', t, flags=re.M):
            if "import QtQuick\n" in t:
                t = t.replace("import QtQuick\n", "import QtQuick\nimport Quickshell\n", 1)
        if t != orig_lb:
            _write_file(p, t)
            changed = True

    if changed:
        _clear_qml_cache(rootfs)
    return changed


MENU_QML_PATHS = (
    "usr/share/omarchy/shell/plugins/menu/Menu.qml",
    "usr/share/omamobile/shell/plugins/menu/Menu.qml",
    "home/andy/.config/omarchy/plugins/menu/Menu.qml",
)


def patch_menu_scroll_qml(rootfs: pathlib.Path) -> bool:
    """Eliminate Menu.qml vertical scroll stutter and touch-drag cursor strobing.

    1. Adds `cacheBuffer: 2400` to `resultList` so menu delegates are pre-warmed
       instead of instantiated/destroyed synchronously on the GUI thread mid-scroll.
    2. Guards `selectFromPointer` against `resultList.moving || resultList.dragging`
       so synthetic touch-drag pointer motion never strobes `selectedIndex` (`hasCursor`
       highlight border/background) across rows during vertical flicks.
    """
    changed = False
    for rel in MENU_QML_PATHS:
        mp = rootfs / rel
        if not mp.is_file():
            continue
        t = mp.read_text(encoding="utf-8", errors="ignore")
        orig = t

        old_list = """          ListView {
            id: resultList
            anchors.fill: parent
            model: displayModel
            clip: true"""
        new_list = """          ListView {
            id: resultList
            anchors.fill: parent
            model: displayModel
            clip: true
            cacheBuffer: 2400"""
        if old_list in t and "cacheBuffer:" not in t.split("id: resultList", 1)[1][:200]:
            t = t.replace(old_list, new_list, 1)

        old_sel = """  function selectFromPointer(index, item, mouse) {
    if (!pointerGate.moved(item, mouse)) return"""
        new_sel = """  function selectFromPointer(index, item, mouse) {
    if (resultList.moving || resultList.dragging) return
    if (!pointerGate.moved(item, mouse)) return"""
        if old_sel in t and "resultList.moving" not in t.split("function selectFromPointer", 1)[1][:200]:
            t = t.replace(old_sel, new_sel, 1)

        if t != orig:
            _write_file(mp, t)
            changed = True

    if changed:
        _clear_qml_cache(rootfs)
    return changed


def patch_screen_corners_qml(rootfs: pathlib.Path, bottom_inset: int = 0) -> bool:
    """Adapt outer shell sheets, launcher dock/drawer, switcher cards, and bar to display corners.

    Reads logical corner radii and edge insets at runtime from
    `$HOME/.config/omamobile/screen-corners.json` (with fallback to
    `/usr/share/omamobile/shell/screen-corners.json`), generated automatically from
    `org.andy.Display.GetInfo` for any Android phone. Square displays (radius 0) stay sharp.
    """
    changed = False

    corners_loader_qml = """  // andy-screen-corners-v1
  property var _screenCornersSys: ({})
  property var _screenCornersUsr: ({})
  function _parseScreenCorners(raw) {
    try {
      var o = JSON.parse(String(raw || "{}"))
      return (o && typeof o === "object") ? o : ({})
    } catch (_e) { return ({}) }
  }
  function _scInt(key, fallback) {
    var u = _screenCornersUsr && _screenCornersUsr[key] !== undefined ? Number(_screenCornersUsr[key]) : NaN
    if (isFinite(u) && u >= 0) return Math.round(u)
    var s = _screenCornersSys && _screenCornersSys[key] !== undefined ? Number(_screenCornersSys[key]) : NaN
    if (isFinite(s) && s >= 0) return Math.round(s)
    return fallback
  }
  FileView {
    path: (Quickshell.env("OMAMOBILE_SHELL_SHARE") || "/usr/share/omamobile/shell") + "/screen-corners.json"
    printErrors: false
    onLoaded: root._screenCornersSys = root._parseScreenCorners(text())
  }
  FileView {
    path: Quickshell.env("HOME") + "/.config/omamobile/screen-corners.json"
    printErrors: false
    watchChanges: true
    onFileChanged: reload()
    onLoaded: root._screenCornersUsr = root._parseScreenCorners(text())
  }
  readonly property int screenRadius: _scInt("radius", 0)
  readonly property int screenTopRadius: _scInt("sheetTopRadius", screenRadius)
  readonly property int screenBottomRadius: _scInt("sheetBottomRadius", screenRadius)
  readonly property int screenBottomInset: _scInt("bottomInset", 0)
  readonly property int screenBarLeft: _scInt("barLeft", 0)
  readonly property int screenBarRight: _scInt("barRight", 0)
"""

    # 1) QuickSettings.qml: round ONLY the physical screen-edge corners (top of sheet, bottom of shade);
    #    inner mid-screen edges and tiles keep crisp Style.cornerRadius.
    for rel in QUICKSETTINGS_PATHS:
        qp = rootfs / rel
        if not qp.is_file():
            continue
        t = qp.read_text(encoding="utf-8")
        orig = t
        if "andy-screen-corners-v2" not in t:
            if "andy-screen-corners-v1" in t:
                t = t.replace("// andy-screen-corners-v1", "// andy-screen-corners-v2", 1)
                t = t.replace(
                    "      radius: Math.max(Style.cornerRadius, Math.max(0, root.screenTopRadius - Style.gapsOut))\n",
                    "      topLeftRadius: Math.max(Style.cornerRadius, Math.max(0, root.screenTopRadius - Style.gapsOut))\n"
                    "      topRightRadius: Math.max(Style.cornerRadius, Math.max(0, root.screenTopRadius - Style.gapsOut))\n"
                    "      bottomLeftRadius: Style.cornerRadius\n"
                    "      bottomRightRadius: Style.cornerRadius\n",
                    1,
                )
                t = t.replace(
                    "      radius: Math.max(Style.cornerRadius, Math.max(0, root.screenBottomRadius - Style.gapsOut))\n",
                    "      topLeftRadius: Style.cornerRadius\n"
                    "      topRightRadius: Style.cornerRadius\n"
                    "      bottomLeftRadius: Math.max(Style.cornerRadius, Math.max(0, root.screenBottomRadius - Style.gapsOut))\n"
                    "      bottomRightRadius: Math.max(Style.cornerRadius, Math.max(0, root.screenBottomRadius - Style.gapsOut))\n",
                    1,
                )
            else:
                anchor = '  readonly property string pluginId: (manifest && manifest.id) || "omamobile.quicksettings"\n'
                if anchor in t:
                    v2_loader = corners_loader_qml.replace("// andy-screen-corners-v1", "// andy-screen-corners-v2", 1)
                    t = t.replace(anchor, anchor + "\n" + v2_loader, 1)
                    t = t.replace(
                        '      borderSpec: Border.surfaceSpec("popups", "border", Commons.Color.popups.border, Math.max(1, Style.space(2)))\n'
                        "      radius: Style.cornerRadius\n"
                        "      padding: root.pad\n",
                        '      borderSpec: Border.surfaceSpec("popups", "border", Commons.Color.popups.border, Math.max(1, Style.space(2)))\n'
                        "      topLeftRadius: Math.max(Style.cornerRadius, Math.max(0, root.screenTopRadius - Style.gapsOut))\n"
                        "      topRightRadius: Math.max(Style.cornerRadius, Math.max(0, root.screenTopRadius - Style.gapsOut))\n"
                        "      bottomLeftRadius: Style.cornerRadius\n"
                        "      bottomRightRadius: Style.cornerRadius\n"
                        "      padding: root.pad\n"
                        "      topPadding: root.pad + (root.screenTopRadius > 0 ? Math.round(root.screenTopRadius * 0.35) : 0)\n"
                        "      leftPadding: Math.max(root.pad, root.screenBarLeft > 0 ? root.screenBarLeft : root.pad)\n"
                        "      rightPadding: Math.max(root.pad, root.screenBarRight > 0 ? root.screenBarRight : root.pad)\n",
                        1,
                    )
                    # Second occurrence is the bottom notification shade card
                    t = t.replace(
                        '      borderSpec: Border.surfaceSpec("popups", "border", Commons.Color.popups.border, Math.max(1, Style.space(2)))\n'
                        "      radius: Style.cornerRadius\n"
                        "      padding: root.pad\n",
                        '      borderSpec: Border.surfaceSpec("popups", "border", Commons.Color.popups.border, Math.max(1, Style.space(2)))\n'
                        "      topLeftRadius: Style.cornerRadius\n"
                        "      topRightRadius: Style.cornerRadius\n"
                        "      bottomLeftRadius: Math.max(Style.cornerRadius, Math.max(0, root.screenBottomRadius - Style.gapsOut))\n"
                        "      bottomRightRadius: Math.max(Style.cornerRadius, Math.max(0, root.screenBottomRadius - Style.gapsOut))\n"
                        "      padding: root.pad\n"
                        "      bottomPadding: root.pad + root.screenBottomInset\n",
                        1,
                    )
        if t != orig:
            _write_file(qp, t)
            changed = True

    # 1b) QuickSettings sub-panels (WifiPanel, BluetoothPanel, RecordPanel): sit below the top bar,
    #     so only their bottom corners follow the physical bottom OLED curve.
    for base in QUICKSETTINGS_PATHS:
        qs_dir = (rootfs / base).parent
        if not qs_dir.is_dir():
            continue
        for sub_name in ("WifiPanel.qml", "BluetoothPanel.qml", "RecordPanel.qml"):
            sp = qs_dir / sub_name
            if not sp.is_file():
                continue
            t = sp.read_text(encoding="utf-8")
            orig = t
            if "andy-screen-corners-v2" not in t:
                if "import Quickshell.Io" not in t and "import Quickshell\n" in t:
                    t = t.replace("import Quickshell\n", "import Quickshell\nimport Quickshell.Io\n", 1)
                sub_anchor = "  readonly property int pad: Style.spacing.panelPadding\n"
                if sub_anchor in t:
                    v2_loader = corners_loader_qml.replace("// andy-screen-corners-v1", "// andy-screen-corners-v2", 1)
                    t = t.replace(sub_anchor, sub_anchor + "\n" + v2_loader, 1)
                    t = t.replace(
                        '      borderSpec: Border.surfaceSpec("popups", "border", Commons.Color.popups.border, Math.max(1, Style.space(2)))\n'
                        "      radius: Style.cornerRadius\n"
                        "      padding: root.pad\n",
                        '      borderSpec: Border.surfaceSpec("popups", "border", Commons.Color.popups.border, Math.max(1, Style.space(2)))\n'
                        "      topLeftRadius: Style.cornerRadius\n"
                        "      topRightRadius: Style.cornerRadius\n"
                        "      bottomLeftRadius: Math.max(Style.cornerRadius, Math.max(0, root.screenBottomRadius - Style.gapsOut))\n"
                        "      bottomRightRadius: Math.max(Style.cornerRadius, Math.max(0, root.screenBottomRadius - Style.gapsOut))\n"
                        "      padding: root.pad\n"
                        "      bottomPadding: root.pad + root.screenBottomInset\n",
                        1,
                    )
            if t != orig:
                _write_file(sp, t)
                changed = True

    # 2) Launcher.qml: centered rounded SearchPill & drawer input clearing bottom corners, flat top / rounded bottom drawer
    for rel in LAUNCHER_PATHS:
        lp = rootfs / rel
        if not lp.is_file():
            continue
        t = lp.read_text(encoding="utf-8")
        orig = t
        if "andy-screen-corners-v3" not in t:
            # Ensure drawer TextField background keeps matching pill radius even when Style.cornerRadius is 0
            if "andy-screen-corners-v2" in t:
                t = t.replace("// andy-screen-corners-v2", "// andy-screen-corners-v3", 1)
                if "background: BorderSurface {" not in t:
                    t = t.replace(
                        "          foreground: root.foreground\n"
                        "          text: root.query\n",
                        "          foreground: root.foreground\n"
                        "          background: BorderSurface {\n"
                        "            color: Style.controlFill(input._focused, input._hot, input.foreground, input.accent)\n"
                        "            borderSpec: input._borderSpec\n"
                        "            radius: root.screenBottomRadius > 0 ? Math.min(Math.round(height / 2), Math.max(Style.cornerRadius, root.screenBottomRadius - Style.spacing.xxl)) : Style.cornerRadius\n"
                        "          }\n"
                        "          text: root.query\n",
                        1,
                    )
            # Upgrade any v1 screen-corners patch cleanly in place before applying v3
            elif "andy-screen-corners-v1" in t:
                t = t.replace("// andy-screen-corners-v1", "// andy-screen-corners-v3", 1)
                t = re.sub(
                    r"  readonly property int screenCornerSideMargin: [^\n]+\n"
                    r"  readonly property int bottomCornerInset: [^\n]+\n"
                    r"  readonly property int dockHeight: [^\n]+\n",
                    "  readonly property int screenCornerSideMargin: Math.max(Style.spacing.xxl, root.screenBottomRadius > 0 ? Math.round(root.screenBottomRadius * 0.48) : 0)\n"
                    "  readonly property int dockMarginV: root.screenBottomRadius > 0 ? Math.max(Style.spacing.xxl, Math.min(screenCornerSideMargin, Math.round(root.screenBottomRadius * 0.40))) : Style.spacing.xxl\n"
                    f"  readonly property int bottomCornerInset: root.screenBottomRadius > 0 ? Math.max(0, dockMarginV - Style.spacing.xxl) : (root.screenBottomInset > 0 ? root.screenBottomInset : {bottom_inset})\n"
                    "  readonly property int dockHeight: inputHeight + dockMarginV * 2\n",
                    t,
                    count=1,
                )
                t = t.replace(
                    "          anchors.margins: Style.spacing.xxl\n"
                    "          anchors.bottomMargin: Style.spacing.xxl + root.bottomCornerInset\n"
                    "          anchors.leftMargin: root.screenCornerSideMargin\n"
                    "          anchors.rightMargin: root.screenCornerSideMargin",
                    "          anchors.topMargin: root.dockMarginV\n"
                    "          anchors.bottomMargin: root.dockMarginV\n"
                    "          anchors.leftMargin: root.screenCornerSideMargin\n"
                    "          anchors.rightMargin: root.screenCornerSideMargin",
                )
                t = t.replace(
                    "          foreground: root.foreground\n"
                    "          text: root.query\n",
                    "          foreground: root.foreground\n"
                    "          background: BorderSurface {\n"
                    "            color: Style.controlFill(input._focused, input._hot, input.foreground, input.accent)\n"
                    "            borderSpec: input._borderSpec\n"
                    "            radius: root.screenBottomRadius > 0 ? Math.min(Math.round(height / 2), Math.max(Style.cornerRadius, root.screenBottomRadius - Style.spacing.xxl)) : Style.cornerRadius\n"
                    "          }\n"
                    "          text: root.query\n",
                    1,
                )
                t = t.replace(
                    '    Rectangle {\n      id: sheet\n      objectName: "drawer"\n      radius: Math.max(Style.cornerRadius, root.screenBottomRadius)\n',
                    '    Rectangle {\n      id: sheet\n      objectName: "drawer"\n      topLeftRadius: 0\n      topRightRadius: 0\n      bottomLeftRadius: Math.max(Style.cornerRadius, root.screenBottomRadius)\n      bottomRightRadius: Math.max(Style.cornerRadius, root.screenBottomRadius)\n',
                    1,
                )
            else:
                geom_anchor = "  readonly property int inputHeight: Math.max(48, Style.space(48))\n"
                if geom_anchor in t:
                    v3_loader = corners_loader_qml.replace("// andy-screen-corners-v1", "// andy-screen-corners-v3", 1)
                    t = t.replace(
                        geom_anchor,
                        geom_anchor
                        + v3_loader
                        + "  readonly property int screenCornerSideMargin: Math.max(Style.spacing.xxl, root.screenBottomRadius > 0 ? Math.round(root.screenBottomRadius * 0.48) : 0)\n"
                        + "  readonly property int dockMarginV: root.screenBottomRadius > 0 ? Math.max(Style.spacing.xxl, Math.min(screenCornerSideMargin, Math.round(root.screenBottomRadius * 0.40))) : Style.spacing.xxl\n",
                        1,
                    )
                    if re.search(r"readonly property int bottomCornerInset: \d+", t):
                        t = re.sub(
                            r"readonly property int bottomCornerInset: (\d+)\n[ \t]*readonly property int dockHeight: [^\n]+",
                            r"readonly property int bottomCornerInset: root.screenBottomRadius > 0 ? Math.max(0, dockMarginV - Style.spacing.xxl) : (root.screenBottomInset > 0 ? root.screenBottomInset : \1)\n"
                            r"  readonly property int dockHeight: inputHeight + dockMarginV * 2",
                            t,
                            count=1,
                        )
                    else:
                        t = t.replace(
                            "readonly property int dockHeight: inputHeight + Style.spacing.xxl * 2",
                            f"readonly property int bottomCornerInset: root.screenBottomRadius > 0 ? Math.max(0, dockMarginV - Style.spacing.xxl) : (root.screenBottomInset > 0 ? root.screenBottomInset : {bottom_inset})\n"
                            "  readonly property int dockHeight: inputHeight + dockMarginV * 2",
                            1,
                        )
                    # Center SearchPill symmetrically inside dockHeight with rounded corner side clearance
                    t = re.sub(
                        r"(SearchPill \{\n[ \t]*anchors\.fill: parent\n)[ \t]*anchors\.margins: Style\.spacing\.xxl\n[ \t]*anchors\.bottomMargin: Style\.spacing\.xxl \+ root\.bottomCornerInset",
                        r"\1          anchors.topMargin: root.dockMarginV\n          anchors.bottomMargin: root.dockMarginV\n          anchors.leftMargin: root.screenCornerSideMargin\n          anchors.rightMargin: root.screenCornerSideMargin",
                        t,
                        count=1,
                    )
                    t = re.sub(
                        r"(SearchPill \{\n[ \t]*anchors\.fill: parent\n)[ \t]*anchors\.margins: Style\.spacing\.xxl(?!\n[ \t]*anchors\.bottomMargin)",
                        r"\1          anchors.topMargin: root.dockMarginV\n          anchors.bottomMargin: root.dockMarginV\n          anchors.leftMargin: root.screenCornerSideMargin\n          anchors.rightMargin: root.screenCornerSideMargin",
                        t,
                        count=1,
                    )
                    # SearchPill component radius follows concentric bottom screen corner curvature
                    t = t.replace(
                        "  component SearchPill: BorderSurface {\n"
                        "    id: pill\n\n"
                        '    property string placeholder: ""\n'
                        "    signal tapped()\n"
                        "    signal held()\n\n"
                        "    radius: Style.cornerRadius\n",
                        "  component SearchPill: BorderSurface {\n"
                        "    id: pill\n\n"
                        '    property string placeholder: ""\n'
                        "    signal tapped()\n"
                        "    signal held()\n\n"
                        "    radius: root.screenBottomRadius > 0 ? Math.min(Math.round(height / 2), Math.max(Style.cornerRadius, root.screenBottomRadius - Style.spacing.xxl)) : Style.cornerRadius\n",
                        1,
                    )
                    # Center drawer search TextField identically over SearchPill and match its pill radius
                    t = re.sub(
                        r"(TextField \{\n[ \t]*id: input\n[ \t]*anchors\.fill: parent\n)[ \t]*anchors\.margins: Style\.spacing\.xxl\n[ \t]*anchors\.bottomMargin: Style\.spacing\.xxl \+ root\.bottomCornerInset",
                        r"\1          anchors.topMargin: root.dockMarginV\n          anchors.bottomMargin: root.dockMarginV\n          anchors.leftMargin: root.screenCornerSideMargin\n          anchors.rightMargin: root.screenCornerSideMargin",
                        t,
                        count=1,
                    )
                    t = re.sub(
                        r"(TextField \{\n[ \t]*id: input\n[ \t]*anchors\.fill: parent\n)[ \t]*anchors\.margins: Style\.spacing\.xxl(?!\n[ \t]*anchors\.bottomMargin)",
                        r"\1          anchors.topMargin: root.dockMarginV\n          anchors.bottomMargin: root.dockMarginV\n          anchors.leftMargin: root.screenCornerSideMargin\n          anchors.rightMargin: root.screenCornerSideMargin",
                        t,
                        count=1,
                    )
                    t = t.replace(
                        "          foreground: root.foreground\n"
                        "          text: root.query\n",
                        "          foreground: root.foreground\n"
                        "          background: BorderSurface {\n"
                        "            color: Style.controlFill(input._focused, input._hot, input.foreground, input.accent)\n"
                        "            borderSpec: input._borderSpec\n"
                        "            radius: root.screenBottomRadius > 0 ? Math.min(Math.round(height / 2), Math.max(Style.cornerRadius, root.screenBottomRadius - Style.spacing.xxl)) : Style.cornerRadius\n"
                        "          }\n"
                        "          text: root.query\n",
                        1,
                    )
                    # Drawer sheet sits flush below the top status bar (top corners square) and matches the physical bottom OLED corners
                    t = t.replace(
                        '    Rectangle {\n      id: sheet\n      objectName: "drawer"\n',
                        '    Rectangle {\n      id: sheet\n      objectName: "drawer"\n      topLeftRadius: 0\n      topRightRadius: 0\n      bottomLeftRadius: Math.max(Style.cornerRadius, root.screenBottomRadius)\n      bottomRightRadius: Math.max(Style.cornerRadius, root.screenBottomRadius)\n',
                        1,
                    )
        if t != orig:
            _write_file(lp, t)
            changed = True

    # 3) Switcher.qml: keep sharp Style.cornerRadius on preview cards (ScreencopyView is
    #    rectangular and switcher cards sit mid-screen, away from the physical OLED corners).
    #    Cleanly revert any older v1 screen-corners rounding if present.
    for rel in SWITCHER_PATHS:
        sp = rootfs / rel
        if not sp.is_file():
            continue
        t = sp.read_text(encoding="utf-8")
        orig = t
        if "andy-screen-corners-v1" in t:
            t = re.sub(
                r"\n  // andy-screen-corners-v1\n.*?  readonly property int screenBarRight: _scInt\(\"barRight\", 0\)\n",
                "\n",
                t,
                count=1,
                flags=re.S,
            )
            t = re.sub(
                r"          radius: root\.screenRadius > 0 \? Math\.max\(Style\.cornerRadius, Math\.round\(root\.screenRadius \* 0\.\d+\)\) : Style\.cornerRadius\n",
                "          radius: Style.cornerRadius\n",
                t,
                count=1,
            )
        if t != orig:
            _write_file(sp, t)
            changed = True

    # 4) Bar.qml: also load user-writable ~/.config/omamobile/bar-cutout.json written by autoconfig
    for rel in BAR_PATHS:
        bp = rootfs / rel
        if not bp.is_file():
            continue
        t = bp.read_text(encoding="utf-8")
        orig = t
        if "andy-user-bar-cutout-v1" not in t:
            bar_anchor = (
                "  FileView {\n"
                '    path: (Quickshell.env("OMAMOBILE_SHELL_SHARE") || "/usr/share/omamobile/shell") + "/bar-cutout.json"\n'
                "    printErrors: false\n"
                "    onLoaded: root.deviceCutout = StatusModel.parseCutout(text())\n"
                "  }\n"
            )
            bar_repl = (
                bar_anchor
                + "  // andy-user-bar-cutout-v1\n"
                "  FileView {\n"
                '    path: Quickshell.env("HOME") + "/.config/omamobile/bar-cutout.json"\n'
                "    printErrors: false\n"
                "    watchChanges: true\n"
                "    onFileChanged: reload()\n"
                "    onLoaded: { var c = StatusModel.parseCutout(text()); if (c && (c.left !== undefined || c.right !== undefined)) root.deviceCutout = c }\n"
                "  }\n"
            )
            if bar_anchor in t:
                t = t.replace(bar_anchor, bar_repl, 1)
        if t != orig:
            _write_file(bp, t)
            changed = True

    if changed:
        _clear_qml_cache(rootfs)
    return changed


SWITCHER_LINK_JS = """// SPDX-License-Identifier: MIT
// andy-touch-gestures-v1
.pragma library

// Cross-plugin in-process link between the bottom home bar / dock (`omamobile.launcher`)
// and the App Switcher (`omamobile.switcher`) for 0 ms, 120 Hz interactive gestures and
// horizontal bottom-bar quick app switching.

var switcher = null
var watchers = []

function notify() {
  for (var i = 0; i < watchers.length; i++) {
    try { watchers[i].fn(switcher) } catch (e) { }
  }
}

function publish(item) {
  switcher = item
  notify()
}

function withdraw(item) {
  if (switcher !== item) return
  switcher = null
  notify()
}

function watch(owner, fn) {
  watchers.push({ owner: owner, fn: fn })
  try { fn(switcher) } catch (e) { }
}

function unwatch(owner) {
  var keep = []
  for (var i = 0; i < watchers.length; i++)
    if (watchers[i].owner !== owner) keep.push(watchers[i])
  watchers = keep
}
"""

SWITCHER_LINK_CLIENT_QML = """// SPDX-License-Identifier: MIT
// andy-touch-gestures-v1
import QtQuick
import "SwitcherLink.js" as SwitcherLink

Item {
  id: client
  property var switcher: null
  Component.onCompleted: SwitcherLink.watch(client, function(s) { client.switcher = s })
  Component.onDestruction: SwitcherLink.unwatch(client)
}
"""

SHADE_LINK_JS = """// SPDX-License-Identifier: MIT
// andy-touch-gestures-v1
.pragma library

// Cross-plugin in-process link between the top status bar / home screen and
// Quick Settings / Notification Shade (`omamobile.quicksettings`) for 1:1
// finger-tracking pull-down gestures.

var shade = null
var watchers = []

function notify() {
  for (var i = 0; i < watchers.length; i++) {
    try { watchers[i].fn(shade) } catch (e) { }
  }
}

function publish(item) {
  shade = item
  notify()
}

function withdraw(item) {
  if (shade !== item) return
  shade = null
  notify()
}

function watch(owner, fn) {
  watchers.push({ owner: owner, fn: fn })
  try { fn(shade) } catch (e) { }
}

function unwatch(owner) {
  var keep = []
  for (var i = 0; i < watchers.length; i++)
    if (watchers[i].owner !== owner) keep.push(watchers[i])
  watchers = keep
}
"""

SHADE_LINK_CLIENT_QML = """// SPDX-License-Identifier: MIT
// andy-touch-gestures-v1
import QtQuick
import "ShadeLink.js" as ShadeLink

Item {
  id: client
  property var shade: null
  Component.onCompleted: ShadeLink.watch(client, function(s) { client.shade = s })
  Component.onDestruction: ShadeLink.unwatch(client)
}
"""

BACK_PATHS = (
    "usr/share/omamobile/shell/plugins/omamobile.back/Back.qml",
    "usr/share/omarchy/shell/plugins/omamobile.back/Back.qml",
    "home/andy/.config/omarchy/plugins/omamobile.back/Back.qml",
)

BACK_MODEL_PATHS = (
    "usr/share/omamobile/shell/plugins/omamobile.back/BackModel.js",
    "usr/share/omarchy/shell/plugins/omamobile.back/BackModel.js",
    "home/andy/.config/omarchy/plugins/omamobile.back/BackModel.js",
)

DRAWER_SWIPE_PATHS = (
    "usr/share/omamobile/shell/plugins/omamobile.home/DrawerSwipe.qml",
    "usr/share/omarchy/shell/plugins/omamobile.home/DrawerSwipe.qml",
    "home/andy/.config/omarchy/plugins/omamobile.home/DrawerSwipe.qml",
)

HOME_PAGER_PATHS = (
    "usr/share/omamobile/shell/plugins/omamobile.home/HomePager.qml",
    "usr/share/omarchy/shell/plugins/omamobile.home/HomePager.qml",
    "home/andy/.config/omarchy/plugins/omamobile.home/HomePager.qml",
)


def _find_brace_block(text: str, open_brace_idx: int) -> int:
    """Return index immediately after matching `}` for `{` at `open_brace_idx`, or -1."""
    if open_brace_idx < 0 or open_brace_idx >= len(text) or text[open_brace_idx] != "{":
        return -1
    depth = 0
    in_str: str | None = None
    in_line_comment = False
    i = open_brace_idx
    n = len(text)
    while i < n:
        ch = text[i]
        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue
        if in_str is not None:
            if ch == "\\":
                i += 2
                continue
            if ch == in_str:
                in_str = None
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            in_line_comment = True
            i += 2
            continue
        if ch in ('"', "'"):
            in_str = ch
            i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return -1


def _replace_named_block(text: str, header_prefix: str, replacement: str, search_from: int = 0) -> str:
    """Replace a QML block starting at `header_prefix` through its matching `}`."""
    idx = text.find(header_prefix, search_from)
    if idx < 0:
        return text
    brace = text.find("{", idx)
    end = _find_brace_block(text, brace)
    if end < 0:
        return text
    return text[:idx] + replacement + text[end:]


def _install_gesture_links(rootfs: pathlib.Path) -> bool:
    """Install SwitcherLink and ShadeLink cross-plugin singletons beside their plugins."""
    changed = False
    for rel_dir in (
        "usr/share/omamobile/shell/plugins/omamobile.switcher",
        "usr/share/omarchy/shell/plugins/omamobile.switcher",
        "home/andy/.config/omarchy/plugins/omamobile.switcher",
    ):
        d = rootfs / rel_dir
        if not d.is_dir() or d.is_symlink():
            continue
        for fname, body in (
            ("SwitcherLink.js", SWITCHER_LINK_JS),
            ("SwitcherLinkClient.qml", SWITCHER_LINK_CLIENT_QML),
        ):
            p = d / fname
            if not p.is_file() or p.read_text(encoding="utf-8", errors="ignore") != body:
                _write_file(p, body, 0o644)
                changed = True

    for rel_dir in (
        "usr/share/omamobile/shell/plugins/omamobile.quicksettings",
        "usr/share/omarchy/shell/plugins/omamobile.quicksettings",
        "home/andy/.config/omarchy/plugins/omamobile.quicksettings",
    ):
        d = rootfs / rel_dir
        if not d.is_dir() or d.is_symlink():
            continue
        for fname, body in (
            ("ShadeLink.js", SHADE_LINK_JS),
            ("ShadeLinkClient.qml", SHADE_LINK_CLIENT_QML),
        ):
            p = d / fname
            if not p.is_file() or p.read_text(encoding="utf-8", errors="ignore") != body:
                _write_file(p, body, 0o644)
                changed = True
    return changed


def _patch_touch_launcher(rootfs: pathlib.Path) -> bool:
    """Upgrade Launcher.qml with fluid bottom touch gestures, Quick App Switch, fullscreen rescue, and BackLink (zero GUI edits)."""
    changed = False
    touch_links_snippet = """  Component.onCompleted: DrawerLink.publish(root)
  Component.onDestruction: DrawerLink.withdraw(root)

  // andy-touch-gestures-v1: SwitcherLink + BackLink + haptic helper
  Loader {
    id: switcherLink
    source: Qt.resolvedUrl("../omamobile.switcher/SwitcherLinkClient.qml")
  }
  readonly property var switcherRef: switcherLink.item ? switcherLink.item.switcher : null

  Loader {
    source: Qt.resolvedUrl("../omamobile.back/BackLinkClient.qml")
    onLoaded: {
      item.name = "app drawer"
      item.handler = function() {
        if (!root.opened) return false
        root.keyboardCall("hideKeyboard")
        root.dismiss(0)
        return true
      }
      item.active = Qt.binding(function() { return root.opened })
    }
  }

  function hapticTick() {
    Quickshell.execDetached(["fbcli", "-E", "button-pressed"])
  }

  function isQuickSettingsOpen() {
    return !!(root.shell && typeof root.shell.isPluginOpen === "function" && root.shell.isPluginOpen("omamobile.quicksettings"))
  }"""

    touch_dock_drag = """DragHandler {
          id: dockSwipe
          target: null
          xAxis.enabled: true
          yAxis.enabled: true
          dragThreshold: 6
          property string axis: ""
          property real swipeX: 0
          property real swipeY: 0
          property var samplesX: []
          property var samplesY: []
          property bool linked: false
          onActiveTranslationChanged: {
            if (!active) return
            var dx = activeTranslation.x
            var dy = activeTranslation.y
            swipeX = dx
            swipeY = dy
            var now = root.clock()
            samplesX = LauncherModel.addSample(samplesX, now, dx)
            samplesY = LauncherModel.addSample(samplesY, now, dy)
            if (!axis && (Math.abs(dx) >= 8 || Math.abs(dy) >= 8)) {
              axis = Math.abs(dx) > Math.abs(dy) * 1.15 ? "x" : "y"
            }
            if (axis === "y" && dy < -6) {
              if (!linked && root.switcherRef && typeof root.switcherRef.gestureBegin === "function") {
                linked = root.switcherRef.gestureBegin() === true
              }
              if (linked && root.switcherRef && typeof root.switcherRef.gestureMove === "function") {
                root.switcherRef.gestureMove(-dy)
              }
            }
          }
          onActiveChanged: {
            if (active) {
              axis = ""
              swipeX = 0
              swipeY = 0
              samplesX = []
              samplesY = []
              linked = false
              return
            }
            var now = root.clock()
            var vx = LauncherModel.speedOf(samplesX, now)
            var vy = LauncherModel.speedOf(samplesY, now)
            if (axis === "x") {
              if (linked && root.switcherRef && typeof root.switcherRef.cancelGesture === "function") {
                root.switcherRef.cancelGesture()
              }
              linked = false
              if (Math.abs(swipeX) >= 30 || (Math.abs(vx) >= 340 && Math.abs(swipeX) >= 14)) {
                if (root.switcherRef && typeof root.switcherRef.cycleApp === "function") {
                  if (root.switcherRef.cycleApp(swipeX > 0 ? -1 : 1)) Qt.callLater(root.hapticTick)
                }
              }
              return
            }
            if (linked && root.switcherRef && typeof root.switcherRef.gestureEnd === "function") {
              var openedNow = root.switcherRef.gestureEnd(vy)
              linked = false
              if (openedNow) Qt.callLater(root.hapticTick)
              return
            }
            linked = false
            if (swipeY < -28 || (vy <= -280 && swipeY < -14)) {
              Commons.IpcRegistry.call("shell", "summon", ["omamobile.switcher", "{}"])
              Qt.callLater(root.hapticTick)
            }
          }
        }"""

    fullscreen_overlay_strip = """
  // andy-touch-gestures-v1: invisible touch-only bottom edge strip so fullscreen apps never trap the user (zero drawn chrome).
  Variants {
    model: Quickshell.screens

    PanelWindow {
      id: fullscreenStrip
      required property var modelData
      screen: modelData

      visible: root.fullscreenOnScreen && !root.opened && !root.sessionLocked
      anchors { bottom: true; left: true; right: true }
      implicitHeight: Math.max(24, Style.space(26))
      exclusionMode: ExclusionMode.Ignore
      color: "transparent"
      WlrLayershell.namespace: "omamobile-home-fullscreen"
      WlrLayershell.layer: WlrLayer.Overlay
      WlrLayershell.keyboardFocus: WlrKeyboardFocus.None

      HomeSwipe {
        anchors.fill: parent
        strip: "fullscreen"
      }
    }
  }
"""

    touch_home_swipe = """component HomeSwipe: Item {
    id: swipeArea
    property string strip: "pill"
    property var ownTaps: []

    function onOwnKey(x, y) {
      var keys = swipeArea.ownTaps || []
      for (var i = 0; i < keys.length; i++) {
        var own = keys[i]
        if (own && own.visible && own.contains(own.mapFromItem(swipeArea, x, y))) return true
      }
      return false
    }

    function morphDispatch(body) {
      Hyprland.dispatch("function() if hl.plugin and hl.plugin.hyprmorph then " + body + " end end")
    }

    function morphCardArgs() {
      var scr = (Quickshell.screens && Quickshell.screens.length > 0) ? Quickshell.screens[0] : null
      var sw = (scr && scr.width > 0) ? scr.width : 480
      var sh = (scr && scr.height > 0) ? scr.height : 1072
      var ch = Math.round(sh * 0.68)
      var titleH = Math.round(Style.font.body * 1.4 + Style.space(8))
      var cw = sw > sh
        ? Math.round(Math.min(sw * 0.72, (ch - titleH) * (sw / sh)))
        : Math.round(sw * 0.72)
      var cx = Math.round((sw - cw) / 2)
      var cy = Math.round((sh - ch) / 2 - Style.space(24)) + titleH
      return cx + "," + cy + "," + cw + "," + Math.max(120, ch - titleH)
    }

    function morphBegin() {
      if (swipe.morphActive) return
      if (root.switcherRef && typeof root.switcherRef.gesturePrepare === "function") {
        root.switcherRef.gesturePrepare()
      }
      swipe.morphActive = true
      swipe.lastMorphT = 0
      morphDispatch("hl.plugin.hyprmorph.begin()")
    }

    function morphUpdate(dx, dy, now) {
      if (!swipe.morphActive) return
      if (swipe.lastMorphT > 0 && (now - swipe.lastMorphT) < 8) return
      swipe.lastMorphT = now
      var p = Math.max(0, Math.min(1.4, -dy / 300))
      morphDispatch("hl.plugin.hyprmorph.update(" + p.toFixed(3) + "," + Math.round(dx) + "," + Math.round(-dy) + ")")
    }

    function morphCancel() {
      if (!swipe.morphActive) return
      swipe.morphActive = false
      morphDispatch('hl.plugin.hyprmorph.finish("cancel")')
    }

    TapHandler {
      id: doubleTap
      property bool lastOwn: false
      longPressThreshold: 0.45
      onLongPressed: {
        if (swipeArea.onOwnKey(doubleTap.point.position.x, doubleTap.point.position.y)) return
        root.voiceHold()
      }
      onTapped: function(eventPoint) {
        var onOwn = swipeArea.onOwnKey(eventPoint.position.x, eventPoint.position.y)
        var wasOwn = doubleTap.lastOwn
        doubleTap.lastOwn = onOwn
        if (doubleTap.tapCount === 2 && !onOwn && !wasOwn) root.keyboardCall("toggleKeyboard")
      }
    }

    DragHandler {
      id: swipe
      target: null
      xAxis.enabled: true
      yAxis.enabled: true
      dragThreshold: 4
      property string axis: ""
      property real swipeX: 0
      property real swipeY: 0
      property var samplesX: []
      property var samplesY: []
      property bool recents: false
      property bool prepared: false
      property bool horizTicked: false
      property bool morphActive: false
      property double lastMorphT: 0

      onActiveTranslationChanged: {
        if (!active) return
        var dx = activeTranslation.x
        var dy = activeTranslation.y
        swipeX = dx
        swipeY = dy
        var now = root.clock()
        samplesX = LauncherModel.addSample(samplesX, now, dx)
        samplesY = LauncherModel.addSample(samplesY, now, dy)

        if (!axis && (Math.abs(dx) >= 8 || Math.abs(dy) >= 8)) {
          axis = Math.abs(dx) > Math.abs(dy) * 1.15 ? "x" : "y"
        }

        // Horizontal bottom-bar Quick App Switch
        if (axis === "x") {
          hold.stop()
          swipeArea.morphCancel()
          if (prepared && root.switcherRef && typeof root.switcherRef.cancelGesture === "function") {
            root.switcherRef.cancelGesture()
            prepared = false
          }
          if (Math.abs(dx) >= 34 && !horizTicked) {
            horizTicked = true
            Qt.callLater(root.hapticTick)
          }
          return
        }

        if (recents || root.opened || root.isQuickSettingsOpen()) return

        // Pre-warm App Switcher's Wayland render loop on the first upward pixel so opening has 0 ms wake lag.
        if (dy < -6 && !prepared && root.switcherRef && typeof root.switcherRef.gesturePrepare === "function") {
          prepared = root.switcherRef.gesturePrepare() === true
        }

        // Interactive 1:1 live app-window morphing via Hyprland's hyprmorph plugin (no-op if unloaded).
        if (root.appOnScreen && dy < -6) {
          swipeArea.morphBegin()
          swipeArea.morphUpdate(dx, dy, now)
        } else if (morphActive && dy >= -2) {
          swipeArea.morphUpdate(dx, 0, now)
        }

        // Pause-to-App-Switcher detection:
        // Fast continuous upward flick keeps restarting `hold` so release triggers Home;
        // slowing down / pausing past -42 px for 110 ms (or -115 px for 65 ms) opens App Switcher smoothly.
        if (dy <= -42) {
          var vy = LauncherModel.speedOf(samplesY, now)
          var wantMs = dy <= -115 ? 65 : 110
          var speedGate = dy <= -115 ? -340 : -240
          if (hold.interval !== wantMs) hold.interval = wantMs
          if (vy < speedGate) {
            hold.restart()
          } else if (!hold.running) {
            hold.start()
          }
        } else {
          hold.stop()
        }
      }

      onActiveChanged: {
        if (active) {
          axis = ""
          swipeX = 0
          swipeY = 0
          samplesX = []
          samplesY = []
          recents = false
          prepared = false
          horizTicked = false
          morphActive = false
          lastMorphT = 0
          hold.interval = 110
          hold.stop()
          return
        }
        hold.stop()
        if (swipeY === 0 && swipeX === 0 && centroid && centroid.pressPosition && centroid.position) {
          swipeX = centroid.position.x - centroid.pressPosition.x
          swipeY = centroid.position.y - centroid.pressPosition.y
          if (!axis && (Math.abs(swipeX) >= 8 || Math.abs(swipeY) >= 8)) {
            axis = Math.abs(swipeX) > Math.abs(swipeY) * 1.15 ? "x" : "y"
          }
        }
        var now = root.clock()
        var vx = LauncherModel.speedOf(samplesX, now)
        var vy = LauncherModel.speedOf(samplesY, now)

        if (axis === "x") {
          swipeArea.morphCancel()
          if (prepared && root.switcherRef && typeof root.switcherRef.cancelGesture === "function") {
            root.switcherRef.cancelGesture()
          }
          prepared = false
          if (Math.abs(swipeX) >= 34 || (Math.abs(vx) >= 360 && Math.abs(swipeX) >= 16)) {
            if (root.switcherRef && typeof root.switcherRef.cycleApp === "function") {
              var switched = root.switcherRef.cycleApp(swipeX > 0 ? -1 : 1)
              if (switched && !horizTicked) Qt.callLater(root.hapticTick)
            }
          }
          return
        }

        console.log("omamobile-home-indicator: swipe", Math.round(swipeY), "vy", Math.round(vy), recents ? "recents" : "", "(" + swipeArea.strip + ")")
        if (recents) {
          prepared = false
          morphActive = false
          return
        }

        if (prepared && root.switcherRef && typeof root.switcherRef.cancelGesture === "function") {
          root.switcherRef.cancelGesture()
        }
        prepared = false

        // Dismiss Quick Settings if open
        if (root.isQuickSettingsOpen() && (swipeY <= -22 || (vy <= -260 && swipeY < -10))) {
          swipeArea.morphCancel()
          root.shell.hide("omamobile.quicksettings")
          return
        }

        // Close open App Drawer (with OSK) back to Home
        if (root.opened && (swipeY <= -22 || (vy <= -260 && swipeY < -10))) {
          swipeArea.morphCancel()
          root.keyboardCall("hideKeyboard")
          root.dismiss(vy)
          return
        }

        // Cancelled (dragged back down near bottom edge)
        if (swipeY > -22 && vy > -260) {
          swipeArea.morphCancel()
          return
        }

        // Quick swipe UP from Home Screen while keyboard is up: hide keyboard and expand drawer
        if (!root.appOnScreen && (swipeY <= -30 || (vy <= -280 && swipeY < -14))) {
          swipeArea.morphCancel()
          root.keyboardCall("hideKeyboard")
          root.expand()
          return
        }

        // Controlled slow swipe UP past -85 px and stopped/released slowly: open App Switcher
        if (root.appOnScreen && swipeY <= -85 && vy > -220) {
          var hadMorph = morphActive
          if (hadMorph) {
            morphActive = false
            swipeArea.morphDispatch('hl.plugin.hyprmorph.finish("card-only",' + swipeArea.morphCardArgs() + ')')
          }
          if (root.switcherRef && typeof root.switcherRef.commitOpen === "function") {
            root.switcherRef.commitOpen(0, hadMorph)
          } else {
            root.showRecents()
          }
          Qt.callLater(root.hapticTick)
          return
        }

        // Quick swipe UP from any app (including fullscreen): morph smoothly into Home
        if (swipeY <= -34 || (vy <= -280 && swipeY < -14)) {
          if (root.oskOpen) root.keyboardCall("hideKeyboard")
          if (morphActive) {
            morphActive = false
            Hyprland.dispatch('function() if hl.plugin and hl.plugin.hyprmorph then hl.plugin.hyprmorph.finish("home") else hl.dsp.focus({ workspace = "empty" }) end end')
          } else {
            root.goHome()
          }
          Qt.callLater(root.hapticTick)
        } else {
          swipeArea.morphCancel()
        }
      }
    }

    Timer {
      id: hold
      interval: 110
      onTriggered: {
        if (!swipe.active || swipe.recents || swipe.axis === "x" || root.opened || root.isQuickSettingsOpen()) return
        swipe.recents = true
        var hadMorph = swipe.morphActive
        if (hadMorph) {
          swipe.morphActive = false
          swipeArea.morphDispatch('hl.plugin.hyprmorph.finish("card-only",' + swipeArea.morphCardArgs() + ')')
        }
        if (root.switcherRef && typeof root.switcherRef.commitOpen === "function") {
          root.switcherRef.commitOpen(0, hadMorph)
        } else {
          root.showRecents()
        }
        Qt.callLater(root.hapticTick)
      }
    }
  }"""

    vanilla_home_pill = """component HomePill: Item {
    width: pillBar.width + 6
    height: pillBar.height + 6

    Rectangle {
      anchors.fill: parent
      radius: height / 2
      color: Qt.rgba(0, 0, 0, 0.22)
    }

    Rectangle {
      id: pillBar
      anchors.centerIn: parent
      width: 120
      height: 6
      radius: height / 2
      color: Qt.rgba(1, 1, 1, 0.9)
      border.width: 1
      border.color: Qt.rgba(0, 0, 0, 0.55)
    }
  }"""

    vanilla_home_strip_inner = """Item {
        anchors.fill: parent

        HomePill { anchors.centerIn: parent }

        // The whole strip: nothing of the app is under it, it is below
        // every key, and the side edges' back strips stop above it.
        HomeSwipe {
          anchors.fill: parent
          strip: root.oskOpen ? "keyboard" : "pill"
        }
      }"""

    for rel in LAUNCHER_PATHS:
        lp = rootfs / rel
        if not lp.is_file():
            continue
        t = lp.read_text(encoding="utf-8")
        if "andy-touch-gestures-v5" in t:
            continue
        orig = t

        # 0) Upgrade/repair v1 -> v2 (remove v1 GUI pill/strip modifications)
        t = t.replace(
            'Quickshell.execDetached(["sh", "-c", "command -v fbcli >/dev/null 2>&1 && exec fbcli -E button-pressed"])',
            'Quickshell.execDetached(["fbcli", "-E", "button-pressed"])',
        )
        if "id: pillRoot" in t:
            t = _replace_named_block(t, "component HomePill: Item {", vanilla_home_pill)
        if "pill: stripPill" in t:
            strip_idx0 = t.find('WlrLayershell.namespace: "omamobile-home-strip"')
            if strip_idx0 > 0:
                it0 = t.find("Item {\n        anchors.fill: parent\n\n        HomePill {", strip_idx0)
                if it0 > 0:
                    t = _replace_named_block(t, "Item {", vanilla_home_strip_inner, search_from=it0)
        if "id: fsPill" in t:
            fs_idx = t.find("  // andy-touch-gestures-v1: translucent fullscreen home bar")
            if fs_idx < 0:
                fs_idx = t.find("    PanelWindow {\n      id: fullscreenStrip")
            if fs_idx >= 0:
                v_idx = t.find("  Variants {", fs_idx) if "  Variants {" in t[fs_idx:fs_idx + 140] else t.rfind("  Variants {", 0, fs_idx)
                if v_idx >= 0:
                    v_end = _find_brace_block(t, t.find("{", v_idx))
                    if v_end > v_idx:
                        cut_start = fs_idx if fs_idx < v_idx else v_idx
                        t = t[:cut_start] + fullscreen_overlay_strip.lstrip("\n") + t[v_end:]

        # 1) Add SwitcherLink + BackLink + helpers
        link_anchor = "  Component.onCompleted: DrawerLink.publish(root)\n  Component.onDestruction: DrawerLink.withdraw(root)"
        if link_anchor in t and "id: switcherLink" not in t:
            t = t.replace(link_anchor, touch_links_snippet, 1)

        # 2) Upgrade dock DragHandler (inside omamobile-dock PanelWindow)
        dock_idx = t.find('WlrLayershell.namespace: "omamobile-dock"')
        if dock_idx > 0:
            t = _replace_named_block(t, "DragHandler {", touch_dock_drag, search_from=dock_idx)

        # 3) Add invisible fullscreen rescue touch strip right before `// ---------------------------------------------------------------- drawer`
        strip_idx = t.find('WlrLayershell.namespace: "omamobile-home-strip"')
        if strip_idx > 0:
            drawer_marker = "  // ---------------------------------------------------------------- drawer\n"
            if drawer_marker in t and 'omamobile-home-fullscreen' not in t:
                t = t.replace(drawer_marker, fullscreen_overlay_strip + "\n" + drawer_marker, 1)

        # 4) Replace HomeSwipe gesture logic ONLY (leave vanilla HomePill untouched)
        t = _replace_named_block(t, "component HomeSwipe: Item {", touch_home_swipe)

        if t != orig or "andy-touch-gestures-v1" in t or "andy-touch-gestures-v2" in t or "andy-touch-gestures-v3" in t or "andy-touch-gestures-v4" in t:
            if not t.startswith("// andy-touch-gestures-v5\n"):
                t = "// andy-touch-gestures-v5\n" + t
            _write_file(lp, t)
            changed = True
    return changed


def _patch_touch_switcher(rootfs: pathlib.Path) -> bool:
    """Upgrade Switcher.qml with true MRU, SwitcherLink, BackLink, velocity card swipe & bottom swipe-up Home (zero GUI edits)."""
    changed = False

    mru_and_link_block = """  // andy-touch-gestures-v1: True MRU + SwitcherLink + BackLink + 120Hz zero-jank slide (zero GUI edits)
  property var mruList: []
  property int mruRev: 0
  property double mruFreezeUntil: 0
  property int cycleIndex: 0
  property real progress: 0
  property real gestureBase: 0
  property bool gestureActive: false
  property bool warm: false
  property bool captureBlocked: false
  property real gestureSpeed: 0
  readonly property real travel: Math.max(1, overlay.height > 0 ? overlay.height : 1000)

  Timer { id: warmTimer; interval: 600; onTriggered: root.warm = false }
  Timer { id: captureUnblockTimer; interval: 420; onTriggered: root.captureBlocked = false }

  NumberAnimation {
    id: switcherSettle
    target: root
    property: "progress"
    easing.type: Easing.OutCubic
    onFinished: {
      if (!root.opened && !root.gestureActive) root.warm = false
    }
  }

  function settleTo(wantOpen, speed) {
    switcherSettle.stop()
    var target = wantOpen ? 1 : 0
    var dist = Math.abs(target - progress) * travel
    if (dist <= 1) {
      progress = target
      if (!wantOpen && !gestureActive) warm = false
      return
    }
    var spd = Math.abs(Number(speed) || 0)
    var ms = spd > 300 ? Math.round((dist / spd) * 1000) : (wantOpen ? 165 : 135)
    ms = Math.max(105, Math.min(wantOpen ? 190 : 155, ms))
    switcherSettle.from = progress
    switcherSettle.to = target
    switcherSettle.duration = ms
    switcherSettle.start()
  }

  function hapticTick() {
    Quickshell.execDetached(["fbcli", "-E", "button-pressed"])
  }

  function promoteToplevel(tl) {
    if (!tl || root.opened || root.gestureActive) return
    if (Date.now() < mruFreezeUntil) return
    var next = [tl]
    for (var i = 0; i < mruList.length; i++) {
      if (mruList[i] && mruList[i] !== tl) next.push(mruList[i])
    }
    mruList = next
    mruRev += 1
  }

  Connections {
    target: Hyprland
    function onActiveToplevelChanged() {
      var htl = Hyprland.activeToplevel
      if (htl && htl.wayland) root.promoteToplevel(htl.wayland)
    }
  }

  // Wake overlay's Wayland render loop before Switcher opens so frame 0 never waits ~100 ms on compositor.
  // Also block ScreencopyView captures while a window is being morphed so cards never capture shrunk geometry.
  function gesturePrepare() {
    if (opened) return false
    warm = true
    captureBlocked = true
    captureUnblockTimer.stop()
    warmTimer.restart()
    captureNudge += 1
    if (!gestureActive && progress <= 0.001) cards.centreOn(0)
    return true
  }

  function gestureBegin() {
    if (opened) return false
    switcherSettle.stop()
    warm = true
    warmTimer.restart()
    gestureActive = true
    gestureBase = progress > 0.01 ? progress : 0
    if (gestureBase <= 0.01) cards.centreOn(0)
    progress = Math.max(0.01, gestureBase)
    return true
  }

  function gestureMove(px) {
    if (!gestureActive) return
    progress = Math.max(0.01, Math.min(1, gestureBase + (Number(px) || 0) / travel))
  }

  function gestureEnd(speed) {
    if (!gestureActive) return false
    gestureActive = false
    gestureBase = 0
    var v = Number(speed) || 0
    var projected = progress + (-v / travel) * 0.14
    if (projected >= 0.22 || progress >= 0.18 || v <= -260) {
      gestureSpeed = v
      if (shell && typeof shell.summon === "function") shell.summon(pluginId, "{}")
      else open("{}")
      return true
    }
    settleTo(false, v)
    return false
  }

  function commitOpen(speed, fromMorph) {
    gestureActive = false
    captureBlocked = true
    captureUnblockTimer.restart()
    gestureSpeed = Number(speed) || 0
    if (fromMorph) {
      switcherSettle.stop()
      cards.centreOn(0)
      progress = 1
    }
    if (shell && typeof shell.summon === "function") shell.summon(pluginId, "{}")
    else open("{}")
    return true
  }

  function cancelGesture() {
    gestureActive = false
    captureUnblockTimer.restart()
    if (!opened) {
      warmTimer.stop()
      if (progress > 0.001) settleTo(false, 0)
      else warm = false
    }
  }

  // Horizontal bottom-bar quick app switch: direction = -1 (swipe right -> previous/older app),
  // direction = +1 (swipe left -> next/newer app). Freezes MRU order for 2.5s while chaining swipes.
  function cycleApp(direction) {
    var list = root.windows || []
    if (list.length === 0) return false
    var now = Date.now()
    var cur = -1
    var htl = Hyprland.activeToplevel
    var activeWayland = htl && htl.wayland ? htl.wayland : null
    if (activeWayland) cur = list.indexOf(activeWayland)
    if (cur < 0) {
      for (var i = 0; i < list.length; i++) {
        if (list[i] && list[i].activated) { cur = i; break }
      }
    }
    var targetIdx = 0
    if (cur < 0) {
      // Currently on Home Screen: jump straight back to most recently used app
      targetIdx = 0
    } else if (list.length === 1) {
      targetIdx = 0
    } else {
      var baseIdx = (now < mruFreezeUntil && cycleIndex >= 0 && cycleIndex < list.length) ? cycleIndex : cur
      var step = direction < 0 ? 1 : -1
      targetIdx = (baseIdx + step + list.length) % list.length
    }
    cycleIndex = targetIdx
    mruFreezeUntil = now + 2500
    var target = list[targetIdx]
    if (target && typeof target.activate === "function") {
      target.activate()
      return true
    }
    return false
  }

  Loader {
    source: Qt.resolvedUrl("../omamobile.back/BackLinkClient.qml")
    onLoaded: {
      item.name = "app switcher"
      item.handler = function() {
        if (!root.opened) return false
        if (root.actionsOpen && root.actionPage === "pick") { root.actionPage = "menu"; return true }
        if (root.actionsOpen) { root.closeActions(); return true }
        root.dismiss()
        return true
      }
      item.active = Qt.binding(function() { return root.opened })
    }
  }

  // Newest / most recently used first, matching standard mobile recents.
  readonly property var windows: {
    var _rev = mruRev
    var raw = ToplevelManager.toplevels.values.slice()
    raw.reverse()
    if (!mruList || mruList.length === 0) return raw
    var ordered = []
    for (var i = 0; i < mruList.length; i++) {
      if (raw.indexOf(mruList[i]) >= 0 && ordered.indexOf(mruList[i]) < 0) ordered.push(mruList[i])
    }
    for (var j = 0; j < raw.length; j++) {
      if (ordered.indexOf(raw[j]) < 0) ordered.push(raw[j])
    }
    return ordered
  }"""

    touch_card_drag = """DragHandler {
            id: drag
            target: null
            xAxis.enabled: false
            dragThreshold: 6
            property real lift: 0
            property var samples: []
            property real vy: 0
            onActiveTranslationChanged: {
              if (!active) return
              var ty = activeTranslation.y
              lift = ty < 0 ? ty : (ty / (1 + ty / 180))
              var now = Date.now()
              var s = []
              for (var i = 0; i < samples.length; i++) if (now - samples[i].t <= 160) s.push(samples[i])
              s.push({ t: now, y: ty })
              samples = s
              if (s.length >= 2) {
                var dt = s[s.length - 1].t - s[0].t
                if (dt >= 8) vy = (s[s.length - 1].y - s[0].y) / dt * 1000
              }
            }
            onActiveChanged: {
              if (active) { samples = []; vy = 0; springBack.stop(); return }
              var projectedLift = lift + vy * 0.14
              if (lift < -card.height * 0.22 || (lift < -Style.space(36) && projectedLift < -card.height * 0.26)) {
                root.hapticTick()
                closeOut.start()
              } else if (lift > Style.space(52) || (lift > Style.space(22) && vy > 480)) {
                springBack.start()
                root.switchTo(slot.modelData)
              } else {
                springBack.start()
              }
            }
          }"""

    band_swipe_addition = """      MouseArea { anchors.fill: parent }
      DragHandler {
        id: bandHomeSwipe
        target: null
        xAxis.enabled: false
        dragThreshold: 4
        property real dy: 0
        onActiveTranslationChanged: if (active) dy = activeTranslation.y
        onActiveChanged: {
          if (active) { dy = 0; return }
          if (dy <= -28) {
            root.hapticTick()
            root.goHome()
          }
          dy = 0
        }
      }"""

    vanilla_title_block = """        // The app's name, one line, centred over the card.
        Text {
          id: title
          objectName: "cardTitle"
          anchors.left: card.left
          anchors.right: card.right
          anchors.bottom: card.top
          anchors.bottomMargin: Style.space(8)
          opacity: card.opacity
          textFormat: Text.PlainText
          text: root.appName(slot.modelData)
          horizontalAlignment: Text.AlignHCenter
          maximumLineCount: 1
          wrapMode: Text.NoWrap
          elide: Text.ElideRight
          color: root.foreground
          font.family: Style.font.family
          font.pixelSize: Style.font.body
        }"""

    vanilla_action_chrome = """    Item {
      id: actionBand
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.bottom: parent.bottom
      height: actionRow.height + Style.space(28) * 2
      z: 1

      MouseArea { anchors.fill: parent }
      DragHandler {
        id: bandHomeSwipe
        target: null
        xAxis.enabled: false
        dragThreshold: 4
        property real dy: 0
        onActiveTranslationChanged: if (active) dy = activeTranslation.y
        onActiveChanged: {
          if (active) { dy = 0; return }
          if (dy <= -28) {
            root.hapticTick()
            root.goHome()
          }
          dy = 0
        }
      }
    }

    Row {
      id: actionRow
      z: 2
      anchors.horizontalCenter: parent.horizontalCenter
      anchors.bottom: parent.bottom
      anchors.bottomMargin: Style.space(28)
      spacing: Style.space(40)

      Repeater {
        model: [
          { label: "Clear all", action: "clear" },
          { label: "Home", action: "home" }
        ]

        delegate: BorderSurface {
          id: bottomButton
          required property var modelData
          readonly property bool danger: modelData.action === "clear"
          readonly property bool armed: danger && root.confirmClear
          readonly property color base: armed ? Commons.Color.urgent
            : danger ? Qt.tint(Commons.Color.background, Util.alpha(Commons.Color.urgent, 0.18))
            : Commons.Color.background
          visible: !danger || root.windows.length > 0
          width: Math.max(root.touch * 2.6, label.implicitWidth + Style.space(32))
          height: root.touch
          radius: Style.cornerRadius
          color: tap.pressed ? Qt.tint(base, Style.pressedFillFor(root.foreground, Commons.Color.accent)) : base

          Text {
            id: label
            anchors.centerIn: parent
            textFormat: Text.PlainText
            text: !bottomButton.armed ? bottomButton.modelData.label
              : root.windows.length === 1 ? "Close 1 app?" : "Close " + root.windows.length + " apps?"
            color: bottomButton.armed ? Commons.Color.background
              : bottomButton.danger ? Commons.Color.urgent : root.foreground
            font.family: Style.font.family
            font.pixelSize: Style.font.body
            font.bold: bottomButton.armed
          }

          TapHandler {
            id: tap
            gesturePolicy: TapHandler.ReleaseWithinBounds
            onTapped: bottomButton.modelData.action === "home" ? root.goHome() : root.clearAll()
          }
        }
      }
    }"""

    for rel in SWITCHER_PATHS:
        sp = rootfs / rel
        if not sp.is_file():
            continue
        t = sp.read_text(encoding="utf-8")
        if "andy-touch-gestures-v5" in t:
            continue
        orig = t

        # 0) Upgrade/repair v1/v2 -> v3 (strip v1 GUI chrome/scale/title edits and upgrade MRU/interruptibility block)
        mru_tag_idx = t.find(": True MRU")
        v1_mru_idx = t.rfind("\n", 0, mru_tag_idx) + 1 if mru_tag_idx >= 0 else -1
        if v1_mru_idx >= 0 and t[v1_mru_idx:mru_tag_idx].lstrip().startswith("// andy-"):
            win_idx = t.find("  readonly property var windows: {", v1_mru_idx)
            if win_idx > v1_mru_idx:
                win_end = _find_brace_block(t, t.find("{", win_idx))
                if win_end > win_idx:
                    t = t[:v1_mru_idx] + mru_and_link_block + t[win_end:]
        t = t.replace(
            "      readonly property bool shown: root.opened || root.gestureActive || root.reveal > 0.005\n"
            "      y: shown ? 0 : parent.height + 4\n"
            "      enabled: root.opened",
            "      y: root.progress > 0.001 ? Math.round((1 - root.progress) * parent.height) : parent.height + 4\n"
            "      enabled: root.opened",
            1,
        )
        t = t.replace(
            "      color: Commons.Color.menu.background\n      opacity: 0.90 * root.reveal",
            "      color: Commons.Color.menu.background\n      opacity: 0.94",
            1,
        )
        t = t.replace(
            "    // Tapping empty space in App Switcher goes Home.\n    MouseArea {\n      anchors.fill: parent\n      onClicked: { root.hapticTick(); root.goHome() }\n    }",
            "    // Tapping empty space goes back to whatever was on screen.\n    MouseArea {\n      anchors.fill: parent\n      onClicked: root.dismiss()\n    }",
            1,
        )
        t = t.replace(
            "      boundsBehavior: Flickable.DragAndOvershootBounds\n"
            "      highlightMoveDuration: 150\n"
            "      scale: 0.90 + 0.10 * root.reveal\n"
            "      opacity: Math.min(1, root.reveal * 1.35)\n"
            "      transform: Translate { y: Math.round((1 - root.reveal) * 56) }",
            "      boundsBehavior: Flickable.DragAndOvershootBounds\n      highlightMoveDuration: 100",
            1,
        )
        t = t.replace(
            "        width: cards.cardWidth\n"
            "        height: cards.height\n"
            "        readonly property real viewCenter: cards.contentX + cards.width / 2\n"
            "        readonly property real itemCenter: slot.x + slot.width / 2\n"
            "        readonly property real centerDist: Math.min(1.5, Math.abs(itemCenter - viewCenter) / Math.max(1, cards.cardWidth + cards.spacing))\n"
            "        scale: Math.max(0.88, 1.0 - centerDist * 0.09)\n"
            "        opacity: Math.max(0.62, 1.0 - centerDist * 0.22)",
            "        width: cards.cardWidth\n        height: cards.height",
            1,
        )
        if "id: titleLbl" in t:
            row_idx = t.find("        // App icon + name centred over the card")
            if row_idx < 0:
                row_idx = t.find("        Row {\n          id: title")
            if row_idx >= 0:
                r_end = _find_brace_block(t, t.find("{", row_idx))
                if r_end > row_idx:
                    t = t[:row_idx] + vanilla_title_block + t[r_end:]
        if "id: topClearPill" in t and "id: switcherHomeBar" in t:
            cp_idx = t.find("    // Sleek top-right Clear all pill")
            if cp_idx < 0:
                cp_idx = t.find("    BorderSurface {\n      id: topClearPill")
            hb_idx = t.find("    Item {\n      id: switcherHomeBar", cp_idx)
            if cp_idx >= 0 and hb_idx > cp_idx:
                hb_end = _find_brace_block(t, t.find("{", hb_idx))
                if hb_end > cp_idx:
                    t = t[:cp_idx] + vanilla_action_chrome + t[hb_end:]

        # 1) Import SwitcherLink.js
        if 'import "SwitcherLink.js" as SwitcherLink' not in t and 'import "SwitcherModel.js" as SwitcherModel' in t:
            t = t.replace(
                'import "SwitcherModel.js" as SwitcherModel',
                'import "SwitcherModel.js" as SwitcherModel\nimport "SwitcherLink.js" as SwitcherLink',
                1,
            )

        # 2) Upgrade `readonly property var windows: { ... }` with true MRU + SwitcherLink + BackLink
        win_anchor = "  readonly property var windows: {\n    var list = ToplevelManager.toplevels.values.slice()\n    list.reverse()\n    return list\n  }"
        if win_anchor in t:
            t = t.replace(win_anchor, mru_and_link_block, 1)

        # 3) Publish SwitcherLink on Component.onCompleted / Destruction + smooth 120Hz open()/close()
        if "Component.onCompleted: syncWindowModel()" in t:
            t = t.replace(
                "Component.onCompleted: syncWindowModel()",
                "Component.onCompleted: { syncWindowModel(); SwitcherLink.publish(root) }\n  Component.onDestruction: SwitcherLink.withdraw(root)",
                1,
            )

        old_lifecycle = """  function open(payloadJson) {
    opened = true
    confirmClear = false
  }
  function close() {
    opened = false
    confirmClear = false
    closeActions()
  }"""
        new_lifecycle = """  function open(payloadJson) {
    confirmClear = false
    warm = true
    captureNudge += 1
    if (!gestureActive && progress <= 0.001) cards.centreOn(0)
    opened = true
    settleTo(true, gestureSpeed)
    gestureSpeed = 0
  }
  function close() {
    opened = false
    gestureActive = false
    confirmClear = false
    closeActions()
    settleTo(false, gestureSpeed)
    gestureSpeed = 0
  }"""
        if old_lifecycle in t:
            t = t.replace(old_lifecycle, new_lifecycle, 1)
        elif "  function open(payloadJson) {\n    confirmClear = false\n    if (!gestureActive && progress <= 0.001) cards.centreOn(0)\n" in t:
            t = t.replace(
                "  function open(payloadJson) {\n    confirmClear = false\n    if (!gestureActive && progress <= 0.001) cards.centreOn(0)\n",
                "  function open(payloadJson) {\n    confirmClear = false\n    warm = true\n    captureNudge += 1\n    if (!gestureActive && progress <= 0.001) cards.centreOn(0)\n",
                1,
            )

        # 3b) Keep overlay Wayland render loop ticking at 120 Hz during pre-warm/slide + smooth y slide (zero GUI edits).
        # Never expand the overlay input mask during an interactive gesture (dock swipe UP lives on Bottom layer;
        # expanding Overlay mask mid-drag cancels the active touch on the dock).
        t = t.replace(
            "    mask: Region { item: (root.opened || root.gestureActive) ? switcherSheet : null }",
            "    mask: Region { item: root.opened ? switcherSheet : null }",
            1,
        )
        t = t.replace(
            "    Connections {\n      target: root\n      function onOpenedChanged() { if (root.opened) cards.centreOn(0) }\n    }",
            "    FrameAnimation {\n      id: switcherTicker\n      running: root.warm || root.gestureActive || switcherSettle.running\n    }\n\n"
            "    Connections {\n      target: root\n      function onOpenedChanged() { if (root.opened && !root.gestureActive && root.progress <= 0.001) cards.centreOn(0) }\n    }",
            1,
        )
        t = t.replace(
            "      y: root.opened ? 0 : parent.height + 4",
            "      y: root.progress > 0.001 ? Math.round((1 - root.progress) * parent.height) : parent.height + 4",
            1,
        )

        # 3c) Upgrade legacy synchronous frame-0 capture storm in switcherOpenConn if present on already-patched rootfs
        old_open_conn = """          Connections {
            id: switcherOpenConn
            target: root
            function onClosingAllChanged() {
              if (root.closingAll) card.releaseAll()
            }
            function onOpenedChanged() {
              if (root.opened && !root.closingAll && !card.closing) {
                if (!card.hasAnyPreview || Math.abs(slot.index - cards.currentIndex) <= 1) {
                  card.requestFreshCapture(false)
                }
              }
            }
          }"""
        new_open_conn = """          Timer {
            id: openRefresh
            interval: card.hasAnyPreview ? 480 : (200 + Math.min(slot.index, 4) * 50)
            onTriggered: {
              if (root.opened && !root.closingAll && !card.closing) {
                if (root.captureBlocked) openRefresh.restart()
                else card.requestFreshCapture(false)
              }
            }
          }

          Connections {
            id: switcherOpenConn
            target: root
            function onClosingAllChanged() {
              if (root.closingAll) { openRefresh.stop(); card.releaseAll() }
            }
            function onOpenedChanged() {
              if (!root.opened) { openRefresh.stop(); return }
              if (!root.closingAll && !card.closing) {
                if (!card.hasAnyPreview || slot.index === cards.currentIndex) {
                  openRefresh.restart()
                }
              }
            }
          }"""
        if old_open_conn in t:
            t = t.replace(old_open_conn, new_open_conn, 1)
        if "if (root.captureBlocked)" not in t:
            t = t.replace(
                "          function requestFreshCapture(isRetry) {\n"
                "            if (root.closingAll || card.closing || !slot.modelData) return\n",
                "          function requestFreshCapture(isRetry) {\n"
                "            if (root.closingAll || card.closing || !slot.modelData) return\n"
                "            if (root.captureBlocked) {\n"
                "              if (root.opened) openRefresh.restart()\n"
                "              return\n"
                "            }\n",
                1,
            )
            t = t.replace(
                "          Timer {\n"
                "            id: openRefresh\n"
                "            interval: card.hasAnyPreview ? 240 : (170 + Math.min(slot.index, 4) * 50)\n"
                "            onTriggered: {\n"
                "              if (root.opened && !root.closingAll && !card.closing) {\n"
                "                card.requestFreshCapture(false)\n"
                "              }\n"
                "            }\n"
                "          }",
                "          Timer {\n"
                "            id: openRefresh\n"
                "            interval: card.hasAnyPreview ? 480 : (200 + Math.min(slot.index, 4) * 50)\n"
                "            onTriggered: {\n"
                "              if (root.opened && !root.closingAll && !card.closing) {\n"
                "                if (root.captureBlocked) openRefresh.restart()\n"
                "                else card.requestFreshCapture(false)\n"
                "              }\n"
                "            }\n"
                "          }",
                1,
            )

        # 4) Cards ListView: elastic overshoot bounds ONLY (leave all card visuals/titles/chrome vanilla)
        t = t.replace(
            "      boundsBehavior: Flickable.StopAtBounds",
            "      boundsBehavior: Flickable.DragAndOvershootBounds",
            1,
        )

        # 5) Velocity-aware swipe-up kill + swipe-down return on card DragHandler
        drag_idx = t.find("          DragHandler {\n            id: drag")
        if drag_idx > 0:
            t = _replace_named_block(t, "DragHandler {", touch_card_drag, search_from=drag_idx)

        # 6) Add invisible swipe-up-to-Home gesture inside vanilla actionBand (keeping vanilla Clear all + Home buttons untouched)
        ab_idx = t.find("    Item {\n      id: actionBand")
        if ab_idx > 0:
            ab_end = _find_brace_block(t, t.find("{", ab_idx))
            if ab_end > ab_idx:
                ab_slice = t[ab_idx:ab_end]
                if "      MouseArea { anchors.fill: parent }" in ab_slice and "bandHomeSwipe" not in ab_slice:
                    t = t[:ab_idx] + ab_slice.replace("      MouseArea { anchors.fill: parent }", band_swipe_addition, 1) + t[ab_end:]

        if t != orig or "andy-touch-gestures-v1" in t or "andy-touch-gestures-v2" in t or "andy-touch-gestures-v3" in t or "andy-touch-gestures-v4" in t:
            if not t.startswith("// andy-touch-gestures-v5\n"):
                t = "// andy-touch-gestures-v5\n" + t
            _write_file(sp, t)
            changed = True
    return changed


def _patch_touch_back(rootfs: pathlib.Path) -> bool:
    """Upgrade Back.qml + BackModel.js: wider 18px edge, 44px threshold, velocity flick, fullscreen active (zero GUI edits)."""
    changed = False
    for rel in BACK_MODEL_PATHS:
        bp = rootfs / rel
        if not bp.is_file():
            continue
        t = bp.read_text(encoding="utf-8")
        if "andy-touch-gestures-v1" in t:
            continue
        orig = t
        t = t.replace("var THRESHOLD = 56", "// andy-touch-gestures-v1\nvar THRESHOLD = 44\nvar FLICK_MIN = 24\nvar FLICK_VELOCITY = 380", 1)
        old_fires = """function fires(inward, across, threshold) {
  var t = threshold > 0 ? threshold : THRESHOLD
  var i = Number(inward) || 0
  return i >= t && Math.abs(Number(across) || 0) < i
}"""
        new_fires = """function fires(inward, across, threshold, velocity) {
  var t = threshold > 0 ? threshold : THRESHOLD
  var i = Number(inward) || 0
  var v = Number(velocity) || 0
  var a = Math.abs(Number(across) || 0)
  return (i >= t || (i >= FLICK_MIN && v >= FLICK_VELOCITY)) && a < i * 1.15
}"""
        if old_fires in t:
            t = t.replace(old_fires, new_fires, 1)
        if t != orig:
            _write_file(bp, t)
            changed = True

    touch_back_drag = """DragHandler {
          id: swipe
          target: null
          dragThreshold: 4
          property var samples: []
          property real vx: 0
          property real lastInward: 0
          property real lastAcross: 0
          readonly property real inward: active ? BackModel.inwardFor(win.rightEdge, activeTranslation.x) : 0
          readonly property real across: active ? activeTranslation.y : 0
          readonly property real progress: BackModel.progress(inward, BackModel.THRESHOLD)
          readonly property bool armed: BackModel.fires(inward, across, BackModel.THRESHOLD, vx)
          property real atY: 0
          property bool wasArmed: false
          onActiveTranslationChanged: {
            if (!active) return
            var now = Date.now()
            var inv = BackModel.inwardFor(win.rightEdge, activeTranslation.x)
            lastInward = inv
            lastAcross = activeTranslation.y
            var s = []
            for (var i = 0; i < samples.length; i++) if (now - samples[i].t <= 140) s.push(samples[i])
            s.push({ t: now, x: inv })
            samples = s
            if (s.length >= 2) {
              var dt = s[s.length - 1].t - s[0].t
              if (dt >= 8) vx = (s[s.length - 1].x - s[0].x) / dt * 1000
            }
          }
          onCentroidChanged: if (active) atY = centroid.position.y
          property bool feedbackSent: false
          onArmedChanged: {
            if (!active) return
            wasArmed = armed
            if (armed && !feedbackSent) {
              feedbackSent = true
              root.haptic()
            }
          }
          onActiveChanged: {
            if (active) { atY = centroid.position.y; samples = []; vx = 0; lastInward = 0; lastAcross = 0; wasArmed = false; feedbackSent = false; return }
            var fireNow = wasArmed || BackModel.fires(lastInward, lastAcross, BackModel.THRESHOLD, vx)
            console.log("omamobile-back: swipe", win.rightEdge ? "right" : "left", fireNow ? "back" : "")
            if (fireNow) {
              if (!feedbackSent) root.haptic()
              root.back()
            }
          }
        }"""

    vanilla_back_arrow = """Rectangle {
        id: arrow
        readonly property real shown: swipe.progress
        visible: swipe.active && shown > 0
        width: root.arrowSize
        height: root.arrowSize
        radius: width / 2
        x: win.rightEdge ? parent.width - shown * (width + 12) : -width + shown * (width + 12)
        y: Math.max(0, Math.min(parent.height - height, swipe.atY - height / 2))
        opacity: 0.4 + 0.55 * shown
        color: swipe.armed ? Commons.Color.accent : Commons.Color.bar.background
        border.width: 1
        border.color: Qt.rgba(Commons.Color.bar.text.r, Commons.Color.bar.text.g, Commons.Color.bar.text.b, 0.3)

        Text {
          anchors.centerIn: parent
          textFormat: Text.PlainText
          // nf-md-chevron_left / chevron_right: pointing back at the edge
          text: String.fromCodePoint(win.rightEdge ? 0xF0142 : 0xF0141)
          color: swipe.armed ? Commons.Color.background : Commons.Color.bar.text
          font.family: Style.font.family
          font.pixelSize: Math.round(root.arrowSize * 0.6)
        }
      }"""

    for rel in BACK_PATHS:
        bp = rootfs / rel
        if not bp.is_file():
            continue
        t = bp.read_text(encoding="utf-8")
        if "andy-touch-gestures-v2" in t:
            continue
        orig = t
        if "elastic edge pill" in t:
            t = _replace_named_block(t, "Rectangle {\n        id: arrow", vanilla_back_arrow)
        t = t.replace("readonly property int edge: 14", "readonly property int edge: 18", 1)
        # Keep edge back strips active in fullscreen too so fullscreen apps never trap the user
        t = t.replace("    visible: !root.fullscreenOnScreen\n", "    visible: true\n", 1)
        t = _replace_named_block(t, "DragHandler {", touch_back_drag)
        if t != orig or "andy-touch-gestures-v1" in t:
            t = "// andy-touch-gestures-v2\n" + t
            _write_file(bp, t)
            changed = True
    return changed


def _patch_touch_bar_and_quicksettings(rootfs: pathlib.Path) -> bool:
    """Upgrade Bar.qml + QuickSettings.qml with split top-bar 1:1 pull-down, ShadeLink, BackLink & spring-back."""
    changed = False

    # 1) QuickSettings.qml
    qs_shade_link_block = """  // andy-touch-gestures-v3: ShadeLink + BackLink + interruptible 1:1 pull-down with projected velocity
  property bool pullActive: false
  property real pullProgress: 0
  property real pullBase: 0

  function beginPull(wantExpanded) {
    if (opened) return false
    wifiPicker.close()
    bluetoothPanelItem.close()
    recordPanelItem.close()
    if (editing) finishEditing()
    expanded = !!wantExpanded
    pullBase = reveal > 0.02 ? reveal : 0
    pullActive = true
    pullProgress = Math.max(0.02, pullBase)
    return true
  }

  function updatePull(p) {
    if (!pullActive) return
    pullProgress = Math.max(0.01, Math.min(1, pullBase + (Number(p) || 0)))
  }

  function endPull(speed) {
    if (!pullActive) return false
    var p = pullProgress
    var v = Number(speed) || 0
    var projected = p + (v / 1000) * 0.14
    if (projected >= 0.24 || p >= 0.16) {
      var payload = JSON.stringify({ expanded: expanded })
      if (shell && typeof shell.summon === "function") shell.summon(pluginId, payload)
      else open(payload)
      pullActive = false
      pullBase = 0
      return true
    }
    pullActive = false
    pullBase = 0
    pullProgress = 0
    return false
  }

  Loader {
    source: Qt.resolvedUrl("../omamobile.back/BackLinkClient.qml")
    onLoaded: {
      item.name = "quick settings"
      item.handler = function() {
        if (wifiPicker.opened) { root.backToSheet(wifiPicker); return true }
        if (bluetoothPanelItem.opened) { root.backToSheet(bluetoothPanelItem); return true }
        if (recordPanelItem.opened) { root.backToSheet(recordPanelItem); return true }
        if (!root.opened) return false
        if (root.editing) { root.finishEditing(); return true }
        root.dismiss()
        return true
      }
      item.active = Qt.binding(function() {
        return root.opened || wifiPicker.opened || bluetoothPanelItem.opened || recordPanelItem.opened
      })
    }
  }

  Component.onCompleted: { refreshProbe(); ShadeLink.publish(root) }
  Component.onDestruction: ShadeLink.withdraw(root)"""

    qs_drag_area = """MouseArea {
        id: drag
        anchors.fill: parent
        property real startY: 0
        property real lastY: 0
        property double lastT: 0
        property real vy: 0
        property bool dragging: false
        property real offset: 0
        Behavior on offset {
          enabled: !drag.dragging
          NumberAnimation { duration: 180; easing.type: Easing.OutCubic }
        }
        function beginDrag(y) {
          startY = y; lastY = y; lastT = Date.now(); vy = 0; dragging = true; offset = 0
        }
        function moveDrag(y, allowExpand) {
          var now = Date.now()
          if (now > lastT) vy = (y - lastY) * 1000 / (now - lastT)
          lastY = y; lastT = now
          offset = Math.min(0, y - startY)
          if (allowExpand && y - startY > Style.space(40) && !root.expanded) root.expanded = true
        }
        function endDrag(threshold) {
          dragging = false
          var th = threshold || Style.space(48)
          var projected = offset + vy * 0.14
          if (offset < -th || (offset < -Style.space(14) && projected < -th * 1.15)) root.dismiss()
          offset = 0
          vy = 0
        }
        function cancelDrag() { dragging = false; offset = 0; vy = 0 }
        onPressed: function(mouse) { beginDrag(mouse.y) }
        onPositionChanged: function(mouse) { moveDrag(mouse.y, true) }
        onReleased: endDrag(Style.space(52))
        onCanceled: cancelDrag()
      }"""

    qs_scrim_area = """MouseArea {
      // andy-bottom-swipe-dismiss
      anchors.fill: parent
      property real startY: 0
      onPressed: function(mouse) { startY = mouse.y; drag.beginDrag(mouse.y) }
      onPositionChanged: function(mouse) { drag.moveDrag(mouse.y, false) }
      onReleased: function(mouse) {
        var moved = Math.abs(mouse.y - startY)
        if (moved < Style.space(12)) { drag.cancelDrag(); root.dismiss() }
        else drag.endDrag(Style.space(34))
      }
      onCanceled: drag.cancelDrag()
    }"""

    qs_shade_area = """MouseArea {
        anchors.fill: parent
        onPressed: function(mouse) { drag.beginDrag(mouse.y) }
        onPositionChanged: function(mouse) { drag.moveDrag(mouse.y, false) }
        onReleased: drag.endDrag(Style.space(34))
        onCanceled: drag.cancelDrag()
      }"""

    qs_bottom_pill_mouse = """MouseArea {
        anchors.fill: parent
        onPressed: function(mouse) { drag.beginDrag(mouse.y) }
        onPositionChanged: function(mouse) { drag.moveDrag(mouse.y, false) }
        onReleased: drag.endDrag(Style.space(26))
        onCanceled: drag.cancelDrag()
      }"""

    qs_handle_mouse = """MouseArea {
          objectName: "handle"
          anchors.horizontalCenter: parent.horizontalCenter
          anchors.verticalCenter: parent.verticalCenter
          width: Math.max(96, Style.space(120))
          height: Math.max(44, parent.height)
          cursorShape: Qt.PointingHandCursor
          property real sy: 0
          property bool swiped: false
          onPressed: function(m) { sy = m.y; swiped = false; drag.beginDrag(m.y) }
          onPositionChanged: function(m) {
            var dy = m.y - sy
            if (dy > Style.space(28) && !root.expanded) { swiped = true; root.expanded = true }
            else if (dy < -Style.space(10)) { swiped = true; drag.moveDrag(m.y, false) }
          }
          onReleased: function(m) {
            var dy = m.y - sy
            if (!swiped && Math.abs(dy) < Style.space(12)) {
              drag.cancelDrag()
              root.expanded = !root.expanded
              return
            }
            if (drag.vy < -360 && dy < -Style.space(20)) {
              drag.cancelDrag()
              root.dismiss()
            } else if (dy < -Style.space(34) && root.expanded) {
              drag.cancelDrag()
              root.expanded = false
            } else {
              drag.endDrag(Style.space(42))
            }
          }
          onCanceled: drag.cancelDrag()
        }"""

    for rel in QUICKSETTINGS_PATHS:
        qsp = rootfs / rel
        if not qsp.is_file():
            continue
        t = qsp.read_text(encoding="utf-8")
        if "andy-touch-gestures-v4" in t and (
            "      visible: root.opened || root.pullActive || root.reveal > 0\n"
            "      visible: root.opened || root.pullActive || root.reveal > 0\n"
        ) not in t:
            continue
        orig = t

        # Upgrade any prior ShadeLink + BackLink block in-place regardless of marker prefix
        shade_tag_idx = t.find(": ShadeLink + BackLink")
        if shade_tag_idx >= 0:
            v1_s = t.rfind("\n", 0, shade_tag_idx) + 1
            v1_e = t.find("  Component.onDestruction: ShadeLink.withdraw(root)", v1_s)
            if v1_s >= 0 and v1_e > v1_s and t[v1_s:shade_tag_idx].lstrip().startswith("// andy-"):
                v1_end = v1_e + len("  Component.onDestruction: ShadeLink.withdraw(root)")
                t = t[:v1_s] + qs_shade_link_block + t[v1_end:]

        if 'import "ShadeLink.js" as ShadeLink' not in t and 'import "WifiModel.js" as WifiModel' in t:
            t = t.replace(
                'import "WifiModel.js" as WifiModel',
                'import "WifiModel.js" as WifiModel\nimport "ShadeLink.js" as ShadeLink',
                1,
            )

        if "  Component.onCompleted: refreshProbe()" in t:
            t = t.replace("  Component.onCompleted: refreshProbe()", qs_shade_link_block, 1)

        t = t.replace(
            "  property real reveal: opened ? 1 : 0\n  Behavior on reveal { NumberAnimation { id: revealAnimation; duration: 220; easing.type: Easing.OutCubic } }",
            "  property real reveal: pullActive ? pullProgress : (opened ? 1 : 0)\n"
            "  Behavior on reveal { enabled: !root.pullActive; NumberAnimation { id: revealAnimation; duration: 200; easing.type: Easing.OutCubic } }\n"
            "  FrameAnimation { id: pullTicker; running: root.pullActive; onTriggered: {} }",
            1,
        )
        if "id: pullTicker" not in t:
            t = t.replace(
                "  Behavior on reveal { enabled: !root.pullActive; NumberAnimation { id: revealAnimation; duration: 200; easing.type: Easing.OutCubic } }",
                "  Behavior on reveal { enabled: !root.pullActive; NumberAnimation { id: revealAnimation; duration: 200; easing.type: Easing.OutCubic } }\n"
                "  FrameAnimation { id: pullTicker; running: root.pullActive; onTriggered: {} }",
                1,
            )
        # Keep the overlay PanelWindow resident with empty input mask when closed
        # (same pattern as Launcher.qml / Switcher.qml) so 1:1 pull-down from
        # Home or Bar never maps a fresh Overlay surface mid-drag (which cancels touch).
        if "id: qsMaskTarget" not in t:
            t = t.replace(
                "    visible: root.opened || root.reveal > 0\n",
                "    visible: true\n"
                "    mask: Region { item: root.opened ? qsMaskTarget : null }\n"
                "    Item { id: qsMaskTarget; anchors.fill: parent }\n",
                1,
            )
        else:
            t = t.replace(
                "    visible: root.opened || root.pullActive || root.reveal > 0\n"
                "    mask: Region { item: root.opened ? qsMaskTarget : null }",
                "    visible: true\n"
                "    mask: Region { item: root.opened ? qsMaskTarget : null }",
                1,
            )
        # Hide scrim/sheet/shade when fully closed so zero pixels draw while resident.
        t = t.replace(
            "    Rectangle {\n      anchors.fill: parent\n      color: Commons.Color.menu.scrim\n      opacity: root.reveal\n    }",
            "    Rectangle {\n      visible: root.opened || root.pullActive || root.reveal > 0\n      anchors.fill: parent\n      color: Commons.Color.menu.scrim\n      opacity: root.reveal\n    }",
            1,
        )
        # Deduplicate any repeated sheet visibility line left by an earlier marker rename
        while (
            "      visible: root.opened || root.pullActive || root.reveal > 0\n"
            "      visible: root.opened || root.pullActive || root.reveal > 0\n"
        ) in t:
            t = t.replace(
                "      visible: root.opened || root.pullActive || root.reveal > 0\n"
                "      visible: root.opened || root.pullActive || root.reveal > 0\n",
                "      visible: root.opened || root.pullActive || root.reveal > 0\n",
            )
        if '    BorderSurface {\n      id: sheet\n      objectName: "sheet"\n      visible:' not in t:
            t = t.replace(
                '    BorderSurface {\n      id: sheet\n      objectName: "sheet"\n',
                '    BorderSurface {\n      id: sheet\n      objectName: "sheet"\n      visible: root.opened || root.pullActive || root.reveal > 0\n',
                1,
            )
        t = _replace_named_block(t, "MouseArea {\n        id: drag", qs_drag_area)
        scrim_idx = t.find("// andy-bottom-swipe-dismiss")
        if scrim_idx > 0:
            ma_start = t.rfind("MouseArea {", 0, scrim_idx)
            if ma_start > 0:
                t = _replace_named_block(t, "MouseArea {", qs_scrim_area, search_from=ma_start)
        shade_idx = t.find('objectName: "shade"')
        if shade_idx > 0:
            t = _replace_named_block(t, "MouseArea {", qs_shade_area, search_from=shade_idx)
        strip_idx = t.find("id: bottomDismissStrip")
        if strip_idx > 0:
            t = _replace_named_block(t, "MouseArea {", qs_bottom_pill_mouse, search_from=strip_idx)
        handle_idx = t.find('objectName: "handle"')
        if handle_idx > 0:
            hma_start = t.rfind("MouseArea {", 0, handle_idx)
            if hma_start > 0:
                t = _replace_named_block(t, "MouseArea {", qs_handle_mouse, search_from=hma_start)

        if t != orig or "andy-touch-gestures-v1" in t or "andy-touch-gestures-v3" in t:
            if not t.startswith("// andy-touch-gestures-v4\n"):
                t = "// andy-touch-gestures-v4\n" + t
            _write_file(qsp, t)
            changed = True

    # 2) Bar.qml: Split top-bar (right 42% Control Center expanded, left 58% Notification Shade) + 1:1 finger tracking + fullscreen top pull-down strip!
    bar_fs_state = """  property int hyprRevision: 0
  readonly property bool fullscreenOnScreen: {
    var _rev = hyprRevision
    var ws = Hyprland.focusedWorkspace
    if (!ws) return false
    var wins = ws.toplevels ? ws.toplevels.values : []
    for (var i = 0; i < wins.length; i++) {
      var ipc = wins[i].lastIpcObject || ({})
      if ((Number(ipc.fullscreen) & 2) !== 0) return true
    }
    return false
  }
  Connections {
    target: Hyprland
    ignoreUnknownSignals: true
    function onRawEvent(event) {
      switch (event.name) {
      case "fullscreen": case "openwindow": case "closewindow": case "activewindowv2": case "workspacev2":
        fsRefresh.restart()
      }
    }
  }
  Timer { id: fsRefresh; interval: 100; onTriggered: { Hyprland.refreshToplevels(); fsSettle.restart() } }
  Timer { id: fsSettle; interval: 250; onTriggered: root.hyprRevision++ }"""

    bar_fs_strip = """
  // Invisible top pull-down strip over fullscreen windows (TOUCH-PLAN 3.7, zero visual chrome).
  Variants {
    model: Quickshell.screens

    PanelWindow {
      id: fullscreenBarStrip
      required property var modelData
      screen: modelData

      visible: root.fullscreenOnScreen
      anchors { top: true; left: true; right: true }
      implicitHeight: Math.max(20, Style.space(22))
      exclusionMode: ExclusionMode.Ignore
      color: "transparent"
      WlrLayershell.namespace: "omamobile-bar-fullscreen"
      WlrLayershell.layer: WlrLayer.Overlay
      WlrLayershell.keyboardFocus: WlrKeyboardFocus.None

      MouseArea {
        anchors.fill: parent
        property real pressX: 0
        property real pressY: 0
        property real lastY: 0
        property double lastT: 0
        property real vy: 0
        property bool pulled: false
        property bool linked: false
        readonly property real pullThreshold: Style.space(10)

        onPressed: function(mouse) {
          pressX = mouse.x; pressY = mouse.y; lastY = mouse.y; lastT = Date.now()
          vy = 0; pulled = false; linked = false
        }
        onPositionChanged: function(mouse) {
          var dy = mouse.y - pressY
          var now = Date.now()
          if (now > lastT) vy = (mouse.y - lastY) * 1000 / (now - lastT)
          lastY = mouse.y; lastT = now
          if (!pulled && dy > pullThreshold) {
            pulled = true
            var wantCC = root.isControlCenterZone(pressX, width)
            if (root.shadeRef && typeof root.shadeRef.beginPull === "function")
              linked = root.shadeRef.beginPull(wantCC) === true
            if (!linked) root.openQuickSettings(wantCC)
          }
          if (linked && root.shadeRef && typeof root.shadeRef.updatePull === "function") {
            var span = Math.max(240, (fullscreenBarStrip.screen ? fullscreenBarStrip.screen.height : 900) * 0.40)
            root.shadeRef.updatePull(Math.max(0, dy) / span)
          }
        }
        onReleased: {
          if (linked && root.shadeRef && typeof root.shadeRef.endPull === "function")
            root.shadeRef.endPull(vy)
          linked = false
        }
        onCanceled: {
          if (linked && root.shadeRef && typeof root.shadeRef.endPull === "function")
            root.shadeRef.endPull(0)
          linked = false
        }
      }
    }
  }
"""
    bar_helpers = """  // andy-touch-gestures-v1: Split top bar + 1:1 interactive pull-down via ShadeLink
  Loader {
    id: shadeLink
    source: Qt.resolvedUrl("../omamobile.quicksettings/ShadeLinkClient.qml")
  }
  readonly property var shadeRef: shadeLink.item ? shadeLink.item.shade : null

  function isControlCenterZone(x, width) {
    return width > 0 && x >= width * 0.58
  }

  function openQuickSettings(wantExpanded) {
    if (shell && typeof shell.summon === "function")
      shell.summon(quickSettingsId, JSON.stringify({ source: "bar", expanded: wantExpanded === true }))
  }

  function toggleQuickSettings(wantExpanded) {
    if (shell && typeof shell.toggle === "function")
      shell.toggle(quickSettingsId, JSON.stringify({ source: "bar", expanded: wantExpanded === true }))
  }"""

    bar_touch = """MouseArea {
        id: touch
        anchors.fill: parent
        property real pressX: 0
        property real pressY: 0
        property real lastY: 0
        property double lastT: 0
        property real vy: 0
        property bool pulled: false
        property bool linked: false
        readonly property real pullThreshold: Style.space(10)

        onPressed: function(mouse) {
          pressX = mouse.x
          pressY = mouse.y
          lastY = mouse.y
          lastT = Date.now()
          vy = 0
          pulled = false
          linked = false
        }
        onPositionChanged: function(mouse) {
          var dy = mouse.y - pressY
          var now = Date.now()
          if (now > lastT) vy = (mouse.y - lastY) * 1000 / (now - lastT)
          lastY = mouse.y
          lastT = now
          if (!pulled && dy > pullThreshold) {
            pulled = true
            var wantCC = root.isControlCenterZone(pressX, width)
            if (root.shadeRef && typeof root.shadeRef.beginPull === "function") {
              linked = root.shadeRef.beginPull(wantCC) === true
            }
            if (!linked) root.openQuickSettings(wantCC)
          }
          if (linked && root.shadeRef && typeof root.shadeRef.updatePull === "function") {
            var span = Math.max(240, (barWindow.screen ? barWindow.screen.height : 900) * 0.40)
            root.shadeRef.updatePull(Math.max(0, dy) / span)
          }
        }
        onReleased: function(mouse) {
          if (linked && root.shadeRef && typeof root.shadeRef.endPull === "function") {
            root.shadeRef.endPull(vy)
          }
          linked = false
        }
        onCanceled: {
          if (linked && root.shadeRef && typeof root.shadeRef.endPull === "function") {
            root.shadeRef.endPull(0)
          }
          linked = false
        }
        onClicked: function(mouse) {
          if (!pulled && !root.cardsOnTap) root.toggleQuickSettings(root.isControlCenterZone(mouse.x, width))
        }
      }"""

    bar_chip_mouse = """MouseArea {
            id: chipTap
            anchors.centerIn: parent
            width: parent.width
            height: Math.max(parent.height, root.barSize)
            property real sy: 0
            property bool pulled: false
            onPressed: function(m) { sy = m.y; pulled = false }
            onPositionChanged: function(m) {
              if (!pulled && m.y - sy > Style.space(14)) {
                pulled = true
                root.openQuickSettings(false)
              }
            }
            onClicked: if (!pulled) Quickshell.execDetached(["omaphone", "--in-call"])
          }"""

    for rel in BAR_PATHS:
        bp = rootfs / rel
        if not bp.is_file():
            continue
        t = bp.read_text(encoding="utf-8")
        if "andy-touch-gestures-v3" in t:
            continue
        orig = t
        if "import Quickshell.Hyprland" not in t and "import Quickshell.Bluetooth" in t:
            t = t.replace("import Quickshell.Bluetooth", "import Quickshell.Bluetooth\nimport Quickshell.Hyprland", 1)
        old_open = """  function openQuickSettings() {
    if (shell && typeof shell.summon === "function")
      shell.summon(quickSettingsId, JSON.stringify({ source: "bar" }))
  }

  function toggleQuickSettings() {
    if (shell && typeof shell.toggle === "function")
      shell.toggle(quickSettingsId, JSON.stringify({ source: "bar" }))
  }"""
        if old_open in t:
            t = t.replace(old_open, bar_helpers, 1)
        if "readonly property bool fullscreenOnScreen:" not in t and "function toggleQuickSettings(" in t:
            tq_idx = t.find("function toggleQuickSettings(")
            tq_end = _find_brace_block(t, t.find("{", tq_idx))
            if tq_end > tq_idx:
                t = t[:tq_end] + "\n\n" + bar_fs_state + t[tq_end:]
        t = _replace_named_block(t, "MouseArea {\n        id: touch", bar_touch)
        t = _replace_named_block(t, "MouseArea {\n            id: chipTap", bar_chip_mouse)
        if 'omamobile-bar-fullscreen' not in t and "  component StatusGlyph: Text {" in t:
            t = t.replace("  component StatusGlyph: Text {", bar_fs_strip + "\n  component StatusGlyph: Text {", 1)
        if t != orig or "andy-touch-gestures-v1" in t:
            t = "// andy-touch-gestures-v3\n" + t
            _write_file(bp, t)
            changed = True
    return changed


def _patch_touch_home_screen(rootfs: pathlib.Path) -> bool:
    """Add 1:1 swipe-down Notification Shade on Home Screen (DrawerSwipe.qml) and rubber-band pager (HomePager.qml)."""
    changed = False

    drawer_swipe_drag = """  // andy-touch-gestures-v1: 1:1 swipe-down Notification Shade + swipe-up App Drawer
  Loader {
    id: shadeLink
    source: Qt.resolvedUrl("../omamobile.quicksettings/ShadeLinkClient.qml")
  }
  readonly property var shadeRef: shadeLink.item ? shadeLink.item.shade : null

  Item {
    anchors.fill: parent

    DragHandler {
      id: drag
      target: null
      xAxis.enabled: false
      acceptedDevices: PointerDevice.TouchScreen
      enabled: swipe.active && !swipe.blocked

      property bool up: false
      property bool down: false
      property bool linked: false
      property bool shadeLinked: false
      property var samples: []

      onActiveChanged: {
        if (active) {
          up = centroid.scenePosition.y < centroid.scenePressPosition.y
          down = !up
          samples = HomeModel.addSample([], swipe.clock(), centroid.scenePosition.y)
          swipe.travel = 0
          linked = false
          shadeLinked = false
          if (swipe.home && typeof swipe.home.sawTouch === "function") swipe.home.sawTouch()
          if (up) {
            try { linked = !!swipe.drawer && swipe.drawer.gestureBegin() === true } catch (e) { linked = false }
          } else if (down && swipe.shadeRef && typeof swipe.shadeRef.beginPull === "function") {
            try { shadeLinked = swipe.shadeRef.beginPull(false) === true } catch (e) { shadeLinked = false }
          }
          return
        }
        var speed = HomeModel.speedOf(samples, swipe.clock())
        var travel = swipe.travel
        swipe.travel = 0
        if (up) {
          up = false
          if (linked) {
            linked = false
            try { swipe.drawer.gestureEnd(speed) } catch (e) { }
          } else if (HomeModel.drawerFallbackOpens(travel, speed)) {
            swipe.fallbackOpen()
          }
        } else if (down) {
          down = false
          if (shadeLinked && swipe.shadeRef && typeof swipe.shadeRef.endPull === "function") {
            shadeLinked = false
            try { swipe.shadeRef.endPull(speed) } catch (e) { }
          } else if (travel >= 48 || speed >= 300) {
            Commons.IpcRegistry.call("shell", "summon", ["omamobile.quicksettings", JSON.stringify({ expanded: false })])
          }
        }
      }

      onCentroidChanged: {
        if (!active) return
        samples = HomeModel.addSample(samples, swipe.clock(), centroid.scenePosition.y)
        if (up) {
          swipe.travel = Math.max(0, centroid.scenePressPosition.y - centroid.scenePosition.y)
          if (linked) {
            try { swipe.drawer.gestureMove(swipe.travel) } catch (e) { linked = false }
          }
        } else if (down) {
          swipe.travel = Math.max(0, centroid.scenePosition.y - centroid.scenePressPosition.y)
          if (shadeLinked && swipe.shadeRef && typeof swipe.shadeRef.updatePull === "function") {
            try { swipe.shadeRef.updatePull(swipe.travel / 320) } catch (e) { shadeLinked = false }
          }
        }
      }
    }
  }"""

    for rel in DRAWER_SWIPE_PATHS:
        dp = rootfs / rel
        if not dp.is_file():
            continue
        t = dp.read_text(encoding="utf-8")
        if "andy-touch-gestures-v3" in t and t.count("id: shadeLink") == 1:
            continue
        orig = t
        if "import qs.Commons as Commons" not in t and 'import "HomeModel.js" as HomeModel' in t:
            t = t.replace('import "HomeModel.js" as HomeModel', 'import qs.Commons as Commons\nimport "HomeModel.js" as HomeModel', 1)
        # Match any prior ShadeLink injection structurally (regardless of marker prefix)
        # so upgrades and accidental duplicates collapse cleanly to a single block.
        prev_idx = -1
        tag_idx = t.find(": 1:1 swipe-down Notification Shade")
        if tag_idx >= 0:
            line_start = t.rfind("\n", 0, tag_idx) + 1
            if t[line_start:tag_idx].lstrip().startswith("// andy-"):
                prev_idx = line_start
        if prev_idx < 0:
            loader_idx = t.find("  Loader {\n    id: shadeLink")
            if loader_idx >= 0:
                prev_idx = loader_idx
        if prev_idx >= 0:
            t = t[:prev_idx] + drawer_swipe_drag.replace("andy-touch-gestures-v1", "andy-touch-gestures-v3", 1) + "\n}\n"
        else:
            item_idx = t.find("  Item {\n    anchors.fill: parent\n\n    DragHandler {\n      id: drag")
            if item_idx > 0:
                t = _replace_named_block(t, "  Item {", drawer_swipe_drag.replace("andy-touch-gestures-v1", "andy-touch-gestures-v3", 1), search_from=item_idx)
        if t != orig:
            _write_file(dp, t)
            changed = True

    for rel in HOME_PAGER_PATHS:
        hp = rootfs / rel
        if not hp.is_file():
            continue
        t = hp.read_text(encoding="utf-8")
        if "Flickable.DragAndOvershootBounds" in t:
            continue
        if "boundsBehavior: Flickable.StopAtBounds" in t:
            _write_file(hp, t.replace("boundsBehavior: Flickable.StopAtBounds", "boundsBehavior: Flickable.DragAndOvershootBounds", 1))
            changed = True

    # Ensure always-mapped QuickSettings, Switcher, and fullscreen edge strips are in BACK_FURNITURE
    for rel in (
        "usr/share/omamobile/shell/plugins/omamobile.home/HomeModel.js",
        "home/andy/.config/omarchy/plugins/omamobile.home/HomeModel.js",
    ):
        hm = rootfs / rel
        if not hm.is_file():
            continue
        t = hm.read_text(encoding="utf-8")
        if '"omamobile-quicksettings"' in t:
            continue
        updated = t.replace(
            '"omamobile-launcher",',
            '"omamobile-launcher", "omamobile-quicksettings", "omamobile-switcher", "omamobile-home-fullscreen", "omamobile-bar-fullscreen",',
            1,
        )
        if updated != t:
            _write_file(hm, updated)
            changed = True
    return changed


def _patch_touch_toast_and_lock(rootfs: pathlib.Path) -> bool:
    """Upgrade Toast.qml (swipe UP + sideways with velocity & spring-back) and LockGlance.qml (spring-back + PIN swipe down, zero GUI edits)."""
    changed = False

    toast_qml = rootfs / "usr/share/omarchy/shell/plugins/notifications/Toast.qml"
    if toast_qml.is_file():
        t = toast_qml.read_text(encoding="utf-8")
        if "andy-touch-gestures-v1" not in t:
            orig = t
            old_toast_drag = """  property real swipeOffset: 0
  transform: Translate { x: card.swipeOffset }
  DragHandler {
    target: null
    enabled: !card.replyOpen && !card.place.hidden && !card.place.leaving
    acceptedDevices: PointerDevice.TouchScreen
    xAxis.enabled: true
    yAxis.enabled: false
    onActiveTranslationChanged: if (active) card.swipeOffset = activeTranslation.x
    onActiveChanged: {
      if (!active) {
        var dismiss = Math.abs(card.swipeOffset) >= Math.min(Style.space(90), card.width * 0.25)
        card.swipeOffset = 0
        if (dismiss) card.dismissed()
      }
    }
  }"""
            new_toast_drag = """  // andy-touch-gestures-v1: Swipe-up banner dismiss + sideways swipe with velocity & spring-back
  property real swipeOffset: 0
  property real swipeOffsetY: 0
  property bool toastSwiping: toastDrag.active
  Behavior on swipeOffset { enabled: !card.toastSwiping; NumberAnimation { duration: 170; easing.type: Easing.OutCubic } }
  Behavior on swipeOffsetY { enabled: !card.toastSwiping; NumberAnimation { duration: 170; easing.type: Easing.OutCubic } }
  transform: Translate { x: card.swipeOffset; y: card.swipeOffsetY }
  DragHandler {
    id: toastDrag
    target: null
    enabled: !card.replyOpen && !card.place.hidden && !card.place.leaving
    acceptedDevices: PointerDevice.TouchScreen
    xAxis.enabled: true
    yAxis.enabled: true
    dragThreshold: 6
    property string axis: ""
    property real vx: 0
    property real vy: 0
    onActiveTranslationChanged: {
      if (!active) return
      var dx = activeTranslation.x
      var dy = activeTranslation.y
      if (!axis && (Math.abs(dx) >= 8 || Math.abs(dy) >= 8)) {
        axis = (dy < 0 && Math.abs(dy) >= Math.abs(dx) * 0.9) ? "y" : "x"
      }
      if (axis === "y") {
        card.swipeOffset = 0
        card.swipeOffsetY = Math.min(0, dy)
        vy = centroid.velocity.y
      } else if (axis === "x") {
        card.swipeOffsetY = 0
        card.swipeOffset = dx
        vx = centroid.velocity.x
      }
    }
    onActiveChanged: {
      if (active) { axis = ""; vx = 0; vy = 0; return }
      var dismissX = axis === "x" && (Math.abs(card.swipeOffset) >= Math.min(Style.space(84), card.width * 0.24)
                                      || (Math.abs(vx) >= 420 && Math.abs(card.swipeOffset) >= Style.space(22)))
      var dismissY = axis === "y" && (card.swipeOffsetY <= -Style.space(32)
                                      || (vy <= -320 && card.swipeOffsetY <= -Style.space(14)))
      card.swipeOffset = 0
      card.swipeOffsetY = 0
      if (dismissX || dismissY) card.dismissed()
    }
  }"""
            if old_toast_drag in t:
                t = t.replace(old_toast_drag, new_toast_drag, 1)
            if t != orig:
                _write_file(toast_qml, t)
                changed = True

    lock_glance = rootfs / "usr/share/omarchy/shell/plugins/lock/LockGlance.qml"
    if lock_glance.is_file():
        t = lock_glance.read_text(encoding="utf-8")
        if "andy-touch-gestures-v2" not in t:
            orig = t
            # 0) Upgrade/repair v1 -> v2: remove v1 lockHomePill visual Rectangle
            if "id: lockHomePill" in t:
                lp_idx = t.find("      Rectangle {\n        id: lockHomePill")
                if lp_idx >= 0:
                    lp_end = _find_brace_block(t, t.find("{", lp_idx))
                    if lp_end > lp_idx:
                        while lp_end < len(t) and t[lp_end] == "\n":
                            lp_end += 1
                        t = t[:lp_idx] + t[lp_end:]
            # 1) Smooth spring-back on Glance upward drag
            if "Behavior on dragY" not in t:
                t = t.replace(
                    "      property real dragY: 0\n",
                    "      // andy-touch-gestures-v2\n"
                    "      property real dragY: 0\n"
                    "      Behavior on dragY { enabled: !swipe.pressed; NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }\n",
                    1,
                )
            # 2) Swipe DOWN on top area of PIN view returns smoothly to Lockscreen Glance (zero visual elements added)
            pin_down_qml = """
  // Swipe down on PIN header area returns smoothly to lockscreen glance.
  MouseArea {
    anchors.top: parent.top
    anchors.left: parent.left
    anchors.right: parent.right
    height: Math.max(Style.space(180), glance.pinTop)
    z: 19
    visible: glance.active && !glance.shown && glance.lock && !glance.lock.authenticatingPassword
    property real sy: 0
    property real sx: 0
    property double st: 0
    onPressed: function(m) { sy = m.y; sx = m.x; st = Date.now(); if (glance.lock) glance.lock.wakeRequested() }
    onReleased: function(m) {
      var dy = m.y - sy
      var dx = m.x - sx
      var quick = (Date.now() - st) < 350 && dy > Style.space(24)
      if ((dy > Style.space(44) || quick) && Math.abs(dy) > Math.abs(dx)) {
        glance.show()
      }
    }
  }
"""
            if "glance.show()" not in t and "  // Edge back-swipe from left or right screen edge on the PIN keypad returns to lockscreen glance." in t:
                t = t.replace(
                    "  // Edge back-swipe from left or right screen edge on the PIN keypad returns to lockscreen glance.",
                    pin_down_qml + "\n  // Edge back-swipe from left or right screen edge on the PIN keypad returns to lockscreen glance.",
                    1,
                )

            if t != orig or "andy-touch-gestures-v1" in t:
                t = "// andy-touch-gestures-v2\n" + t
                _write_file(lock_glance, t)
                changed = True
    return changed


def patch_upstream_shell_fixes(rootfs: pathlib.Path) -> bool:
    """Apply vetted upstream omamobile-shell / omarchy performance and UX fixes not yet in packages.

    Covers:
    - OwlScheduler idle clock disarm when no widgets registered or panel off (`omamobile#1377`)
    - Home backlight polling paused while foreground apps cover Home (`omamobile#470`)
    - Home sharing Launcher's AppLibrary + 400 ms desktop-entry burst settle (`omamobile#1004`)
    - Launcher drawer PanelWindow unmapped when idle (`omamobile#1377`) and stale gesture cancel (`omamobile#1308`)
    - Wi-Fi network list scroll-position anchoring across scan updates (`omamobile#1288`)
    - Swipe-up dismiss strip on Wi-Fi and Bluetooth QuickSettings sub-panels (`omamobile#553`)
    - Notification overlay `BackgroundEffect.blurRegion` restricted to active deck (`omarchy#22643`)
    """
    changed = False

    # 1. OwlScheduler.qml (`omamobile#1377`): disarm seconds/frames clocks when empty or panel off
    for base in (
        "usr/share/omamobile/shell/plugins/omamobile.home/owl/OwlScheduler.qml",
        "usr/share/omarchy/shell/plugins/omamobile.home/owl/OwlScheduler.qml",
        "home/andy/.config/omarchy/plugins/omamobile.home/owl/OwlScheduler.qml",
    ):
        p = rootfs / base
        if not p.is_file():
            continue
        t = p.read_text(encoding="utf-8", errors="ignore")
        if "property bool stopped:" in t:
            continue
        orig = t
        t = t.replace(
            "  property bool paused: false\n",
            "  property bool paused: false\n  property bool stopped: false\n",
            1,
        )
        t = t.replace(
            "  readonly property bool framing: frames.running\n",
            "  readonly property bool framing: frames.running\n  readonly property bool ticking: seconds.running\n",
            1,
        )
        t = t.replace(
            "  onPausedChanged: {\n    if (!scheduler.paused) scheduler.tick()\n    scheduler.armTick()\n  }\n",
            (
                "  onPausedChanged: {\n"
                "    if (scheduler.stopped || scheduler.clients.length === 0) return\n"
                "    if (!scheduler.paused) scheduler.tick()\n"
                "    scheduler.armTick()\n"
                "  }\n"
                "  onStoppedChanged: {\n"
                "    if (scheduler.stopped || scheduler.clients.length === 0) { seconds.stop(); return }\n"
                "    scheduler.tick()\n"
                "    scheduler.armTick()\n"
                "  }\n"
            ),
            1,
        )
        t = t.replace(
            "  function armTick() {\n    seconds.interval = Phone.tickDelay(Date.now(), scheduler.paused)\n    seconds.restart()\n  }\n",
            (
                "  function armTick() {\n"
                "    if (scheduler.stopped || scheduler.clients.length === 0) {\n"
                "      seconds.stop()\n"
                "      return\n"
                "    }\n"
                "    seconds.interval = Phone.tickDelay(Date.now(), scheduler.paused)\n"
                "    seconds.restart()\n"
                "  }\n"
                "  onClientsChanged: scheduler.armTick()\n"
            ),
            1,
        )
        t = t.replace(
            "  Timer {\n    id: seconds\n    running: true\n",
            "  Timer {\n    id: seconds\n    running: !scheduler.stopped && scheduler.clients.length > 0\n",
            1,
        )
        t = t.replace(
            "    running: !scheduler.paused && scheduler.framesWanted\n",
            "    running: !scheduler.paused && !scheduler.stopped && scheduler.framesWanted\n",
            1,
        )
        if t != orig:
            _write_file(p, t)
            changed = True

    # 2. Home.qml (`omamobile#1377`, `#470`, `#1004`) + HomeSheets.qml (`#1004`)
    for base in (
        "usr/share/omamobile/shell/plugins/omamobile.home/Home.qml",
        "usr/share/omarchy/shell/plugins/omamobile.home/Home.qml",
        "home/andy/.config/omarchy/plugins/omamobile.home/Home.qml",
    ):
        p = rootfs / base
        if not p.is_file():
            continue
        t = p.read_text(encoding="utf-8", errors="ignore")
        orig = t
        # 2a. OwlScheduler stopped when panel off (#1377)
        t = t.replace(
            "Owl.OwlScheduler { id: owlSchedulerObject; paused: root.owlPaused }",
            "Owl.OwlScheduler { id: owlSchedulerObject; paused: root.owlPaused; stopped: root.owlPanelOff }",
            1,
        )
        # 2b. Pause Home backlight polling behind foreground apps (#470)
        old_bl = (
            "  Timer {\n"
            "    interval: 2000\n"
            "    repeat: true\n"
            '    running: root.owlBacklight !== ""\n'
            "    onTriggered: blPower.reload()\n"
            "  }"
        )
        new_bl = (
            "  Timer {\n"
            "    interval: 2000\n"
            "    repeat: true\n"
            '    running: root.owlBacklight !== "" && !root.appOnScreen\n'
            "    onTriggered: { if (!root.appOnScreen) blPower.reload() }\n"
            "  }\n\n"
            "  onAppOnScreenChanged: {\n"
            '    if (!appOnScreen && owlBacklight !== "") blPower.reload()\n'
            "  }"
        )
        if old_bl in t and "onAppOnScreenChanged:" not in t:
            t = t.replace(old_bl, new_bl, 1)
        # 2c. Share Launcher's AppLibrary + debounce DesktopEntries bursts (#1004)
        old_lib = (
            "  readonly property var appLibrary: shell && shell.appLibrary ? shell.appLibrary : localLibrary.item\n"
        )
        if old_lib in t and "drawerLibrary" not in t:
            t = t.replace(
                old_lib,
                (
                    "  readonly property var appLibrary: shell && shell.appLibrary ? shell.appLibrary : (drawerLibrary || localLibrary.item)\n"
                    "  readonly property var drawerLibrary: drawer && drawer.appLibrary ? drawer.appLibrary : null\n"
                    "  property bool ownLibraryWanted: false\n"
                    "  onDrawerLibraryChanged: { ownLibraryWanted = false; if (!drawerLibrary) libraryGrace.restart() }\n"
                ),
                1,
            )
            t = t.replace(
                "    active: !!root.shell && !root.shell.appLibrary\n    sourceComponent: Component { OmarchyServices.AppLibrary { } }\n  }",
                (
                    "    active: !!root.shell && !root.shell.appLibrary && root.ownLibraryWanted\n"
                    "    sourceComponent: Component { OmarchyServices.AppLibrary { } }\n"
                    "  }\n"
                    "  Timer {\n"
                    "    id: libraryGrace\n"
                    "    interval: 5000\n"
                    "    running: true\n"
                    "    onTriggered: if (!root.drawerLibrary) root.ownLibraryWanted = true\n"
                    "  }"
                ),
                1,
            )
        old_apps_rev = (
            "  property int appsRevision: 0\n"
            "  Connections {\n"
            "    target: DesktopEntries.applications\n"
            "    function onValuesChanged() {\n"
            "      root.appsRevision += 1\n"
            "      if (root.waitingForApps) root.makeDefault(false)\n"
            "    }\n"
            "  }"
        )
        new_apps_rev = (
            "  property int appsRevision: 0\n"
            "  property double appsFirstChange: 0\n"
            "  Connections {\n"
            "    target: DesktopEntries.applications\n"
            "    function onValuesChanged() {\n"
            "      if (!appsSettle.running) root.appsFirstChange = Date.now()\n"
            "      if (Date.now() - root.appsFirstChange < 2000) appsSettle.restart()\n"
            "      if (root.waitingForApps) root.makeDefault(false)\n"
            "    }\n"
            "  }\n"
            "  Timer { id: appsSettle; interval: 400; onTriggered: root.appsRevision += 1 }"
        )
        if old_apps_rev in t and "appsSettle" not in t:
            t = t.replace(old_apps_rev, new_apps_rev, 1)
        if t != orig:
            _write_file(p, t)
            changed = True

    for base in (
        "usr/share/omamobile/shell/plugins/omamobile.home/HomeSheets.qml",
        "usr/share/omarchy/shell/plugins/omamobile.home/HomeSheets.qml",
        "home/andy/.config/omarchy/plugins/omamobile.home/HomeSheets.qml",
    ):
        p = rootfs / base
        if not p.is_file():
            continue
        t = p.read_text(encoding="utf-8", errors="ignore")
        old_hs = (
            "          image: sheets.home.appLibrary.iconSource(modelData.entry.icon)\n"
            "          title: sheets.home.appLibrary.entryName(modelData.entry)\n"
            '          subtitle: sheets.home.appLibrary.entrySubtext(modelData.entry) || ""'
        )
        new_hs = (
            "          readonly property var lib: sheets.home ? sheets.home.appLibrary : null\n"
            '          image: lib ? lib.iconSource(modelData.entry.icon) : ""\n'
            '          title: lib ? lib.entryName(modelData.entry) : ""\n'
            '          subtitle: lib ? (lib.entrySubtext(modelData.entry) || "") : ""'
        )
        if old_hs in t:
            _write_file(p, t.replace(old_hs, new_hs, 1))
            changed = True

    # 3. Launcher.qml (`omamobile#1377` unmap closed drawer + `#1308` cancel stale gestures)
    for rel in LAUNCHER_PATHS:
        lp = rootfs / rel
        if not lp.is_file():
            continue
        t = lp.read_text(encoding="utf-8", errors="ignore")
        orig = t
        # 3a. Unmap full-screen drawer PanelWindow when closed and idle (#1377)
        old_vis = "    visible: true\n    mask: Region { item: root.opened ? sheet : null }"
        new_vis = (
            "    readonly property bool needed: root.opened || root.progress > 0 || root.fingerOnDrawer || root.warm || settle.running\n"
            "    visible: needed\n"
            "    mask: Region { item: root.opened ? sheet : null }"
        )
        if old_vis in t and "readonly property bool needed:" not in t:
            t = t.replace(old_vis, new_vis, 1)
        # 3b. Cancel stale drawer gestures on explicit open/close and disable closed sheet (#1308)
        if "function cancelDrawerGestures()" not in t:
            t = t.replace(
                "    var gesture = payload.gesture === true\n    query =",
                "    var gesture = payload.gesture === true\n    cancelDrawerGestures()\n    query =",
                1,
            )
            t = t.replace(
                "  function close() {\n    if (input.activeFocus) sheet.forceActiveFocus()\n    opened = false\n    query = \"\"\n    homeSwipe = false\n    pulling = false",
                "  function close() {\n    if (input.activeFocus) sheet.forceActiveFocus()\n    cancelDrawerGestures()\n    opened = false\n    query = \"\"",
                1,
            )
            t = t.replace(
                "    onFinished: root.settled(settle.toOpen)\n  }\n",
                (
                    "    onFinished: root.settled(settle.toOpen)\n  }\n\n"
                    "  function cancelDrawerGestures() {\n"
                    "    homeSwipe = false\n"
                    "    if (typeof pullPoint !== \"undefined\" && pullPoint) pullPoint.candidate = false\n"
                    "    pulling = false\n"
                    "  }\n"
                ),
                1,
            )
            t = t.replace(
                '    Rectangle {\n      id: sheet\n      objectName: "drawer"\n      width: parent.width',
                '    Rectangle {\n      id: sheet\n      objectName: "drawer"\n      enabled: root.opened\n      width: parent.width',
                1,
            )
        if t != orig:
            _write_file(lp, t)
            changed = True

    # 4. Wi-Fi list scroll anchoring across scans (`omamobile#1288`)
    wifi_model_helpers = """
// andy-wifi-scroll-anchor-v1 (upstream omamobile#1288)
function entryKey(row) {
  if (!row) return ""
  if (row.kind === "network" || row.kind === "saved") return row.kind + ":" + row.ssid
  return String(row.kind || "") + ":" + String(row.text || "")
}

function entryHeight(row, heights) {
  var h = heights || {}
  if (row && row.kind === "header") return h.header || 36
  if (row && row.kind === "empty") return h.empty || 48
  return h.row || 64
}

function findScrollAnchor(entries, scrollOffset, heights) {
  var list = entries || []
  var offset = Number(scrollOffset) || 0
  if (list.length === 0 || offset <= 0) return { index: -1, subOffset: 0 }
  var y = 0
  for (var i = 0; i < list.length; i++) {
    var h = entryHeight(list[i], heights)
    if (y + h > offset) return { index: i, subOffset: Math.max(0, offset - y) }
    y += h
  }
  var last = list.length - 1
  var lastH = entryHeight(list[last], heights)
  return { index: last, subOffset: Math.max(0, Math.min(lastH, offset - (y - lastH))) }
}

function resolveScrollAnchor(prevEntries, nextEntries, anchorIndex, subOffset) {
  var prev = prevEntries || []
  var next = nextEntries || []
  if (anchorIndex < 0 || anchorIndex >= prev.length || next.length === 0) {
    return { index: -1, subOffset: 0 }
  }
  var nextIndexByKey = {}
  for (var i = 0; i < next.length; i++) {
    var key = entryKey(next[i])
    if (key && nextIndexByKey[key] === undefined) nextIndexByKey[key] = i
  }
  var anchorKey = entryKey(prev[anchorIndex])
  if (anchorKey && nextIndexByKey[anchorKey] !== undefined) {
    return { index: nextIndexByKey[anchorKey], subOffset: Math.max(0, Number(subOffset) || 0) }
  }
  for (var j = anchorIndex + 1; j < prev.length; j++) {
    var fwdKey = entryKey(prev[j])
    if (fwdKey && nextIndexByKey[fwdKey] !== undefined) {
      return { index: nextIndexByKey[fwdKey], subOffset: 0 }
    }
  }
  for (var k = anchorIndex - 1; k >= 0; k--) {
    var backKey = entryKey(prev[k])
    if (backKey && nextIndexByKey[backKey] !== undefined) {
      return { index: nextIndexByKey[backKey], subOffset: 0 }
    }
  }
  return { index: -1, subOffset: 0 }
}
"""
    for base in (
        "usr/share/omamobile/shell/plugins/omamobile.quicksettings/WifiModel.js",
        "usr/share/omarchy/shell/plugins/omamobile.quicksettings/WifiModel.js",
        "home/andy/.config/omarchy/plugins/omamobile.quicksettings/WifiModel.js",
    ):
        p = rootfs / base
        if not p.is_file():
            continue
        t = p.read_text(encoding="utf-8", errors="ignore")
        if "function resolveScrollAnchor(" not in t and 'if (typeof module !== "undefined") {' in t:
            new_t = t.replace(
                'if (typeof module !== "undefined") {',
                wifi_model_helpers + '\nif (typeof module !== "undefined") {',
                1,
            ).replace(
                "    sameRows: sameRows\n",
                "    sameRows: sameRows,\n    entryKey: entryKey,\n    entryHeight: entryHeight,\n    findScrollAnchor: findScrollAnchor,\n    resolveScrollAnchor: resolveScrollAnchor\n",
                1,
            )
            if new_t != t:
                _write_file(p, new_t)
                changed = True

    for base in (
        "usr/share/omamobile/shell/plugins/omamobile.quicksettings/WifiPanel.qml",
        "usr/share/omarchy/shell/plugins/omamobile.quicksettings/WifiPanel.qml",
        "home/andy/.config/omarchy/plugins/omamobile.quicksettings/WifiPanel.qml",
    ):
        p = rootfs / base
        if not p.is_file():
            continue
        t = p.read_text(encoding="utf-8", errors="ignore")
        orig = t
        # 4a. Scroll anchoring across scan updates (#1288)
        if "WifiModel.resolveScrollAnchor(" not in t:
            t = t.replace(
                "    if (holdSync && !force) return\n",
                "    if (!force && (holdSync || list.moving || list.contentY < list.originY)) return\n",
                1,
            )
            old_assign = "    if (!WifiModel.sameRows(next, entries)) entries = next\n"
            new_assign = (
                "    if (!WifiModel.sameRows(next, entries)) {\n"
                "      var anchor = { index: -1, subOffset: 0 }\n"
                "      if (list.contentY > list.originY && entries.length > 0 && list.height > 0) {\n"
                "        var probeY = list.contentY + 0.5\n"
                "        var item = list.itemAt(list.width / 2, probeY)\n"
                "        var anchorIdx = item ? list.indexAt(list.width / 2, probeY) : -1\n"
                "        var anchorSub = 0\n"
                "        if (item && anchorIdx >= 0) {\n"
                "          anchorSub = Math.max(0, list.contentY - item.y)\n"
                "        } else {\n"
                "          var found = WifiModel.findScrollAnchor(entries, list.contentY - list.originY, list.rowHeights)\n"
                "          anchorIdx = found.index\n"
                "          anchorSub = found.subOffset\n"
                "        }\n"
                "        anchor = WifiModel.resolveScrollAnchor(entries, next, anchorIdx, anchorSub)\n"
                "      }\n"
                "      entries = next\n"
                "      if (anchor.index >= 0) {\n"
                "        list.positionViewAtIndex(anchor.index, ListView.Beginning)\n"
                "        var maxContentY = list.originY + Math.max(0, list.contentHeight - list.height)\n"
                "        list.contentY = Math.max(list.originY, Math.min(list.contentY + anchor.subOffset, maxContentY))\n"
                "      }\n"
                "    }\n"
            )
            if old_assign in t:
                t = t.replace(old_assign, new_assign, 1)
            t = t.replace(
                "          readonly property real pullThreshold: Style.space(70)\n"
                "          onDragEnded: if (contentY < originY - pullThreshold) root.rescan()\n",
                (
                    "          readonly property var rowHeights: ({\n"
                    "            header: Math.max(32, Style.space(36)),\n"
                    "            empty: root.touchSize,\n"
                    "            row: Math.max(56, Style.space(64))\n"
                    "          })\n"
                    "          readonly property real pullThreshold: Style.space(70)\n"
                    "          onDragEnded: if (contentY < originY - pullThreshold) root.rescan()\n"
                    "          onMovingChanged: if (!moving && root.opened) root.syncRows(false)\n"
                ),
                1,
            )
        # 4b. Bottom swipe-up dismiss strip on WifiPanel (#553)
        if "id: swipeStrip" not in t:
            swipe_strip_qml = """    // Swipe up from the bottom edge closes the panel (`omamobile#553`).
    Item {
      id: swipeStrip
      z: 100
      anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
      height: Math.max(44, Style.space(44))

      DragHandler {
        target: null
        xAxis.enabled: false
        property real swipeY: 0
        onActiveTranslationChanged: swipeY = activeTranslation.y
        onActiveChanged: {
          if (active) swipeY = 0
          else if (swipeY < -24) root.close()
        }
      }
    }

    BorderSurface {
      id: panel"""
            if "    BorderSurface {\n      id: panel" in t:
                t = t.replace("    BorderSurface {\n      id: panel", swipe_strip_qml, 1)
                t = t.replace(
                    "        anchors.bottomMargin: panel.contentBottomInset\n",
                    "        anchors.bottomMargin: Math.max(panel.contentBottomInset, swipeStrip.height)\n",
                    1,
                )
        if t != orig:
            _write_file(p, t)
            changed = True

    # 5. Bottom swipe-up dismiss strip on BluetoothPanel (`omamobile#553`)
    for base in (
        "usr/share/omamobile/shell/plugins/omamobile.quicksettings/BluetoothPanel.qml",
        "usr/share/omarchy/shell/plugins/omamobile.quicksettings/BluetoothPanel.qml",
        "home/andy/.config/omarchy/plugins/omamobile.quicksettings/BluetoothPanel.qml",
    ):
        p = rootfs / base
        if not p.is_file():
            continue
        t = p.read_text(encoding="utf-8", errors="ignore")
        if "id: swipeStrip" not in t and "    BorderSurface {\n      id: panel" in t:
            swipe_strip_qml = """    // Swipe up from the bottom edge closes the panel (`omamobile#553`).
    Item {
      id: swipeStrip
      z: 100
      anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
      height: Math.max(44, Style.space(44))

      DragHandler {
        target: null
        xAxis.enabled: false
        property real swipeY: 0
        onActiveTranslationChanged: swipeY = activeTranslation.y
        onActiveChanged: {
          if (active) swipeY = 0
          else if (swipeY < -24) root.close()
        }
      }
    }

    BorderSurface {
      id: panel"""
            new_t = t.replace("    BorderSurface {\n      id: panel", swipe_strip_qml, 1).replace(
                "        anchors.bottomMargin: panel.contentBottomInset\n",
                "        anchors.bottomMargin: Math.max(panel.contentBottomInset, swipeStrip.height)\n",
                1,
            )
            if new_t != t:
                _write_file(p, new_t)
                changed = True

    # 6. Restrict notification overlay blurRegion to active deck (`omarchy#22643`)
    notif_svc = rootfs / "usr/share/omarchy/shell/plugins/notifications/Service.qml"
    if notif_svc.is_file():
        t = notif_svc.read_text(encoding="utf-8", errors="ignore")
        orig = t
        # Upgrade earlier drawnWidth/drawnHeight snippet that logged `Unable to assign [undefined] to double`
        # when `layout.width` is undefined on older Omarchy builds.
        if "var w = layout.width\n" in t and "readonly property real drawnWidth:" in t:
            t = t.replace(
                "    var w = layout.width\n",
                "    var w = Number(layout && layout.width) || (toasts.count > 0 ? Number(notificationWidth) || 0 : 0)\n",
                1,
            ).replace(
                "    var h = deckHeight\n",
                "    var h = Number(deckHeight) || 0\n",
                1,
            )
        if "BackgroundEffect.blurRegion" not in t and "mask: Region { item: surface.showingNotifications ? deck : null }" in t:
            if "import qs.Commons as Commons" not in t and "import qs.Commons\n" in t:
                t = t.replace("import qs.Commons\n", "import qs.Commons\nimport qs.Commons as Commons\n", 1)
            old_deck_h = "  readonly property real deckHeight: t >= 1 ? layout.height\n                                            : deckWas + (layout.height - deckWas) * t\n"
            if old_deck_h in t and "readonly property real drawnWidth:" not in t:
                t = t.replace(
                    old_deck_h,
                    old_deck_h + (
                        "\n  readonly property real drawnWidth: {\n"
                        "    var w = Number(layout && layout.width) || (toasts.count > 0 ? Number(notificationWidth) || 0 : 0)\n"
                        "    for (var k in departures) {\n"
                        "      var departure = departures[k]\n"
                        "      if (!departure.hidden) w = Math.max(w, Number(departure.width || notificationWidth) || 0)\n"
                        "    }\n"
                        "    return w\n"
                        "  }\n"
                        "  readonly property real drawnHeight: {\n"
                        "    var h = Number(deckHeight) || 0\n"
                        "    for (var k in departures) {\n"
                        "      var departure = departures[k]\n"
                        "      if (!departure.hidden) h = Math.max(h, Math.max(0, (Number(departure.y) || 0) + (Number(travel) || 0)) + (Number(departure.height) || 0))\n"
                        "    }\n"
                        "    return h\n"
                        "  }\n"
                    ),
                    1,
                )
                t = t.replace(
                    "      mask: Region { item: surface.showingNotifications ? deck : null }\n",
                    (
                        "      readonly property bool blurWanted: Commons.Color.notifications.background.a < 1.0\n"
                        "      BackgroundEffect.blurRegion: Region { item: surface.hasSomethingToShow && surface.blurWanted ? blurBounds : null }\n\n"
                        "      mask: Region { item: surface.showingNotifications ? deck : null }\n"
                    ),
                    1,
                )
                t = t.replace(
                    "        Item {\n          id: deck\n",
                    (
                        "        Item {\n"
                        "          id: blurBounds\n"
                        "          anchors.right: deck.right\n"
                        "          anchors.top: deck.top\n"
                        "          width: service.drawnWidth\n"
                        "          height: service.drawnHeight\n"
                        "        }\n\n"
                        "        Item {\n          id: deck\n"
                    ),
                    1,
                )
        if t != orig:
            _write_file(notif_svc, t)
            changed = True

    # 7. Fix non-bindable WlSessionLockSurface::contentItem warnings (`omarchy#22683` / `#20634`)
    lock_svc = rootfs / "usr/share/omarchy/shell/plugins/lock/Service.qml"
    lock_view = rootfs / "usr/share/omarchy/shell/plugins/lock/LockView.qml"
    if lock_svc.is_file() and lock_view.is_file():
        t_svc = lock_svc.read_text(encoding="utf-8", errors="ignore")
        t_lv = lock_view.read_text(encoding="utf-8", errors="ignore")
        orig_svc, orig_lv = t_svc, t_lv
        if "target: lockSurface.contentItem" in t_svc or "target: previewWindow.contentItem" in t_svc:
            t_svc = re.sub(
                r'^[ \t]*// Right-to-left languages read this window mirrored\.\n'
                r'[ \t]*Binding \{ target: (?:lockSurface|previewWindow)\.contentItem; property: "LayoutMirroring\.enabled";[^\n]*\}\n'
                r'[ \t]*Binding \{ target: (?:lockSurface|previewWindow)\.contentItem; property: "LayoutMirroring\.childrenInherit";[^\n]*\}\n',
                "",
                t_svc,
                flags=re.M,
            )
            t_svc = re.sub(
                r'^[ \t]*Binding \{ target: (?:lockSurface|previewWindow)\.contentItem; property: "LayoutMirroring\.(?:enabled|childrenInherit)";[^\n]*\}\n',
                "",
                t_svc,
                flags=re.M,
            )
            if "LayoutMirroring.enabled:" not in t_lv and "  id: root\n" in t_lv:
                t_lv = t_lv.replace(
                    "  id: root\n",
                    (
                        "  id: root\n\n"
                        "  // Right-to-left languages read the lock screen mirrored (`omarchy#22683`).\n"
                        "  LayoutMirroring.enabled: Commons.I18n.rightToLeft\n"
                        "  LayoutMirroring.childrenInherit: true\n"
                    ),
                    1,
                )
        if t_svc != orig_svc:
            _write_file(lock_svc, t_svc)
            changed = True
        if t_lv != orig_lv:
            _write_file(lock_view, t_lv)
            changed = True

    # 8. Defer Menu.qml guard subprocess evaluation while closed (`omarchy#20675`)
    for rel in MENU_QML_PATHS:
        mp = rootfs / rel
        if not mp.is_file():
            continue
        t = mp.read_text(encoding="utf-8", errors="ignore")
        if "function requestGuardEvaluation()" in t:
            continue
        orig = t
        if "property bool guardsPending: false" in t and "if (!skipGuards && root.defaultMenuSettled && root.userMenuSettled) root.evaluateGuards()" in t:
            t = t.replace(
                "if (!skipGuards && root.defaultMenuSettled && root.userMenuSettled) root.evaluateGuards()",
                "if (!skipGuards && root.defaultMenuSettled && root.userMenuSettled) root.requestGuardEvaluation()",
                1,
            )
            t = t.replace(
                "onLoadFailed: { root.defaultMenuSettled = true; if (root.userMenuSettled) root.evaluateGuards() }",
                "onLoadFailed: { root.defaultMenuSettled = true; if (root.userMenuSettled) root.requestGuardEvaluation() }",
                1,
            )
            t = t.replace(
                "  property bool guardsPending: false\n",
                (
                    "  property bool guardsPending: false\n"
                    "  property bool guardsDirty: false\n\n"
                    "  function requestGuardEvaluation() {\n"
                    "    if (root.opened && !root.dmenuActive) root.evaluateGuards()\n"
                    "    else root.guardsDirty = true\n"
                    "  }\n"
                ),
                1,
            )
            t = t.replace(
                "    root.guardsPending = false\n",
                "    root.guardsPending = false\n    root.guardsDirty = false\n",
                1,
            )
            t = t.replace(
                "if (root.guardsPending) Qt.callLater(function() { root.evaluateGuards() })",
                "if (root.guardsPending) { root.guardsPending = false; Qt.callLater(function() { root.requestGuardEvaluation() }) }",
            )
        if t != orig:
            _write_file(mp, t)
            changed = True

    if changed:
        _clear_qml_cache(rootfs)
    return changed


def patch_session_and_shell_hygiene(rootfs: pathlib.Path) -> bool:
    """Apply session, shell-launch, Tile long-press, Toast touch-hold, and software reduceMotion hygiene."""
    changed = False

    # 1. Terminal desktop entry for StartupWMClass matching (`omamobile#1394`)
    apps_dir = rootfs / "usr/share/applications"
    if apps_dir.is_dir():
        term_desktop = apps_dir / "org.omarchy.terminal.desktop"
        term_content = (
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Terminal\n"
            "Icon=foot\n"
            "Exec=xdg-terminal-exec\n"
            "NoDisplay=true\n"
            "StartupWMClass=org.omarchy.terminal\n"
        )
        if not term_desktop.is_file() or term_desktop.read_text(encoding="utf-8", errors="ignore") != term_content:
            _write_file(term_desktop, term_content, 0o644)
            changed = True

    # 2. Shell launch memory & tmpfs log hygiene (`omamobile#1395`):
    #    --no-detailed-logs + default MALLOC_CONF + prune stale quickshell/by-id dirs.
    launch_shell = rootfs / "usr/bin/omarchy-launch-shell"
    if _is_regular_file(launch_shell):
        t = launch_shell.read_text(encoding="utf-8", errors="ignore")
        orig = t
        if "prune_quickshell_runtime" not in t and "run_shell() {" in t:
            t = t.replace(
                '  local -a device_env=()\n  startup_background=',
                '  local -a device_env=()\n  prune_quickshell_runtime\n  startup_background=',
                1,
            )
            t = t.replace(
                '  env "${device_env[@]}" \\\n',
                '  env \\\n    MALLOC_CONF="${MALLOC_CONF:-narenas:1,tcache:false,dirty_decay_ms:0,muzzy_decay_ms:0}" \\\n    "${device_env[@]}" \\\n',
                1,
            )
            t = t.replace(
                'quickshell -n -p "$OMARCHY_PATH/shell"',
                'quickshell --no-detailed-logs -n -p "$OMARCHY_PATH/shell"',
                1,
            )
            prune_fn = """
prune_quickshell_runtime() {
  local runtime=${XDG_RUNTIME_DIR:-}
  [[ -n $runtime ]] || return 0
  local by_id="$runtime/quickshell/by-id"
  local by_pid="$runtime/quickshell/by-pid"
  [[ -d $by_id && ! -L $by_id ]] || return 0
  local by_id_real
  by_id_real=$(readlink -f -- "$by_id" 2>/dev/null) || return 0
  local -A live=()
  local link pid target id entry
  if [[ -d $by_pid && ! -L $by_pid ]]; then
    for link in "$by_pid"/*; do
      [[ -L $link ]] || continue
      pid=${link##*/}
      if [[ $pid =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null; then
        target=$(readlink -f -- "$link" 2>/dev/null) || continue
        if [[ $target == "$by_id_real/"* ]]; then
          id=${target#"$by_id_real/"}
          [[ $id != */* ]] && live["$id"]=1
        fi
      elif [[ $pid =~ ^[0-9]+$ ]]; then
        rm -f -- "$link" 2>/dev/null || true
      fi
    done
  fi
  for entry in "$by_id"/*; do
    [[ -d $entry && ! -L $entry ]] || continue
    id=${entry##*/}
    [[ -n ${live[$id]:-} ]] && continue
    rm -rf -- "$entry" 2>/dev/null || true
  done
  return 0
}
"""
            anchor = "\ncompositor_alive() {"
            if anchor in t:
                t = t.replace(anchor, prune_fn + anchor, 1)
        if t != orig:
            _write_file(launch_shell, t, 0o755)
            changed = True

    # 3. QuickSettings Tile.qml touchSpent long-press release guard (`omamobile#1399`)
    for rel in (
        "usr/share/omamobile/shell/plugins/omamobile.quicksettings/Tile.qml",
        "home/andy/.config/omarchy/plugins/omamobile.quicksettings/Tile.qml",
    ):
        tp = rootfs / rel
        if not tp.is_file():
            continue
        t = tp.read_text(encoding="utf-8", errors="ignore")
        if "property bool touchSpent:" in t:
            continue
        orig = t
        t = t.replace(
            "  property bool longPress: false\n",
            "  property bool longPress: false\n  property bool touchSpent: false\n",
            1,
        )
        t = t.replace(
            "      onTapped: root.clicked()\n      // Handling longPressed is what stops the release from also tapping.\n      onLongPressed: if (root.details || root.longPress) root.detailsRequested()\n",
            (
                "      onPressedChanged: if (!pressed) Qt.callLater(function() { if (!touch.pressed) root.touchSpent = false })\n"
                "      onTapped: if (!root.touchSpent) root.clicked()\n"
                "      // Handling longPressed is what stops the release from also tapping.\n"
                "      onLongPressed: {\n"
                "        if (!root.details && !root.longPress) return\n"
                "        root.touchSpent = true\n"
                "        root.detailsRequested()\n"
                "      }\n"
            ),
            1,
        )
        if t != orig:
            _write_file(tp, t)
            changed = True

    # 4. Notifications Toast.qml touch-hold auto-dismiss pause (`omamobile#1408`)
    for rel in ("usr/share/omarchy/shell/plugins/notifications/Toast.qml",):
        tp = rootfs / rel
        if not tp.is_file():
            continue
        t = tp.read_text(encoding="utf-8", errors="ignore")
        if "readonly property bool fingerHeld:" in t:
            continue
        orig = t
        if "  property real swipeOffset: 0\n" in t:
            t = t.replace(
                "  property real swipeOffset: 0\n",
                (
                    "  property real swipeOffset: 0\n"
                    "  readonly property bool fingerHeld: touchHold.active\n"
                    "  Item {\n"
                    "    anchors.fill: parent\n"
                    "    z: 100\n"
                    "    PointHandler {\n"
                    "      id: touchHold\n"
                    "      target: null\n"
                    "      enabled: !card.place.hidden && !card.place.leaving\n"
                    "      acceptedDevices: PointerDevice.TouchScreen\n"
                    "    }\n"
                    "  }\n"
                ),
                1,
            )
        t = t.replace(
            "readonly property bool ticking: Number(row.duration || 0) > 0 && !paused && !replyOpen",
            "readonly property bool ticking: Number(row.duration || 0) > 0 && !paused && !replyOpen && !fingerHeld",
            1,
        )
        if t != orig:
            _write_file(tp, t)
            changed = True

    # 5. Commons/Style.qml software-renderer reduceMotion default (`omamobile#1408`)
    style_qml = rootfs / "usr/share/omarchy/shell/Commons/Style.qml"
    if style_qml.is_file():
        t = style_qml.read_text(encoding="utf-8", errors="ignore")
        if "readonly property bool softwareRenderer:" not in t:
            orig = t
            old_rm = "  property bool reduceMotion: false\n"
            new_rm = (
                "  readonly property bool softwareRenderer:\n"
                '    String(Quickshell.env("QT_QUICK_BACKEND") || "").replace(/^\\s+|\\s+$/g, "").toLowerCase() === "software"\n'
                "  property bool hyprAnimationsDisabled: false\n"
                "  property bool reduceMotion: hyprAnimationsDisabled || softwareRenderer\n"
            )
            if old_rm in t:
                t = t.replace(old_rm, new_rm, 1)
                t = t.replace(
                    'root.reduceMotion = JSON.parse(text || "{}").bool === false',
                    'root.hyprAnimationsDisabled = JSON.parse(text || "{}").bool === false',
                    1,
                )
            if t != orig:
                _write_file(style_qml, t)
                changed = True

    if changed:
        _clear_qml_cache(rootfs)
    return changed


def patch_touch_gestures(rootfs: pathlib.Path) -> bool:
    """Install fluid mobile swipe gestures across Home Bar, Switcher, Back, Bar, QuickSettings, Home, Toasts & Lock."""
    c1 = _install_gesture_links(rootfs)
    c2 = _patch_touch_launcher(rootfs)
    c3 = _patch_touch_switcher(rootfs)
    c4 = _patch_touch_back(rootfs)
    c5 = _patch_touch_bar_and_quicksettings(rootfs)
    c6 = _patch_touch_home_screen(rootfs)
    c7 = _patch_touch_toast_and_lock(rootfs)
    changed = any((c1, c2, c3, c4, c5, c6, c7))
    if changed:
        _clear_qml_cache(rootfs)
    return changed


def patch_all(
    rootfs: pathlib.Path,
    uid: int = 10500,
    gid: int = 10500,
    display_mode: str = "",
    bottom_inset: int = 0,
) -> dict[str, bool]:
    """Run every rootfs adaptation in canonical order and return a map of changes."""
    # Ordering invariants:
    # - `patch_dpms_guards` & `patch_lock_view_and_glance` run before `patch_lock_notification_routing`.
    # - `patch_inproc_ipc` runs before `patch_quicksettings_qml` (which extends the in-process DND line)
    #   and before `patch_switcher_thumbnails` (which replaces ScreencopyView).
    # - `patch_touch_gestures` runs last after `patch_screen_corners_qml` and `patch_switcher_thumbnails`.
    return {
        "monitors_lua": patch_monitors_lua(rootfs, uid, gid, display_mode=display_mode),
        "chromium_notifications": purge_chromium_notifications(rootfs, uid, gid),
        "dpms_guards": patch_dpms_guards(rootfs),
        "idle_and_shell_qml": patch_idle_and_shell_qml(rootfs),
        "border_sdf": patch_border_sdf(rootfs),
        "shell_json": patch_shell_json(rootfs, uid, gid),
        "first_run_done": mark_first_run_done(rootfs, uid, gid),
        "lock_view_and_glance": patch_lock_view_and_glance(rootfs),
        "mimeapps": patch_mimeapps(rootfs, uid, gid),
        "notifications_service": patch_notifications_service(rootfs),
        "lock_notification_routing": patch_lock_notification_routing(rootfs),
        "launcher_qml": patch_launcher_qml(rootfs, bottom_inset=bottom_inset),
        "switcher_live_false": patch_switcher_live_false(rootfs),
        "toast_qml": patch_toast_qml(rootfs),
        "inproc_ipc": patch_inproc_ipc(rootfs),
        "lightweight_watchers": patch_lightweight_watchers(rootfs),
        "lazy_manifests": patch_lazy_manifests(rootfs),
        "resize_flush": patch_resize_flush(rootfs),
        "quicksettings_qml": patch_quicksettings_qml(rootfs),
        "switcher_thumbnails": patch_switcher_thumbnails(rootfs),
        "tile_state_and_tiles_model": patch_tile_state_and_tiles_model(rootfs),
        "squeekboard": patch_squeekboard(rootfs, uid, gid),
        "theme_switching": patch_theme_switching(rootfs, uid, gid),
        "firefox_and_launchers": patch_firefox_and_launchers(rootfs),
        "fingerprint_idle_poll": patch_fingerprint_idle_poll(rootfs),
        "idle_timers": patch_idle_timers(rootfs),
        "menu_scroll_qml": patch_menu_scroll_qml(rootfs),
        "screen_corners_qml": patch_screen_corners_qml(rootfs, bottom_inset=bottom_inset),
        "upstream_shell_fixes": patch_upstream_shell_fixes(rootfs),
        "touch_gestures": patch_touch_gestures(rootfs),
        "session_and_shell_hygiene": patch_session_and_shell_hygiene(rootfs),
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
    raw_inset = os.environ.get("ANDY_BOTTOM_CORNER_INSET", "0")
    bottom_inset = int(raw_inset) if raw_inset.isdigit() else 0
    patch_all(rootfs, uid=uid, gid=gid, display_mode=display_mode, bottom_inset=bottom_inset)
    return 0


if __name__ == "__main__":
    sys.exit(main())
