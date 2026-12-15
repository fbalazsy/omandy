#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Unit tests for upstream-prs.json and apply-upstream-prs.py."""

import importlib.util
import pathlib
import stat
import subprocess
import tempfile
import unittest

MOD_PATH = pathlib.Path(__file__).resolve().parent / "apply-upstream-prs.py"
MANIFEST_PATH = pathlib.Path(__file__).resolve().parent / "upstream-prs.json"
SPEC = importlib.util.spec_from_file_location("apply_upstream_prs", MOD_PATH)
MOD = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(MOD)


class ApplyUpstreamPrsTest(unittest.TestCase):
    def test_real_manifest_is_valid_and_disjoint(self) -> None:
        prs = MOD.load_manifest(MANIFEST_PATH)
        self.assertEqual(len(prs), 14)
        ids = {e["id"] for e in prs}
        for required in (
            "omamobile-553",
            "omamobile-1152",
            "omamobile-1354",
            "omamobile-1384",
            "omamobile-1404",
            "omamobile-1405",
            "omamobile-1435",
            "omamobile-1448",
            "omamobile-1452",
            "omatel-6",
            "omaphone-5",
            "omarchy-23045",
            "omarchy-23159",
            "omarchy-23162",
        ):
            self.assertIn(required, ids)
        by_id = {e["id"]: e for e in prs}
        extra_ids = {ex["id"] for ex in by_id["omamobile-1404"].get("extra_patches", [])}
        self.assertIn("omamobile-1453", extra_ids)
        for retired in ("omamobile-1353", "omamobile-1371"):
            self.assertNotIn(retired, ids)
        for entry in prs:
            self.assertNotEqual(entry["kind"], "patch_rootfs")
        by_id = {e["id"]: e for e in prs}
        for oid in ("omarchy-23045", "omarchy-23159", "omarchy-23162"):
            self.assertEqual(by_id[oid]["kind"], "omarchy-patch")
            self.assertTrue(by_id[oid]["include_prefixes"])

    def test_validate_rejects_removed_patch_rootfs_kind(self) -> None:
        bad = [
            {
                "id": "legacy", "repo": "o/r", "pr": 1, "fork": "f/r", "head_sha": "a" * 40,
                "kind": "patch_rootfs", "summary": "removed",
            }
        ]
        with self.assertRaises(ValueError):
            MOD.validate_manifest(bad)

    def test_validate_rejects_overlapping_shell_targets(self) -> None:
        sha = "a" * 40
        bad = [
            {
                "id": "p1", "repo": "o/r", "pr": 1, "fork": "f/r", "head_sha": sha,
                "kind": "omamobile-shell-files", "summary": "s",
                "files": [{"src": "a", "dst": "usr/share/foo.qml", "mode": "0644"}],
            },
            {
                "id": "p2", "repo": "o/r", "pr": 2, "fork": "f/r", "head_sha": sha,
                "kind": "omamobile-shell-files", "summary": "s",
                "files": [{"src": "b", "dst": "usr/share/foo.qml", "mode": "0644"}],
            },
        ]
        with self.assertRaises(ValueError):
            MOD.validate_manifest(bad)

    def test_filter_patch_by_prefixes_drops_docs_and_tests(self) -> None:
        sample = (
            "From deadbeef Mon Sep 17 00:00:00 2001\n"
            "diff --git a/docs/notifications.md b/docs/notifications.md\n"
            "--- a/docs/notifications.md\n+++ b/docs/notifications.md\n"
            "@@ -1 +1 @@\n-old\n+new\n"
            "diff --git a/shell/plugins/lock/Service.qml b/shell/plugins/lock/Service.qml\n"
            "--- a/shell/plugins/lock/Service.qml\n+++ b/shell/plugins/lock/Service.qml\n"
            "@@ -1 +1 @@\n-a\n+b\n"
            "diff --git a/test/shell.d/lock-state-test.sh b/test/shell.d/lock-state-test.sh\n"
            "--- a/test/shell.d/lock-state-test.sh\n+++ b/test/shell.d/lock-state-test.sh\n"
            "@@ -1 +1 @@\n-x\n+y\n"
        )
        out = MOD.filter_patch_by_prefixes(sample, ["shell/plugins/lock/"])
        self.assertIn("shell/plugins/lock/Service.qml", out)
        self.assertNotIn("docs/notifications.md", out)
        self.assertNotIn("test/shell.d/lock-state-test.sh", out)

    def test_atomic_install_preserves_dir_exec_and_file_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            target = root / "usr/share/omamobile/shell/plugins/omamobile.home/owl/Test.qml"
            MOD.atomic_install(b"// qml\n", target, 0o644)
            self.assertEqual(target.read_bytes(), b"// qml\n")
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
            self.assertTrue(stat.S_IMODE(target.parent.stat().st_mode) & 0o111)

    def test_validate_extra_patches_rejects_bad_sha(self) -> None:
        bad = [
            {
                "id": "hypr", "repo": "derekross/omamobile", "pr": 1404, "fork": "f/o",
                "head_sha": "a" * 40, "kind": "hyprland-pkg", "summary": "s",
                "pkgver": "0.57.0", "patches": ["p1.patch"], "install_path": "usr/bin/Hyprland",
                "extra_patches": [
                    {"id": "extra", "repo": "derekross/omamobile", "pr": 1, "fork": "f/o", "head_sha": "bad", "path": "p2.patch"}
                ],
            }
        ]
        with self.assertRaises(ValueError):
            MOD.validate_manifest(bad)

    def test_omarchy_patch_is_idempotent_with_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            omarchy = root / "usr/share/omarchy/shell/plugins/lock"
            omarchy.mkdir(parents=True)
            svc = omarchy / "Service.qml"
            svc.write_text("line1\nold\nline3\n", encoding="utf-8")

            cache = root / "cache"
            sha = "1" * 40
            pr_cache = cache / f"omarchy-test-{sha[:12]}"
            pr_cache.mkdir(parents=True)
            (pr_cache / "filtered.patch").write_text(
                "diff --git a/shell/plugins/lock/Service.qml b/shell/plugins/lock/Service.qml\n"
                "--- a/shell/plugins/lock/Service.qml\n"
                "+++ b/shell/plugins/lock/Service.qml\n"
                "@@ -1,3 +1,3 @@\n"
                " line1\n"
                "-old\n"
                "+new\n"
                " line3\n",
                encoding="utf-8",
            )
            entry = {
                "id": "omarchy-test", "repo": "omacom/omarchy", "pr": 1, "fork": "f/o",
                "head_sha": sha, "kind": "omarchy-patch", "summary": "test",
                "include_prefixes": ["shell/plugins/lock/"],
            }
            MOD.apply_omarchy_patch(entry, root, cache)
            self.assertEqual(svc.read_text(encoding="utf-8"), "line1\nnew\nline3\n")
            # Second call must skip cleanly (already applied).
            MOD.apply_omarchy_patch(entry, root, cache)
            self.assertEqual(svc.read_text(encoding="utf-8"), "line1\nnew\nline3\n")


if __name__ == "__main__":
    unittest.main()
