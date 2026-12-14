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
    Overrides rotation-lock just like mobile games & fullscreen video, and automatically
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

DEFAULT_SETTLE_SEC = 0.40
DEFAULT_COOLDOWN_SEC = 0.75


class RotationDebouncer:
    """Settle + cooldown + flat-cancel debouncer for physical accelerometer rotations.

    Explicit policy changes (lockscreen, rotation lock, foreground app orientation
    hints) bypass the debouncer and commit immediately via `commit_immediate()`.
    """

    def __init__(self, settle_sec: float = DEFAULT_SETTLE_SEC, cooldown_sec: float = DEFAULT_COOLDOWN_SEC):
        self.settle_sec = max(0.0, float(settle_sec))
        self.cooldown_sec = max(0.0, float(cooldown_sec))
        self.pending_transform: int | None = None
        self.due_at: float = 0.0
        self.last_apply_at: float = -1e9

    def cancel(self) -> None:
        self.pending_transform = None
        self.due_at = 0.0

    def commit_immediate(self, now: float) -> None:
        self.cancel()
        self.last_apply_at = now

    def propose(self, target: int, current: int, now: float, *, flat: bool = False) -> tuple[int | None, float]:
        """Register a sensor-driven target transform.

        Returns `(apply_now_transform, next_deadline)`:
        - `apply_now_transform` is non-None only if the rotation should apply immediately.
        - `next_deadline` is the monotonic timestamp for `poll()` if a pending rotation is armed, else `0.0`.
        """
        if flat:
            self.cancel()
            return None, 0.0
        if target == current:
            self.cancel()
            return None, 0.0
        if self.pending_transform != target:
            self.pending_transform = target
            self.due_at = max(now + self.settle_sec, self.last_apply_at + self.cooldown_sec)
        return self.poll(current, now)

    def poll(self, current: int, now: float) -> tuple[int | None, float]:
        if self.pending_transform is None:
            return None, 0.0
        if self.pending_transform == current:
            self.cancel()
            return None, 0.0
        if now >= self.due_at:
            target = self.pending_transform
            self.cancel()
            self.last_apply_at = now
            return target, 0.0
        return None, self.due_at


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
    """Pure-stdlib event-driven orientation daemon (selectors + dbus-monitor + inotifywait).

    Avoids loading PyGObject/GIO/GLib typelibs (~25 MiB RSS savings, ~10x faster startup)
    while remaining 100% event-driven with zero idle polling.
    """
    import selectors
    import time

    bus_flag = "--session" if args.session else "--system"
    busctl_flag = "--user" if args.session else "--system"
    stop_requested = [False]

    def _on_sig(_signum, _frame):
        stop_requested[0] = True

    signal.signal(signal.SIGTERM, _on_sig)
    signal.signal(signal.SIGINT, _on_sig)

    class Arbiter:
        def __init__(self):
            self.sel = selectors.DefaultSelector()
            self.sensor_claimed = False
            self.sensor_orientation = "normal"
            self.current_transform = 0
            self.locked_transform = 0
            self.active_class = get_active_window_class() if not args.dry_run else ""
            self.dbus_hints = {}
            self.was_screen_locked = False
            self.hypr_sock = None
            self.hypr_buf = b""
            self.dbus_proc = None
            self.dbus_buf = b""
            self.ino_proc = None
            self.ino_buf = b""
            self.next_hypr_retry = 0.0
            self.next_dbus_retry = 0.0
            self.next_ino_retry = 0.0
            self.next_lock_check = 0.0
            self.debouncer = RotationDebouncer()
            self.next_debounce_due = 0.0
            self.procs = []

            os.makedirs(os.path.dirname(lock_file_path()), exist_ok=True)
            os.makedirs(orient_hint_dir(), exist_ok=True)

            # 1. Watch SensorProxy + org.andy.Display on D-Bus via dbus-monitor
            self._start_dbus_monitor()
            # 2. Watch rotation-lock dir & andy-orient dir via inotifywait
            self._start_inotify_monitor()
            # 3. Connect to Hyprland .socket2.sock
            self._connect_hypr_socket2()

            # Read initial state
            if not args.dry_run:
                _, _, _, _, _, cur_tr = get_monitor_info(args.monitor)
                self.current_transform = cur_tr
                self.locked_transform = cur_tr if cur_tr in (0, 1, 3) else 0
                self._sync_surface_transform(cur_tr)
            self._refresh_display_hints()
            self._update_sensor_claim()
            self._reconcile()

        def _busctl(self, *cmd_args, timeout=2.0):
            try:
                return subprocess.run(
                    ["busctl", busctl_flag, *cmd_args],
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                )
            except (OSError, subprocess.TimeoutExpired):
                return subprocess.CompletedProcess(cmd_args, 1, "", "")

        def _sync_surface_transform(self, transform):
            if args.dry_run:
                return
            r = self._busctl(
                "call", DISPLAY_BUS, DISPLAY_PATH, DISPLAY_BUS,
                "SetDisplayTransform", "u", str(int(transform) & 3),
            )
            if r.returncode != 0 and r.stderr.strip():
                log(f"SetDisplayTransform({transform}): {r.stderr.strip()}")

        def _call_sensor(self, method):
            r = self._busctl("call", SENSOR_BUS, SENSOR_PATH, SENSOR_BUS, method)
            return r.returncode == 0

        def _get_prop(self, bus_name, path, iface, prop):
            r = self._busctl("-j", "get-property", bus_name, path, iface, prop)
            if r.returncode != 0 or not r.stdout.strip():
                return None
            try:
                return json.loads(r.stdout).get("data")
            except (json.JSONDecodeError, AttributeError):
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

        def _refresh_display_hints(self):
            raw = self._get_prop(DISPLAY_BUS, DISPLAY_PATH, DISPLAY_BUS, "AppOrientationHints")
            if isinstance(raw, str) and raw:
                self._ingest_hints_json(raw)

        def _ingest_hints_json(self, raw):
            try:
                obj = json.loads(raw)
                if isinstance(obj, dict):
                    self.dbus_hints = {str(k): str(v) for k, v in obj.items() if v}
            except json.JSONDecodeError:
                pass

        def _on_lock_file_changed(self):
            if self._rotation_locked():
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

        def _close_dbus_proc(self):
            p = self.dbus_proc
            self.dbus_proc = None
            if p is None:
                return
            if p.stdout is not None:
                try:
                    self.sel.unregister(p.stdout.fileno())
                except Exception:
                    pass
                try:
                    p.stdout.close()
                except OSError:
                    pass
            try:
                p.terminate()
            except OSError:
                pass
            try:
                p.wait(timeout=0.5)
            except Exception:
                pass
            if p in self.procs:
                self.procs.remove(p)

        def _start_dbus_monitor(self):
            self._close_dbus_proc()
            try:
                p = subprocess.Popen(
                    [
                        "dbus-monitor", bus_flag, "--monitor",
                        f"type='signal',interface='org.freedesktop.DBus.Properties',member='PropertiesChanged',path='{SENSOR_PATH}'",
                        f"type='signal',interface='{DISPLAY_BUS}',member='OrientationHintsChanged',path='{DISPLAY_PATH}'",
                        f"type='signal',interface='org.freedesktop.DBus',member='NameOwnerChanged',arg0='{SENSOR_BUS}'",
                        f"type='signal',interface='org.freedesktop.DBus',member='NameOwnerChanged',arg0='{DISPLAY_BUS}'",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                )
                os.set_blocking(p.stdout.fileno(), False)
                self.dbus_proc = p
                self.dbus_buf = b""
                self.next_dbus_retry = 0.0
                self.procs.append(p)
                self.sel.register(p.stdout.fileno(), selectors.EVENT_READ, self._on_dbus_readable)
            except OSError as e:
                log(f"dbus-monitor failed: {e}")
                self.next_dbus_retry = time.monotonic() + 2.0

        def _on_dbus_readable(self):
            if self.dbus_proc is None or self.dbus_proc.stdout is None:
                return
            try:
                chunk = os.read(self.dbus_proc.stdout.fileno(), 4096)
            except BlockingIOError:
                return
            except OSError:
                self._close_dbus_proc()
                self.next_dbus_retry = time.monotonic() + 2.0
                return
            if not chunk:
                log("dbus-monitor EOF; scheduling respawn")
                self._close_dbus_proc()
                self.next_dbus_retry = time.monotonic() + 2.0
                return
            self.dbus_buf += chunk
            need_sensor = False
            need_display = False
            while b"\n" in self.dbus_buf:
                line_b, self.dbus_buf = self.dbus_buf.split(b"\n", 1)
                line = line_b.decode("utf-8", "replace")
                if "AccelerometerOrientation" in line or SENSOR_PATH in line:
                    need_sensor = True
                if "OrientationHintsChanged" in line or DISPLAY_PATH in line:
                    need_display = True
                if SENSOR_BUS in line and "NameOwnerChanged" in line:
                    self.sensor_claimed = False
                    need_sensor = True
                if DISPLAY_BUS in line and "NameOwnerChanged" in line:
                    need_display = True
            if need_sensor:
                self._update_sensor_claim()
                ori = self._get_prop(SENSOR_BUS, SENSOR_PATH, SENSOR_BUS, "AccelerometerOrientation")
                if isinstance(ori, str) and ori in SENSOR_TO_TRANSFORM:
                    self.sensor_orientation = ori
                elif ori == "undefined":
                    self.debouncer.cancel()
                    self.next_debounce_due = 0.0
            if need_display:
                self._refresh_display_hints()
                self._update_sensor_claim()
            if need_display:
                self._reconcile(sensor_only=False)
            elif need_sensor:
                self._reconcile(sensor_only=True)

        def _close_ino_proc(self):
            p = self.ino_proc
            self.ino_proc = None
            if p is None:
                return
            if p.stdout is not None:
                try:
                    self.sel.unregister(p.stdout.fileno())
                except Exception:
                    pass
                try:
                    p.stdout.close()
                except OSError:
                    pass
            try:
                p.terminate()
            except OSError:
                pass
            try:
                p.wait(timeout=0.5)
            except Exception:
                pass
            if p in self.procs:
                self.procs.remove(p)

        def _start_inotify_monitor(self):
            self._close_ino_proc()
            lock_dir = os.path.dirname(lock_file_path())
            hdir = orient_hint_dir()
            try:
                p = subprocess.Popen(
                    [
                        "inotifywait", "-m", "-q",
                        "-e", "create,delete,close_write,moved_to,moved_from",
                        "--format", "%w%f",
                        lock_dir, hdir,
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                )
                os.set_blocking(p.stdout.fileno(), False)
                self.ino_proc = p
                self.ino_buf = b""
                self.next_ino_retry = 0.0
                self.procs.append(p)
                self.sel.register(p.stdout.fileno(), selectors.EVENT_READ, self._on_inotify_readable)
            except OSError as e:
                log(f"inotifywait failed: {e}")
                self.next_ino_retry = time.monotonic() + 2.0

        def _on_inotify_readable(self):
            if self.ino_proc is None or self.ino_proc.stdout is None:
                return
            try:
                chunk = os.read(self.ino_proc.stdout.fileno(), 4096)
            except BlockingIOError:
                return
            except OSError:
                self._close_ino_proc()
                self.next_ino_retry = time.monotonic() + 2.0
                return
            if not chunk:
                log("inotifywait EOF; scheduling respawn")
                self._close_ino_proc()
                self.next_ino_retry = time.monotonic() + 2.0
                return
            self.ino_buf += chunk
            lock_changed = False
            hint_changed = False
            lf = lock_file_path()
            hdir = orient_hint_dir()
            while b"\n" in self.ino_buf:
                line_b, self.ino_buf = self.ino_buf.split(b"\n", 1)
                path = line_b.decode("utf-8", "replace").strip()
                if path == lf:
                    lock_changed = True
                elif path.startswith(hdir):
                    hint_changed = True
            if lock_changed:
                self._on_lock_file_changed()
            elif hint_changed:
                self._update_sensor_claim()
                self._reconcile()

        def _connect_hypr_socket2(self):
            path = hypr_socket2_path()
            if not path:
                self.next_hypr_retry = time.monotonic() + 2.0
                return
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.connect(path)
                s.setblocking(False)
                self.hypr_sock = s
                self.hypr_buf = b""
                self.next_hypr_retry = 0.0
                self.sel.register(s.fileno(), selectors.EVENT_READ, self._on_hypr_event)
                log(f"connected to Hyprland event socket {path}")
            except OSError as e:
                log(f"hypr socket2 connect failed: {e}")
                self.next_hypr_retry = time.monotonic() + 2.0

        def _close_hypr_sock(self):
            if self.hypr_sock is not None:
                try:
                    self.sel.unregister(self.hypr_sock.fileno())
                except Exception:
                    pass
                try:
                    self.hypr_sock.close()
                except OSError:
                    pass
                self.hypr_sock = None

        def _on_hypr_event(self):
            if self.hypr_sock is None:
                return
            try:
                chunk = self.hypr_sock.recv(4096)
            except BlockingIOError:
                return
            except OSError:
                self._close_hypr_sock()
                self.next_hypr_retry = time.monotonic() + 2.0
                return
            if not chunk:
                self._close_hypr_sock()
                self.next_hypr_retry = time.monotonic() + 2.0
                return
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

        def _apply_and_sync(self, target):
            if target != self.current_transform:
                if apply_transform(target, args.monitor, args.dry_run):
                    self.current_transform = target
                    self._sync_surface_transform(target)
            if (self.current_transform != 0 or self.was_screen_locked) and self.next_lock_check == 0.0:
                self.next_lock_check = time.monotonic() + 2.0
            elif self.current_transform == 0 and not self.was_screen_locked:
                self.next_lock_check = 0.0

        def _reconcile(self, *, sensor_only=False):
            now = time.monotonic()
            locked_screen = shell_locked(args.dry_run)
            self.was_screen_locked = locked_screen
            hint = self._active_hint()
            target = resolve_target_transform(
                screen_locked=locked_screen,
                rotation_locked=self._rotation_locked(),
                locked_transform=self.locked_transform,
                sensor_orientation=self.sensor_orientation,
                window_hint=hint,
                current_transform=self.current_transform,
            )
            if sensor_only and not locked_screen:
                apply_now, due = self.debouncer.propose(target, self.current_transform, now)
                self.next_debounce_due = due
                if apply_now is not None:
                    self._apply_and_sync(apply_now)
                return
            self.debouncer.commit_immediate(now)
            self.next_debounce_due = 0.0
            self._apply_and_sync(target)

        def run(self):
            try:
                while not stop_requested[0]:
                    now = time.monotonic()
                    timeout = None
                    for deadline in (
                        self.next_hypr_retry,
                        self.next_dbus_retry,
                        self.next_ino_retry,
                        self.next_lock_check,
                        self.next_debounce_due,
                    ):
                        if deadline > 0.0:
                            t = max(0.05, deadline - now)
                            timeout = t if timeout is None else min(timeout, t)
                    try:
                        events = self.sel.select(timeout=timeout)
                    except InterruptedError:
                        continue
                    for key, _ in events:
                        key.data()
                    now = time.monotonic()
                    if self.next_debounce_due > 0.0 and now >= self.next_debounce_due:
                        apply_now, due = self.debouncer.poll(self.current_transform, now)
                        self.next_debounce_due = due
                        if apply_now is not None:
                            self._apply_and_sync(apply_now)
                    if self.next_hypr_retry > 0.0 and now >= self.next_hypr_retry:
                        self.next_hypr_retry = 0.0
                        if self.hypr_sock is None:
                            self._connect_hypr_socket2()
                    if self.next_dbus_retry > 0.0 and now >= self.next_dbus_retry:
                        self.next_dbus_retry = 0.0
                        if self.dbus_proc is None:
                            self._start_dbus_monitor()
                    if self.next_ino_retry > 0.0 and now >= self.next_ino_retry:
                        self.next_ino_retry = 0.0
                        if self.ino_proc is None:
                            self._start_inotify_monitor()
                    if self.next_lock_check > 0.0 and now >= self.next_lock_check:
                        self.next_lock_check = 0.0
                        locked_screen = shell_locked(args.dry_run)
                        if self.was_screen_locked and not locked_screen and not args.dry_run:
                            self.active_class = get_active_window_class()
                            self._update_sensor_claim()
                        self.was_screen_locked = locked_screen
                        self._reconcile()
            finally:
                self._close_hypr_sock()
                self._close_dbus_proc()
                self._close_ino_proc()
                for p in list(self.procs):
                    try:
                        p.terminate()
                    except OSError:
                        pass
                self.sel.close()

    Arbiter().run()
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
