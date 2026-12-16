# -*- coding: utf-8 -*-
"""DSH bridge service tests (no DSH process or real mouse input required)."""
import base64
import copy
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import cv2
import numpy as np
from PySide6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])

import agent_service
import gui_pyside6 as g
import paths
import preset_manager
from recorder import Event, Session


class AgentServiceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig = {
            "TASKS": copy.deepcopy(g.TASKS),
        }
        self.window = g.PySide6ScriptWindow()
        self.window.mode_tasks = {"custom": []}
        g.TASKS[:] = []
        self.window.mode_combo.blockSignals(True)
        self.window.mode_combo.clear()
        self.window.mode_combo.addItems(["custom"])
        self.window.mode_combo.setCurrentText("custom")
        self.window.mode_combo.blockSignals(False)
        self.window.window_combo.setCurrentText("")
        self.window.worker_thread = None
        self.window._editor_dirty = False
        self.service = agent_service.AgentService(self.window)
        # Isolate template writes and saves.
        self.icon_dir = Path(self._tmp.name) / "icons"
        self.icon_dir.mkdir()
        self._patch = [
            mock.patch.object(paths, "ICON_DIR", str(self.icon_dir)),
            mock.patch.object(g, "save_tasks", lambda *a, **k: None),
            mock.patch.object(g, "save_presets", lambda *a, **k: None),
            mock.patch.object(preset_manager, "save_presets", lambda *a, **k: None),
            mock.patch.object(agent_service.main_module, "reload_templates", lambda *a, **k: None),
        ]
        for patch in self._patch:
            patch.start()

    def tearDown(self):
        for patch in reversed(self._patch):
            patch.stop()
        self.window.close()
        g.TASKS[:] = self._orig["TASKS"]
        self._tmp.cleanup()

    def _add_action(self, before, after=None, x=50, y=60, kind="click"):
        session_id = "sess"
        if session_id not in self.service.sessions:
            session = Session(start=time.monotonic(), events=[])
            recorder = SimpleNamespace(session=session, running=False)
            self.service.sessions[session_id] = {
                "session_id": session_id, "window_id": "1", "title": "Test window",
                "rect": {"left": 0, "top": 0, "width": before.shape[1], "height": before.shape[0]},
                "target_rect": (0, 0, before.shape[1], before.shape[0]),
                "recorder": recorder, "synthetic": [], "hints": [], "stopped": True,
                "stop_error": "",
            }
        session = self.service.sessions[session_id]
        event = Event(kind, time.monotonic(), x=x, y=y, button="left" if kind == "click" else "",
                      before=before, after=after if after is not None else before)
        session["recorder"].session.events.append(event)
        return "sess"

    def _template_image_and_frame(self):
        frame = np.zeros((120, 240, 3), dtype=np.uint8)
        template = np.zeros((24, 30, 3), dtype=np.uint8)
        template[:, :] = (20, 80, 160)
        template[3:8, 4:12] = (240, 240, 240)
        frame[40:64, 80:110] = template
        return template, frame

    def test_ping_and_project_state_pagination(self):
        g.TASKS[:] = [
            {"id": f"step{i}", "type": "delay", "description": f"step {i}", "enabled": True}
            for i in range(85)
        ]
        ping = self.service.dispatch("vf_ping", {})
        self.assertTrue(ping["ok"])
        self.assertEqual(ping["version"], g.config.APP_VERSION)
        state = self.service.project_state(offset=80, limit=20)
        self.assertEqual(state["total"], 85)
        self.assertEqual(len(state["steps"]), 5)
        self.assertIsNone(state["next_offset"])
        self.assertEqual(state["steps"][0]["index"], 80)
        self.assertEqual(state["steps"][0]["index1"], 81)

    def test_template_extraction_recognition_and_commit_idempotency(self):
        template, frame = self._template_image_and_frame()
        session_id = self._add_action(frame)
        action_id = self.service.get_recording(session_id)["actions"][0]["action_id"]
        image = self.service.action_image(action_id, "before")
        self.assertTrue(image["ok"])
        extracted = self.service.extract_template(action_id, [80, 40, 30, 24], "before")
        self.assertTrue(extracted["ok"])
        template_id = extracted["template_id"]
        result = self.service.test_recognition(template_id, action_id, "before", threshold=0.9)
        self.assertTrue(result["ok"])
        self.assertTrue(result["hit"])
        self.assertEqual(result["center"], [95, 52])

        preview = self.service.preview_steps(
            session_id, "custom",
            [{"action_id": action_id, "mode": "recognition", "template_id": template_id,
              "description": "打开面板"}],
            insert_mode="append")
        self.assertTrue(preview["ok"], preview)
        self.assertTrue(preview["committable"])
        self.assertEqual(preview["steps"][0]["index"], 0)
        self.assertEqual(preview["steps"][0]["index1"], 1)
        self.assertEqual(preview["target_preset"], "custom")
        commit = self.service.commit_steps(
            preview["draft_id"], preview["revision"], "req-1")
        self.assertTrue(commit["ok"], commit)
        self.assertEqual(len(g.TASKS), 1)
        self.assertEqual(g.TASKS[0]["type"], "normal")
        self.assertEqual(g.TASKS[0]["description"], "打开面板")
        self.assertTrue((self.icon_dir / "1.png").is_file())
        again = self.service.commit_steps(preview["draft_id"], preview["revision"], "req-1")
        self.assertEqual(again, commit)

    def test_stale_revision_and_pending_reject_commit(self):
        template, frame = self._template_image_and_frame()
        session_id = self._add_action(frame)
        action_id = self.service.get_recording(session_id)["actions"][0]["action_id"]
        # Missing template -> pending; no valid steps.
        preview = self.service.preview_steps(
            session_id, "custom",
            [{"action_id": action_id, "mode": "recognition"}], insert_mode="append")
        self.assertFalse(preview["ok"])
        extracted = self.service.extract_template(action_id, [80, 40, 30, 24], "before")
        preview = self.service.preview_steps(
            session_id, "custom",
            [{"action_id": action_id, "mode": "recognition", "template_id": extracted["template_id"]}],
            insert_mode="append")
        self.assertTrue(preview["ok"])
        bad = self.service.commit_steps(preview["draft_id"], "wrong", "req-x")
        self.assertFalse(bad["ok"])
        self.assertEqual(len(g.TASKS), 0)

    def test_cancel_and_stale_project_leave_zero_writes(self):
        template, frame = self._template_image_and_frame()
        session_id = self._add_action(frame)
        action_id = self.service.get_recording(session_id)["actions"][0]["action_id"]
        extracted = self.service.extract_template(action_id, [80, 40, 30, 24], "before")
        preview = self.service.preview_steps(
            session_id, "取消测试",
            [{"action_id": action_id, "mode": "recognition",
              "template_id": extracted["template_id"]}],
            insert_mode="new")
        self.assertTrue(preview["ok"])
        # Cancel: no commit is made, so no preset, icon or task is written.
        self.assertNotIn("取消测试", self.window.mode_tasks)
        self.assertEqual(list(self.icon_dir.glob("*.png")), [])
        self.assertEqual(g.TASKS, [])
        # A preview whose base project changed must reject even the right draft revision.
        preview2 = self.service.preview_steps(
            session_id, "取消测试",
            [{"action_id": action_id, "mode": "recognition",
              "template_id": extracted["template_id"]}],
            insert_mode="new")
        g.TASKS.append({"id": "external", "type": "delay", "description": "外部变化"})
        stale = self.service.commit_steps(
            preview2["draft_id"], preview2["revision"], "req-stale-project")
        self.assertFalse(stale["ok"])
        self.assertNotIn("取消测试", self.window.mode_tasks)
        self.assertEqual(list(self.icon_dir.glob("*.png")), [])

    def test_commit_failure_rolls_back_templates_and_memory(self):
        template, frame = self._template_image_and_frame()
        session_id = self._add_action(frame)
        action_id = self.service.get_recording(session_id)["actions"][0]["action_id"]
        extracted = self.service.extract_template(action_id, [80, 40, 30, 24], "before")
        preview = self.service.preview_steps(
            session_id, "回滚测试",
            [{"action_id": action_id, "mode": "recognition",
              "template_id": extracted["template_id"]}],
            insert_mode="new")
        self.assertTrue(preview["ok"])
        old_mode_tasks = copy.deepcopy(self.window.mode_tasks)
        with mock.patch.object(self.window, "save_current_tasks",
                               side_effect=OSError("disk full")):
            failed = self.service.commit_steps(
                preview["draft_id"], preview["revision"], "req-fail")
        self.assertFalse(failed["ok"])
        self.assertIn("回滚", failed["error"])
        self.assertEqual(self.window.mode_tasks, old_mode_tasks)
        self.assertEqual(list(self.icon_dir.glob("*.png")), [])
        self.assertEqual(g.TASKS, [])

    def test_preview_named_preset_new_and_after_insert(self):
        template, frame = self._template_image_and_frame()
        session_id = self._add_action(frame)
        action_id = self.service.get_recording(session_id)["actions"][0]["action_id"]
        extracted = self.service.extract_template(action_id, [80, 40, 30, 24], "before")
        preview = self.service.preview_steps(
            session_id, "新预设",
            [{"action_id": action_id, "mode": "recognition", "template_id": extracted["template_id"]}],
            insert_mode="new")
        self.assertTrue(preview["ok"], preview)
        commit = self.service.commit_steps(preview["draft_id"], preview["revision"], "req-new")
        self.assertTrue(commit["ok"], commit)
        self.assertEqual(len(self.window.mode_tasks["新预设"]), 1)
        self.assertEqual(self.window.mode_combo.currentText(), "新预设")
        self.window.mode_tasks["existing"] = [{"id": "anchor", "type": "delay", "description": "锚点"}]
        # Return to custom for clean service state; create a second action for existing.
        self.window.mode_combo.setCurrentText("custom")
        session_id = self._add_action(frame)
        action_id = self.service.get_recording(session_id)["actions"][-1]["action_id"]
        extracted = self.service.extract_template(action_id, [80, 40, 30, 24], "before")
        preview2 = self.service.preview_steps(
            session_id, "existing",
            [{"action_id": action_id, "mode": "recognition", "template_id": extracted["template_id"]}],
            insert_mode="after", anchor_step_id="anchor")
        self.assertTrue(preview2["ok"], preview2)
        commit2 = self.service.commit_steps(preview2["draft_id"], preview2["revision"], "req-after")
        self.assertTrue(commit2["ok"], commit2)
        self.assertEqual(len(self.window.mode_tasks["existing"]), 2)
        self.assertEqual(self.window.mode_tasks["existing"][0]["id"], "anchor")


if __name__ == "__main__":
    unittest.main()
