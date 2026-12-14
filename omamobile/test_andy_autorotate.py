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

    def test_rotation_debouncer_settle_cooldown_and_flat_cancel(self):
        db = MOD.RotationDebouncer(settle_sec=0.40, cooldown_sec=0.75)

        # Initial sensor proposal waits for settle_sec
        apply_now, due = db.propose(3, current=0, now=10.0)
        self.assertIsNone(apply_now)
        self.assertAlmostEqual(due, 10.40)

        # Flat reading cancels pending rotation before settle completes
        apply_now, due = db.propose(3, current=0, now=10.20, flat=True)
        self.assertIsNone(apply_now)
        self.assertEqual(due, 0.0)
        self.assertEqual(db.poll(current=0, now=10.50), (None, 0.0))

        # Re-propose settles after 0.40 s and records last_apply_at
        apply_now, due = db.propose(3, current=0, now=11.0)
        self.assertIsNone(apply_now)
        self.assertAlmostEqual(due, 11.40)
        apply_now, due = db.poll(current=0, now=11.40)
        self.assertEqual(apply_now, 3)
        self.assertEqual(due, 0.0)

        # Immediate flip right after rotation respects 0.75 s cooldown (> 0.40 s settle)
        apply_now, due = db.propose(1, current=3, now=11.50)
        self.assertIsNone(apply_now)
        self.assertAlmostEqual(due, 12.15)
        self.assertEqual(db.poll(current=3, now=12.00), (None, 12.15))
        self.assertEqual(db.poll(current=3, now=12.15), (1, 0.0))

        # Returning to current transform before due cancels pending rotation
        apply_now, due = db.propose(0, current=1, now=13.0)
        self.assertIsNone(apply_now)
        self.assertEqual(db.propose(1, current=1, now=13.1), (None, 0.0))

        # Explicit immediate commit cancels pending sensor rotation and arms cooldown
        db.propose(3, current=0, now=15.0)
        db.commit_immediate(15.1)
        self.assertEqual(db.poll(current=0, now=16.0), (None, 0.0))


if __name__ == "__main__":
    unittest.main()
