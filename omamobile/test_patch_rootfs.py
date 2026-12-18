#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Unit tests for `patch_rootfs.py` container hygiene and `omamobile/bin/*` runtime helpers."""
from __future__ import annotations

import hashlib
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
        _write(root, "home/andy/.config/omarchy/shell.json", '{"disabledPlugins":["omarchy.remote-session"]}\n')
        _write(root, "usr/share/applications/uuctl.desktop", "[Desktop Entry]\nName=uuctl\n")
        _write(root, "etc/xdg/autostart/localsearch-3.desktop", "[Desktop Entry]\nName=LocalSearch\n")
        _write(root, "home/andy/.local/share/applications/andy-android-uri.desktop", "[Desktop Entry]\n")
        (root / "usr/lib/firefox").mkdir(parents=True, exist_ok=True)
        _write(root, "home/andy/.config/mozilla/firefox/abc123.default-release/prefs.js", "")
        _write(root, "home/andy/.config/mozilla/firefox/abc123.default-release/chrome/userChrome.css", "/* user */\n")
        _write(
            root,
            "home/andy/.config/mimeapps.list",
            "[Default Applications]\nx-scheme-handler/https=andy-android-uri.desktop\n",
        )
        _write(
            root,
            "home/andy/.gemini/config/mcp_config.json",
            '{"mcpServers":{"host_only":{"command":"/nonexistent/host-mcp"}}}\n',
        )

    def test_patch_all_applies_idempotently_and_never_mutates_system_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            self._seed_synthetic_rootfs(root)

            uuctl_orig = (root / "usr/share/applications/uuctl.desktop").read_bytes()
            ls_orig = (root / "etc/xdg/autostart/localsearch-3.desktop").read_bytes()

            first = MOD.patch_all(root, uid=os.getuid(), gid=os.getgid(), display_mode="1080x2400@120")
            self.assertTrue(all(first.values()), f"Expected all hygiene steps to apply on first run, got: {first}")

            # Snapshot file contents after first pass
            snap1 = {
                p.relative_to(root).as_posix(): p.read_bytes()
                for p in sorted(root.rglob("*"))
                if p.is_file() and not p.is_symlink()
            }

            second = MOD.patch_all(root, uid=os.getuid(), gid=os.getgid(), display_mode="1080x2400@120")
            self.assertFalse(any(second.values()), f"Expected zero changes on second run, got: {second}")

            snap2 = {
                p.relative_to(root).as_posix(): p.read_bytes()
                for p in sorted(root.rglob("*"))
                if p.is_file() and not p.is_symlink()
            }
            self.assertEqual(snap1, snap2)

            # Packaged system files stay completely untouched
            self.assertEqual((root / "usr/share/applications/uuctl.desktop").read_bytes(), uuctl_orig)
            self.assertEqual((root / "etc/xdg/autostart/localsearch-3.desktop").read_bytes(), ls_orig)

            # Clean overrides and user hygiene applied
            self.assertIn('mode = "1080x2400@120"', (root / "home/andy/.config/hypr/monitors.lua").read_text())
            self.assertIn('output = "WAYLAND-1"', (root / "home/andy/.config/hypr/monitors.lua").read_text())
            shell_cfg = json.loads((root / "home/andy/.config/omarchy/shell.json").read_text())
            self.assertEqual(shell_cfg["disabledPlugins"], ["omamobile.fingerprint", "omarchy.remote-session"])
            self.assertIn("NoDisplay=true", (root / "usr/local/share/applications/uuctl.desktop").read_text())
            self.assertIn("Hidden=true", (root / "home/andy/.config/autostart/localsearch-3.desktop").read_text())
            self.assertTrue((root / "home/andy/.local/state/omarchy/done/first-run-user").is_file())
            self.assertFalse((root / "home/andy/.local/share/applications/andy-android-uri.desktop").exists())
            mime = (root / "home/andy/.config/mimeapps.list").read_text()
            self.assertIn("x-scheme-handler/tel=org.omamobile.Phone.desktop", mime)
            self.assertIn("x-scheme-handler/sms=org.omamobile.Messages.desktop", mime)
            self.assertNotIn("andy-android-uri.desktop", mime)
            ff_pol = json.loads((root / "etc/firefox/policies/policies.json").read_text())
            self.assertTrue(ff_pol["policies"]["Preferences"]["toolkit.legacyUserProfileCustomizations.stylesheets"]["Value"])
            self.assertEqual(ff_pol["policies"]["Preferences"]["browser.uidensity"]["Value"], 1)
            ff_css = (root / "home/andy/.config/mozilla/firefox/abc123.default-release/chrome/userChrome.css").read_text()
            self.assertIn("/* user */", ff_css)
            self.assertIn("andy-firefox-phone-width-v1:start", ff_css)
            self.assertIn("min-width: 0 !important", ff_css)
            self.assertIn("flex: 400 1 0 !important", ff_css)
            self.assertIn("customizableui-special-spring", ff_css)

    def test_as_user_switches_and_restores_euid_egid_when_root(self) -> None:
        from unittest import mock

        calls: list[tuple[str, int]] = []
        with (
            mock.patch.object(MOD.os, "geteuid", return_value=0),
            mock.patch.object(MOD.os, "getegid", return_value=0),
            mock.patch.object(MOD.os, "setegid", side_effect=lambda v: calls.append(("egid", v))),
            mock.patch.object(MOD.os, "seteuid", side_effect=lambda v: calls.append(("euid", v))),
        ):
            with self.assertRaises(RuntimeError):
                with MOD._as_user(10500, 10500):
                    calls.append(("body", 1))
                    raise RuntimeError("boom")
        self.assertEqual(calls, [("egid", 10500), ("euid", 10500), ("body", 1), ("euid", 0), ("egid", 0)])

    def test_shell_json_keeps_fingerprint_enabled_when_chroot_present(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            _write(root, "usr/lib/omamobile-fp/omamobile-fp-chroot", "#!/bin/sh\n", 0o755)
            _write(root, "home/andy/.config/omarchy/shell.json", '{"disabledPlugins":[]}\n')
            self.assertFalse(MOD.patch_shell_json(root, os.getuid(), os.getgid()))
            shell_cfg = json.loads((root / "home/andy/.config/omarchy/shell.json").read_text())
            self.assertEqual(shell_cfg["disabledPlugins"], [])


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
                "org.andy.Audio.SetVolume": {"percent": 55, "muted": False},
                "org.andy.Telephony.GetState": {
                    "state": {
                        "present": True,
                        "simReady": True,
                        "registration": "home",
                        "mobileData": True,
                        "dataRoaming": False,
                        "airplaneMode": False,
                        "operatorName": "ExampleNet",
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
                "org.andy.Power.GetPowerSave": {"enabled": True},
                "org.andy.Power.SetPowerSave": {},
                "org.andy.Display.SetPowerState": {},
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

    def _run(self, tool: str, *args: str, with_socket: bool = True, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["PATH"] = f"{self.mock_bin}:{env['PATH']}"
        env["HOME"] = str(self.tmp / "home")
        env["XDG_CACHE_HOME"] = str(self.tmp / "cache")
        env["XDG_STATE_HOME"] = str(self.tmp / "state")
        env["ANDY_FRAMEWORK_SOCKET"] = str(self.sock_path if with_socket else self.tmp / "missing.sock")
        if extra_env:
            env.update(extra_env)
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
            "omarchy-brightness-display",
            "omarchy-shell",
            "omarchy-theme-set-browser",
            "omamobile-gnss",
            "powerprofilesctl",
            "omamobile-mobile-network",
            "rfkill",
        ):
            txt = (BIN_DIR / name).read_text(encoding="utf-8")
            self.assertNotIn("python3", txt, f"{name} must not spawn python3")

    def test_audio_output_volume_hardware_keys(self) -> None:
        r_raise = self._run("omarchy-audio-output-volume", "raise")
        self.assertEqual(r_raise.returncode, 0, r_raise.stderr)
        self.assertEqual(r_raise.stdout.strip(), "OSD:-i volume-high -p 55")
        self.assertIn('org.andy.Audio.SetVolume {"step":"raise"}', self.log_file.read_text())

        r_mute = self._run("omarchy-audio-output-volume", "mute-toggle")
        self.assertEqual(r_mute.returncode, 0, r_mute.stderr)
        self.assertIn('org.andy.Audio.SetVolume {"step":"toggle_mute"}', self.log_file.read_text())

        r_delta = self._run("omarchy-audio-output-volume", "+10", "media")
        self.assertEqual(r_delta.returncode, 0, r_delta.stderr)
        self.assertIn('org.andy.Audio.SetVolume {"stream":"music","percent":50}', self.log_file.read_text())

    def test_brightness_display_wrapper_guards_off_under_andy(self) -> None:
        r_off = self._run("omarchy-brightness-display", "off", extra_env={"ANDY_RUNTIME_DIR": "/run/andy"})
        self.assertEqual(r_off.returncode, 0, r_off.stderr)
        self.assertEqual(r_off.stdout, "")
        self.assertIn('org.andy.Display.SetPowerState {"state":"off"}', self.log_file.read_text())

        r_on = self._run("omarchy-brightness-display", "on", extra_env={"ANDY_RUNTIME_DIR": "/run/andy"})
        self.assertEqual(r_on.returncode, 0, r_on.stderr)
        self.assertIn('org.andy.Display.SetPowerState {"state":"on"}', self.log_file.read_text())

    def test_theme_set_browser_wrapper_noops_without_chromium(self) -> None:
        env = {"PATH": str(self.mock_bin)}
        r = subprocess.run(
            ["/usr/bin/bash", str(BIN_DIR / "omarchy-theme-set-browser")],
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_omarchy_shell_wrapper_discovers_wayland_and_hyprland(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="os-") as short_tmp:
            rt = pathlib.Path(short_tmp)
            omarchy_path = "/usr/share/omarchy"
            sock_id = hashlib.md5(f"{omarchy_path}/shell\nwayland-1".encode()).hexdigest()[:16]
            hypr_dir = rt / "hypr/s1"
            hypr_dir.mkdir(parents=True)
            sockets: list[socket.socket] = []
            try:
                for sp in (
                    rt / "wayland-1",
                    rt / f"omarchy-shell-{sock_id}.sock",
                    hypr_dir / ".socket.sock",
                ):
                    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    s.bind(str(sp))
                    s.listen(1)
                    sockets.append(s)

                wrapper_txt = (BIN_DIR / "omarchy-shell").read_text(encoding="utf-8")
                fake_upstream = _write(
                    self.tmp,
                    "fake-omarchy-shell",
                    '#!/usr/bin/env bash\nprintf "%s|%s|%s" "$WAYLAND_DISPLAY" "$HYPRLAND_INSTANCE_SIGNATURE" "$*"\n',
                    0o755,
                )
                test_wrapper = _write(
                    self.tmp,
                    "test-omarchy-shell",
                    wrapper_txt.replace("/usr/share/omarchy/bin/omarchy-shell", str(fake_upstream)),
                    0o755,
                )
                env = {
                    "PATH": os.environ["PATH"],
                    "XDG_RUNTIME_DIR": str(rt),
                    "OMARCHY_PATH": omarchy_path,
                }
                r = subprocess.run([str(test_wrapper), "lock", "status"], env=env, capture_output=True, text=True, check=True)
                self.assertEqual(r.stdout, "wayland-1|s1|lock status")
            finally:
                for s in sockets:
                    s.close()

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
        self.assertEqual(data["carrier"], "ExampleNet")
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

        r_bt_off = self._run("rfkill", "block", "bluetooth")
        self.assertEqual(r_bt_off.returncode, 0)
        self.assertIn('org.andy.Bluetooth.SetPowered {"powered":false}', self.log_file.read_text())

        r_bt_on = self._run("rfkill", "unblock", "bluetooth")
        self.assertEqual(r_bt_on.returncode, 0)
        self.assertIn('org.andy.Bluetooth.SetPowered {"powered":true}', self.log_file.read_text())

        r_nfc = self._run("rfkill", "unblock", "nfc")
        self.assertEqual(r_nfc.returncode, 0)
        self.assertIn('org.andy.Nfc.SetEnabled {"enabled":true}', self.log_file.read_text())

    def test_omarchy_launch_app_zero_systemd_shim(self) -> None:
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

    def test_telephony_agent_runs_in_unfrozen_background_cgroup(self) -> None:
        profile = (BIN_DIR.parent / "profile.sh").read_text(encoding="utf-8")
        device_lua = (BIN_DIR.parent / "device.lua").read_text(encoding="utf-8")
        self.assertIn("andy_profile_post_init()", profile)
        self.assertIn("org.andy.Supervisor.EnsureSession", profile)
        self.assertIn(r'\"class\":\"background\",\"name\":\"omatel-agent\"', profile)
        self.assertIn(r'\"WAYLAND_DISPLAY\":\"wayland-1\"', profile)
        self.assertNotIn('o.launch_on_start("omatel-agent")', device_lua)

    def test_apply_transform_uses_lua_eval_and_fails_closed_on_stuck_output(self) -> None:
        state_file = self.tmp / "mon_transform.txt"
        cmd_log = self.tmp / "hyprctl.log"
        mode_file = self.tmp / "hypr_mode.txt"

        _write(
            self.mock_bin,
            "hyprctl",
            f"""#!/usr/bin/env bash
printf '%s\\n' "$*" >> {cmd_log!s}
if [[ "$1" == "-j" && "$2" == "monitors" ]]; then
    cur=$(cat {state_file!s} 2>/dev/null || echo 0)
    printf '[{{"name":"WAYLAND-1","width":1080,"height":2412,"refreshRate":119.998,"scale":2.25,"transform":%s}}]\\n' "$cur"
    exit 0
fi
mode=$(cat {mode_file!s} 2>/dev/null || echo lua)
if [[ "$1" == "eval" ]]; then
    if [[ "$mode" == "stuck" ]]; then
        echo "unknown request"
        exit 0
    fi
    if [[ "$mode" == "lua" && "$2" =~ transform[[:space:]]*=[[:space:]]*([0-3]) ]]; then
        printf '%s' "${{BASH_REMATCH[1]}}" > {state_file!s}
        echo "ok"
        exit 0
    fi
    echo "unknown request"
    exit 0
fi
if [[ "$1" == "--batch" && "$mode" == "legacy" && "$2" =~ transform,([0-3]) ]]; then
    printf '%s' "${{BASH_REMATCH[1]}}" > {state_file!s}
    echo "ok"
    exit 0
fi
echo "unknown request"
exit 0
""",
            0o755,
        )

        # 1. Hyprland 0.57+ Lua path: rotates image via hl.monitor + rounded 120 Hz and exits 0
        state_file.write_text("0", encoding="utf-8")
        mode_file.write_text("lua", encoding="utf-8")
        r_lua = self._run("andy-apply-transform", "3", with_socket=False)
        self.assertEqual(r_lua.returncode, 0, r_lua.stderr)
        log_txt = cmd_log.read_text(encoding="utf-8")
        self.assertIn('eval hl.monitor({ output = "WAYLAND-1", mode = "1080x2412@120"', log_txt)
        self.assertIn("transform = 3", log_txt)
        self.assertEqual(state_file.read_text(encoding="utf-8"), "3")

        # 2. Fail-closed: if compositor ignores transform (stays 0), exit non-zero so touch NEVER desyncs
        state_file.write_text("0", encoding="utf-8")
        mode_file.write_text("stuck", encoding="utf-8")
        r_stuck = self._run("andy-apply-transform", "1", with_socket=False)
        self.assertNotEqual(r_stuck.returncode, 0, "must fail closed when monitor transform did not change")

        # 3. Legacy pre-0.57 fallback: eval returns unknown request -> falls back to keyword monitor
        state_file.write_text("0", encoding="utf-8")
        mode_file.write_text("legacy", encoding="utf-8")
        r_leg = self._run("andy-apply-transform", "1", with_socket=False)
        self.assertEqual(r_leg.returncode, 0, r_leg.stderr)
        self.assertEqual(state_file.read_text(encoding="utf-8"), "1")

    def test_sanitize_agent_mcp_configs_removes_missing_absolute_commands(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            existing = root / "usr/local/bin/local-mcp"
            existing.parent.mkdir(parents=True, exist_ok=True)
            existing.write_text("#!/bin/sh\n", encoding="utf-8")
            cfg = root / "home/andy/.gemini/config/mcp_config.json"
            cfg.parent.mkdir(parents=True, exist_ok=True)
            cfg.write_text(
                json.dumps({
                    "mcpServers": {
                        "missing_host": {"command": "/home/host/.local/bin/host-only-mcp"},
                        "present_local": {"command": "/usr/local/bin/local-mcp"},
                        "relative_cmd": {"command": "npx"},
                    }
                }),
                encoding="utf-8",
            )
            self.assertTrue(MOD.sanitize_agent_mcp_configs(root, 10500, 10500))
            updated = json.loads(cfg.read_text(encoding="utf-8"))
            self.assertEqual(sorted(updated["mcpServers"].keys()), ["present_local", "relative_cmd"])
            self.assertFalse(MOD.sanitize_agent_mcp_configs(root, 10500, 10500))

            empty = root / "home/andy/.gemini/settings.json"
            empty.write_text("", encoding="utf-8")
            self.assertFalse(MOD.sanitize_agent_mcp_configs(root, 10500, 10500))
            self.assertEqual(empty.read_text(encoding="utf-8"), "")


if __name__ == "__main__":
    unittest.main()
