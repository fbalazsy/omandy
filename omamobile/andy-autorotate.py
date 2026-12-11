#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Full-system orientation arbiter for Hyprland + omamobile-shell + Android VirtualDisplays.

Unifies three event-driven sources with zero polling:
  1. Hardware accelerometer orientation via standard `net.hadess.SensorProxy` (exported by `andyd`).
  2. User rotation lock (`$XDG_STATE_HOME/omamobile/rotation-lock`) & lockscreen portrait policy.
  3. Foreground window orientation hints from `org.andy.Display` (`AppOrientationHints` /
     `OrientationHintsChanged`) and `$XDG_RUNTIME_DIR/andy-orient/<class>` (set dynamically by
     any embedded Android app via Android's `TaskStackListener.onActivityRequestedOrientationChanged`
     or static manifest `android:screenOrientation`, e.g. games & fullscreen video).

System policy (identical across Linux and Android apps, zero per-app hardcoding):
  - Lockscreen active -> always portrait (`transform = 0`).
  - Focused window requests `landscape` -> natural landscape (`transform = 3`, camera left).
  - Focused window requests `sensor_landscape` / `user_landscape` -> `transform = 1` if the
    phone is physically `left-up` (camera right), otherwise `transform = 3` (camera left).
    Overrides rotation-lock just like iOS/Android games & fullscreen video, and automatically
    restores portrait/locked orientation when leaving the window.
  - Focused window requests `reverse_landscape` -> `transform = 1`.
  - Focused window requests `portrait` / `sensor_portrait` / `user_portrait` -> `transform = 0`.
  - Focused window requests `reverse_portrait` -> `transform = 2`.
  - Focused window has `auto` / no hint (Home, Linux apps, non-locked Android apps):
      * Rotation lock ON  -> stay at user-locked transform (default `0` portrait).
      * Rotation lock OFF -> follow physical accelerometer (`normal->0`, `left-up->1`, `right-up->3`;
        `bottom-up->2` only when `full_sensor` is requested, otherwise hold last non-inverted).

