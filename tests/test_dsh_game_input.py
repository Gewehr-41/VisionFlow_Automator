# -*- coding: utf-8 -*-
"""Scoped game input tools: coordinate checks and delegated pyautogui calls."""
import unittest
from types import SimpleNamespace
from unittest import mock

import agent_service


class GameInputTests(unittest.TestCase):
    def setUp(self):
        self.window = SimpleNamespace()
        self.service = agent_service.AgentService(self.window)
        self.fake_window = SimpleNamespace(title="Game", width=600, height=400)
        self.rect = {"left": 100, "top": 50, "width": 600, "height": 400}

    def test_click_uses_window_local_to_global_coordinates(self):
        with mock.patch.object(self.service, "_input_target",
                               return_value=(self.fake_window, self.rect, None)), \
                mock.patch.object(agent_service.pyautogui, "click") as click:
            result = self.service.click("1", 20, 30, button="right")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["screen_position"], [120, 80])
        click.assert_called_once_with(120, 80, button="right")

    def test_click_outside_window_is_rejected(self):
        with mock.patch.object(self.service, "_input_target",
                               return_value=(self.fake_window, self.rect, None)), \
                mock.patch.object(agent_service.pyautogui, "click") as click:
            result = self.service.click("1", 999, 30)
        self.assertFalse(result["ok"])
        self.assertIn("不在目标窗口范围", result["error"])
        click.assert_not_called()

    def test_missing_target_is_rejected_before_input(self):
        with mock.patch.object(self.service, "_find_window", return_value=None), \
                mock.patch.object(agent_service.pyautogui, "click") as click:
            result = self.service.click("missing", 10, 10)
        self.assertFalse(result["ok"])
        click.assert_not_called()

    def test_key_rejects_arbitrary_text(self):
        with mock.patch.object(self.service, "_input_target",
                               return_value=(self.fake_window, self.rect, None)), \
                mock.patch.object(agent_service.pyautogui, "press") as press:
            result = self.service.key("1", "hello world")
        self.assertFalse(result["ok"])
        press.assert_not_called()


if __name__ == "__main__":
    unittest.main()
