#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Unit tests for the full-system orientation arbiter (`andy-autorotate.py`)."""
import importlib.util
import os
import unittest

MOD_PATH = os.path.join(os.path.dirname(__file__), "andy-autorotate.py")
SPEC = importlib.util.spec_from_file_location("andy_autorotate", MOD_PATH)
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)


class TestOrientationArbiter(unittest.TestCase):
    def test_landscape_game_rotates_even_when_phone_is_upright_and_rotation_locked(self):
        # Brawl Stars / games request sensor_landscape while phone is held upright with Rotation Lock ON
        t = MOD.resolve_target_transform(
            screen_locked=False,
            rotation_locked=True,
            locked_transform=0,
            sensor_orientation="normal",
            window_hint="sensor_landscape",
            current_transform=0,
        )
        self.assertEqual(t, 3)

    def test_sensor_landscape_flips_180_between_both_landscape_sides(self):
        # Camera right (left-up) -> transform 1; camera left (right-up) -> transform 3
        t1 = MOD.resolve_target_transform(
            screen_locked=False,
            rotation_locked=True,
            locked_transform=0,
            sensor_orientation="left-up",
            window_hint="sensor_landscape",
            current_transform=3,
        )
        self.assertEqual(t1, 1)

        t2 = MOD.resolve_target_transform(
            screen_locked=False,
            rotation_locked=True,
            locked_transform=0,
            sensor_orientation="right-up",
            window_hint="sensor_landscape",
            current_transform=1,
        )
        self.assertEqual(t2, 3)

    def test_leaving_landscape_game_restores_portrait_under_rotation_lock(self):
        t = MOD.resolve_target_transform(
            screen_locked=False,
            rotation_locked=True,
            locked_transform=0,
            sensor_orientation="right-up",
            window_hint="auto",
            current_transform=3,
        )
        self.assertEqual(t, 0)

    def test_auto_rotate_follows_sensor_for_linux_and_android_apps(self):
        for ori, expected in [("normal", 0), ("left-up", 1), ("right-up", 3)]:
            t = MOD.resolve_target_transform(
                screen_locked=False,
                rotation_locked=False,
                locked_transform=0,
                sensor_orientation=ori,
                window_hint="auto",
                current_transform=0,
            )
            self.assertEqual(t, expected, f"sensor={ori}")

    def test_bottom_up_ignored_unless_full_sensor(self):
        t_auto = MOD.resolve_target_transform(
            screen_locked=False,
            rotation_locked=False,
            locked_transform=0,
            sensor_orientation="bottom-up",
            window_hint="auto",
            current_transform=0,
        )
        self.assertEqual(t_auto, 0)

        t_full = MOD.resolve_target_transform(
            screen_locked=False,
            rotation_locked=False,
            locked_transform=0,
            sensor_orientation="bottom-up",
            window_hint="full_sensor",
            current_transform=0,
        )
        self.assertEqual(t_full, 2)

    def test_portrait_only_app_stays_portrait_even_when_phone_sideways(self):
        t = MOD.resolve_target_transform(
            screen_locked=False,
            rotation_locked=False,
            locked_transform=0,
            sensor_orientation="right-up",
            window_hint="portrait",
            current_transform=3,
        )
        self.assertEqual(t, 0)

    def test_lockscreen_always_forces_portrait(self):
        t = MOD.resolve_target_transform(
            screen_locked=True,
            rotation_locked=False,
            locked_transform=0,
            sensor_orientation="right-up",
            window_hint="sensor_landscape",
            current_transform=3,
        )
        self.assertEqual(t, 0)


if __name__ == "__main__":
    unittest.main()
