#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Full-stack incoming-call E2E regression test:
Mock `org.andy.Framework` Varlink -> real `andyd` -> real `dbus-daemon` ->
real `omatel-agent` -> real `omamobile-call-watch` (`org.omamobile.CallCard`)
+ `org.andy.Audio.SetRinging` + SQLite `calls.db` (Recents).

Verifies all three telephony regressions together against the real binaries:
  1. Caller ID & incoming call card (`omamobile-call-watch` JSON carries caller number & state).
  2. Loudspeaker ringtone (`org.andy.Audio.SetRinging(active=true)` on ring, `false` on end).
  3. Recents persistence (`~/.local/share/omatel/calls.db` records missed/answered calls).
"""
from __future__ import annotations

import json
import os
import pathlib
import queue
import select
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest


def _find_binary(env_var: str, candidates: list[pathlib.Path]) -> pathlib.Path | None:
    override = os.environ.get(env_var)
    if override and pathlib.Path(override).is_file():
        return pathlib.Path(override)
    for c in candidates:
        if c.is_file() and os.access(c, os.X_OK):
            return c
    return None


class MockFrameworkServer:
    def __init__(self, sock_path: pathlib.Path) -> None:
        self.sock_path = sock_path
        self.calls: list[tuple[str, dict]] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._tel_queues: list[queue.Queue[list[dict]]] = []
        self._cur_calls: list[dict] = []
        self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if sock_path.exists():
            sock_path.unlink()
        self._srv.bind(str(sock_path))
        self._srv.listen(32)
        self._srv.settimeout(0.2)
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def push_calls(self, calls: list[dict]) -> None:
        with self._lock:
            self._cur_calls = list(calls)
            qs = list(self._tel_queues)
        for q in qs:
            q.put(list(calls))

    def has_call(self, method: str, expected_params: dict | None = None) -> bool:
        with self._lock:
            for m, p in self.calls:
                if m == method and (expected_params is None or p == expected_params):
                    return True
            return False

    def close(self) -> None:
        self._stop.set()
        try:
            self._srv.close()
        except OSError:
            pass

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _modem_reply(self, call_list: list[dict]) -> bytes:
        return (
            json.dumps(
                {
                    "continues": True,
                    "parameters": {
                        "event": {
                            "modem": {
                                "present": True,
                                "simReady": True,
                                "operatorName": "TestNet",
                                "operatorCode": "23101",
                                "registration": "home",
                                "accessTechnology": "lte",
                                "signalQuality": 85,
                                "mobileData": True,
                                "dataRoaming": False,
                                "airplaneMode": False,
                                "ownNumber": "+421900111222",
                                "calls": call_list,
                            }
                        }
                    },
                }
            ).encode("utf-8")
            + b"\x00"
        )

    def _handle(self, conn: socket.socket) -> None:
        buf = b""
        try:
            while not self._stop.is_set():
                chunk = conn.recv(65536)
                if not chunk:
                    break
                buf += chunk
                while b"\x00" in buf:
                    raw, buf = buf.split(b"\x00", 1)
                    if not raw:
                        continue
                    req = json.loads(raw.decode("utf-8"))
                    method = req.get("method", "")
                    params = req.get("parameters", {})
                    more = bool(req.get("more", False))
                    with self._lock:
                        self.calls.append((method, params))
                    if method == "org.andy.Telephony.Monitor":
                        q: queue.Queue[list[dict]] = queue.Queue()
                        with self._lock:
                            self._tel_queues.append(q)
                            init = list(self._cur_calls)
                        conn.sendall(self._modem_reply(init))
                        while not self._stop.is_set():
                            try:
                                nxt = q.get(timeout=0.2)
                            except queue.Empty:
                                continue
                            conn.sendall(self._modem_reply(nxt))
                        return
                    rep = self._reply_for(method, params, more)
                    conn.sendall(json.dumps(rep).encode("utf-8") + b"\x00")
                    if more:
                        while not self._stop.is_set():
                            time.sleep(0.1)
                        return
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    @staticmethod
    def _reply_for(method: str, params: dict, more: bool) -> dict:
        if method == "org.andy.Audio.SetRinging":
            return {"parameters": {"playing": bool(params.get("active", False))}}
        if method == "org.andy.Power.Monitor":
            body = {
                "event": {
                    "battery": {
                        "present": True,
                        "percentage": 80.0,
                        "state": "discharging",
                        "pluggedIn": False,
                        "timeToEmptySec": 10000,
                        "timeToFullSec": 0,
                    }
                }
            }
        elif method == "org.andy.Network.Monitor":
            body = {
                "event": {
                    "wifi": {
                        "enabled": True,
                        "connected": False,
                        "accessPoints": [],
                        "saved": [],
                    },
                    "dnsServers": [],
                }
            }
        elif method == "org.andy.Bluetooth.Monitor":
            body = {
                "event": {
                    "state": {
                        "powered": False,
                        "name": "andy-test",
                        "address": "02:00:00:00:00:10",
                        "discovering": False,
                        "devices": [],
                    }
                }
            }
        elif method == "org.andy.Display.Monitor":
            body = {"event": {"brightness": {"percent": 50, "current": 128, "max": 255}, "orientation": "normal"}}
        elif method == "org.andy.Notifications.Monitor":
            body = {"event": {"active": [], "removed": []}}
        elif method == "org.andy.Apps.Monitor":
            body = {"event": {"apps": []}}
        elif method == "org.andy.Camera.Monitor":
            body = {"event": {"torch": {"available": False, "enabled": False, "level": 0, "maxLevel": 0}}}
        elif method == "org.andy.Audio.Monitor":
            body = {
                "event": {
                    "ringer": "normal",
                    "doNotDisturb": False,
                    "dndFilter": "all",
                    "micMuted": False,
                    "activeOutput": "speaker",
                }
            }
        elif method == "org.andy.Audio.SetRinger":
            body = {}
        else:
            body = {}
        out: dict = {"parameters": body}
        if more:
            out["continues"] = True
        return out


class TestTelephonyFullStackE2E(unittest.TestCase):
    def test_incoming_call_shows_caller_rings_speaker_and_logs_recents(self) -> None:
        here = pathlib.Path(__file__).resolve()
        ws = here.parents[2]
        andy_bin = _find_binary(
            "ANDY_TEST_BIN",
            [
                ws / "andy/userland/target/debug/andy",
                ws / "andy/userland/target/release/andy",
                ws / "andy/userland/target/aarch64-unknown-linux-musl/release/andy",
                pathlib.Path(shutil.which("andy") or "/nonexistent"),
            ],
        )
        omatel_bin = _find_binary(
            "OMATEL_AGENT_TEST_BIN",
            [
                pathlib.Path(shutil.which("omatel-agent") or "/nonexistent"),
            ],
        )
        call_watch = _find_binary(
            "OMAMOBILE_CALL_WATCH_BIN",
            [
                ws.parent / "omamobile/packages/omamobile-shell/bin/omamobile-call-watch",
                pathlib.Path(shutil.which("omamobile-call-watch") or "/nonexistent"),
            ],
        )
        if not andy_bin or not omatel_bin:
            self.skipTest(f"missing binaries: andy={andy_bin} omatel-agent={omatel_bin}")

        procs: list[subprocess.Popen] = []
        with tempfile.TemporaryDirectory(prefix="omandy-tel-e2e-") as td:
            root = pathlib.Path(td)
            bus_sock = root / "bus"
            fw_sock = root / "org.andy.Framework"
            dbus_cfg = root / "dbus.conf"
            dbus_cfg.write_text(
                f"""<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-BUS Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:path={bus_sock}</listen>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
