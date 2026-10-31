# -*- coding: utf-8 -*-
"""Windows 深色模式下强制应用浅色主题，避免半黑半白/白字白底。"""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QPalette

import gui_pyside6 as g


class LightThemeTests(unittest.TestCase):
    def test_palette_is_light_and_text_is_dark(self):
        palette = g._light_palette()
        self.assertEqual(palette.color(QPalette.ColorRole.Window).name(), "#f3f5f8")
        self.assertEqual(palette.color(QPalette.ColorRole.Base).name(), "#ffffff")
        self.assertEqual(palette.color(QPalette.ColorRole.Text).name(), "#1f2937")
        self.assertEqual(palette.color(QPalette.ColorRole.WindowText).name(), "#1f2937")
        self.assertEqual(palette.color(QPalette.ColorRole.HighlightedText).name(), "#ffffff")

    def test_main_applies_theme_before_window_creation(self):
        import pathlib
        source = pathlib.Path("gui_pyside6.py").read_text(encoding="utf-8")
        self.assertIn("_apply_light_theme(app)", source)
        self.assertIn("_force_light_title_bar(window)", source)
        self.assertIn("_force_light_title_bar(self.blueprint_window)", source)
        # 主题必须在创建窗口之前应用
        self.assertLess(source.index("_apply_light_theme(app)"),
                        source.index("window = PySide6ScriptWindow()"))


if __name__ == "__main__":
    unittest.main()
