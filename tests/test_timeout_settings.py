# -*- coding: utf-8 -*-
"""步骤数值设置：超时必须真正生效，None/字符串不能导致立即失败。"""

import os
import time
import unittest
from unittest import mock

import numpy as np

import main


class TimeoutSettingTests(unittest.TestCase):
    def setUp(self):
        self._original = (main.capture_screen, main.match_task_templates)
        main.capture_screen = lambda: np.zeros((12, 12, 3), dtype=np.uint8)
        main.match_task_templates = lambda *args, **kwargs: {}

    def tearDown(self):
        main.capture_screen, main.match_task_templates = self._original

    def _task(self, **extra):
        task = {
            "type": "normal",
            "template": "missing",
            "timeout": 0.3,
            "retry_count": 0,
            "retry_interval": None,
            "wait_for": "time",
            "after_wait": None,
        }
        task.update(extra)
        return task

    def test_normal_timeout_is_honored_and_retry_interval_none_is_safe(self):
        started = time.monotonic()
        with self.assertRaises(RuntimeError):
            main.execute_task(self._task())
        elapsed = time.monotonic() - started
        self.assertGreaterEqual(elapsed, 0.2, "没有按 timeout 等待，而是立即判失败")

    def test_drag_after_wait_is_applied(self):
        with mock.patch.object(main, "drag_position", return_value=True), \
                mock.patch.object(main, "interruptible_sleep", return_value=False) as sleep:
            self.assertTrue(main.execute_drag_task({
                "type": "drag", "start_x": 1, "start_y": 2,
                "end_x": 3, "end_y": 4, "duration": 0.1, "after_wait": 0.7,
            }))
        self.assertTrue(any(call.args and call.args[0] == 0.7 for call in sleep.call_args_list),
                        "拖拽步骤的完成后等待没有生效")

    def test_timeout_accepts_none_and_strings(self):
        self.assertEqual(main.get_task_timeout({"timeout": None, "wait_timeout": 7}), 7.0)
        self.assertEqual(main.get_task_timeout({"timeout": "9.5"}), 9.5)
        self.assertEqual(main.get_task_timeout({"timeout": "bad"}), main.DEFAULT_TIMEOUT)

    def test_other_steps_accept_none_numeric_settings(self):
        with mock.patch.object(main, "key_down"), \
                mock.patch.object(main, "key_up"), \
                mock.patch.object(main, "interruptible_sleep", return_value=False):
            self.assertTrue(main.execute_key_press_task({
                "type": "key_press", "key": "E", "hold_time": None,
                "press_count": None, "press_interval": None, "after_wait": None,
            }))
            self.assertTrue(main.execute_delay_task({"type": "delay", "duration": None}))
            with mock.patch.object(main, "drag_position", return_value=True):
                self.assertTrue(main.execute_drag_task({
                    "type": "drag", "start_x": None, "start_y": None,
                    "end_x": None, "end_y": None, "duration": None,
                }))


if __name__ == "__main__":
    unittest.main()