""",
                encoding="utf-8",
            )
            bus_addr = f"unix:path={bus_sock}"
            env = dict(os.environ)
            env.update(
                {
                    "HOME": str(root / "home"),
                    "XDG_RUNTIME_DIR": str(root / "run"),
                    "XDG_DATA_HOME": str(root / "home/.local/share"),
                    "XDG_CONFIG_HOME": str(root / "home/.config"),
                    "DBUS_SESSION_BUS_ADDRESS": bus_addr,
                    "DBUS_SYSTEM_BUS_ADDRESS": bus_addr,
                    "ANDY_FRAMEWORK_SOCKET": str(fw_sock),
                    "OMAMOBILE_CALL_WATCH_HOLD_LOG": str(root / "hold.log"),
                }
            )
            (root / "home/.local/share/applications").mkdir(parents=True)
            (root / "run").mkdir(parents=True)

            fw = MockFrameworkServer(fw_sock)
            try:
                dbus_p = subprocess.Popen(
                    ["dbus-daemon", f"--config-file={dbus_cfg}", "--nofork"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                procs.append(dbus_p)
                for _ in range(100):
                    if bus_sock.exists():
                        break
                    time.sleep(0.02)
                self.assertTrue(bus_sock.exists(), "dbus-daemon failed to start")

                andyd_p = subprocess.Popen(
                    [
                        str(andy_bin),
                        "daemon",
                        "--bus",
                        bus_addr,
                        "--framework-socket",
                        str(fw_sock),
                        "--applications-dir",
                        str(root / "home/.local/share/applications"),
                    ],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
                procs.append(andyd_p)
                time.sleep(0.4)

                agent_p = subprocess.Popen(
                    [str(omatel_bin), "--no-launch"],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
                procs.append(agent_p)

                watch_lines: list[dict] = []
                watch_p = None
                if call_watch:
                    watch_p = subprocess.Popen(
                        [sys.executable, str(call_watch), "--no-wake"],
                        env=env,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        text=True,
                        bufsize=1,
                    )
                    procs.append(watch_p)

                    def _drain_watch() -> None:
                        assert watch_p is not None and watch_p.stdout is not None
                        for ln in watch_p.stdout:
                            try:
                                watch_lines.append(json.loads(ln))
                            except ValueError:
                                pass

                    threading.Thread(target=_drain_watch, daemon=True).start()

                # Wait for omatel-agent to attach to ModemManager1 & claim org.omamobile.Phone1
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    if any(st.get("agent") is True for st in watch_lines):
                        break
                    if not call_watch:
                        r = subprocess.run(
                            [
                                "dbus-send",
                                "--session",
                                "--print-reply",
                                "--dest=org.freedesktop.DBus",
                                "/org/freedesktop/DBus",
                                "org.freedesktop.DBus.NameHasOwner",
                                "string:org.omamobile.Phone1",
                            ],
                            env=env,
                            capture_output=True,
                            text=True,
                        )
                        if "boolean true" in r.stdout:
                            break
                    time.sleep(0.05)

                # 1. Deliver an incoming call from +421901234567
                fw.push_calls(
                    [
                        {
                            "id": 91,
                            "number": "+421901234567",
                            "direction": "incoming",
                            "state": "ringing_in",
                        }
                    ]
                )

                # Verify: speaker ringtone started (`SetRinging(true)`) AND CallCard received caller ID
                deadline = time.monotonic() + 5.0
                saw_ring_on = False
                saw_caller_card = not bool(call_watch)
                while time.monotonic() < deadline and not (saw_ring_on and saw_caller_card):
                    saw_ring_on = fw.has_call("org.andy.Audio.SetRinging", {"active": True})
                    if call_watch:
                        for st in list(watch_lines):
                            for c in st.get("calls", []):
                                if (
                                    c.get("number") == "+421901234567"
                                    and c.get("direction") == "incoming"
                                    and c.get("state") == "ringing-in"
                                    and c.get("silenced") is False
                                ):
                                    saw_caller_card = True
                    time.sleep(0.05)

                self.assertTrue(saw_ring_on, f"expected SetRinging(true); fw calls={fw.calls}")
                self.assertTrue(saw_caller_card, f"expected caller in omamobile-call-watch; lines={watch_lines}")

                # 2. Caller hangs up (missed call) -> speaker ring stops AND call is persisted in calls.db (Recents!)
                fw.push_calls([])

                deadline = time.monotonic() + 5.0
                saw_ring_off = False
                db_path = root / "home/.local/share/omatel/calls.db"
                recents_rows: list[tuple] = []
                while time.monotonic() < deadline and not (saw_ring_off and recents_rows):
                    saw_ring_off = fw.has_call("org.andy.Audio.SetRinging", {"active": False})
                    if db_path.is_file():
                        try:
                            con = sqlite3.connect(str(db_path))
                            recents_rows = con.execute(
                                "SELECT raw_number, direction, outcome FROM calls"
                            ).fetchall()
                            con.close()
                        except sqlite3.Error:
                            pass
                    time.sleep(0.05)

                self.assertTrue(saw_ring_off, f"expected SetRinging(false); fw calls={fw.calls}")
                self.assertEqual(
                    recents_rows,
                    [("+421901234567", "in", "missed")],
                    f"expected missed call persisted in Recents calls.db; got {recents_rows}",
                )
            finally:
                fw.close()
                for p in reversed(procs):
                    try:
                        p.terminate()
                        p.wait(timeout=2)
                    except Exception:
                        try:
                            p.kill()
                        except Exception:
                            pass
                    for pipe in (p.stdout, p.stderr):
                        if pipe is not None:
                            try:
                                pipe.close()
                            except OSError:
                                pass

    def test_answered_incoming_call_stops_ringing_immediately_and_logs_answered_recents(self) -> None:
        here = pathlib.Path(__file__).resolve()
        ws = here.parents[2]
        andy_bin = _find_binary(
            "ANDY_TEST_BIN",
            [
                ws / "andy/userland/target/debug/andy",
                ws / "andy/userland/target/release/andy",
                ws / "andy/userland/target/aarch64-unknown-linux-musl/release/andy",
                pathlib.Path(shutil.which("andy") or "/nonexistent"),
            ],
        )
        omatel_bin = _find_binary(
            "OMATEL_AGENT_TEST_BIN",
            [pathlib.Path(shutil.which("omatel-agent") or "/nonexistent")],
        )
        if not andy_bin or not omatel_bin:
            self.skipTest(f"missing binaries: andy={andy_bin} omatel-agent={omatel_bin}")

        procs: list[subprocess.Popen] = []
        with tempfile.TemporaryDirectory(prefix="omandy-tel-ans-") as td:
            root = pathlib.Path(td)
            bus_sock = root / "bus"
            fw_sock = root / "org.andy.Framework"
            dbus_cfg = root / "dbus.conf"
            dbus_cfg.write_text(
                f"""<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-BUS Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:path={bus_sock}</listen>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
