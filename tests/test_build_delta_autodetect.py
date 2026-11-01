# -*- coding: utf-8 -*-
"""打包时自动寻找上一版 zip 作为增量基准。"""

import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

import build_package as bp


class FindPreviousZipTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _make_zip(self, name, version, mtime):
        path = self.root / name
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("update_manifest.json", json.dumps({
                "format": 1, "kind": "full", "version": version,
                "base_version": "", "deleted": [], "files": [],
            }))
        os.utime(path, (mtime, mtime))
        return path

    def test_picks_newest_older_full_zip(self):
        old = self._make_zip("VisionFlow_Automator_old.zip", "0.5.3", 1000)
        newer = self._make_zip("VisionFlow_Automator_new.zip", "0.5.3", 2000)
        current = self._make_zip("VisionFlow_Automator_current.zip", "0.5.4", 3000)
        found, manifest = bp.find_previous_zip(
            self.root, "0.5.4", exclude=(current,))
        self.assertEqual(found, newer)
        self.assertEqual(manifest["version"], "0.5.3")
        self.assertNotEqual(found, old)

    def test_picks_previous_delta_zip_as_next_base(self):
        # 以后不自动生成完整包时，上一版 delta zip 里的 manifest 也能作为下一版基准
        delta = self._make_zip("delta_from_v0.5.4_to_v0.5.5.zip", "0.5.5", 4000)
        current = self._make_zip("VisionFlow_Automator_current.zip", "0.5.6", 5000)
        found, manifest = bp.find_previous_zip(
            self.root, "0.5.6", exclude=(current,))
        self.assertEqual(found, delta)
        self.assertEqual(manifest["version"], "0.5.5")

    def test_returns_none_without_previous_manifest(self):
        current = self._make_zip("VisionFlow_Automator_current.zip", "0.5.4", 3000)
        found, manifest = bp.find_previous_zip(self.root, "0.5.4", exclude=(current,))
        self.assertIsNone(found)
        self.assertIsNone(manifest)

    def test_ignores_invalid_zip(self):
        (self.root / "VisionFlow_Automator_bad.zip").write_bytes(b"not a zip")
        found, _manifest = bp.find_previous_zip(self.root, "0.5.4")
        self.assertIsNone(found)


if __name__ == "__main__":
    unittest.main()
