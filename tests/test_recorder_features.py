# -*- coding: utf-8 -*-
"""录制操作转换与执行步骤的回归测试。"""
import os
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog

import config
import main
import step_types
import paths
from recorder import Event, Session
from recorder_ui import RecorderPanel, Review

_APP = QApplication.instance() or QApplication([])


class RecorderReviewTests(unittest.TestCase):
    def test_recrop_from_template_uses_original_after_frame(self):
        from PySide6.QtCore import QTimer
        from recorder_ui import ZoomSelection
        frame = np.zeros((80,100,3), dtype=np.uint8)
        event = Event("click", 1, 20, 20, before=frame, after=frame+77)
        dialog = Review(None, Session(events=[event]))
        self.addCleanup(dialog.close)
        dialog.which.setCurrentIndex(1)
        for rect in [(5,5,15,15), (40,30,70,50)]:
            QTimer.singleShot(0, lambda: _APP.activeModalWidget().findChild(ZoomSelection).selected.emit(rect))
            dialog.crop_template.click()
            self.assertFalse(dialog.crop_template.isHidden())
            self.assertEqual(dialog.which.currentIndex(), 3)
        np.testing.assert_array_equal(dialog.template_images[0][0], event.after[30:50,40:70])
        self.assertEqual(dialog.image.pixmap.width(), 30)

    def test_release_commits_only_current_recording_row(self):
        from PySide6.QtCore import QPoint, QTimer
        from PySide6.QtTest import QTest
        from recorder_ui import ZoomSelection
        frame = np.arange(80*100*3, dtype=np.uint8).reshape(80,100,3)
        dialog = Review(None, Session(events=[
            Event("click", 1, 20, 20, before=frame),
            Event("click", 2, 55, 45, before=frame)]))
        self.addCleanup(dialog.close)

        def drag():
            popup = _APP.activeModalWidget()
            canvas = popup.findChild(ZoomSelection)
            QTest.mousePress(canvas, Qt.LeftButton, pos=QPoint(35,30))
            QTest.mouseRelease(canvas, Qt.LeftButton, pos=QPoint(10,5))
            QTest.mouseMove(canvas, QPoint(70,60))
            if popup.isVisible():
                popup.reject()

        QTimer.singleShot(0, drag)
        dialog.choose_template_crop()
        self.assertEqual(dialog.crop_template.text(), "重新框选")
        self.assertEqual(dialog.which.currentIndex(), 3)
        dialog.items.setCurrentRow(1)
        self.assertEqual(dialog.crop_template.text(), "从当前画面框选识别图")
        self.assertEqual(dialog.which.currentIndex(), 0)
        self.assertNotIn(1, dialog.template_images)
        dialog.items.setCurrentRow(0)
        self.assertEqual(dialog.crop_template.text(), "重新框选")
        self.assertEqual(dialog.which.currentIndex(), 3)
        tasks = dialog.build_tasks()
        self.assertNotEqual(tasks[0]["template"], tasks[1]["template"])
        np.testing.assert_array_equal(dialog.pending_templates[0][1], frame[5:30,10:35])
        np.testing.assert_array_equal(dialog.pending_templates[1][1], frame)

    def test_click_review_preserves_coordinates_and_marker(self):
        frame = np.zeros((100, 100, 3), dtype=np.uint8)
        event = Event("click", 12.0, 40, 60, button="left", before=frame, after=frame,
                      crop_x=40, crop_y=60)
        dialog = Review(None, Session(events=[event], start=10.0, rect=(0, 0, 800, 600)))
        dialog.render(0)
        self.assertIn("(40,60)", dialog.info.text())
        dialog.close()

    def test_selected_click_generates_deferred_recognition_template(self):
        frame = np.zeros((40, 40, 3), dtype=np.uint8)
        event = Event("click", 12.0, 40, 60, button="left", before=frame, after=frame,
                      crop_x=20, crop_y=30)
        dialog = Review(None, Session(events=[event], start=10.0, rect=(0, 0, 800, 600)))
        dialog.items.item(0).setData(Qt.UserRole + 2, 0)
        dialog.template_images[0]=(frame[5:25,5:25].copy(),(10,20))
        tasks = dialog.build_tasks()
        self.assertEqual(tasks[0]["type"], "normal")
        self.assertTrue(tasks[0]["click_requires_match"])
        self.assertNotIn("click_x", tasks[0])
        self.assertEqual(tasks[0]["offset"], (0, 10))
        self.assertEqual(tasks[0]["recorded_mouse_button"], "left")
        self.assertEqual(tasks[0]["search_rect"], (0, 0, 290, 310))
        self.assertEqual(len(dialog.pending_templates), 1)
        dialog.close()

    def test_click_step_type_can_be_changed_to_coordinate_without_template(self):
        frame=np.zeros((40,40,3),dtype=np.uint8)
        event=Event("click",12.0,12,15,button="left",before=frame,after=frame)
        dialog=Review(None,Session(events=[event],start=10.0,rect=(0,0,800,600)))
        dialog.items.item(0).setData(Qt.UserRole+3,"mouse_click")
        tasks=dialog.build_tasks()
        self.assertEqual(tasks[0]["type"],"mouse_click")
        self.assertEqual((tasks[0]["click_x"],tasks[0]["click_y"]),(12,15))
        dialog.close()

    def test_click_step_type_can_be_changed_to_click_until_gone(self):
        frame=np.zeros((40,40,3),dtype=np.uint8)
        event=Event("click",12.0,12,15,button="left",before=frame,after=frame)
        dialog=Review(None,Session(events=[event],start=10.0,rect=(0,0,800,600)))
        dialog.template_images[0]=(frame[5:25,5:25].copy(),(7,10))
        dialog.items.item(0).setData(Qt.UserRole+3,"click_until_gone")
        tasks=dialog.build_tasks()
        self.assertEqual(tasks[0]["type"],"click_until_gone")
        dialog.close()

    def test_default_recognition_template_uses_feature_area_around_click(self):
        frame=np.zeros((300,400,3),dtype=np.uint8)
        frame[45:255,95:305]=180
        event=Event("click",12.0,200,150,button="left",before=frame,after=frame,
                    crop_x=100,crop_y=100)
        dialog=Review(None,Session(events=[event],start=10.0,rect=(0,0,400,300)),"Game")
        dialog.items.item(0).setData(Qt.UserRole+2,0)
        tasks=dialog.build_tasks()
        self.assertEqual(tasks[0]["type"],"normal")
        self.assertEqual(tasks[0]["recorded_mouse_button"],"left")
        self.assertEqual(tasks[0]["recorded_window_title"],"Game")
        self.assertEqual(tasks[0]["recorded_window_coordinates"],False)
        self.assertEqual(dialog.pending_templates[0][1].shape[:2],(200,200))
        dialog.close()

    def test_ignored_click_generates_no_task(self):
        event = Event("click", 12.0, 40, 60, button="right")
        dialog = Review(None, Session(events=[event], start=10.0))
        dialog.items.item(0).setCheckState(Qt.Unchecked)
        self.assertEqual(dialog.build_tasks(), [])
        dialog.close()

    def test_export_includes_click_images_in_self_contained_json(self):
        frame = np.zeros((12, 12, 3), dtype=np.uint8)
        event = Event("click", 12.0, 2, 3, button="left", before=frame, after=frame)
        dialog = Review(None, Session(events=[event], start=10.0))
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as handle:
            filename = handle.name
        try:
            from PySide6.QtWidgets import QFileDialog
            with mock.patch.object(QFileDialog, "getSaveFileName", return_value=(filename, "JSON (*.json)")):
                dialog.save_json()
            with open(filename, encoding="utf-8") as handle:
                exported = json.load(handle)
            self.assertIn("before_image", exported["events"][0])
            self.assertIn("after_image", exported["events"][0])
        finally:
            os.unlink(filename)
            dialog.close()


