import unittest
from unittest.mock import patch

import numpy as np

import main
import ocr
from core import template_match as tm


class SelectionTests(unittest.TestCase):
    def test_positions(self):
        tpl = np.random.default_rng(2).integers(0, 256, (16, 16, 3), dtype=np.uint8)
        frame = np.zeros((100, 1000, 3), np.uint8)
        for i in range(40):
            frame[i:i+16, i*24:i*24+16] = tpl
        with patch.object(main, "templates", {"t": tpl}):
            for direction in ("left", "right", "top", "bottom"):
                task = {"match_strategy": "instance_"+direction, "threshold": .95}
                center, _ = main.match_task_templates(task, frame, ["t"])["t"]
                self.assertEqual(center, (8, 8) if direction in ("left", "top") else (944, 47))

    def test_numbers(self):
        for text, rule in [("100", ">=100"), ("-3.25", "< -3"), ("42", "42"), ("0.50", "=0.5")]:
            self.assertTrue(main._ocr_text_matches(text, rule, "number"))
        for text in ("100元", "99", "1O0", "100/200", "100%"):
            self.assertFalse(ocr.number_matches(text, ">=100"))

    def test_no_fuzzy_numbers(self):
        with patch.object(ocr, "recognize_numbers", return_value=[ocr.TextBlock("1001", .99, (3, 5))]):
            result = main._recognize_text_step({"ocr_match": "number", "ocr_text": "1000"}, None)
            self.assertIsNone(result[1])

    def test_numeric_retry_offset(self):
        with patch.object(ocr, "recognize", side_effect=[[], [ocr.TextBlock("42", .9, (4, 8))]]):
            block = ocr.recognize_numbers(np.zeros((100, 100, 3), np.uint8), (10, 20, 80, 70))[0]
            self.assertEqual(block.center, (14, 28))

    def test_edges(self):
        a = np.zeros((30, 30), np.uint8)
        a[10:20] = 255
        self.assertGreater(tm.edge_score(a, 255-a), .99)
        self.assertLess(tm.edge_score(a, a.T), .3)

    def test_pyramid(self):
        self.assertEqual([tm.pyramid_factor(n, .5) for n in (30, 60, 150)], [.75, .5, .25])
        self.assertEqual(tm.pyramid_factor(150, .6), .6)

