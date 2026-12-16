# -*- coding: utf-8 -*-
"""Blueprint branch/loop editing tests for the DSH bridge."""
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


def _tasks():
    return [
        {"id": "cond", "type": "condition", "description": "判断是否已领取",
         "condition_templates": ["new_step"], "condition_operator": "any", "enabled": True},
        {"id": "claim", "type": "delay", "description": "领取奖励", "duration": 0.1, "enabled": True},
        {"id": "skip", "type": "delay", "description": "跳过已领取", "duration": 0.1, "enabled": True},
        {"id": "loop", "type": "loop", "description": "最多重试三次", "loop_count": 3, "enabled": True},
    ]


def _connections():
    return [
        {"source": "cond", "output": "true", "target": "claim"},
        {"source": "cond", "output": "false", "target": "skip"},
        {"source": "claim", "output": "output", "target": "loop"},
        {"source": "loop", "output": "body", "target": "claim"},
        {"source": "loop", "output": "exit", "target": "skip"},
    ]


class BlueprintToolTests(unittest.TestCase):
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
        self.window.blueprint_layouts = {}
        self.window.blueprint_graphs = {}
        self.window.mode_group_metadata = {"custom": {}}
        self.window.blueprint_window = None
        self.window.worker_thread = None
        self.window._editor_dirty = False
        self.service = agent_service.AgentService(self.window)
        self._patches = [
            mock.patch.object(g, "save_tasks", lambda *a, **k: None),
            mock.patch.object(g, "save_presets", lambda *a, **k: None),
            mock.patch.object(g, "save_blueprint_layouts", lambda *a, **k: None),
            mock.patch.object(g, "save_blueprint_graphs", lambda *a, **k: None),
            mock.patch.object(preset_manager, "save_presets", lambda *a, **k: None),
        ]
        for patch in self._patches:
            patch.start()

    def tearDown(self):
        for patch in reversed(self._patches):
            patch.stop()
        self.window.close()
        g.TASKS[:] = self._orig_tasks

    def test_preview_commit_condition_loop_and_connection_edit(self):
        preview = self.service.preview_blueprint(
            "新蓝图", _tasks(), _connections(), create_new=True)
        self.assertTrue(preview["ok"], preview)
        self.assertEqual(preview["errors"], [])
        self.assertTrue(preview["committable"])
        self.assertEqual(len(preview["nodes"]), 4)
        self.assertEqual(preview["target_preset"], "新蓝图")
        # condition true/false and loop body/exit were converted to jump fields.
        committed = self.service.commit_blueprint(
            preview["draft_id"], preview["revision"], "blueprint-1")
        self.assertTrue(committed["ok"], committed)
        self.assertEqual(len(self.window.mode_tasks["新蓝图"]), 4)
        self.assertIn("新蓝图", self.window.blueprint_graphs)
        self.assertTrue((self.window.blueprint_layouts["新蓝图"]["positions"]))
        readback = self.service.get_blueprint("新蓝图")
        self.assertTrue(readback["ok"], readback)
        outputs = {(c["source"], c["output"], c["target"]) for c in readback["connections"]}
        self.assertIn(("cond", "true", "claim"), outputs)
        self.assertIn(("cond", "false", "skip"), outputs)
        self.assertIn(("loop", "body", "claim"), outputs)
        self.assertIn(("loop", "exit", "skip"), outputs)
        again = self.service.commit_blueprint(
            preview["draft_id"], preview["revision"], "blueprint-1")
        self.assertEqual(again, committed)

    def test_missing_branches_and_invalid_loop_are_reported(self):
        tasks = _tasks()
        del tasks[0]["condition_templates"]
        tasks[3]["loop_count"] = 0
        connections = _connections()[:3]  # omit loop body/exit
        preview = self.service.preview_blueprint(
            "坏蓝图", tasks, connections, create_new=True)
        self.assertTrue(preview["ok"], preview)
        self.assertFalse(preview["committable"])
        joined = " ".join(preview["errors"])
        self.assertIn("condition_templates", joined)
        self.assertIn("loop_count", joined)
        self.assertTrue(preview["warnings"])

    def test_unknown_connection_target_is_rejected(self):
        connections = _connections()
        connections[0]["target"] = "missing"
        preview = self.service.preview_blueprint(
            "坏连接", _tasks(), connections, create_new=True)
        self.assertTrue(preview["ok"], preview)
        self.assertFalse(preview["committable"])
        self.assertTrue(any("目标节点不存在" in item for item in preview["errors"]))

    def test_stale_blueprint_or_engineering_revision_rejects_commit(self):
        preview = self.service.preview_blueprint(
            "新蓝图", _tasks(), _connections(), create_new=True)
        self.assertTrue(preview["ok"], preview)
        g.TASKS.append({"id": "external", "type": "delay", "description": "外部变化"})
        stale = self.service.commit_blueprint(
            preview["draft_id"], preview["revision"], "blueprint-stale")
        self.assertFalse(stale["ok"])
        self.assertNotIn("新蓝图", self.window.mode_tasks)

    def test_coordinate_click_is_a_risk(self):
        tasks = _tasks()[:3] + [
            {"id": "coord", "type": "mouse_click", "description": "坐标关闭",
             "click_x": 1000, "click_y": 900, "enabled": True},
        ]
        preview = self.service.preview_blueprint(
            "风险蓝图", tasks, _connections(), create_new=True)
        self.assertTrue(preview["ok"], preview)
        self.assertTrue(any("固定坐标" in item["risk"] for item in preview["risks"]))

    def test_edit_existing_preset_preserves_other_presets(self):
        self.window.mode_tasks["已有"] = [
            {"id": "old", "type": "delay", "description": "旧步骤", "enabled": True}]
        preview = self.service.preview_blueprint(
            "已有", _tasks(), _connections(), create_new=False)
        self.assertTrue(preview["ok"], preview)
        committed = self.service.commit_blueprint(
            preview["draft_id"], preview["revision"], "blueprint-edit")
        self.assertTrue(committed["ok"], committed)
        self.assertEqual(len(self.window.mode_tasks["已有"]), 4)
        self.assertIn("custom", self.window.mode_tasks)


if __name__ == "__main__":
    unittest.main()