class RecorderExecutionTests(unittest.TestCase):
    def test_main_window_opens_recorder_panel(self):
        import gui_pyside6
        window = gui_pyside6.PySide6ScriptWindow()
        try:
            window.open_recorder()
            _APP.processEvents()
            self.assertTrue(window._recorder_panel.isVisible())
            window._recorder_panel.hide()
        finally:
            window.close()

    def test_confirmed_review_inserts_task_and_saves_recorded_template(self):
        import gui_pyside6
        import tasks as tasks_module
        window = gui_pyside6.PySide6ScriptWindow()
        old_tasks = list(tasks_module.TASKS)
        with tempfile.TemporaryDirectory() as temp_dir:
            old_paths = (tasks_module.TASKS_FILE, tasks_module.PRESETS_FILE)
            tasks_module.TASKS_FILE = os.path.join(temp_dir, "tasks.json")
            tasks_module.PRESETS_FILE = os.path.join(temp_dir, "presets.json")
            window.mode_combo.setCurrentText("custom")
            window.current_task_index = -1
            panel = RecorderPanel(window)
            panel.session = Session()

            class AcceptedReview:
                tasks = [{"type": "normal", "template": "recorded_test", "templates": ["recorded_test"]}]
                pending_templates = [("recorded_test", np.zeros((8, 8, 3), dtype=np.uint8))]
                def __init__(self,*_args): pass
                def exec(self): return QDialog.DialogCode.Accepted

            try:
                with mock.patch("recorder_ui.Review", AcceptedReview), \
                        mock.patch("recorder_ui.cv2.imwrite", return_value=True) as write_image, \
                        mock.patch("recorder_ui.main.reload_templates"), \
                        mock.patch.object(window, "append_log"):
                    panel.review()
                self.assertEqual(tasks_module.TASKS[-1]["template"], "recorded_test")
                self.assertEqual(window.mode_tasks["custom"][-1]["template"], "recorded_test")
                self.assertEqual(write_image.call_args.args[0],
                                 str(Path(paths.ICON_DIR) / "recorded_test.png"))
            finally:
                window._recorder_panel = None
                panel.close()
                window.close()
                tasks_module.TASKS[:] = old_tasks
                tasks_module.TASKS_FILE, tasks_module.PRESETS_FILE = old_paths

    def test_stop_requests_worker_shutdown_without_user_input(self):
        from recorder import Recorder
        class FakeSignal:
            def __init__(self): self.calls=[]
            def emit(self,*args): self.calls.append(args)
        recorder=Recorder(FakeSignal(),FakeSignal(),FakeSignal())
        released=threading.Event()
        def fake_run():
            recorder._thread_id=12345
            while not recorder._quit.wait(.01):
                pass
            released.set()
            recorder.on_stopped.emit("")
            recorder._thread_id=0
        recorder._thread=threading.Thread(target=fake_run,daemon=True)
        recorder._thread.start()
        deadline=time.monotonic()+1
        while not recorder._thread_id and time.monotonic()<deadline:time.sleep(.001)
        with mock.patch("recorder.user32.PostThreadMessageW") as post:
            recorder.stop()
        self.assertTrue(released.wait(1))
        recorder._thread.join(1)
        self.assertFalse(recorder.running)
        post.assert_called_once()

    def test_hook_install_failure_reports_error_and_stops_cleanly(self):
        from recorder import Recorder
        class FakeSignal:
            def __init__(self): self.calls=[]
            def emit(self,*args): self.calls.append(args)
        stopped,warning=FakeSignal(),FakeSignal()
        recorder=Recorder(FakeSignal(),stopped,warning)
        with mock.patch.object(recorder,"_refresh_scope"), \
                mock.patch("recorder.user32.SetWindowsHookExW",return_value=None), \
                mock.patch("recorder.user32.GetMessageW",return_value=0):
            recorder._run()
        self.assertFalse(recorder.running)
        self.assertTrue(stopped.calls)
        self.assertTrue(stopped.calls[0][0])
        self.assertTrue(warning.calls)

    def test_coordinate_click_uses_window_local_coordinates_and_button(self):
        with mock.patch.object(config, "USE_WINDOW_MODE", True), \
                mock.patch.object(main, "to_global_position", return_value=(410, 270)) as convert, \
                mock.patch.object(main, "click_button_position") as click:
            self.assertTrue(main.execute_task({"type": "mouse_click", "click_x": 10,
                                               "click_y": 20, "button": "right"}))
        convert.assert_called_once_with(10, 20)
        click.assert_called_once_with(410, 270, "right")

    def test_coordinate_click_uses_recorded_window_position(self):
        window=mock.Mock(left=500,top=300)
        with mock.patch("pygetwindow.getWindowsWithTitle",return_value=[window]), \
                mock.patch.object(main,"click_button_position") as click:
            self.assertTrue(main.execute_task({"type":"mouse_click","click_x":12,"click_y":24,
                                               "button":"middle","recorded_window_title":"Target",
                                               "recorded_window_coordinates":True}))
        click.assert_called_once_with(512,324,"middle")

    def test_recorded_chord_presses_and_releases_each_key(self):
        calls = []
        with mock.patch.object(main, "key_down", side_effect=lambda key: calls.append(("down", key))), \
                mock.patch.object(main, "key_up", side_effect=lambda key: calls.append(("up", key))), \
                mock.patch.object(main, "interruptible_sleep", return_value=False):
            self.assertTrue(main.execute_key_press_task({"key": "ctrl+a", "hold_time": 0.05,
                                                         "after_wait": 0}))
        self.assertEqual(calls, [("down", "ctrl"), ("down", "a"), ("up", "a"), ("up", "ctrl")])

    def test_recorded_printable_key_uses_placeholder(self):
        from recorder import Recorder
        recorder = Recorder(None, None, None)
        recorder._handle(("key", ord("A"), True, 1.0))
        self.assertEqual(recorder.session.events[0].key, "<key>")

    def test_recorder_stop_key_is_configurable(self):
        from recorder import Recorder, VK_F8
        recorder=Recorder(None,None,None)
        recorder.stop_vk=VK_F8
        self.assertEqual(recorder.stop_vk,VK_F8)

    def test_stop_key_works_outside_target_window_and_is_swallowed(self):
        import ctypes
        from recorder import (Recorder, KBDLLHOOKSTRUCT, VK_F8, WM_KEYDOWN)
        recorder=Recorder(None,None,None)
        recorder.stop_vk=VK_F8
        recorder._scope_cache=False
        data=KBDLLHOOKSTRUCT(VK_F8,0,0,0,0)
        with mock.patch("recorder.user32.CallNextHookEx") as next_hook, \
                mock.patch("recorder.user32.PostThreadMessageW") as post:
            recorder._thread_id=4321
            result=recorder._keyboard_proc(0,WM_KEYDOWN,ctypes.addressof(data))
        self.assertEqual(result,1)
        self.assertTrue(recorder._quit.is_set())
        post.assert_called_once_with(4321,0x0012,0,0)
        next_hook.assert_not_called()

    def test_normal_key_is_ignored_outside_target_window(self):
        import ctypes
        from recorder import Recorder, KBDLLHOOKSTRUCT, WM_KEYDOWN
        recorder=Recorder(None,None,None)
        recorder._scope_cache=False
        data=KBDLLHOOKSTRUCT(ord("A"),0,0,0,0)
        with mock.patch("recorder.user32.CallNextHookEx",return_value=7):
            result=recorder._keyboard_proc(0,WM_KEYDOWN,ctypes.addressof(data))
        self.assertEqual(result,7)
        self.assertTrue(recorder._queue.empty())

    def test_recorded_printable_key_can_be_explicitly_enabled(self):
        from recorder import Recorder
        recorder = Recorder(None, None, None)
        recorder.capture_printable_keys = True
        recorder._handle(("key", 0x11, True, 1.0))
        recorder._handle(("key", ord("A"), True, 1.1))
        self.assertEqual(recorder.session.events[-1].key, "ctrl+a")

    def test_mouse_click_label_is_known(self):
        self.assertEqual(step_types.type_label("mouse_click"), "坐标点击")


if __name__ == "__main__":
    unittest.main()
