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
        }
        dp = set(data.get("disabledPlugins", []))
        dp.discard("omarchy.menu")
        dp.discard("omarchy.agents")
        dp.discard("omarchy.image-picker")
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
            t = t.replace("if (!fired && swipeY < -24) {", "if (!fired && swipeY < -14) {")
            if "dragThreshold: 4\n          property real swipeY: 0\n          property bool fired: false" not in t:
                t = t.replace(
                    "          property real swipeY: 0\n          property bool fired: false",
                    "          dragThreshold: 4\n          property real swipeY: 0\n          property bool fired: false",
                    1,
                )
            if "      id: swipe\n      target: null\n      xAxis.enabled: false\n      dragThreshold: 4" not in t:
                t = t.replace(
                    "      id: swipe\n      target: null\n      xAxis.enabled: false",
                    "      id: swipe\n      target: null\n      xAxis.enabled: false\n      dragThreshold: 4",
                )
            t = re.sub(r"(\n[ \t]*dragThreshold: 4){2,}", r"\1", t)
            for thresh in ("-120", "-85", "-55", "-36"):
                t = t.replace(f"if (swipeY < {thresh}) {{", "if (swipeY < -18) {")
            t = t.replace(
                "} else if (swipeY < -24) {\n          hold.restart()",
                "} else if (swipeY < -10) {\n          if (!hold.running) hold.start()",
            )
            t = t.replace(
                "} else if (swipeY < -24) {\n          if (!hold.running) hold.start()",
                "} else if (swipeY < -10) {\n          if (!hold.running) hold.start()",
            )
            for interval in ("350", "180", "90", "60"):
                t = t.replace(f"    Timer {{\n      id: hold\n      interval: {interval}", "    Timer {\n      id: hold\n      interval: 30")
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

          Connections {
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
"""

FIREFOX_ANDY_CFG = """// andy-ff-v3: mobile layout fit (~584 CSS px on 1080px display) + Wayland touch & OSK
defaultPref("layout.css.devPixelsPerPx", "1.85");
defaultPref("browser.uidensity", 1);
defaultPref("browser.tabs.inTitlebar", 0);
defaultPref("apz.allow_zooming", true);
defaultPref("dom.w3c_touch_events.enabled", 1);
defaultPref("ui.touch.enabled", true);
defaultPref("ui.osk.enabled", true);
defaultPref("widget.wayland.vsync.enabled", true);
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
    if ff_dir.is_dir() and (not ff_cfg.is_file() or "andy-ff-v3" not in ff_cfg.read_text(encoding="utf-8", errors="ignore")):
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
