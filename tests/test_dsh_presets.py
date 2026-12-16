# -*- coding: utf-8 -*-
"""Preset lifecycle tools for the DSH bridge."""
import copy
import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])

import agent_service
import gui_pyside6 as g
import preset_manager


class PresetLifecycleTests(unittest.TestCase):
    def setUp(self):
        self._orig_tasks = copy.deepcopy(g.TASKS)
        self.window = g.PySide6ScriptWindow()
        self.window.mode_tasks = {"custom": []}
        g.TASKS[:] = []
        self.window.mode_combo.blockSignals(True)
        self.window.mode_combo.clear()
        self.window.mode_combo.addItems(["custom"])
        self.window.mode_combo.setCurrentText("custom")
        self.window.mode_combo.blockSignals(False)
        self.window.mode_group_metadata = {"custom": {}}
        self.window.mode_fallback_steps = {}
        self.window.blueprint_layouts = {}
        self.window.blueprint_graphs = {}
        self.window.deleted_preset_names = set()
        self.window.worker_thread = None
        self.window._editor_dirty = False
        self.service = agent_service.AgentService(self.window)
        self._patches = [
            mock.patch.object(g, "save_tasks", lambda *a, **k: None),
            mock.patch.object(g, "save_presets", lambda *a, **k: None),
            mock.patch.object(agent_service, "save_blueprint_layouts", lambda *a, **k: None),
            mock.patch.object(agent_service, "save_blueprint_graphs", lambda *a, **k: None),
            mock.patch.object(preset_manager, "save_presets", lambda *a, **k: None),
        ]
        for patch in self._patches:
            patch.start()

    def tearDown(self):
        for patch in reversed(self._patches):
            patch.stop()
        self.window.close()
        g.TASKS[:] = self._orig_tasks

    def test_create_duplicate_rename_select_delete(self):
        created = self.service.create_preset(
            "甲", [{"id": "a", "type": "delay", "description": "A", "enabled": True}])
        self.assertTrue(created["ok"], created)
        self.assertEqual(self.window.mode_combo.currentText(), "甲")
        self.assertEqual(len(self.window.mode_tasks["甲"]), 1)

        duplicate = self.service.duplicate_preset("甲", "乙")
        self.assertTrue(duplicate["ok"], duplicate)
        self.assertEqual(len(self.window.mode_tasks["乙"]), 1)

        renamed = self.service.rename_preset("乙", "丙")
        self.assertTrue(renamed["ok"], renamed)
        self.assertIn("丙", self.window.mode_tasks)
        self.assertNotIn("乙", self.window.mode_tasks)

        selected = self.service.select_preset("丙")
        self.assertTrue(selected["ok"], selected)
        self.assertEqual(self.window.mode_combo.currentText(), "丙")

        renamed_current = self.service.rename_preset("丙", "丁")
        self.assertTrue(renamed_current["ok"], renamed_current)
        self.assertEqual(self.window.mode_combo.currentText(), "丁")
        self.assertIn("丁", self.window.mode_tasks)

        deleted = self.service.delete_preset("丁")
        self.assertTrue(deleted["ok"], deleted)
        self.assertNotIn("丁", self.window.mode_tasks)
        self.assertEqual(self.window.mode_combo.currentText(), "custom")
        self.assertIn("丁", self.window.deleted_preset_names)

    def test_invalid_names_are_rejected(self):
        created = self.service.create_preset("甲")
        self.assertTrue(created["ok"])
        self.assertFalse(self.service.create_preset("甲")["ok"])
        self.assertFalse(self.service.create_preset("custom")["ok"])
        self.assertFalse(self.service.create_preset("__meta")["ok"])
        self.assertFalse(self.service.rename_preset("custom", "x")["ok"])
        self.assertFalse(self.service.delete_preset("custom")["ok"])
        self.assertFalse(self.service.duplicate_preset("missing", "x")["ok"])

    def test_list_templates_is_read_only(self):
        result = self.service.list_templates()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["count"], len(result["templates"]))


if __name__ == "__main__":
    unittest.main()
