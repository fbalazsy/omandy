#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Unit tests for `patch_rootfs.py` idempotence and `omamobile/bin/*` runtime helpers."""
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import socket
import stat
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
BIN_DIR = HERE / "bin"

SPEC = importlib.util.spec_from_file_location("patch_rootfs", HERE / "patch_rootfs.py")
MOD = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MOD)


def _write(root: pathlib.Path, rel: str, content: str, mode: int = 0o644) -> pathlib.Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    os.chmod(p, mode)
    return p


class TestPatchRootfs(unittest.TestCase):
    def _seed_synthetic_rootfs(self, root: pathlib.Path) -> None:
        (root / "home/andy").mkdir(parents=True, exist_ok=True)
        _write(root, "home/andy/.config/hypr/monitors.lua", 'output = ""\nmode = "preferred"\n')
        _write(
            root,
            "home/andy/.local/state/omarchy/notifications/live.json",
            '[{"body":"Please install a Chromium-based browser"}]\n',
        )
        _write(
            root,
            "home/andy/.local/state/omarchy/notifications/old.json",
            '{"body":"Chromium-based browser required"}\n',
        )
        _write(
            root,
            "usr/share/omarchy/bin/omarchy-brightness-display",
            '#!/usr/bin/env bash\nif [[ $step == "off" ]]; then\n  hyprctl dispatch dpms disable\nfi\n',
            0o755,
        )
        _write(
            root,
            "usr/share/omarchy/shell/plugins/lock/Service.qml",
            (
                "QtObject {\n"
                "  property int backgroundVersion: 0\n"
                "  function runBlank() {\n"
                "    markDark()\n"
                "  }\n"
                "  Component {\n"
                "        keypad: root.keypad\n"
                "  }\n"
                "  function finish() {\n"
                "    sessionLock.locked = false\n"
                '    logEvent("unlocked")\n'
                "  }\n"
                "}\n"
            ),
        )
        _write(
            root,
            "usr/share/omarchy/shell/plugins/lock/LockGlance.js",
            "function map(e) {\n  return {\n      file: NotificationLogic.popupFileName(e)\n    })\n}\n",
        )
        _write(
            root,
            "usr/share/omarchy/shell/plugins/lock/LockView.qml",
            (
                "Item {\n"
                "  signal wakeRequested()\n"
                "      layer.enabled: true\n"
                "      layer.smooth: true\n"
                "      layer.textureSize: Qt.size(540, 1080)\n"
                "      blurMax: 32\n"
                "      blurMultiplier: 1.0\n"
                '      running: sensorFile.path !== "" && root.loadBackground && root.sensorTopFraction < 0\n'
                "}\n"
            ),
        )
        _write(
            root,
            "usr/share/omarchy/shell/plugins/lock/LockGlance.qml",
            (
                "Item {\n"
                "  function clear() {\n"
                "    expanded = ({})\n"
                "  }\n"
                "  function toggleCard(file) {}\n"
                "  Column {\n"
                "        id: header\n"
                "        anchors.horizontalCenter: parent.horizontalCenter\n"
                "  }\n"
                "  MouseArea {\n"
                "          var control = glanceMedia.visible ? glanceMedia.buttonAt(swipe, mouse.x, mouse.y) : null\n"
                "          if (control) {\n"
                "            glanceMedia.run(control.action)\n"
                "            return\n"
                "          }\n"
                "    onCardClicked: glance.toggleCard(modelData.file)\n"
                "  }\n"
                "}\n"
            ),
        )
        _write(
            root,
            "usr/share/omarchy/shell/plugins/services/idle/Service.qml",
            (
                "QtObject {\n"
                "  enabled: root.ready && !root.idleRearming\n"
                "  onFirstIdleTimeoutSecondsChanged: { idleRearming = true; idleRearmTimer.restart() }\n"
                "}\n"
            ),
        )
        _write(
            root,
            "usr/share/omarchy/shell/shell.qml",
            (
                "ShellRoot {\n"
                "  property BackgroundIntro bootIntro: BackgroundIntro { host: shell }\n"
                "  active: shell.activeBarId === shell.defaultBarId\n"
                "}\n"
            ),
        )
        _write(
            root,
            "usr/share/omarchy/shell/Ui/BorderSurface.qml",
            "Item { readonly property bool usesOverlayBorder: Border.needsOverlay(borderSpec) }\n",
        )
        _write(root, "usr/share/omarchy/shell/Ui/BorderOverlay.qml", "Shape { preferredRendererType: Shape.CurveRenderer }\n")
        _write(root, "usr/share/omarchy/shell/Ui/SampleShape.qml", "Shape { preferredRendererType: Shape.CurveRenderer }\n")
        _write(root, "usr/share/omarchy/shell/plugins/omarchy.dock/manifest.json", '{"id":"omarchy.dock"}\n')
        _write(root, "usr/share/omamobile/shell/plugins/omamobile.bar/manifest.json", '{"id":"omamobile.bar"}\n')
        _write(
            root,
            "usr/share/omamobile/shell/plugins/omamobile.bar/TimePanel.qml",
            "Panel {\n  id: root\n  SystemClock { id: clock; precision: SystemClock.Seconds }\n}\n",
        )
        _write(root, "home/andy/.config/omarchy/shell.json", '{"disabledPlugins":["omarchy.menu"]}\n')
        _write(
            root,
            "usr/share/omarchy/shell/plugins/notifications/Service.qml",
            (
                "QtObject {\n"
                "    function invokeLast(): string {\n"
                "      var key = service.newestLive()\n"
                '      if (!key) return "none"\n'
                "      service.activate(key, true)\n"
                '      return "ok"\n'
                "    }\n"
                "}\n"
            ),
        )
        _write(
            root,
            "usr/share/omarchy/shell/plugins/notifications/Toast.qml",
            (
                "Item {\n"
                "                enabled: card.hovered\n"
                "                opacity: card.hovered ? 1 : 0\n"
                "                anchors.margins: -Style.space(3)\n"
                "                  cursorShape: Qt.PointingHandCursor\n"
                "                  onClicked: card.dismissed()\n"
                "        if (mouse.button === Qt.LeftButton) card.activated()\n"
                "        else card.dismissed()\n"
                "}\n"
            ),
        )
        _write(
            root,
            "usr/share/omamobile/shell/plugins/omamobile.launcher/Launcher.qml",
            (
                "Item {\n"
                "  readonly property int dockHeight: inputHeight + Style.spacing.xxl * 2\n"
                '  WlrLayershell.namespace: "omamobile-dock"\n'
                "  requestUpdate()\n"
                '  objectName: "drawerGrid"\n'
                "  running: root.warm || root.fingerOnDrawer || settle.running\n"
                "  function f() {\n"
                "    if (recents || root.opened) return\n"
                "    if (!recents && swipeY < -24 && root.opened) {\n"
                "    }\n"
                '    Quickshell.execDetached(["omarchy-shell", "shell", "summon", "omamobile.switcher", "{}"])\n'
                "  }\n"
                "}\n"
            ),
        )
        _write(
            root,
            "usr/share/omamobile/shell/plugins/omamobile.bar/Bar.qml",
            'PanelWindow {\n      WlrLayershell.namespace: "omarchy-bar"\n}\n',
        )
        _write(
            root,
            "usr/share/omamobile/shell/plugins/omamobile.switcher/Switcher.qml",
            (
                "Item {\n"
                "  highlightMoveDuration: 180\n"
                "          ScreencopyView {\n"
                "            id: preview\n"
                "            captureSource: root.opened && !root.closingAll && !card.closing ? slot.modelData : null\n"
                "            live: true\n"
                "          }\n"
                "}\n"
            ),
        )
        _write(
            root,
            "usr/share/omamobile/shell/plugins/omamobile.quicksettings/QuickSettings.qml",
            (
                "Scope {\n"
                '  readonly property string pluginId: (manifest && manifest.id) || "omamobile.quicksettings"\n'
                "  PanelWindow {\n"
                "    function step(s) {\n"
                "      case 2: brightness.refresh(); break\n"
                "    }\n"
                "    function setDnd(enabled) {\n"
                '      dndProc.command = ["qs", "ipc", "-p", Quickshell.shellDir, "call", "notifications", "setDnd", enabled ? "on" : "off"]\n'
                "      dndProc.running = true\n"
                "    }\n"
                "  QtObject {\n"
                "    id: audio\n\n"
                "    // PipeWire names no default sink until something uses one (a volume key\n"
                "    // through wpctl did), which left the row \"No audio output\" after boot.\n"
                "    // Fall back to the first audio sink until it does.\n"
                "    readonly property var sink: Pipewire.defaultAudioSink || firstSink()\n\n"
                "    function firstSink() {\n"
                "      var nodes = Pipewire.nodes ? Pipewire.nodes.values : []\n"
                "      for (var i = 0; i < nodes.length; i++) {\n"
                "        var node = nodes[i]\n"
                "        if (node && node.isSink && !node.isStream && node.audio) return node\n"
                "      }\n"
                "      return null\n"
                "    }\n"
                "    readonly property bool available: !!sink && !!sink.audio\n"
                "    readonly property real volume: available ? Math.min(1, sink.audio.volume) : 0\n"
                "    readonly property bool muted: available ? sink.audio.muted : false\n"
                "    readonly property string icon: {\n"
                '      if (!available) return "󰖁"\n'
                '      if (muted) return "󰖁"\n'
                '      if (volume >= 0.67) return "󰕾"\n'
                '      if (volume >= 0.34) return "󰖀"\n'
                '      return "󰕿"\n'
                "    }\n\n"
                "    function setVolume(value) {\n"
                "      if (!available) return\n"
                "      sink.audio.volume = Math.max(0, Math.min(1, value))\n"
                "      if (sink.audio.muted && value > 0) sink.audio.muted = false\n"
                "    }\n\n"
                "    function toggleMute() {\n"
                "      if (available) sink.audio.muted = !sink.audio.muted\n"
                "    }\n"
                "  }\n"
                "    MouseArea {\n"
                "      anchors.fill: parent\n"
                "      onClicked: root.dismiss()\n"
                "    }\n"
                "      MouseArea { anchors.fill: parent }\n"
                "        Flickable {\n"
                "          id: shadeList\n"
                "          visible: root.notifications.length > 0\n"
                "        }\n"
                "            SliderRow {\n"
                "              visible: root.expanded\n"
                "              width: parent.width\n"
                "              icon: audio.icon\n"
                "              value: audio.volume\n"
                "              available: audio.available\n"
                '              unavailableText: "No audio output"\n'
                "              onMoved: function(value) { audio.setVolume(value) }\n"
                "              onIconClicked: audio.toggleMute()\n"
                "            }\n"
                "  }\n"
                "  component BoundTile: Tile {\n"
                "    onClicked: if (backend) backend.toggle()\n"
                "  }\n"
                "}\n"
            ),
        )
        _write(root, "usr/bin/omamobile-osk-watch", "#!/usr/bin/env python3\nprint('old')\n", 0o755)
        _write(root, "usr/bin/omamobile-cell-watch", "#!/usr/bin/env python3\nprint('old')\n", 0o755)
        _write(root, "usr/bin/omamobile-call-watch", "#!/usr/bin/env python3\nprint('old')\n", 0o755)
        _write(root, "etc/xdg/autostart/localsearch-3.desktop", "[Desktop Entry]\nName=LocalSearch\n")
        _write(root, "usr/share/omamobile/shell/plugins/omamobile.update/manifest.json", '{"keepLoaded": true}\n')
        _write(
            root,
            "usr/share/omamobile/shell/plugins/omamobile.quicksettings/tile-state.sh",
            (
                "#!/bin/sh\n"
                't() { "$@"; }\n'
                'have() { command -v "$1" >/dev/null 2>&1; }\n'
                "state=${OMAMOBILE_SIT_STATE:-/run/omamobile-sit/state.json}\n"
                'if have omamobile-sit && [ -r "$state" ] && have python3; then\n'
                '  echo "data=on"\n'
                "else\n"
                '  echo "data=none"\n'
                "fi\n"
            ),
            0o755,
        )
        _write(
            root,
            "usr/share/omamobile/shell/plugins/omamobile.quicksettings/TilesModel.js",
            'var tiles = ["mobile-data", "rotation-lock", "airplane", "location", "wifi"];\n',
        )
        _write(
            root,
            "usr/share/omamobile/squeekboard/keyboards/us.yaml",
            'buttons:\n  BackSpace:\n    icon: "edit-clear-symbolic"\n',
        )
        _write(root, "usr/share/omarchy/bin/omarchy-shell", "#!/bin/sh\necho ok\n", 0o755)
        _write(root, "usr/share/omarchy/shell/Commons/Color.qml", "QtObject {\n  property string name: ''\n}\n")
        (root / "usr/lib/firefox").mkdir(parents=True, exist_ok=True)
        _write(root, "usr/lib/firefox/distribution/policies.json", "{}\n")
        _write(root, "usr/bin/omarchy-launch-webapp", '#!/bin/bash\nexec chromium --app="$1"\n', 0o755)
        _write(root, "usr/share/applications/uuctl.desktop", "[Desktop Entry]\nName=uuctl\n")
        _write(
            root,
            "usr/bin/omamobile-launch",
            '#!/usr/bin/env python3\ndef matchers(app_id, entry):\n    """(window classes, web-app host) that mean this app is already open."""\n    return set(), None\n',
            0o755,
        )
        _write(root, "usr/local/bin/uwsm-app", '#!/usr/bin/env bash\nexec "$@"\n', 0o755)
        _write(
            root,
            "usr/share/omamobile/shell/plugins/omamobile.fingerprint/Fingerprint.qml",
            "Item {\n  Timer {\n    interval: root.screenOpen ? 500 : 2000\n    repeat: true\n    running: root.shown || root.screenOpen || (root.sensor === null && root.stackInstalled)\n  }\n}\n",
        )
        _write(
            root,
            "usr/share/omamobile/shell/plugins/omamobile.home/owl/OwlScheduler.qml",
            (
                "Item {\n"
                "  id: scheduler\n"
                "  property bool paused: false\n"
                "  property var clients: []\n"
                "  readonly property bool framing: frames.running\n"
                "  Timer {\n"
                "    id: seconds\n"
                "    running: true\n"
                "  }\n"
                "  Timer {\n"
                "    id: frames\n"
                "    running: !scheduler.paused && scheduler.framesWanted\n"
                "  }\n"
                "}\n"
            ),
        )
        _write(
            root,
            "usr/share/omarchy/shell/plugins/menu/Menu.qml",
            (
                "Item {\n"
                "  function selectFromPointer(index, item, mouse) {\n"
                "    if (!pointerGate.moved(item, mouse)) return\n"
                "  }\n"
                "  Item {\n"
                "          ListView {\n"
                "            id: resultList\n"
                "            anchors.fill: parent\n"
                "            model: displayModel\n"
                "            clip: true\n"
                "          }\n"
                "  }\n"
                "}\n"
            ),
        )

    def test_patch_all_applies_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            self._seed_synthetic_rootfs(root)

            first = MOD.patch_all(root, uid=os.getuid(), gid=os.getgid(), display_mode="1080x2400@120", bottom_inset=16)
            self.assertTrue(all(first.values()), f"Expected all patches to apply on first run, got: {first}")

            # Snapshot file contents after first pass
            snap1 = {
                p.relative_to(root).as_posix(): p.read_bytes()
                for p in sorted(root.rglob("*"))
                if p.is_file() and not p.is_symlink()
            }

            second = MOD.patch_all(root, uid=os.getuid(), gid=os.getgid(), display_mode="1080x2400@120", bottom_inset=16)
            self.assertFalse(any(second.values()), f"Expected zero changes on second run, got: {second}")

            snap2 = {
                p.relative_to(root).as_posix(): p.read_bytes()
                for p in sorted(root.rglob("*"))
                if p.is_file() and not p.is_symlink()
            }
            self.assertEqual(snap1, snap2)

            # Spot-check key invariants
            self.assertIn('mode = "1080x2400@120"', (root / "home/andy/.config/hypr/monitors.lua").read_text())
            self.assertIn('output = "WAYLAND-1"', (root / "home/andy/.config/hypr/monitors.lua").read_text())
            self.assertTrue((root / "home/andy/.local/state/omarchy/done/first-run-user").is_file())
            self.assertFalse((root / "home/andy/.local/state/omarchy/notifications/old.json").exists())
            qs = (root / "usr/share/omamobile/shell/plugins/omamobile.quicksettings/QuickSettings.qml").read_text()
            self.assertIn("andy-ipc-inproc-v15", qs)
            self.assertIn("andy-bottom-swipe-dismiss", qs)
            self.assertIn("andy-bottom-edge-dismiss-v3", qs)
            self.assertLess(qs.index("bottomDismissStrip"), qs.index("component BoundTile:"))
            self.assertIn("andy-audio-ringer-v1", qs)
            self.assertIn("omarchy-audio-output-volume", qs)
            sw = (root / "usr/share/omamobile/shell/plugins/omamobile.switcher/Switcher.qml").read_text()
            self.assertIn("andy-switcher-instant-v8", sw)
            self.assertIn("cacheBuffer: Math.max(4000, width * 8)", sw)
            self.assertNotIn("cacheBuffer: 0", sw)
            self.assertNotIn("live: true", sw)
            self.assertTrue((root / "usr/bin/omamobile-call-watch.py").is_file())
            self.assertIn("andy-tile-state-jq-v1", (root / "usr/share/omamobile/shell/plugins/omamobile.quicksettings/tile-state.sh").read_text())
            self.assertNotIn("python3 -I -c", (root / "usr/share/omamobile/shell/plugins/omamobile.quicksettings/tile-state.sh").read_text())
            self.assertIn('"mobile-data", "hotspot"', (root / "usr/share/omamobile/shell/plugins/omamobile.quicksettings/TilesModel.js").read_text())
            self.assertTrue((root / "usr/share/omarchy/bin/omarchy-launch-webapp").is_symlink())
            self.assertEqual(os.readlink(root / "usr/share/omarchy/bin/omarchy-launch-webapp"), "/usr/bin/omarchy-launch-webapp")

    def test_purge_chromium_notifications_resets_live_json_after_first_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            _write(root, "home/andy/.local/state/omarchy/done/first-run-user", "")
            live = _write(
                root,
                "home/andy/.local/state/omarchy/notifications/live.json",
                '[{"body":"Please install a Chromium-based browser"}]\n',
            )
            stale = _write(
                root,
                "home/andy/.local/state/omarchy/notifications/stale.json",
                '{"body":"Chromium-based browser required"}\n',
            )
            self.assertTrue(MOD.purge_chromium_notifications(root, os.getuid(), os.getgid()))
            self.assertEqual(live.read_text(encoding="utf-8"), "[]\n")
            self.assertFalse(stale.exists())
            self.assertFalse(MOD.purge_chromium_notifications(root, os.getuid(), os.getgid()))

    def test_tile_state_upgrades_legacy_python_patch_and_runs_with_jq(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            ts = _write(
                root,
                "usr/share/omamobile/shell/plugins/omamobile.quicksettings/tile-state.sh",
                """#!/bin/sh
t() { "$@"; }
have() { command -v "$1" >/dev/null 2>&1; }
state=${OMAMOBILE_SIT_STATE:-/run/omamobile-sit/state.json}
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
elif have omamobile-sit && [ -r "$state" ] && have python3; then
  echo "data=legacy"
fi
""",
                0o755,
            )
            self.assertTrue(MOD.patch_tile_state_and_tiles_model(root))
            self.assertFalse(MOD.patch_tile_state_and_tiles_model(root))
            patched = ts.read_text(encoding="utf-8")
            self.assertIn("andy-tile-state-jq-v1", patched)
            self.assertNotIn("python3 -I -c", patched)

            # Execute the patched tile-state.sh with a mock omamobile-mobile-network
            mock_bin = root / "mock-bin"
            _write(
                mock_bin,
                "omamobile-mobile-network",
                '#!/bin/sh\necho \'{"data":{"enabled":true},"signal":82,"carrier":"  Orange SK ","tech":"5G"}\'\n',
                0o755,
            )
            env = os.environ.copy()
            env["PATH"] = f"{mock_bin}:{env['PATH']}"
            env["OMAMOBILE_SIT_STATE"] = str(root / "missing-state.json")
            r = subprocess.run(["sh", str(ts)], env=env, capture_output=True, text=True, check=True)
            self.assertEqual(r.stdout.splitlines(), ["data=on", "data_signal=82", "data_status=Orange SK 5G"])


class TestRuntimeBinHelpers(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._td.name)
        self.sock_path = self.tmp / "org.andy.Framework"
        self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._srv.bind(str(self.sock_path))
        self._srv.listen(1)

        self.mock_bin = self.tmp / "bin"
        self.log_file = self.tmp / "andy.log"
        self.state_file = self.tmp / "state.json"
        self._set_mock_state(
            {
                "org.andy.Audio.GetVolume:music": {"percent": 40, "muted": False},
                "org.andy.Audio.GetVolume:ring": {"percent": 70, "muted": False},
                "org.andy.Audio.GetVolume:voice_call": {"percent": 60, "muted": False},
                "org.andy.Audio.SetVolume": {"percent": 55, "muted": False},
                "org.andy.Audio.GetRinger": {
                    "ringer": {"mode": "vibrate", "doNotDisturb": False, "vibrateOnRing": False, "haptics": True}
                },
                "org.andy.Audio.SetRinger": {},
                "org.andy.Telephony.GetState": {
                    "state": {
                        "present": True,
                        "simReady": True,
                        "registration": "home",
                        "mobileData": True,
                        "dataRoaming": False,
                        "airplaneMode": False,
                        "operatorName": "Orange",
                        "accessTechnology": "5G",
                        "signalQuality": 76,
                        "calls": [{"state": "active"}],
                    }
                },
                "org.andy.Telephony.SetAirplaneMode": {},
                "org.andy.Telephony.SetMobileData": {},
                "org.andy.Telephony.SetDataRoaming": {},
                "org.andy.Location.GetState": {"state": {"available": True, "enabled": True}},
                "org.andy.Location.SetEnabled": {},
                "org.andy.Auth.GetBiometrics": {"biometrics": {"available": True, "enrolled": 2}},
                "org.andy.Power.GetPowerSave": {"enabled": True},
                "org.andy.Power.SetPowerSave": {},
                "org.andy.Nfc.GetState": {"available": True, "enabled": False},
                "org.andy.Nfc.SetEnabled": {},
            }
        )
        mock_andy = f"""#!/usr/bin/env bash
set -euo pipefail
if [[ "${{1:-}}" != "call" ]]; then exit 2; fi
shift
method="$1"
params="${{2:-}}"
[[ -n "$params" ]] || params='{{}}'
printf '%s %s\\n' "$method" "$params" >> "{self.log_file}"
key="$method"
if [[ "$method" == "org.andy.Audio.GetVolume" ]]; then
    stream=$(printf '%s' "$params" | jq -r '.stream // "music"')
    key="${{method}}:${{stream}}"
fi
jq -e --arg k "$key" '.[$k]' "{self.state_file}"
"""
        _write(self.mock_bin, "andy", mock_andy, 0o755)
        _write(self.mock_bin, "omarchy-osd", '#!/usr/bin/env bash\necho "OSD:$*"\n', 0o755)

    def tearDown(self) -> None:
        self._srv.close()
        self._td.cleanup()

    def _set_mock_state(self, state: dict) -> None:
        self.state_file.write_text(json.dumps(state), encoding="utf-8")

    def _run(self, tool: str, *args: str, with_socket: bool = True) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["PATH"] = f"{self.mock_bin}:{env['PATH']}"
        env["HOME"] = str(self.tmp / "home")
        env["XDG_CACHE_HOME"] = str(self.tmp / "cache")
        env["XDG_STATE_HOME"] = str(self.tmp / "state")
        env["ANDY_FRAMEWORK_SOCKET"] = str(self.sock_path if with_socket else self.tmp / "missing.sock")
        return subprocess.run([str(BIN_DIR / tool), *args], env=env, capture_output=True, text=True)

    def test_all_bin_scripts_executable_and_valid_syntax(self) -> None:
        scripts = sorted(p for p in BIN_DIR.iterdir() if p.is_file())
        self.assertGreaterEqual(len(scripts), 12)
        for p in scripts:
            st = p.stat()
            self.assertTrue(bool(st.st_mode & stat.S_IXUSR), f"{p.name} is not executable")
            first_line = p.read_text(encoding="utf-8").splitlines()[0]
            shell = "sh" if first_line.strip() == "#!/bin/sh" else "bash"
            r = subprocess.run([shell, "-n", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f"{shell} -n failed for {p.name}: {r.stderr}")

    def test_zero_python3_in_runtime_ui_helpers(self) -> None:
        for name in (
            "omarchy-audio-output-volume",
            "omamobile-gnss",
            "omamobile-fp-enroll",
            "powerprofilesctl",
            "omamobile-mobile-network",
            "rfkill",
        ):
            txt = (BIN_DIR / name).read_text(encoding="utf-8")
            self.assertNotIn("python3", txt, f"{name} must not spawn python3")

    def test_audio_output_volume_commands(self) -> None:
        r = self._run("omarchy-audio-output-volume", "state")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual(
            data,
            {
                "mediaPercent": 40,
                "ringPercent": 70,
                "callPercent": 60,
                "ringerMode": "vibrate",
                "vibrateOnRing": False,
                "haptics": True,
                "inCall": True,
                "ringing": False,
                "muted": False,
            },
        )

        r_set = self._run("omarchy-audio-output-volume", "set", "125.9", "ring")
        self.assertEqual(r_set.returncode, 0, r_set.stderr)
        self.assertEqual(json.loads(r_set.stdout), {"percent": 55, "muted": False})
        self.assertIn('org.andy.Audio.SetVolume {"percent":100,"stream":"ring"}', self.log_file.read_text())

        r_rg = self._run("omarchy-audio-output-volume", "ringer", "normal")
        self.assertEqual(r_rg.returncode, 0, r_rg.stderr)
        self.assertEqual(json.loads(r_rg.stdout)["ringerMode"], "vibrate")
        self.assertIn('org.andy.Audio.SetRinger {"mode":"normal"}', self.log_file.read_text())

        r_vib = self._run("omarchy-audio-output-volume", "vibrate", "off")
        self.assertEqual(r_vib.returncode, 0, r_vib.stderr)
        self.assertIn('org.andy.Audio.SetRinger {"vibrateOnRing":false,"haptics":false}', self.log_file.read_text())

        r_dnd_on = self._run("omarchy-audio-output-volume", "dnd", "on")
        self.assertEqual(r_dnd_on.returncode, 0, r_dnd_on.stderr)
        self.assertEqual((self.tmp / "cache/andy-pre-dnd-ringer").read_text().strip(), "vibrate")
        r_dnd_off = self._run("omarchy-audio-output-volume", "dnd", "off")
        self.assertEqual(r_dnd_off.returncode, 0, r_dnd_off.stderr)
        self.assertIn('org.andy.Audio.SetRinger {"mode":"vibrate","doNotDisturb":false}', self.log_file.read_text())

        r_raise = self._run("omarchy-audio-output-volume", "raise")
        self.assertEqual(r_raise.returncode, 0, r_raise.stderr)
        self.assertEqual(r_raise.stdout.strip(), "OSD:-i volume-high -p 55")

    def test_gnss_status_and_toggles(self) -> None:
        r = self._run("omamobile-gnss", "status")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout), {"installed": True, "location": "on", "running": "yes"})

        r_off = self._run("omamobile-gnss", "off")
        self.assertEqual(r_off.returncode, 0)
        self.assertIn('org.andy.Location.SetEnabled {"enabled":false}', self.log_file.read_text())

        r_tog = self._run("omamobile-gnss", "toggle")
        self.assertEqual(r_tog.returncode, 0)
        self.assertIn('org.andy.Location.SetEnabled {"enabled":false}', self.log_file.read_text())

        r_fb = self._run("omamobile-gnss", "status", with_socket=False)
        self.assertEqual(r_fb.returncode, 0)
        self.assertEqual(json.loads(r_fb.stdout), {"installed": False, "location": "off", "running": "no"})

    def test_fp_enroll(self) -> None:
        r = self._run("omamobile-fp-enroll", "list")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout), {"event": "fingers", "fingers": ["finger-1", "finger-2"]})

        self._set_mock_state({"org.andy.Auth.GetBiometrics": {"biometrics": {"available": False, "enrolled": 0}}})
        self.assertEqual(self._run("omamobile-fp-enroll", "list").returncode, 1)
        self.assertEqual(self._run("omamobile-fp-enroll", "list", with_socket=False).returncode, 1)

    def test_powerprofilesctl(self) -> None:
        r = self._run("powerprofilesctl", "get")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "power-saver")

        r_list = self._run("powerprofilesctl", "list")
        self.assertEqual(r_list.returncode, 0)
        self.assertIn("* power-saver:", r_list.stdout)

        r_set = self._run("powerprofilesctl", "set", "balanced")
        self.assertEqual(r_set.returncode, 0)
        self.assertIn('org.andy.Power.SetPowerSave {"enabled":false}', self.log_file.read_text())

        self.assertEqual(self._run("powerprofilesctl", "get", with_socket=False).returncode, 1)

    def test_mobile_network(self) -> None:
        r = self._run("omamobile-mobile-network", "status")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual(data["carrier"], "Orange")
        self.assertEqual(data["tech"], "5G")
        self.assertEqual(data["registration"], "home")
        self.assertEqual(data["signal"], 76)
        self.assertEqual(data["sim"], {"state": "ready", "pin_lock": "off"})
        self.assertEqual(data["data"], {"available": True, "enabled": True, "up": True})
        self.assertEqual(data["roaming"], {"allowed": False, "now": False})

        r_fb = self._run("omamobile-mobile-network", "status", with_socket=False)
        self.assertEqual(r_fb.returncode, 0)
        fb = json.loads(r_fb.stdout)
        self.assertEqual(fb["registration"], "searching")
        self.assertEqual(fb["signal"], -1)
        self.assertEqual(fb["sim"]["state"], "unknown")
        self.assertTrue(fb["roaming"]["allowed"])

    def test_rfkill(self) -> None:
        r = self._run("rfkill", "-rn", "-o", "TYPE,SOFT")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(
            r.stdout.splitlines(),
            ["wlan unblocked", "bluetooth unblocked", "wwan unblocked", "nfc blocked"],
        )

        r_fb = self._run("rfkill", "list", with_socket=False)
        self.assertEqual(r_fb.returncode, 0)
        self.assertEqual(r_fb.stdout.splitlines(), ["wlan unblocked", "bluetooth unblocked", "wwan unblocked"])

        r_blk = self._run("rfkill", "block", "wlan")
        self.assertEqual(r_blk.returncode, 0)
        self.assertIn('org.andy.Telephony.SetAirplaneMode {"enabled":true}', self.log_file.read_text())

        r_nfc = self._run("rfkill", "unblock", "nfc")
        self.assertEqual(r_nfc.returncode, 0)
        self.assertIn('org.andy.Nfc.SetEnabled {"enabled":true}', self.log_file.read_text())

    def test_quicksettings_repairs_corrupted_v1_bound_tile(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            qs = root / "usr/share/omamobile/shell/plugins/omamobile.quicksettings/QuickSettings.qml"
            _write(
                root,
                "usr/share/omamobile/shell/plugins/omamobile.quicksettings/QuickSettings.qml",
                """import QtQuick
Item {
  PanelWindow {
    id: win
    Item { id: shade }
  }
  component BoundTile: Item {
    id: tile
    // andy-bottom-edge-dismiss-v1: always-reachable bottom swipe-up dismiss strip
    Item {
      id: bottomDismissStrip
      Rectangle {
        width: 96
      }
      MouseArea {
        anchors.fill: parent
        property real startY: 0
        onPressed: function(mouse) { startY = mouse.y; drag.offset = 0 }
        onReleased: {
          if (drag.offset < -Style.space(28)) root.dismiss()
          drag.offset = 0
        }
        onCanceled: drag.offset = 0
      }
    }
  }
}
""",
            )
            self.assertTrue(MOD.patch_quicksettings_qml(root))
            out = qs.read_text(encoding="utf-8")
            bound_idx = out.index("component BoundTile:")
            self.assertIn("andy-bottom-edge-dismiss-v3", out[:bound_idx])
            self.assertNotIn("bottomDismissStrip", out[bound_idx:])
            self.assertNotIn("drag.offset", out[bound_idx:])
            self.assertNotIn("MouseArea", out[bound_idx:])
            # Idempotent on second run
            self.assertFalse(MOD.patch_quicksettings_qml(root))

    def test_menu_scroll_and_quicksettings_scroll_timer_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            menu = _write(
                root,
                "usr/share/omarchy/shell/plugins/menu/Menu.qml",
                """import QtQuick
Item {
  function selectFromPointer(index, item, mouse) {
    if (!pointerGate.moved(item, mouse)) return
    if (!root.rowSelectable(index)) return
    root.cursorActive = true
    root.selectedIndex = index
  }
  Item {
          ListView {
            id: resultList
            anchors.fill: parent
            model: displayModel
            clip: true
            spacing: 4
          }
  }
}
""",
            )
            qs = _write(
                root,
                "usr/share/omamobile/shell/plugins/omamobile.quicksettings/QuickSettings.qml",
                """import QtQuick
Item {
  Timer {
    interval: 3000
    repeat: true
    running: root.opened
    onTriggered: root.refreshNotifications()
  }
  PanelWindow {
    id: win
    Item { id: shade }
  }
  component BoundTile: Item {
    id: tile
  }
}
""",
            )
            self.assertTrue(MOD.patch_menu_scroll_qml(root))
            menu_out = menu.read_text(encoding="utf-8")
            self.assertIn("cacheBuffer: 2400", menu_out)
            self.assertIn("if (resultList.moving || resultList.dragging) return", menu_out)
            self.assertFalse(MOD.patch_menu_scroll_qml(root))

            self.assertTrue(MOD.patch_quicksettings_qml(root))
            qs_out = qs.read_text(encoding="utf-8")
            self.assertIn("andy-notif-event-driven", qs_out)
            self.assertIn("watchChanges: root.opened", qs_out)
            self.assertNotIn("interval: 3000", qs_out)
            self.assertFalse(MOD.patch_quicksettings_qml(root))

    def test_switcher_v6_ping_pong_and_stable_model_upgrade_from_v5(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            sw_src = """import QtQuick
import Quickshell
Item {
  id: root
  property bool opened: false
  readonly property var windows: {
    var list = ToplevelManager.toplevels.values.slice()
    list.reverse()
    return list
  }
  PanelWindow {
    id: overlay

    visible: root.opened
    anchors { top: true; bottom: true; left: true; right: true }

    onVisibleChanged: if (visible) cards.centreOn(0)

    ListView {
      id: cards
      highlightMoveDuration: 180
      model: root.windows
      delegate: Item {
        id: slot
        required property var modelData
        required property int index
        Rectangle {
          id: card
          // andy-switcher-instant-v5
          ScreencopyView { id: preview; live: false }
          Timer {
            id: saveThumb
            interval: 350
            onTriggered: {}
          }
          property bool closing: false
        }
      }
    }
  }
}
"""
            sw = _write(root, "usr/share/omamobile/shell/plugins/omamobile.switcher/Switcher.qml", sw_src)
            lb = _write(
                root,
                "usr/share/omarchy/shell/plugins/lock/LockBattery.qml",
                "import QtQuick\nimport Quickshell.Io\nItem {\n  Timer {\n    interval: 15000\n    repeat: true\n    running: battery.lit\n  }\n}\n",
            )
            self.assertTrue(MOD.patch_inproc_ipc(root))
            self.assertTrue(MOD.patch_switcher_thumbnails(root))
            self.assertTrue(MOD.patch_idle_timers(root))

            out = sw.read_text(encoding="utf-8")
            self.assertIn("andy-switcher-resident-v3", out)
            self.assertIn("andy-switcher-stable-model-v1", out)
            self.assertIn("andy-switcher-instant-v8", out)
            self.assertIn("property int captureNudge: 0", out)
            self.assertIn("nudgeCommit", out)
            self.assertIn("onActiveToplevelChanged", out)
            self.assertIn("model: windowModel", out)
            self.assertIn("required property int winId", out)
            self.assertIn("id: previewA", out)
            self.assertIn("id: previewB", out)
            self.assertIn("cacheBuffer: Math.max(4000, width * 8)", out)
            self.assertNotIn("cacheBuffer: 0", out)
            self.assertNotIn("saveThumb", out)
            self.assertEqual(out.count("{"), out.count("}"), "Unbalanced braces in patched Switcher.qml")

            lb_out = lb.read_text(encoding="utf-8")
            self.assertIn("import Quickshell\n", lb_out)
            self.assertIn('Quickshell.env("ANDY_RUNTIME_DIR") === ""', lb_out)

            # Strict idempotence on second pass
            self.assertFalse(MOD.patch_switcher_thumbnails(root))
            self.assertFalse(MOD.patch_idle_timers(root))

    def test_screen_corners_qml_universal_adaptation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            qs = _write(
                root,
                "usr/share/omamobile/shell/plugins/omamobile.quicksettings/QuickSettings.qml",
                """import QtQuick
import Quickshell
import Quickshell.Io
Item {
  id: root
  readonly property string pluginId: (manifest && manifest.id) || "omamobile.quicksettings"
  BorderSurface {
    id: sheet
      borderSpec: Border.surfaceSpec("popups", "border", Commons.Color.popups.border, Math.max(1, Style.space(2)))
      radius: Style.cornerRadius
      padding: root.pad
  }
  BorderSurface {
    id: shade
      borderSpec: Border.surfaceSpec("popups", "border", Commons.Color.popups.border, Math.max(1, Style.space(2)))
      radius: Style.cornerRadius
      padding: root.pad
  }
}
""",
            )
            launcher = _write(
                root,
                "usr/share/omamobile/shell/plugins/omamobile.launcher/Launcher.qml",
                """import QtQuick
import Quickshell
import Quickshell.Io
Item {
  id: root
  readonly property int inputHeight: Math.max(48, Style.space(48))
  readonly property int bottomCornerInset: 22
  readonly property int dockHeight: inputHeight + Style.spacing.xxl * 2 + bottomCornerInset
  Item {
        SearchPill {
          anchors.fill: parent
          anchors.margins: Style.spacing.xxl
          anchors.bottomMargin: Style.spacing.xxl + root.bottomCornerInset
        }
  }
    Rectangle {
      id: sheet
      objectName: "drawer"
    }
  component SearchPill: BorderSurface {
    id: pill

    property string placeholder: ""
    signal tapped()
    signal held()

    radius: Style.cornerRadius
  }
}
""",
            )
            sw = _write(
                root,
                "usr/share/omamobile/shell/plugins/omamobile.switcher/Switcher.qml",
                """import QtQuick
import Quickshell
Item {
  id: root
  readonly property string pluginId: (manifest && manifest.id) || "omamobile.switcher"
  Rectangle {
          id: card
          radius: Style.cornerRadius
          clip: true
  }
}
""",
            )
            bar = _write(
                root,
                "usr/share/omamobile/shell/plugins/omamobile.bar/Bar.qml",
                """import QtQuick
import Quickshell
import Quickshell.Io
Item {
  id: root
  property var deviceCutout: ({})
  FileView {
    path: (Quickshell.env("OMAMOBILE_SHELL_SHARE") || "/usr/share/omamobile/shell") + "/bar-cutout.json"
    printErrors: false
    onLoaded: root.deviceCutout = StatusModel.parseCutout(text())
  }
}
""",
            )
            self.assertTrue(MOD.patch_screen_corners_qml(root, bottom_inset=22))
            qs_out = qs.read_text(encoding="utf-8")
            self.assertIn("andy-screen-corners-v2", qs_out)
            self.assertIn("topLeftRadius: Math.max(Style.cornerRadius, Math.max(0, root.screenTopRadius - Style.gapsOut))", qs_out)
            self.assertIn("bottomLeftRadius: Style.cornerRadius", qs_out)
            self.assertIn("bottomLeftRadius: Math.max(Style.cornerRadius, Math.max(0, root.screenBottomRadius - Style.gapsOut))", qs_out)
            self.assertIn("bottomPadding: root.pad + root.screenBottomInset", qs_out)
            self.assertEqual(qs_out.count("{"), qs_out.count("}"))

            l_out = launcher.read_text(encoding="utf-8")
            self.assertIn("andy-screen-corners-v3", l_out)
            self.assertIn("dockMarginV", l_out)
            self.assertIn("anchors.topMargin: root.dockMarginV", l_out)
            self.assertIn("anchors.bottomMargin: root.dockMarginV", l_out)
            self.assertIn("anchors.leftMargin: root.screenCornerSideMargin", l_out)
            self.assertIn("topLeftRadius: 0", l_out)
            self.assertIn("bottomLeftRadius: Math.max(Style.cornerRadius, root.screenBottomRadius)", l_out)
            self.assertIn("root.screenBottomRadius > 0 ?", l_out)
            self.assertEqual(l_out.count("{"), l_out.count("}"))

            sw_out = sw.read_text(encoding="utf-8")
            self.assertNotIn("andy-screen-corners-v1", sw_out)
            self.assertIn("radius: Style.cornerRadius\n          clip: true\n", sw_out)
            self.assertEqual(sw_out.count("{"), sw_out.count("}"))

            bar_out = bar.read_text(encoding="utf-8")
            self.assertIn("andy-user-bar-cutout-v1", bar_out)
            self.assertEqual(bar_out.count("{"), bar_out.count("}"))

            # Idempotent on second pass
            self.assertFalse(MOD.patch_screen_corners_qml(root, bottom_inset=22))

    def test_touch_gestures_full_suite_and_idempotence(self) -> None:
        """Verify patch_touch_gestures against full real upstream QML + live-like upgraded QML."""
        up_env = os.environ.get("OMAMOBILE_UPSTREAM_DIR", "")
        up_plugins = (
            pathlib.Path(up_env) / "packages/omamobile-shell/plugins"
            if up_env
            else pathlib.Path(__file__).resolve().parents[2].parent / "omamobile/packages/omamobile-shell/plugins"
        )
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            # Minimal synthetic fixtures if upstream checkout is absent, else real upstream copies
            if up_plugins.is_dir():
                import shutil
                shutil.copytree(up_plugins, root / "usr/share/omamobile/shell/plugins")
            else:
                self._seed_synthetic_rootfs(root)
                _write(
                    root,
                    "usr/share/omamobile/shell/plugins/omamobile.back/Back.qml",
                    "Item {\n  readonly property int edge: 14\n  component EdgeWindow: PanelWindow {\n    visible: !root.fullscreenOnScreen\n    DragHandler { id: swipe }\n    Rectangle {\n        id: arrow\n    }\n  }\n}\n",
                )
                _write(
                    root,
                    "usr/share/omamobile/shell/plugins/omamobile.back/BackModel.js",
                    "var THRESHOLD = 56\nfunction fires(inward, across, threshold) {\n  var t = threshold > 0 ? threshold : THRESHOLD\n  var i = Number(inward) || 0\n  return i >= t && Math.abs(Number(across) || 0) < i\n}\n",
                )
                _write(
                    root,
                    "usr/share/omamobile/shell/plugins/omamobile.home/HomePager.qml",
                    "ListView {\n  boundsBehavior: Flickable.StopAtBounds\n}\n",
                )

            _write(
                root,
                "usr/share/omarchy/shell/plugins/notifications/Toast.qml",
                """Item {
  id: card
  property real swipeOffset: 0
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
  }
}
""",
            )
            _write(
                root,
                "usr/share/omarchy/shell/plugins/lock/LockGlance.qml",
                """Item {
  id: glance
  Item {
      Text {
        id: hint
      }
    MouseArea {
      id: swipe
      property real dragY: 0
    }
  }
  // Edge back-swipe from left or right screen edge on the PIN keypad returns to lockscreen glance.
  Repeater { model: [true, false] }
}
""",
            )

            res1 = MOD.patch_all(root, uid=os.getuid(), gid=os.getgid(), bottom_inset=22)
            self.assertTrue(res1["touch_gestures"])

            # Cross-plugin link files installed
            self.assertTrue((root / "usr/share/omamobile/shell/plugins/omamobile.switcher/SwitcherLink.js").is_file())
            self.assertTrue((root / "usr/share/omamobile/shell/plugins/omamobile.switcher/SwitcherLinkClient.qml").is_file())
            self.assertTrue((root / "usr/share/omamobile/shell/plugins/omamobile.quicksettings/ShadeLink.js").is_file())
            self.assertTrue((root / "usr/share/omamobile/shell/plugins/omamobile.quicksettings/ShadeLinkClient.qml").is_file())

            # Launcher: pure bottom gestures, quick app switch, pause-to-switcher, invisible fullscreen strip, BackLink, 1:1 hyprmorph Lua wiring (zero GUI edits)
            launcher_txt = (root / "usr/share/omamobile/shell/plugins/omamobile.launcher/Launcher.qml").read_text()
            self.assertIn("andy-touch-gestures-v5", launcher_txt)
            self.assertIn("swipeY <= -85 && vy > -220", launcher_txt)
            self.assertIn("commitOpen(0, hadMorph)", launcher_txt)
            self.assertIn("omamobile-home-fullscreen", launcher_txt)
            self.assertIn("SwitcherLinkClient.qml", launcher_txt)
            self.assertIn("BackLinkClient.qml", launcher_txt)
            self.assertIn("cycleApp(", launcher_txt)
            self.assertIn("gesturePrepare(", launcher_txt)
            self.assertIn("gestureBegin(", launcher_txt)
            self.assertIn("root.goHome()", launcher_txt)
            self.assertIn("hl.plugin.hyprmorph.begin()", launcher_txt)
            self.assertIn("hl.plugin.hyprmorph.update(", launcher_txt)
            self.assertIn('hl.plugin.hyprmorph.finish("home")', launcher_txt)
            self.assertIn('hl.plugin.hyprmorph.finish("card-only",', launcher_txt)
            self.assertIn('hl.plugin.hyprmorph.finish("cancel")', launcher_txt)
            self.assertIn("interval: 110", launcher_txt)
            self.assertNotIn("if (swipeY < -18)", launcher_txt)
            self.assertNotIn("id: fsPill", launcher_txt)
            self.assertNotIn("id: pillRoot", launcher_txt)
            self.assertEqual(launcher_txt.count("{"), launcher_txt.count("}"))

            # Switcher: MRU, SwitcherLink, BackLink, 120Hz pre-warm & slide, deferred capture refresh, bottom swipe-up Home (zero GUI edits)
            sw_txt = (root / "usr/share/omamobile/shell/plugins/omamobile.switcher/Switcher.qml").read_text()
            self.assertIn("andy-touch-gestures-v1", sw_txt)
            self.assertIn('import "SwitcherLink.js" as SwitcherLink', sw_txt)
            self.assertIn("SwitcherLink.publish(root)", sw_txt)
            self.assertIn("function cycleApp(direction)", sw_txt)
            self.assertIn("function gesturePrepare()", sw_txt)
            self.assertIn("id: switcherTicker", sw_txt)
            self.assertIn("id: switcherSettle", sw_txt)
            self.assertIn("id: openRefresh", sw_txt)
            self.assertIn("property bool captureBlocked: false", sw_txt)
            self.assertIn("id: captureUnblockTimer", sw_txt)
            self.assertIn("if (root.captureBlocked)", sw_txt)
            self.assertNotIn("(root.opened || root.gestureActive) ? switcherSheet", sw_txt)
            self.assertNotIn("Math.abs(slot.index - cards.currentIndex) <= 1", sw_txt)
            self.assertIn("bandHomeSwipe", sw_txt)
            self.assertIn("id: actionRow", sw_txt)
            self.assertIn("DragAndOvershootBounds", sw_txt)
            self.assertIn("BackLinkClient.qml", sw_txt)
            self.assertNotIn("topClearPill", sw_txt)
            self.assertNotIn("switcherHomeBar", sw_txt)
            self.assertNotIn("centerDist", sw_txt)
            self.assertNotIn("titleLbl", sw_txt)
            self.assertEqual(sw_txt.count("{"), sw_txt.count("}"))

            # Back: wider edge, velocity flick, active in fullscreen (vanilla arrow untouched)
            back_txt = (root / "usr/share/omamobile/shell/plugins/omamobile.back/Back.qml").read_text()
            self.assertIn("readonly property int edge: 18", back_txt)
            self.assertIn("visible: true", back_txt)
            self.assertIn("lastInward", back_txt)
            self.assertNotIn("elastic edge pill", back_txt)
            self.assertEqual(back_txt.count("{"), back_txt.count("}"))

            # Bar + QuickSettings: split top bar, 1:1 ShadeLink, BackLink, smooth offset spring-back
            bar_txt = (root / "usr/share/omamobile/shell/plugins/omamobile.bar/Bar.qml").read_text()
            self.assertIn("isControlCenterZone", bar_txt)
            self.assertIn("ShadeLinkClient.qml", bar_txt)
            self.assertEqual(bar_txt.count("{"), bar_txt.count("}"))

            qs_txt = (root / "usr/share/omamobile/shell/plugins/omamobile.quicksettings/QuickSettings.qml").read_text()
            self.assertIn("ShadeLink.publish(root)", qs_txt)
            self.assertIn("BackLinkClient.qml", qs_txt)
            self.assertIn("qsMaskTarget", qs_txt)
            self.assertIn("Behavior on offset", qs_txt)
            self.assertEqual(qs_txt.count("{"), qs_txt.count("}"))

            # Toast + LockGlance (zero visual elements added)
            toast_txt = (root / "usr/share/omarchy/shell/plugins/notifications/Toast.qml").read_text()
            self.assertIn("swipeOffsetY", toast_txt)
            self.assertEqual(toast_txt.count("{"), toast_txt.count("}"))

            lock_txt = (root / "usr/share/omarchy/shell/plugins/lock/LockGlance.qml").read_text()
            self.assertNotIn("lockHomePill", lock_txt)
            self.assertIn("Behavior on dragY", lock_txt)
            self.assertIn("glance.show()", lock_txt)
            self.assertEqual(lock_txt.count("{"), lock_txt.count("}"))

            # Strict idempotence on second pass
            res2 = MOD.patch_all(root, uid=os.getuid(), gid=os.getgid(), bottom_inset=22)
            self.assertFalse(res2["touch_gestures"])

    def test_upstream_shell_fixes_and_idempotence(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            _write(
                root,
                "usr/share/omamobile/shell/plugins/omamobile.home/owl/OwlScheduler.qml",
                (
                    "Item {\n"
                    "  id: scheduler\n"
                    "  property bool paused: false\n"
                    "  property var clients: []\n"
                    "  readonly property bool framing: frames.running\n"
                    "  onPausedChanged: {\n"
                    "    if (!scheduler.paused) scheduler.tick()\n"
                    "    scheduler.armTick()\n"
                    "  }\n"
                    "  function armTick() {\n"
                    "    seconds.interval = Phone.tickDelay(Date.now(), scheduler.paused)\n"
                    "    seconds.restart()\n"
                    "  }\n"
                    "  Timer {\n"
                    "    id: seconds\n"
                    "    running: true\n"
                    "  }\n"
                    "  Timer {\n"
                    "    id: frames\n"
                    "    running: !scheduler.paused && scheduler.framesWanted\n"
                    "  }\n"
                    "}\n"
                ),
            )
            _write(
                root,
                "usr/share/omamobile/shell/plugins/omamobile.home/Home.qml",
                (
                    "Item {\n"
                    "  readonly property var appLibrary: shell && shell.appLibrary ? shell.appLibrary : localLibrary.item\n"
                    "  Loader {\n"
                    "    id: localLibrary\n"
                    "    active: !!root.shell && !root.shell.appLibrary\n"
                    "    sourceComponent: Component { OmarchyServices.AppLibrary { } }\n"
                    "  }\n"
                    "  property int appsRevision: 0\n"
                    "  Connections {\n"
                    "    target: DesktopEntries.applications\n"
                    "    function onValuesChanged() {\n"
                    "      root.appsRevision += 1\n"
                    "      if (root.waitingForApps) root.makeDefault(false)\n"
                    "    }\n"
                    "  }\n"
                    "  Timer {\n"
                    "    interval: 2000\n"
                    "    repeat: true\n"
                    '    running: root.owlBacklight !== ""\n'
                    "    onTriggered: blPower.reload()\n"
                    "  }\n"
                    "  Owl.OwlScheduler { id: owlSchedulerObject; paused: root.owlPaused }\n"
                    "}\n"
                ),
            )
            _write(
                root,
                "usr/share/omamobile/shell/plugins/omamobile.home/HomeSheets.qml",
                (
                    "Item {\n"
                    "          image: sheets.home.appLibrary.iconSource(modelData.entry.icon)\n"
                    "          title: sheets.home.appLibrary.entryName(modelData.entry)\n"
                    '          subtitle: sheets.home.appLibrary.entrySubtext(modelData.entry) || ""\n'
                    "}\n"
                ),
            )
            _write(
                root,
                "usr/share/omamobile/shell/plugins/omamobile.launcher/Launcher.qml",
                (
                    "Item {\n"
                    "  function open(payloadJson) {\n"
                    "    var gesture = payload.gesture === true\n"
                    '    query = ""\n'
                    "  }\n"
                    "  function close() {\n"
                    "    if (input.activeFocus) sheet.forceActiveFocus()\n"
                    "    opened = false\n"
                    '    query = ""\n'
                    "    homeSwipe = false\n"
                    "    pulling = false\n"
                    "  }\n"
                    "  NumberAnimation {\n"
                    "    id: settle\n"
                    "    onFinished: root.settled(settle.toOpen)\n"
                    "  }\n"
                    "  PanelWindow {\n"
                    "    visible: true\n"
                    "    mask: Region { item: root.opened ? sheet : null }\n"
                    "    Rectangle {\n"
                    "      id: sheet\n"
                    '      objectName: "drawer"\n'
                    "      width: parent.width\n"
                    "    }\n"
                    "  }\n"
                    "}\n"
                ),
            )
            _write(
                root,
                "usr/share/omamobile/shell/plugins/omamobile.quicksettings/WifiModel.js",
                (
                    "function sameRows(a, b) { return false }\n"
                    'if (typeof module !== "undefined") {\n'
                    "  module.exports = {\n"
                    "    sameRows: sameRows\n"
                    "  }\n"
                    "}\n"
                ),
            )
            _write(
                root,
                "usr/share/omamobile/shell/plugins/omamobile.quicksettings/WifiPanel.qml",
                (
                    "Item {\n"
                    "  function syncRows(force) {\n"
                    "    if (holdSync && !force) return\n"
                    "    if (!WifiModel.sameRows(next, entries)) entries = next\n"
                    "  }\n"
                    "  PanelWindow {\n"
                    "    BorderSurface {\n"
                    "      id: panel\n"
                    "      Column {\n"
                    "        anchors.bottomMargin: panel.contentBottomInset\n"
                    "        ListView {\n"
                    "          readonly property real pullThreshold: Style.space(70)\n"
                    "          onDragEnded: if (contentY < originY - pullThreshold) root.rescan()\n"
                    "        }\n"
                    "      }\n"
                    "    }\n"
                    "  }\n"
                    "}\n"
                ),
            )
            _write(
                root,
                "usr/share/omamobile/shell/plugins/omamobile.quicksettings/BluetoothPanel.qml",
                (
                    "Item {\n"
                    "  PanelWindow {\n"
                    "    BorderSurface {\n"
                    "      id: panel\n"
                    "      Column {\n"
                    "        anchors.bottomMargin: panel.contentBottomInset\n"
                    "      }\n"
                    "    }\n"
                    "  }\n"
                    "}\n"
                ),
            )
            _write(
                root,
                "usr/share/omarchy/shell/plugins/notifications/Service.qml",
                (
                    "import QtQuick\n"
                    "import qs.Commons\n"
                    "Item {\n"
                    "  readonly property real deckHeight: t >= 1 ? layout.height\n"
                    "                                            : deckWas + (layout.height - deckWas) * t\n"
                    "  PanelWindow {\n"
                    "      mask: Region { item: surface.showingNotifications ? deck : null }\n"
                    "      Item {\n"
                    "        Item {\n"
                    "          id: deck\n"
                    "        }\n"
                    "      }\n"
                    "  }\n"
                    "}\n"
                ),
            )
            _write(
                root,
                "usr/share/omarchy/shell/plugins/lock/Service.qml",
                (
                    "Item {\n"
                    "  WlSessionLockSurface {\n"
                    "    id: lockSurface\n"
                    "    // Right-to-left languages read this window mirrored.\n"
                    '    Binding { target: lockSurface.contentItem; property: "LayoutMirroring.enabled"; value: Commons.I18n.rightToLeft }\n'
                    '    Binding { target: lockSurface.contentItem; property: "LayoutMirroring.childrenInherit"; value: true }\n'
                    "  }\n"
                    "}\n"
                ),
            )
            _write(
                root,
                "usr/share/omarchy/shell/plugins/lock/LockView.qml",
                "Item {\n  id: root\n  property string backgroundPath: \"\"\n}\n",
            )
            _write(
                root,
                "usr/share/omarchy/shell/plugins/menu/Menu.qml",
                (
                    "Item {\n"
                    "  function rebuildItemsFromSources() {\n"
                    "    if (!skipGuards && root.defaultMenuSettled && root.userMenuSettled) root.evaluateGuards()\n"
                    "  }\n"
                    "  FileView {\n"
                    "    onLoadFailed: { root.defaultMenuSettled = true; if (root.userMenuSettled) root.evaluateGuards() }\n"
                    "  }\n"
                    "  property bool guardsPending: false\n"
                    "  function evaluateGuards() {\n"
                    "    root.guardsPending = false\n"
                    "  }\n"
                    "  Process {\n"
                    "    onExited: {\n"
                    "      if (root.guardsPending) Qt.callLater(function() { root.evaluateGuards() })\n"
                    "    }\n"
                    "  }\n"
                    "}\n"
                ),
            )

            self.assertTrue(MOD.patch_upstream_shell_fixes(root))
            # Verify each upstream adaptation landed with balanced braces
            owl_txt = (root / "usr/share/omamobile/shell/plugins/omamobile.home/owl/OwlScheduler.qml").read_text()
            self.assertIn("property bool stopped: false", owl_txt)
            self.assertIn("onClientsChanged: scheduler.armTick()", owl_txt)
            self.assertEqual(owl_txt.count("{"), owl_txt.count("}"))

            home_txt = (root / "usr/share/omamobile/shell/plugins/omamobile.home/Home.qml").read_text()
            self.assertIn("stopped: root.owlPanelOff", home_txt)
            self.assertIn("running: root.owlBacklight !== \"\" && !root.appOnScreen", home_txt)
            self.assertIn("drawerLibrary", home_txt)
            self.assertIn("appsSettle", home_txt)
            self.assertEqual(home_txt.count("{"), home_txt.count("}"))

            launcher_txt = (root / "usr/share/omamobile/shell/plugins/omamobile.launcher/Launcher.qml").read_text()
            self.assertIn("visible: needed", launcher_txt)
            self.assertIn("function cancelDrawerGestures()", launcher_txt)
            self.assertIn("enabled: root.opened", launcher_txt)
            self.assertEqual(launcher_txt.count("{"), launcher_txt.count("}"))

            wifi_js = (root / "usr/share/omamobile/shell/plugins/omamobile.quicksettings/WifiModel.js").read_text()
            self.assertIn("function resolveScrollAnchor(", wifi_js)
            wifi_qml = (root / "usr/share/omamobile/shell/plugins/omamobile.quicksettings/WifiPanel.qml").read_text()
            self.assertIn("WifiModel.resolveScrollAnchor(", wifi_qml)
            self.assertIn("id: swipeStrip", wifi_qml)
            self.assertEqual(wifi_qml.count("{"), wifi_qml.count("}"))

            bt_qml = (root / "usr/share/omamobile/shell/plugins/omamobile.quicksettings/BluetoothPanel.qml").read_text()
            self.assertIn("id: swipeStrip", bt_qml)
            self.assertEqual(bt_qml.count("{"), bt_qml.count("}"))

            notif_qml = (root / "usr/share/omarchy/shell/plugins/notifications/Service.qml").read_text()
            self.assertIn("BackgroundEffect.blurRegion", notif_qml)
            self.assertIn("id: blurBounds", notif_qml)
            self.assertIn("Number(layout && layout.width)", notif_qml)
            self.assertEqual(notif_qml.count("{"), notif_qml.count("}"))

            lock_svc_qml = (root / "usr/share/omarchy/shell/plugins/lock/Service.qml").read_text()
            self.assertNotIn("lockSurface.contentItem", lock_svc_qml)
            self.assertEqual(lock_svc_qml.count("{"), lock_svc_qml.count("}"))
            lock_view_qml = (root / "usr/share/omarchy/shell/plugins/lock/LockView.qml").read_text()
            self.assertIn("LayoutMirroring.enabled: Commons.I18n.rightToLeft", lock_view_qml)
            self.assertEqual(lock_view_qml.count("{"), lock_view_qml.count("}"))

            menu_qml = (root / "usr/share/omarchy/shell/plugins/menu/Menu.qml").read_text()
            self.assertIn("function requestGuardEvaluation()", menu_qml)
            self.assertIn("root.guardsDirty = true", menu_qml)
            self.assertEqual(menu_qml.count("{"), menu_qml.count("}"))

            # Idempotence on second pass
            self.assertFalse(MOD.patch_upstream_shell_fixes(root))

    def test_omarchy_launch_app_zero_systemd_shim(self):
        shim = BIN_DIR / "omarchy-launch-app"
        self.assertTrue(shim.is_file())
        env = dict(os.environ)
        env["ANDY_RUNTIME_DIR"] = "/run/andy"
        env["QS_DISABLE_DMABUF"] = "1"
        res = subprocess.run(
            [str(shim), "-p", "Description=Test", "--", "sh", "-c", 'printf "%s|%s|%s" "${QS_DISABLE_DMABUF:-unset}" "$GTK_IM_MODULE" "$1"', "_", "hello"],
            env=env,
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertEqual(res.stdout, "unset|wayland|hello")

    def test_session_and_shell_hygiene_and_firefox_v4(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            (root / "usr/share/applications").mkdir(parents=True)
            (root / "usr/lib/firefox/defaults/pref").mkdir(parents=True)
            _write(
                root,
                "usr/bin/omarchy-launch-shell",
                (
                    "#!/bin/bash\n"
                    "run_shell() {\n"
                    "  local startup_background\n"
                    "  local -a device_env=()\n"
                    '  startup_background=$(readlink -f "$HOME/.local/state/omarchy/current/background" 2>/dev/null)\n'
                    "  mapfile -d '' -t device_env < <(shell_env)\n"
                    '  env "${device_env[@]}" \\\n'
                    '    OMARCHY_STARTUP_BACKGROUND="$startup_background" QS_DISABLE_FILE_WATCHER=1 QS_NO_RELOAD_POPUP=1 \\\n'
                    '    systemd-cat -t omarchy-shell -- quickshell -n -p "$OMARCHY_PATH/shell" &\n'
                    "}\n\n"
                    "compositor_alive() {\n"
                    "  return 0\n"
                    "}\n"
                ),
            )
            _write(
                root,
                "usr/share/omamobile/shell/plugins/omamobile.quicksettings/Tile.qml",
                (
                    "BorderSurface {\n"
                    "  id: root\n"
                    "  property bool longPress: false\n"
                    "  TapHandler {\n"
                    "    id: touch\n"
                    "      onTapped: root.clicked()\n"
                    "      // Handling longPressed is what stops the release from also tapping.\n"
                    "      onLongPressed: if (root.details || root.longPress) root.detailsRequested()\n"
                    "  }\n"
                    "}\n"
                ),
            )
            _write(
                root,
                "usr/share/omarchy/shell/plugins/notifications/Toast.qml",
                (
                    "Item {\n"
                    "  id: card\n"
                    "  property real swipeOffset: 0\n"
                    "  readonly property bool ticking: Number(row.duration || 0) > 0 && !paused && !replyOpen\n"
                    "}\n"
                ),
            )
            _write(
                root,
                "usr/share/omarchy/shell/Commons/Style.qml",
                (
                    "Singleton {\n"
                    "  id: root\n"
                    "  property bool reduceMotion: false\n"
                    '  function check(text) { root.reduceMotion = JSON.parse(text || "{}").bool === false }\n'
                    "}\n"
                ),
            )

            self.assertTrue(MOD.patch_firefox_and_launchers(root))
            self.assertTrue(MOD.patch_session_and_shell_hygiene(root))

            ff_cfg = (root / "usr/lib/firefox/andy.cfg").read_text()
            self.assertIn("andy-ff-v4", ff_cfg)
            self.assertIn("browser.tabs.unloadOnLowMemory", ff_cfg)
            self.assertIn("apz.gtk.kinetic_scroll.enabled", ff_cfg)
            self.assertIn("min-width: 0 !important", ff_cfg)

            term = (root / "usr/share/applications/org.omarchy.terminal.desktop").read_text()
            self.assertIn("StartupWMClass=org.omarchy.terminal", term)

            ls_txt = (root / "usr/bin/omarchy-launch-shell").read_text()
            self.assertIn("prune_quickshell_runtime", ls_txt)
            self.assertIn("--no-detailed-logs", ls_txt)
            self.assertIn("MALLOC_CONF=", ls_txt)

            tile_txt = (root / "usr/share/omamobile/shell/plugins/omamobile.quicksettings/Tile.qml").read_text()
            self.assertIn("property bool touchSpent: false", tile_txt)
            self.assertIn("if (!root.touchSpent) root.clicked()", tile_txt)
            self.assertEqual(tile_txt.count("{"), tile_txt.count("}"))

            toast_txt = (root / "usr/share/omarchy/shell/plugins/notifications/Toast.qml").read_text()
            self.assertIn("readonly property bool fingerHeld: touchHold.active", toast_txt)
            self.assertIn("&& !fingerHeld", toast_txt)
            self.assertEqual(toast_txt.count("{"), toast_txt.count("}"))

            style_txt = (root / "usr/share/omarchy/shell/Commons/Style.qml").read_text()
            self.assertIn("readonly property bool softwareRenderer:", style_txt)
            self.assertIn("root.hyprAnimationsDisabled =", style_txt)
            self.assertEqual(style_txt.count("{"), style_txt.count("}"))

            # Strict idempotence on second pass
            self.assertFalse(MOD.patch_firefox_and_launchers(root))
            self.assertFalse(MOD.patch_session_and_shell_hygiene(root))

    def test_touch_gestures_upgrade_and_deduplication(self) -> None:
        """Upgrading from a prior marker prefix or repairing duplicated QML properties must never duplicate properties."""
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            # 1) Simulate a DrawerSwipe.qml with both a legacy marker block and a duplicated shadeLink block
            _write(
                root,
                "usr/share/omamobile/shell/plugins/omamobile.home/DrawerSwipe.qml",
                """import QtQuick
import qs.Commons as Commons
import "HomeModel.js" as HomeModel

Item {
  id: swipe
  // andy-legacy-gestures-v3: 1:1 swipe-down Notification Shade + swipe-up App Drawer
  Loader {
    id: shadeLink
    source: Qt.resolvedUrl("../omamobile.quicksettings/ShadeLinkClient.qml")
  }
  readonly property var shadeRef: shadeLink.item ? shadeLink.item.shade : null

  // andy-touch-gestures-v3: 1:1 swipe-down Notification Shade + swipe-up App Drawer
  Loader {
    id: shadeLink
    source: Qt.resolvedUrl("../omamobile.quicksettings/ShadeLinkClient.qml")
  }
  readonly property var shadeRef: shadeLink.item ? shadeLink.item.shade : null

  Item {
    anchors.fill: parent
    DragHandler { id: drag }
  }
}
""",
            )
            # 2) Simulate a QuickSettings.qml with legacy marker + duplicated sheet visible: line
            _write(
                root,
                "usr/share/omamobile/shell/plugins/omamobile.quicksettings/QuickSettings.qml",
                """// andy-touch-gestures-v4
// andy-legacy-gestures-v4
import QtQuick
import "WifiModel.js" as WifiModel
import "ShadeLink.js" as ShadeLink

Item {
  id: root
  // andy-legacy-gestures-v3: ShadeLink + BackLink + interruptible 1:1 pull-down with projected velocity
  property bool pullActive: false
  Component.onCompleted: { refreshProbe(); ShadeLink.publish(root) }
  Component.onDestruction: ShadeLink.withdraw(root)

  PanelWindow {
    visible: true
    mask: Region { item: root.opened ? qsMaskTarget : null }
    Item { id: qsMaskTarget; anchors.fill: parent }

    BorderSurface {
      id: sheet
      objectName: "sheet"
      visible: root.opened || root.pullActive || root.reveal > 0
      visible: root.opened || root.pullActive || root.reveal > 0
    }
  }
}
""",
            )

            self.assertTrue(MOD.patch_touch_gestures(root))

            ds_txt = (root / "usr/share/omamobile/shell/plugins/omamobile.home/DrawerSwipe.qml").read_text()
            self.assertEqual(ds_txt.count("id: shadeLink"), 1)
            self.assertEqual(ds_txt.count("readonly property var shadeRef:"), 1)
            self.assertIn("andy-touch-gestures-v3", ds_txt)
            self.assertEqual(ds_txt.count("{"), ds_txt.count("}"))

            qs_txt = (root / "usr/share/omamobile/shell/plugins/omamobile.quicksettings/QuickSettings.qml").read_text()
            self.assertEqual(qs_txt.count("visible: root.opened || root.pullActive || root.reveal > 0"), 1)
            self.assertEqual(qs_txt.count("property bool pullActive:"), 1)
            self.assertEqual(qs_txt.count("ShadeLink.withdraw(root)"), 1)
            self.assertEqual(qs_txt.count("{"), qs_txt.count("}"))

            # Strict idempotence on second pass
            self.assertFalse(MOD.patch_touch_gestures(root))


if __name__ == "__main__":
    unittest.main()
