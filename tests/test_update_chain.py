# -*- coding: utf-8 -*-
"""链式更新：多段 delta 规划与合并成一个合成增量包。"""

import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import update_check
import update_manifest
import update_ui


class UpdateChainTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.install = self.root / "install"
        self.install.mkdir()

        self.old = self.root / "old"
        self.mid = self.root / "mid"
        self.new = self.root / "new"
        for directory in (self.old, self.mid, self.new):
            directory.mkdir()
        self._write(self.old, "VisionFlow_Automator.exe", "old-exe")
        self._write(self.old, "_internal/a.txt", "A0")
        self._write(self.old, "_internal/gone.txt", "G")
        self._write(self.old, "_internal/same.txt", "S")
        self._write(self.mid, "VisionFlow_Automator.exe", "mid-exe")
        self._write(self.mid, "_internal/a.txt", "A1")
        self._write(self.mid, "_internal/same.txt", "S")
        self._write(self.mid, "_internal/temp.txt", "T")
        self._write(self.new, "VisionFlow_Automator.exe", "new-exe")
        self._write(self.new, "_internal/a.txt", "A2")
        self._write(self.new, "_internal/same.txt", "S")
        self._write(self.new, "_internal/added.txt", "N")
        self.old_manifest = update_manifest.build_manifest(self.old, "0.5.6")
        self.mid_manifest = update_manifest.build_manifest(self.mid, "0.5.7")
        self.new_manifest = update_manifest.build_manifest(self.new, "0.5.8")
        self._write(self.install, update_manifest.MANIFEST_NAME,
                    json.dumps(self.old_manifest))

        self.delta1 = self.root / "delta_from_v0.5.6_to_v0.5.7.zip"
        self.delta2 = self.root / "delta_from_v0.5.7_to_v0.5.8.zip"
        update_manifest.make_delta_zip(self.mid, self.mid_manifest, self.old_manifest, self.delta1)
        update_manifest.make_delta_zip(self.new, self.new_manifest, self.mid_manifest, self.delta2)

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, root, relative, text):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def _result(self, assets, full_url="", full_size=0):
        class Result:
            remote_version = "0.5.8"
            full_url = ""
            full_name = ""
            full_size = 0
            delta_assets = assets

        result = Result()
        result.full_url = full_url
        result.full_name = "VisionFlow_Automator_full.zip" if full_url else ""
        result.full_size = full_size
        return result

    def test_route_uses_two_segment_chain(self):
        assets = [
            {"url": "u1", "name": "delta_from_v0.5.6_to_v0.5.7.zip",
             "size": 10, "base_version": "0.5.6", "target_version": "0.5.7"},
            {"url": "u2", "name": "delta_from_v0.5.7_to_v0.5.8.zip",
             "size": 10, "base_version": "0.5.7", "target_version": "0.5.8"},
        ]
        route = update_ui.plan_update_route(self._result(assets), self.install)
        self.assertEqual(route["kind"], "chain")
        self.assertEqual([a["url"] for a in route["assets"]], ["u1", "u2"])

    def test_route_prefers_direct_delta(self):
        assets = [
            {"url": "u1", "name": "delta_from_v0.5.6_to_v0.5.7.zip",
             "size": 10, "base_version": "0.5.6", "target_version": "0.5.7"},
            {"url": "u2", "name": "delta_from_v0.5.7_to_v0.5.8.zip",
             "size": 10, "base_version": "0.5.7", "target_version": "0.5.8"},
            {"url": "direct", "name": "delta_from_v0.5.6_to_v0.5.8.zip",
             "size": 15, "base_version": "0.5.6", "target_version": "0.5.8"},
        ]
        route = update_ui.plan_update_route(self._result(assets), self.install)
        self.assertEqual(route["kind"], "delta")
        self.assertEqual(route["url"], "direct")

    def test_prepare_chain_merges_payload_and_deletions(self):
        package = update_ui.prepare_update_chain(
            [self.delta1, self.delta2], self.root / "extract", self.install,
            target_version="0.5.8")
        self.assertEqual(package["kind"], "delta")
        self.assertEqual(package["manifest"]["base_version"], "0.5.6")
        self.assertEqual(package["manifest"]["version"], "0.5.8")
        self.assertIn("VisionFlow_Automator.exe", package["changed"])
        self.assertIn("_internal/added.txt", package["changed"])
        self.assertIn("_internal/gone.txt", package["deleted"])
        self.assertNotIn("_internal/temp.txt", package["deleted"])
        self.assertNotIn("_internal/same.txt", package["changed"])
        payload = package["root"] / update_manifest.PAYLOAD_DIR
        self.assertEqual((payload / "VisionFlow_Automator.exe").read_text(encoding="utf-8"), "new-exe")
        self.assertEqual((payload / "_internal/a.txt").read_text(encoding="utf-8"), "A2")
        self.assertEqual(update_manifest.verify_payload(package["root"], package["manifest"]), [])

    def test_prepare_chain_rejects_broken_chain(self):
        with self.assertRaises(RuntimeError):
            update_ui.prepare_update_chain(
                [self.delta2], self.root / "extract_bad", self.install,
                target_version="0.5.8")


if __name__ == "__main__":
    unittest.main()
