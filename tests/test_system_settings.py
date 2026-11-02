# -*- coding: utf-8 -*-
"""系统设置：停止热键捕获、执行时自动最小化、启动检查更新。"""

import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

import settings_store

_APP = QApplication.instance() or QApplication([])

import gui_pyside6 as g


class SettingsStoreSystemTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = settings_store.SETTINGS_FILE
        settings_store.SETTINGS_FILE = os.path.join(self._tmp.name, "saved_settings.json")

    def tearDown(self):
        settings_store.SETTINGS_FILE = self._old
        self._tmp.cleanup()

    def test_defaults(self):
        self.assertEqual(settings_store.get_stop_hotkey(), "ctrl+c")
        self.assertTrue(settings_store.get_auto_minimize())
        self.assertTrue(settings_store.get_check_update_on_start())

    def test_round_trip(self):
        settings_store.set_stop_hotkey("ctrl+alt+f9")
        settings_store.set_auto_minimize(False)
        settings_store.set_check_update_on_start(False)
        self.assertEqual(settings_store.get_stop_hotkey(), "ctrl+alt+f9")
        self.assertFalse(settings_store.get_auto_minimize())
        self.assertFalse(settings_store.get_check_update_on_start())


class HotkeyEditTests(unittest.TestCase):
    def _key(self, key, modifiers=Qt.KeyboardModifier.NoModifier, text=""):
        return QKeyEvent(QEvent.Type.KeyPress, key, modifiers, text)

    def test_click_clears_and_records_combination(self):
        edit = g.HotkeyEdit("ctrl+c")
        edit.begin_capture()
        self.assertEqual(edit.text(), "")
        edit.keyPressEvent(self._key(Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier, "c"))
        self.assertEqual(edit.text(), "ctrl+c")

    def test_escape_cancels_and_restores(self):
        edit = g.HotkeyEdit("ctrl+c")
        edit.begin_capture()
        edit.keyPressEvent(self._key(Qt.Key.Key_Escape))
        self.assertEqual(edit.text(), "ctrl+c")
        self.assertFalse(edit._capturing)

    def test_modifier_only_does_not_finish(self):
        edit = g.HotkeyEdit("ctrl+c")
        edit.begin_capture()
        edit.keyPressEvent(self._key(Qt.Key.Key_Control, Qt.KeyboardModifier.ControlModifier))
        self.assertTrue(edit._capturing)
        self.assertEqual(edit.text(), "")

    def test_function_key_records(self):
        edit = g.HotkeyEdit("ctrl+c")
        edit.begin_capture()
        edit.keyPressEvent(self._key(Qt.Key.Key_F9))
        self.assertEqual(edit.text(), "f9")


class SettingsLayoutTests(unittest.TestCase):
    def test_minimize_and_update_checks_are_on_same_row(self):
        source = open("gui_pyside6.py", encoding="utf-8").read()
        self.assertIn("checks_row.addWidget(auto_minimize_check)", source)
        self.assertIn("checks_row.addWidget(startup_check)", source)
        self.assertNotIn("layout.addWidget(auto_minimize_check)", source)
        self.assertNotIn("layout.addWidget(startup_check)", source)


class SystemSettingsSourceTests(unittest.TestCase):
    def test_execution_and_startup_read_settings(self):
        execution = open("execution_control.py", encoding="utf-8").read()
        gui = open("gui_pyside6.py", encoding="utf-8").read()
        self.assertIn("settings_store.get_auto_minimize()", execution)
        self.assertIn("settings_store.get_stop_hotkey()", execution)
        self.assertIn("settings_store.get_check_update_on_start()", gui)


if __name__ == "__main__":
    unittest.main()
