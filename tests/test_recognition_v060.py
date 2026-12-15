import unittest
from unittest.mock import patch

import cv2
import numpy as np

import ocr
from core import template_match as tm


class RecognitionTests(unittest.TestCase):
    def setUp(self):
        tm.clear_last_hits()
        tm.clear_template_cache()
        self.addCleanup(tm.clear_last_hits)
        self.addCleanup(tm.clear_template_cache)
        self.rng = np.random.default_rng(60)
        self.tpl = self.rng.integers(0, 256, (30, 30, 3), dtype=np.uint8)
        self.frame = np.zeros((160, 900, 3), np.uint8)

    def test_motion_after_stable_hits(self):
        for x in (100, 100, 100, 600):
            self.frame.fill(0)
            self.frame[40:70, x:x+30] = self.tpl
            result = tm.match_all_templates(self.frame, {"t": self.tpl})
            self.assertEqual(result["t"][0], (x+15, 55))

    def test_spatial_color(self):
        a = np.zeros_like(self.tpl)
        a[:, :15, 0] = 255
        a[:, 15:, 2] = 255
        self.assertFalse(tm._color_check(a, None, a[:, ::-1], 0, 0, 30, 30))

    def test_rejected_peak_fallback(self):
        self.frame[0:30, 60:90] = self.tpl
        scores = np.zeros((1, 61), np.float32)
        scores[0, 0], scores[0, 60] = 1, .94
        with patch.object(cv2, "matchTemplate", return_value=scores):
            result = tm.match_all_templates(self.frame, {"t": self.tpl})
        self.assertEqual(result["t"][0], (75, 15))

    def test_exact_ocr_signature(self):
        sig = ocr._image_signature(self.frame)
        self.frame[5, 5] = 1
        self.assertNotEqual(sig, ocr._image_signature(self.frame))

    def test_shared_gray(self):
        tm._split_template(self.tpl)
        with patch.object(cv2, "cvtColor", wraps=cv2.cvtColor) as convert:
            tm.match_all_templates(self.frame, {"a": self.tpl, "b": self.tpl})
        self.assertEqual(convert.call_count, 1)

    def test_static_miss(self):
        def run(**kwargs):
            return tm.match_all_templates(self.frame, {"t": self.tpl}, use_multi_scale=False, **kwargs)

        with patch.object(cv2, "matchTemplate", wraps=cv2.matchTemplate) as match:
            run()
            run()
            self.assertEqual(match.call_count, 1)
            self.frame[0, 0] = 1
            run()
            run(threshold=.87)
            self.assertEqual(match.call_count, 3)
            import threading
            stop = threading.Event()
            stop.set()
            with self.assertRaises(tm.StopExecution):
                run(threshold=.87, stop_flag=stop)
            self.frame[:30, :30] = self.tpl
            self.assertEqual(run(threshold=.87)["t"][0], (15, 15))

    def test_local_detail(self):
        base = np.zeros((32, 32, 3), np.uint8)
        other = base.copy()
        other[:4, :8] = 255
        self.assertFalse(tm._color_check(base, None, other, 0, 0, 32, 32))

    def test_template_warnings(self):
        rgba = np.zeros((10, 10, 4), np.uint8)
        self.assertTrue(tm.template_warnings(rgba))
        rgba[:, :, 3] = 255
        self.assertEqual(len(tm.template_warnings(rgba)), 2)

    def test_ocr_retry(self):
        with patch.object(ocr, "available", return_value=True), patch.object(ocr, "_get_engine") as engine:
            engine.return_value.text_rec.side_effect = [([("1", .2)], None), ([("7", .95)], None)]
            with patch.object(ocr.config, "OCR_CACHE", False):
                result = ocr.recognize(self.frame[:40, :160])
            self.assertEqual(result[0].text, "7")
