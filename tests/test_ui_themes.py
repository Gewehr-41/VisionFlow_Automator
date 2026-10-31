# -*- coding: utf-8 -*-
"""界面风格：默认浅色，可选蓝色/绿色/紫色/深色/跟随系统。"""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QPalette

import settings_store
import ui_theme


class ThemeCatalogTests(unittest.TestCase):
    def setUp(self):
        ui_theme.set_dark(False)

    def tearDown(self):
        ui_theme.set_dark(False)

    def test_default_is_light_and_labels(self):
        names = [name for name, _label in ui_theme.theme_choices()]
        self.assertEqual(names[0], "light")
        self.assertIn("blue", names)
        self.assertIn("green", names)
        self.assertIn("purple", names)
        self.assertIn("dark", names)
        self.assertIn("system", names)
        self.assertEqual(ui_theme.resolve_theme("unknown"), "light")
        self.assertEqual(ui_theme.resolve_theme("light"), "light")

    def test_colored_stylesheets_are_distinct(self):
        blue = ui_theme.stylesheet("blue")
        green = ui_theme.stylesheet("green")
        purple = ui_theme.stylesheet("purple")
        self.assertIn("#edf5ff", blue)
        self.assertIn("#eef8f1", green)
        self.assertIn("#f5f0fd", purple)
        self.assertNotEqual(blue, green)
        self.assertNotEqual(green, purple)

    def test_colored_palettes_use_scheme(self):
        blue = ui_theme.scheme_palette("blue")
        self.assertEqual(blue.color(QPalette.ColorRole.Window).name(), "#edf5ff")
        self.assertEqual(blue.color(QPalette.ColorRole.Highlight).name(), "#1d6fd8")
        green = ui_theme.scheme_palette("green")
        self.assertEqual(green.color(QPalette.ColorRole.Window).name(), "#eef8f1")

    def test_apply_blue_sets_palette_without_dark(self):
        holder = {}

        class FakeHints:
            def setColorScheme(self, scheme):
                self.scheme = scheme

        class FakeApp:
            def __init__(self):
                self.hints = FakeHints()

            def styleHints(self):
                return self.hints

            def setPalette(self, palette):
                holder["palette"] = palette

            def setStyle(self, name):
                holder["style"] = name

        old = ui_theme._BASE_STYLE
        try:
            ui_theme._BASE_STYLE = None
            app = FakeApp()
            self.assertFalse(ui_theme.apply(app, "blue"))
            self.assertEqual(ui_theme.current_theme(), "blue")
            self.assertEqual(holder["palette"].color(QPalette.ColorRole.Window).name(), "#edf5ff")
        finally:
            ui_theme._BASE_STYLE = old
            ui_theme.set_dark(False)


class ThemeSettingsStoreTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.old = settings_store.SETTINGS_FILE
        settings_store.SETTINGS_FILE = os.path.join(self.tmp.name, "saved_settings.json")

    def tearDown(self):
        settings_store.SETTINGS_FILE = self.old
        self.tmp.cleanup()

    def test_default_and_set_get(self):
        self.assertEqual(settings_store.get_theme(), "light")
        settings_store.set_theme("purple")
        self.assertEqual(settings_store.get_theme(), "purple")
        settings_store.set_theme("bogus")
        self.assertEqual(settings_store.get_theme(), "light")


if __name__ == "__main__":
    unittest.main()
