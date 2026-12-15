import os
import unittest
from unittest.mock import patch
import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import gui_pyside6 as gui
import main
import workspace_ui as ui
from core import template_match as tm


class WorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = gui.QApplication.instance() or gui.QApplication([])

    def test_probe_is_read_only(self):
        image = np.random.default_rng(16).integers(0, 256, (32, 32, 3), dtype=np.uint8)
        with patch.object(main, "templates", {"target": image}), \
             patch.object(tm, "_record_last_hit") as record, \
             patch.object(main, "execute_task") as execute:
            result = ui.probe({"template": "target", "threshold": .9}, image.copy())
            self.assertTrue(result["hit"])
            record.assert_not_called()
            execute.assert_not_called()

    def test_no_template_never_searches_everything(self):
        with self.assertRaises(ValueError):
            ui.probe({"template": ""}, None)

    def test_ocr_probe(self):
        with patch.object(main, "_recognize_text_step", return_value=("字", (4, 5), .91)):
            result = ui.probe({"ocr_enabled": True, "ocr_text": "字", "ocr_min_confidence": .8}, None)
            self.assertEqual(result["threshold"], .8)
            self.assertEqual(result["center"], (4, 5))

    def test_mask_keeps_original(self):
        pixmap = ui.QPixmap(40, 40)
        pixmap.fill(ui.Qt.white)
        canvas = ui.Selection(pixmap)
        canvas.band.setGeometry(0, 0, canvas.zoom*5, canvas.zoom*5)
        canvas.band.show()
        canvas.apply_selection(True)
        self.assertEqual(canvas.image.toImage().pixelColor(2, 2).alpha(), 0)
        self.assertEqual(pixmap.toImage().pixelColor(2, 2).alpha(), 255)

    def test_detail_toggle_preserves_draft(self):
        window = gui.PySide6ScriptWindow()
        try:
            window.threshold_edit.setText(".777")
            window.detailed.setChecked(True)
            window.detailed.setChecked(False)
            self.assertEqual(window.threshold_edit.text(), ".777")
        finally:
            window.close()

    def test_expander(self):
        host = ui.QWidget()
        layout = ui.QVBoxLayout(host)
        inner = ui.section(layout, "test")
        row = ui.QHBoxLayout()
        field = ui.QLineEdit()
        row.addWidget(field)
        inner.addLayout(row)
        toggle = host.findChild(ui.QToolButton)
        toggle.click()
        self.assertTrue(field.isHidden())
        toggle.click()
        self.assertFalse(field.isHidden())

