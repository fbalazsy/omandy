#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Unit tests for runtime hardware-to-omamobile config generator (`andy-omamobile-autoconfig.py`)."""
import importlib.util
import json
import os
import tempfile
import unittest

MOD_PATH = os.path.join(os.path.dirname(__file__), "andy-omamobile-autoconfig.py")
SPEC = importlib.util.spec_from_file_location("andy_omamobile_autoconfig", MOD_PATH)
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)


class TestOmamobileAutoconfig(unittest.TestCase):
    def test_1080x2412_punch_hole_and_rounded_corners_geometry(self):
        hw = {
            "hardware": {
                "manufacturer": "Example",
                "model": "OLED",
                "device": "example-oled",
                "display": {
                    "widthPx": 1080,
                    "heightPx": 2412,
                    "refreshHz": 120,
                    "statusBarHeightPx": 126,
                    "cutoutRects": [{"left": 511, "top": 33, "right": 570, "bottom": 92}],
                    "cornerRadiusPx": {"topLeft": 115, "topRight": 115, "bottomLeft": 115, "bottomRight": 115},
                },
                "cameras": [
                    {
                        "id": "0",
                        "libcameraId": "/andy/camera/0",
                        "role": "main",
                        "facing": "back",
                        "focalLengthMm": 5.59,
                        "aperture": 1.88,
                        "autofocus": True,
                        "maxWidth": 4096,
                        "maxHeight": 3072,
                        "modes": [[4096, 3072], [1920, 1440], [1280, 720]],
                    },
                    {
                        "id": "2",
                        "libcameraId": "/andy/camera/2",
                        "role": "ultrawide",
                        "facing": "back",
                        "focalLengthMm": 2.15,
                        "aperture": 2.2,
                        "autofocus": True,
                        "maxWidth": 4080,
                        "maxHeight": 3072,
                        "modes": [[4080, 3072], [1920, 1440]],
                    },
                    {
                        "id": "1",
                        "libcameraId": "/andy/camera/1",
                        "role": "front",
                        "facing": "front",
                        "focalLengthMm": 3.77,
                        "aperture": 2.45,
                        "autofocus": False,
                        "maxWidth": 3280,
                        "maxHeight": 2464,
                        "modes": [[3280, 2464], [1920, 1440]],
                    },
                ],
            }
        }
        info = MOD.unwrap_hardware_info(hw)
        cfg = MOD.compute_display_config(info["display"])
        self.assertEqual(cfg["scale"], 2.25)
        self.assertEqual(cfg["sizeHorizontal"], 56)
        self.assertEqual(cfg["cutoutLeft"], 30)
        self.assertEqual(cfg["cutoutRight"], 30)
        self.assertEqual(cfg["screenCornerRadius"], 51)
        self.assertEqual(cfg["uiCornerRadius"], 23)
        self.assertEqual(cfg["sheetTopRadius"], 51)
        self.assertEqual(cfg["sheetBottomRadius"], 51)
        self.assertEqual(cfg["bottomInset"], 22)

        with tempfile.TemporaryDirectory() as td:
            self.assertTrue(MOD.apply_autoconfig(info, td, system_cutout_path=None, system_corners_path=None))
            with open(os.path.join(td, ".config/andy/display.lua")) as f:
                lua = f.read()
                self.assertIn("1080x2412@120, 0x0, 2.25", lua)
                self.assertNotIn("decoration", lua)
            with open(os.path.join(td, ".config/omarchy/shell.toml")) as f:
                self.assertIn("size-horizontal = 56", f.read())
            with open(os.path.join(td, ".config/omamobile/bar-cutout.json")) as f:
                self.assertEqual(json.load(f), {"left": 30, "right": 30})
            with open(os.path.join(td, ".config/omamobile/screen-corners.json")) as f:
                sc = json.load(f)
                self.assertEqual(sc["panelWidthPx"], 1080)
                self.assertEqual(sc["cornerRadiusPx"], 115)
                self.assertEqual(sc["radius"], 51)
                self.assertEqual(sc["uiRadius"], 23)
                self.assertEqual(sc["sheetTopRadius"], 51)
                self.assertEqual(sc["sheetBottomRadius"], 51)
                self.assertEqual(sc["bottomInset"], 22)
            with open(os.path.join(td, ".config/omacam/lenses.toml")) as f:
                lenses = f.read()
                self.assertIn('id = "/andy/camera/0"', lenses)
                self.assertIn('id = "/andy/camera/2"', lenses)
                self.assertIn("mirror = true", lenses)

    def test_square_corners_no_cutout_high_dpi_panel(self):
        info = {
            "device": "example-square",
            "display": {
                "widthPx": 1440,
                "heightPx": 3120,
                "refreshHz": 120,
                "statusBarHeightPx": 0,
                "cutoutRects": [],
                "cornerRadiusPx": {"topLeft": 0, "topRight": 0, "bottomLeft": 0, "bottomRight": 0},
            },
            "cameras": [],
        }
        cfg = MOD.compute_display_config(info["display"])
        self.assertEqual(cfg["scale"], 3.0)
        self.assertEqual(cfg["sizeHorizontal"], 44)
        self.assertEqual(cfg["cutoutLeft"], 0)
        self.assertEqual(cfg["cutoutRight"], 0)
        self.assertEqual(cfg["screenCornerRadius"], 0)
        self.assertEqual(cfg["uiCornerRadius"], 0)
        self.assertEqual(cfg["sheetTopRadius"], 0)
        self.assertEqual(cfg["sheetBottomRadius"], 0)
        self.assertEqual(cfg["bottomInset"], 0)

    def test_display_get_info_asymmetric_corners(self):
        reply = {
            "displays": [
                {
                    "id": 0,
                    "kind": "internal",
                    "widthPx": 1080,
                    "heightPx": 2340,
                    "dpi": 420,
                    "refreshRatesHz": [60.0, 120.0],
                    "cutoutRects": [{"left": 500, "top": 24, "right": 580, "bottom": 88}],
                    "roundedCornerRadiusPx": 108,
                    "roundedCornerTopLeftPx": 108,
                    "roundedCornerTopRightPx": 108,
                    "roundedCornerBottomLeftPx": 81,
                    "roundedCornerBottomRightPx": 81,
                    "powerState": "on",
                }
            ]
        }
        info = MOD.unwrap_hardware_info(reply)
        cfg = MOD.compute_display_config(info["display"])
        self.assertEqual(cfg["scale"], 2.25)
        self.assertEqual(cfg["refreshHz"], 120)
        self.assertEqual(cfg["screenCornerTopLeft"], 48)
        self.assertEqual(cfg["screenCornerBottomLeft"], 36)
        self.assertEqual(cfg["sheetTopRadius"], 48)
        self.assertEqual(cfg["sheetBottomRadius"], 36)
        self.assertEqual(cfg["uiCornerRadius"], 22)
        self.assertEqual(cfg["bottomInset"], 15)

    def test_autoconfig_lock_preserves_manual_user_overrides(self):
        info = {"device": "locked", "display": {"widthPx": 1080, "heightPx": 2400, "refreshHz": 60}, "cameras": []}
        with tempfile.TemporaryDirectory() as td:
            lock_dir = os.path.join(td, ".config", "andy")
            os.makedirs(lock_dir, exist_ok=True)
            open(os.path.join(lock_dir, "autoconfig.lock"), "w").close()
            self.assertFalse(MOD.apply_autoconfig(info, td, system_cutout_path=None))
            self.assertFalse(os.path.exists(os.path.join(lock_dir, "display.lua")))

    def test_reply_without_display_geometry_is_rejected(self):
        reply = {"hardware": {"manufacturer": "Example", "model": "X", "displays": ["0"], "cameras": 3}}
        with self.assertRaises(ValueError):
            MOD.unwrap_hardware_info(reply)
        self.assertEqual(MOD.main(["--input", "/nonexistent/hardware.json"]), 1)

    def test_camera_list_record_maps_to_lens(self):
        lens = MOD.camera_info_to_lens(
            {"id": "1", "facing": "front", "role": "", "sensorOrientation": 270, "maxWidth": 3280, "maxHeight": 2464})
        self.assertEqual(lens["role"], "front")
        toml = MOD.render_lenses_toml("example", [lens])
        self.assertIn('id = "/andy/camera/1"', toml)
        self.assertIn("mirror = true", toml)


if __name__ == "__main__":
    unittest.main()
