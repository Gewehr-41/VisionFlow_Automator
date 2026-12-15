import unittest
from unittest.mock import patch

import cv2
import numpy as np

import config
import recognition_debug as debug
from core import template_match as tm


class DynamicSearchTests(unittest.TestCase):
    def setUp(self):
        tm.clear_template_cache()
        tm.clear_last_hits()
        self.addCleanup(tm.clear_template_cache)
        self.addCleanup(tm.clear_last_hits)
        self.tpl = np.random.default_rng(55).integers(0, 256, (60, 80, 3), dtype=np.uint8)
        self.frame = np.zeros((540, 960, 3), np.uint8)

    def run_match(self, **kwargs):
        return tm.match_all_templates(self.frame, {"t": self.tpl}, **kwargs)["t"][0]

    def test_partial_target_at_edge(self):
        self.frame[-60:, -80:-40] = self.tpl[:, :40]
        self.assertIsNone(self.run_match())
        self.frame[-60:, -40:] = self.tpl[:, 40:]
        with debug.measure("template") as info:
            self.assertEqual(self.run_match(), (920, 510))
        self.assertGreater(info["regions"][0][0], 0)

    def test_refresh_deadline_is_not_extended(self):
        with patch.object(tm.time, "monotonic", return_value=2):
            self.run_match()
        self.frame[15, 15] = 1
        with patch.object(tm.time, "monotonic", return_value=2.9):
            self.run_match()
        with patch.object(tm.time, "monotonic", return_value=3.1), debug.measure("t") as info:
            self.run_match()
        self.assertEqual(info["regions"], ((0, 0, 960, 540),))

    def test_roi_ignores_external_change(self):
        rect = (10, 10, 210, 210)
        self.run_match(search_rect=rect)
        self.frame[250, 250] = 1
        with debug.measure("t") as info:
            self.run_match(search_rect=rect)
        self.assertEqual(info["cache"], 1)
        self.frame[10:70, 10:90] = self.tpl
        self.assertEqual(self.run_match(search_rect=rect), (50, 40))

    def test_scale_recovery(self):
        for factor in (1.02, 1.07, 1.08, 1.12):
            tm.clear_last_hits()
            scaled = cv2.resize(self.tpl, None, fx=factor, fy=factor)
            frame = cv2.copyMakeBorder(scaled, 40, 40, 40, 40, 0)
            center, score = tm.match_all_templates(frame, {"t": self.tpl}, threshold=.91)["t"]
            self.assertIsNotNone(center)
            self.assertGreater(score, .98)

    def test_multiple_candidates_without_side_effects(self):
        self.frame[20:80, 10:90] = self.tpl
        self.frame[70:130, 500:580] = self.tpl
        with debug.measure("t") as info, tm.preview_only():
            center = self.run_match(use_multi_scale=False)
        peaks = info["peaks"]["t"][1]
        self.assertEqual({p[:2] for p in peaks}, {(50, 50), (540, 100)})
        self.assertIn(center, {(50, 50), (540, 100)})
        self.assertTrue(all(p[3] > .99 for p in peaks))
        self.assertFalse(tm._LAST_HITS)

    def test_rerank_is_optional(self):
        self.frame[20:80, 10:90] = self.tpl
        self.frame[70:130, 500:580] = self.tpl
        with patch.object(config, "STRUCTURE_RERANK", True), debug.measure("t") as info, \
                patch.object(tm, "structure_score", side_effect=[.6, .99]):
            center = self.run_match(use_multi_scale=False)
        self.assertEqual(center, info["peaks"]["t"][1][1][:2])

