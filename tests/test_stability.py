import unittest
from unittest.mock import patch
import numpy as np
from core import template_match as tm


class ScaleBudgetTests(unittest.TestCase):
    def test_lru_and_reset(self):
        tm.clear_template_cache()
        self.addCleanup(tm.clear_template_cache)
        tpl = np.zeros((10, 10, 3), np.uint8)
        with patch.object(tm, "_SCALE_LIMIT", 250):
            tm._scaled_template(tpl, .9)
            tm._scaled_template(tpl, 1.)
            tm._scaled_template(tpl, .9)
            tm._scaled_template(tpl, 1.1)
            self.assertEqual([k[-1] for k in tm._SCALED_CACHE], [.9, 1.1])
            self.assertEqual(tm._scale_bytes, 202)
            tm._scaled_template(tpl, 2.)
            self.assertEqual(tm._scale_bytes, 202)
            tm.clear_template_cache()
            self.assertEqual(tm._scale_bytes, 0)