""",
                encoding="utf-8",
            )
            bus_addr = f"unix:path={bus_sock}"
            env = dict(os.environ)
            env.update(
                {
                    "HOME": str(root / "home"),
                    "XDG_RUNTIME_DIR": str(root / "run"),
                    "XDG_DATA_HOME": str(root / "home/.local/share"),
                    "XDG_CONFIG_HOME": str(root / "home/.config"),
                    "DBUS_SESSION_BUS_ADDRESS": bus_addr,
                    "DBUS_SYSTEM_BUS_ADDRESS": bus_addr,
                    "ANDY_FRAMEWORK_SOCKET": str(fw_sock),
                }
            )
            (root / "home/.local/share/applications").mkdir(parents=True)
            (root / "run").mkdir(parents=True)

            fw = MockFrameworkServer(fw_sock)
            try:
                dbus_p = subprocess.Popen(
                    ["dbus-daemon", f"--config-file={dbus_cfg}", "--nofork"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                procs.append(dbus_p)
                for _ in range(100):
                    if bus_sock.exists():
                        break
                    time.sleep(0.02)

                andyd_p = subprocess.Popen(
                    [
                        str(andy_bin),
                        "daemon",
                        "--bus",
                        bus_addr,
                        "--framework-socket",
                        str(fw_sock),
                        "--applications-dir",
                        str(root / "home/.local/share/applications"),
                    ],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                procs.append(andyd_p)
                time.sleep(0.4)

                agent_p = subprocess.Popen(
                    [str(omatel_bin), "--no-launch"],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                procs.append(agent_p)

                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    r = subprocess.run(
                        [
                            "dbus-send",
                            "--session",
                            "--print-reply",
                            "--dest=org.freedesktop.DBus",
                            "/org/freedesktop/DBus",
                            "org.freedesktop.DBus.NameHasOwner",
                            "string:org.omamobile.Phone1",
                        ],
                        env=env,
                        capture_output=True,
                        text=True,
                    )
                    if "boolean true" in r.stdout:
                        break
                    time.sleep(0.05)

                # 1. Incoming call rings
                fw.push_calls(
                    [
                        {
                            "id": 92,
                            "number": "+421902223344",
                            "direction": "incoming",
                            "state": "ringing_in",
                        }
                    ]
                )
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and not fw.has_call("org.andy.Audio.SetRinging", {"active": True}):
                    time.sleep(0.05)
                self.assertTrue(fw.has_call("org.andy.Audio.SetRinging", {"active": True}))

                # 2. Call answered -> ringing MUST stop immediately while call is still active
                fw.push_calls(
                    [
                        {
                            "id": 92,
                            "number": "+421902223344",
                            "direction": "incoming",
                            "state": "active",
                        }
                    ]
                )
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and not fw.has_call("org.andy.Audio.SetRinging", {"active": False}):
                    time.sleep(0.05)
                self.assertTrue(
                    fw.has_call("org.andy.Audio.SetRinging", {"active": False}),
                    "ringtone must stop immediately when call becomes active",
                )

                # 3. Call ends -> persisted as answered in Recents calls.db
                fw.push_calls([])
                db_path = root / "home/.local/share/omatel/calls.db"
                rows: list[tuple] = []
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and not rows:
                    if db_path.is_file():
                        try:
                            con = sqlite3.connect(str(db_path))
                            rows = con.execute("SELECT raw_number, direction, outcome FROM calls").fetchall()
                            con.close()
                        except sqlite3.Error:
                            pass
                    time.sleep(0.05)
                self.assertEqual(rows, [("+421902223344", "in", "answered")])
            finally:
                fw.close()
                for p in reversed(procs):
                    try:
                        p.terminate()
                        p.wait(timeout=2)
                    except Exception:
                        try:
                            p.kill()
                        except Exception:
                            pass
                    for pipe in (p.stdout, p.stderr):
                        if pipe is not None:
                            try:
                                pipe.close()
                            except OSError:
                                pass


if __name__ == "__main__":
    unittest.main()