Preserves the monitor's exact refresh rate and updates
`input:touchdevice:transform` in sync so 240 Hz touch stays 1:1 aligned across all rotations.
"""
import argparse
import json
import os
import signal
import socket
import subprocess
import sys

SENSOR_BUS = "net.hadess.SensorProxy"
SENSOR_PATH = "/net/hadess/SensorProxy"
DISPLAY_BUS = "org.andy.Display"
DISPLAY_PATH = "/org/andy/Display"

SENSOR_TO_TRANSFORM = {
    "normal": 0,
    "left-up": 1,
    "bottom-up": 2,
    "right-up": 3,
}

# Natural landscape on phones (camera on left, top edge rotated 90 deg CCW -> compositor rotates 270 deg CCW = transform 3).
NATURAL_LANDSCAPE_TRANSFORM = 3
REVERSE_LANDSCAPE_TRANSFORM = 1


def log(msg):
    print(f"andy-autorotate: {msg}", file=sys.stderr, flush=True)


def lock_file_path():
    state = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(state, "omamobile", "rotation-lock")


def orient_hint_dir():
    rdir = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    return os.path.join(rdir, "andy-orient")


def resolve_target_transform(
    *,
    screen_locked: bool,
    rotation_locked: bool,
    locked_transform: int,
    sensor_orientation: str,
    window_hint: str,
    current_transform: int,
) -> int:
    """Pure deterministic orientation arbiter (tested directly in unit tests)."""
    if screen_locked:
        return 0

    hint = (window_hint or "auto").strip().lower()
    sensor_t = SENSOR_TO_TRANSFORM.get(sensor_orientation, 0)

    if hint == "landscape":
        return NATURAL_LANDSCAPE_TRANSFORM
    if hint in ("sensor_landscape", "user_landscape"):
        if sensor_orientation == "left-up":
            return REVERSE_LANDSCAPE_TRANSFORM
        if sensor_orientation == "right-up":
            return NATURAL_LANDSCAPE_TRANSFORM
        # If already in either landscape side, keep it; otherwise enter natural landscape.
        if current_transform in (NATURAL_LANDSCAPE_TRANSFORM, REVERSE_LANDSCAPE_TRANSFORM):
            return current_transform
        return NATURAL_LANDSCAPE_TRANSFORM
    if hint == "reverse_landscape":
        return REVERSE_LANDSCAPE_TRANSFORM
    if hint in ("portrait", "sensor_portrait", "user_portrait"):
        return 0
    if hint == "reverse_portrait":
        return 2
    if hint == "locked":
        return current_transform

    # Generic / auto / full_sensor / unspecified window (Home, Linux apps, resizable Android apps)
    if rotation_locked:
        return locked_transform

    if sensor_t == 2 and hint != "full_sensor":
        # Avoid accidental upside-down flips on normal portrait/landscape apps unless full_sensor requested.
        return current_transform if current_transform in (0, 1, 3) else 0
    return sensor_t


def hyprctl(*args):
    try:
        return subprocess.run(["hyprctl", *args], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return subprocess.CompletedProcess(args, 1, "", "")


def shell_locked(dry_run=False):
    if dry_run:
        return os.environ.get("OMAMOBILE_TEST_LOCKED") == "1"
    try:
        r = subprocess.run(["omarchy-shell", "lock", "isLocked"], capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.stdout.strip() == "true"


def get_monitor_info(preferred_name=None):
    """Returns (name, width, height, refresh_hz, scale, transform) of the active monitor."""
    r = hyprctl("-j", "monitors")
    try:
        mons = json.loads(r.stdout or "[]")
    except json.JSONDecodeError:
        mons = []
    for m in mons:
        if preferred_name is None or m.get("name") == preferred_name:
            w = int(m.get("width") or 1080)
            h = int(m.get("height") or 2400)
            hz = int(round(float(m.get("refreshRate") or 60.0)))
            scale = float(m.get("scale") or 2.25)
            tr = int(m.get("transform") or 0)
            return m.get("name"), w, h, hz, scale, tr
    return None, 1080, 2400, 60, 2.25, 0


def get_active_window_class():
    r = hyprctl("-j", "activewindow")
    try:
        w = json.loads(r.stdout or "{}")
    except json.JSONDecodeError:
        return ""
    if not isinstance(w, dict):
        return ""
    return str(w.get("class") or "").strip()


def apply_transform(transform, monitor_name=None, dry_run=False):
    if dry_run:
        mon, w, h, hz, scale = (monitor_name or "WAYLAND-1", 1080, 2400, 60, 2.25)
    else:
        mon, w, h, hz, scale, cur_tr = get_monitor_info(monitor_name)
        if mon is None:
            log("no monitor found")
            return False
        if cur_tr == transform:
            return True

    mode = f"{w}x{h}@{hz}"
    lua = (
        f'hl.monitor({{ output = "{mon}", mode = "{mode}", position = "0x0", '
        f'scale = {scale:g}, transform = {transform} }}); '
        f'hl.config({{ input = {{ touchdevice = {{ transform = {transform}, output = "{mon}" }} }} }})'
    )
    if dry_run:
        log(f"would run: hyprctl eval {lua!r}")
        return True

    r = hyprctl("eval", lua)
    if r.returncode != 0 or "error" in (r.stdout + r.stderr).lower():
        hyprctl("keyword", "monitor", f"{mon},{mode},0x0,{scale:g},transform,{transform}")
        hyprctl("keyword", "input:touchdevice:transform", str(transform))
        hyprctl("keyword", "input:touchdevice:output", mon)
    log(f"{mon}: mode={mode} scale={scale:g} transform={transform}")
    return True


def read_hint_file(window_class):
    if not window_class:
        return ""
    safe = "".join(c if (c.isalnum() or c in "._-") else "_" for c in window_class)
    p = os.path.join(orient_hint_dir(), safe)
    try:
        with open(p, "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def hypr_socket2_path():
    his = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    rdir = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    if not his:
        hypr_dir = os.path.join(rdir, "hypr")
        if os.path.isdir(hypr_dir):
            entries = sorted(os.listdir(hypr_dir))
            for e in entries:
                cand = os.path.join(hypr_dir, e, ".socket2.sock")
                if os.path.exists(cand):
                    return cand
        return None
    cand = os.path.join(rdir, "hypr", his, ".socket2.sock")
    return cand if os.path.exists(cand) else None


def run_daemon(args):
    import gi
    gi.require_version("Gio", "2.0")
    gi.require_version("GLibUnix", "2.0")
    from gi.repository import Gio, GLib, GLibUnix  # noqa: E402

    class Arbiter:
        def __init__(self):
            self.bus = Gio.bus_get_sync(
                Gio.BusType.SESSION if args.session else Gio.BusType.SYSTEM,
                None,
            )
            self.sensor_claimed = False
            self.sensor_orientation = "normal"
            self.current_transform = 0
            self.locked_transform = 0
            self.active_class = get_active_window_class() if not args.dry_run else ""
            self.dbus_hints = {}
            self.lock_poll_id = 0
            self.was_screen_locked = False
            self.hypr_sock = None
            self.hypr_buf = b""
            self.hypr_watch_id = 0

            # 1. Watch net.hadess.SensorProxy
            self.bus.signal_subscribe(
                SENSOR_BUS,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                SENSOR_PATH,
                None,
                Gio.DBusSignalFlags.NONE,
                self._on_sensor_props_changed,
            )
            Gio.bus_watch_name_on_connection(
                self.bus,
                SENSOR_BUS,
                Gio.BusNameWatcherFlags.NONE,
                self._on_sensor_appeared,
                self._on_sensor_vanished,
            )

            # 2. Watch org.andy.Display OrientationHintsChanged
            self.bus.signal_subscribe(
                DISPLAY_BUS,
                DISPLAY_BUS,
                "OrientationHintsChanged",
                DISPLAY_PATH,
                None,
                Gio.DBusSignalFlags.NONE,
                self._on_display_hints_changed,
            )
            Gio.bus_watch_name_on_connection(
                self.bus,
                DISPLAY_BUS,
                Gio.BusNameWatcherFlags.NONE,
                self._on_display_appeared,
                None,
            )

            # 3. Watch rotation-lock file
            lock_f = Gio.File.new_for_path(lock_file_path())
            os.makedirs(os.path.dirname(lock_file_path()), exist_ok=True)
            self.lock_mon = lock_f.monitor_file(Gio.FileMonitorFlags.NONE, None)
            self.lock_mon.connect("changed", lambda *_: self._on_lock_file_changed())

            # 4. Watch $XDG_RUNTIME_DIR/andy-orient/ directory for instant C client hints
            os.makedirs(orient_hint_dir(), exist_ok=True)
            hint_dir = Gio.File.new_for_path(orient_hint_dir())
            self.hint_mon = hint_dir.monitor_directory(Gio.FileMonitorFlags.NONE, None)
            self.hint_mon.connect("changed", lambda *_: self._reconcile())

            # 5. Connect to Hyprland .socket2.sock (zero-polling activewindow tracking)
            self._connect_hypr_socket2()

            # Read initial state
            if not args.dry_run:
                _, _, _, _, _, cur_tr = get_monitor_info(args.monitor)
                self.current_transform = cur_tr
                self.locked_transform = cur_tr if cur_tr in (0, 1, 3) else 0
                self._sync_surface_host_transform(cur_tr)
            self._reconcile()

        def _sync_surface_host_transform(self, transform):
            if args.dry_run:
                return
            try:
                self.bus.call_sync(
                    DISPLAY_BUS,
                    DISPLAY_PATH,
                    DISPLAY_BUS,
                    "SetDisplayTransform",
                    GLib.Variant("(u)", (int(transform) & 3,)),
                    None,
                    Gio.DBusCallFlags.NONE,
                    2000,
                    None,
                )
            except GLib.Error as e:
                log(f"SetDisplayTransform({transform}): {e.message}")

        def _call_sensor(self, method):
            try:
                self.bus.call_sync(
                    SENSOR_BUS, SENSOR_PATH, SENSOR_BUS, method,
                    None, None, Gio.DBusCallFlags.NONE, 3000, None,
                )
                return True
            except GLib.Error as e:
                log(f"sensor {method}: {e.message}")
                return False

        def _get_prop(self, bus_name, path, iface, prop):
            try:
                v = self.bus.call_sync(
                    bus_name, path, "org.freedesktop.DBus.Properties", "Get",
                    GLib.Variant("(ss)", (iface, prop)),
                    GLib.VariantType.new("(v)"),
                    Gio.DBusCallFlags.NONE, 3000, None,
                )
                return v.unpack()[0]
            except GLib.Error:
                return None

        def _rotation_locked(self):
            return os.path.exists(lock_file_path())

        def _active_hint(self):
            if not self.active_class:
                return "auto"
            h = self.dbus_hints.get(self.active_class)
            if h:
                return h
            fh = read_hint_file(self.active_class)
            if fh:
                return fh
            return "auto"

        def _update_sensor_claim(self):
            # Claim accelerometer whenever rotation is unlocked OR active app uses sensor_landscape/full_sensor.
            hint = self._active_hint()
            want_claim = (not self._rotation_locked()) or (hint in ("sensor_landscape", "user_landscape", "full_sensor"))
            if want_claim and not self.sensor_claimed:
                if self._call_sensor("ClaimAccelerometer"):
                    self.sensor_claimed = True
                    ori = self._get_prop(SENSOR_BUS, SENSOR_PATH, SENSOR_BUS, "AccelerometerOrientation")
                    if isinstance(ori, str) and ori in SENSOR_TO_TRANSFORM:
                        self.sensor_orientation = ori
            elif not want_claim and self.sensor_claimed:
                if self._call_sensor("ReleaseAccelerometer"):
                    self.sensor_claimed = False

        def _on_sensor_appeared(self, *_):
            if not self._get_prop(SENSOR_BUS, SENSOR_PATH, SENSOR_BUS, "HasAccelerometer"):
                log("SensorProxy reports HasAccelerometer=false")
                return
            self._update_sensor_claim()
            self._reconcile()

        def _on_sensor_vanished(self, *_):
            self.sensor_claimed = False

        def _on_display_appeared(self, *_):
            self._sync_surface_host_transform(self.current_transform)
            raw = self._get_prop(DISPLAY_BUS, DISPLAY_PATH, DISPLAY_BUS, "AppOrientationHints")
            if isinstance(raw, str) and raw:
                self._ingest_hints_json(raw)
                self._reconcile()

        def _on_display_hints_changed(self, _conn, _sender, _path, _iface, _sig, params):
            try:
                raw = params.unpack()[0]
                self._ingest_hints_json(raw)
                self._reconcile()
            except Exception as e:
                log(f"OrientationHintsChanged parse error: {e}")

        def _ingest_hints_json(self, raw):
            try:
                obj = json.loads(raw)
                if isinstance(obj, dict):
                    self.dbus_hints = {str(k): str(v) for k, v in obj.items() if v}
            except json.JSONDecodeError:
                pass

        def _on_sensor_props_changed(self, _conn, _sender, _path, _iface, _sig, params):
            _iface_name, changed, _ = params.unpack()
            ori = changed.get("AccelerometerOrientation")
            if isinstance(ori, str) and ori in SENSOR_TO_TRANSFORM:
                self.sensor_orientation = ori
                self._reconcile()

        def _on_lock_file_changed(self):
            if self._rotation_locked():
                # Lock at current non-forced transform (if currently forced landscape by a game, lock to portrait 0).
                hint = self._active_hint()
                if hint in ("landscape", "sensor_landscape", "user_landscape", "reverse_landscape"):
                    self.locked_transform = 0
                else:
                    self.locked_transform = self.current_transform if self.current_transform in (0, 1, 3) else 0
                log(f"rotation locked (locked_transform={self.locked_transform})")
            else:
                log("rotation unlocked (auto-rotate)")
            self._update_sensor_claim()
            self._reconcile()

        def _connect_hypr_socket2(self):
            path = hypr_socket2_path()
            if not path:
                GLib.timeout_add_seconds(2, self._retry_hypr_socket2)
                return
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(path)
                s.setblocking(False)
                self.hypr_sock = s
                self.hypr_buf = b""
                self.hypr_watch_id = GLib.io_add_watch(
                    s.fileno(),
                    GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR,
                    self._on_hypr_event,
                )
                log(f"connected to Hyprland event socket {path}")
            except OSError as e:
                log(f"hypr socket2 connect failed: {e}")
                GLib.timeout_add_seconds(2, self._retry_hypr_socket2)

        def _retry_hypr_socket2(self):
            if self.hypr_sock is None:
                self._connect_hypr_socket2()
            return False

        def _on_hypr_event(self, _fd, cond):
            if cond & (GLib.IO_HUP | GLib.IO_ERR):
                self._close_hypr_sock()
                GLib.timeout_add_seconds(2, self._retry_hypr_socket2)
                return False
            try:
                chunk = self.hypr_sock.recv(4096)
            except OSError:
                return True
            if not chunk:
                self._close_hypr_sock()
                GLib.timeout_add_seconds(2, self._retry_hypr_socket2)
                return False
            self.hypr_buf += chunk
            changed = False
            while b"\n" in self.hypr_buf:
                line_b, self.hypr_buf = self.hypr_buf.split(b"\n", 1)
                line = line_b.decode("utf-8", "replace")
                if line.startswith("activewindow>>"):
                    rest = line[len("activewindow>>"):]
                    cls = rest.split(",", 1)[0].strip()
                    if cls != self.active_class:
                        self.active_class = cls
                        changed = True
                elif line.startswith("closewindow>>") or line.startswith("workspace>>"):
                    cls = get_active_window_class()
                    if cls != self.active_class:
                        self.active_class = cls
                        changed = True
            if changed:
                self._update_sensor_claim()
                self._reconcile()
            return True

        def _close_hypr_sock(self):
            if self.hypr_sock is not None:
                try:
                    self.hypr_sock.close()
                except OSError:
                    pass
                self.hypr_sock = None
            self.hypr_watch_id = 0

        def _reconcile(self):
            locked_screen = shell_locked(args.dry_run)
            hint = self._active_hint()
            target = resolve_target_transform(
                screen_locked=locked_screen,
                rotation_locked=self._rotation_locked(),
                locked_transform=self.locked_transform,
                sensor_orientation=self.sensor_orientation,
                window_hint=hint,
                current_transform=self.current_transform,
            )
            if target != self.current_transform:
                if apply_transform(target, args.monitor, args.dry_run):
                    self.current_transform = target
                    self._sync_surface_host_transform(target)

            # Only check lock state while non-portrait (when already portrait, unlock triggers
            # Hyprland activewindow>> events directly, avoiding 1 Hz subprocess wakeups while locked).
            if self.current_transform != 0 and not self.lock_poll_id:
                self.lock_poll_id = GLib.timeout_add_seconds(2, self._lock_poll_tick)

        def _lock_poll_tick(self):
            locked_screen = shell_locked(args.dry_run)
            if self.was_screen_locked and not locked_screen and not args.dry_run:
                # Re-query active window on unlock: while locked, Hyprland may have emitted
                # an empty activewindow>> event and won't re-emit when the session unlocks.
                self.active_class = get_active_window_class()
                self._update_sensor_claim()
            self.was_screen_locked = locked_screen
            self._reconcile()
            if self.current_transform != 0:
                return True
            self.lock_poll_id = 0
            return False

    Arbiter()
    loop = GLib.MainLoop()
    GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, loop.quit)
    GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, loop.quit)
    loop.run()
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--monitor", help="Hyprland monitor output name (default: first monitor)")
    ap.add_argument("--dry-run", action="store_true", help="Log hyprctl calls without executing them")
    ap.add_argument("--session", action="store_true", help="Use session D-Bus instead of system D-Bus")
    args = ap.parse_args(argv)
    return run_daemon(args)


if __name__ == "__main__":
    sys.exit(main())
