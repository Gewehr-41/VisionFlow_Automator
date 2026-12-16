# -*- coding: utf-8 -*-
"""Publish-ready checks for the standalone DSH plugin bundle."""
import hashlib
import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "dsh_plugin" / "visionflow"


class DshPluginPackageTests(unittest.TestCase):
    def setUp(self):
        self.manifest = json.loads((PLUGIN / "package.json").read_text("utf-8"))
        self.patch = (PLUGIN / "cordis.patch.yml").read_text("utf-8")

    def test_public_package_metadata(self):
        self.assertEqual(self.manifest["name"], "@gewehr_41/visionflow-dsh")
        self.assertEqual(self.manifest["license"], "MIT")
        self.assertNotEqual(self.manifest.get("private"), True)
        self.assertEqual(self.manifest["publishConfig"]["access"], "public")
        self.assertIn("python", self.manifest["files"])
        self.assertIn("skills", self.manifest["files"])
        self.assertIn("LICENSE", self.manifest["files"])
        self.assertTrue((PLUGIN / "LICENSE").is_file())
        self.assertTrue((ROOT / "LICENSE").is_file())

    def test_no_local_absolute_paths_in_patch(self):
        self.assertNotIn("C:/Users/baconing", self.patch)
        self.assertNotIn("@local/visionflow-dsh", self.patch)
        self.assertIn("VISIONFLOW_HOME", self.patch)
        self.assertIn("VISIONFLOW_PYTHON", self.patch)
        self.assertIn("DSH_PROFILE_DIR", self.patch)
        self.assertIn("process.argv", self.patch)

    def test_bundled_adapter_matches_root(self):
        root = (ROOT / "mcp_server.py").read_bytes()
        bundled = (PLUGIN / "python" / "mcp_server.py").read_bytes()
        self.assertEqual(hashlib.sha256(root).hexdigest(),
                         hashlib.sha256(bundled).hexdigest())

    def test_install_links_are_present(self):
        readme = (PLUGIN / "README.md").read_text("utf-8")
        self.assertIn("@gewehr_41/visionflow-dsh", readme)
        self.assertIn("VISIONFLOW_HOME", readme)
        self.assertIn("MIT", readme)


if __name__ == "__main__":
    unittest.main()
