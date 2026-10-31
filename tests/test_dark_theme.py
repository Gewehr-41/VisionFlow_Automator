# -*- coding: utf-8 -*-
"""Windows 深色模式适配：调色板、QSS、分组/执行状态配色。"""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QPalette

import ui_theme


class DarkThemeTests(unittest.TestCase):
    def setUp(self):
        ui_theme.set_dark(False)

    def tearDown(self):
        ui_theme.set_dark(False)

    def test_stylesheets_differ(self):
        light = ui_theme.stylesheet(False)
        dark = ui_theme.stylesheet(True)
        self.assertIn("#f3f5f8", light)
        self.assertIn("#1b2028", dark)
        self.assertIn("color: #e5e7eb", dark)
        self.assertIn("QTreeWidget::item:selected", dark)

    def test_dark_palette_has_light_text(self):
        palette = ui_theme.dark_palette()
        self.assertEqual(palette.color(QPalette.ColorRole.Window).name(), "#1b2028")
        self.assertEqual(palette.color(QPalette.ColorRole.Text).name(), "#e5e7eb")
        self.assertEqual(palette.color(QPalette.ColorRole.WindowText).name(), "#e5e7eb")

    def test_light_palette_is_clean_not_standard_warm(self):
        palette = ui_theme.light_palette()
        self.assertEqual(palette.color(QPalette.ColorRole.Window).name(), "#f3f5f8")
        self.assertEqual(palette.color(QPalette.ColorRole.Base).name(), "#ffffff")
        self.assertEqual(palette.color(QPalette.ColorRole.Text).name(), "#1f2937")

    def test_apply_light_uses_light_palette(self):
        palette_holder = {}

        class FakeHints:
            def setColorScheme(self, scheme):
                self.scheme = scheme

        class FakeApp:
            def __init__(self):
                self.hints = FakeHints()

            def styleHints(self):
                return self.hints

            def setStyle(self, name):
                self.style_name = name

            def setPalette(self, palette):
                palette_holder["palette"] = palette

        old_detect = ui_theme.detect_windows_dark
        try:
            ui_theme.detect_windows_dark = lambda app=None: False
            app = FakeApp()
            self.assertFalse(ui_theme.apply(app, "light"))
            self.assertEqual(palette_holder["palette"].color(QPalette.ColorRole.Window).name(), "#f3f5f8")
            self.assertFalse(hasattr(app, "style_name"))
        finally:
            ui_theme.detect_windows_dark = old_detect

    def test_dark_group_and_execution_colors(self):
        ui_theme.set_dark(True)
        color = ui_theme.group_background("#e0f2fe")
        self.assertLess(color.red(), 0xe0)
        self.assertEqual(ui_theme.execution_style("running")[0], "#1e3a5f")
        ui_theme.set_dark(False)
        light = ui_theme.group_background("#e0f2fe")
        self.assertEqual(light.name(), "#e0f2fe")

    def test_apply_sets_dark_palette_and_fusion(self):
        palette_holder = {}

        class FakeHints:
            def setColorScheme(self, scheme):
                self.scheme = scheme

        class FakeStyle:
            def standardPalette(self):
                return ui_theme.dark_palette()

        class FakeApp:
            def __init__(self):
                self.hints = FakeHints()
                self.style_obj = FakeStyle()

            def styleHints(self):
                return self.hints

            def setStyle(self, name):
                self.style_name = name

            def setPalette(self, palette):
                palette_holder["palette"] = palette

            def style(self):
                return self.style_obj

        old_detect = ui_theme.detect_windows_dark
        try:
            ui_theme.detect_windows_dark = lambda app=None: True
            app = FakeApp()
            self.assertTrue(ui_theme.apply(app, "dark"))
            self.assertEqual(app.style_name, "Fusion")
            self.assertEqual(palette_holder["palette"].color(QPalette.ColorRole.Window).name(), "#1b2028")
            self.assertTrue(ui_theme.is_dark())
        finally:
            ui_theme.detect_windows_dark = old_detect

    def test_main_applies_theme_before_window(self):
        import pathlib
        source = pathlib.Path("gui_pyside6.py").read_text(encoding="utf-8")
        main_start = source.index("def main():")
        self.assertIn("ui_theme.apply(app)", source[main_start:])
        self.assertIn("ui_theme.apply_title_bar(window)", source[main_start:])
        self.assertLess(source.index("ui_theme.apply(app)", main_start),
                        source.index("window = PySide6ScriptWindow()", main_start))


if __name__ == "__main__":
    unittest.main()