# -*- coding: utf-8 -*-
"""Core breakpoint/pause behavior used by the DSH run tools."""
import threading
import time
import unittest

import main


class BreakpointTests(unittest.TestCase):
    def test_breakpoint_pauses_before_target_step_and_resume_continues(self):
        tasks = [
            {"id": "a", "type": "delay", "description": "A", "duration": 0.01, "enabled": True},
            {"id": "b", "type": "delay", "description": "B", "duration": 0.01, "enabled": True},
        ]
        stop = threading.Event()
        pause = threading.Event()
        done = threading.Event()
        logs = []
        executed = []

        def run():
            main.run_task_queue(
                tasks, stop_flag=stop, pause_flag=pause,
                log_callback=logs.append, execution_callback=executed.append,
                completion_callback=lambda _state: done.set(),
                breakpoint_ids={"b"})

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not pause.is_set():
            time.sleep(0.01)
        self.assertTrue(pause.is_set(), logs)
        self.assertTrue(any("命中断点" in line for line in logs))
        self.assertEqual([task["id"] for task in executed], ["a"])

        pause.clear()
        self.assertTrue(done.wait(3), logs)
        thread.join(3)
        self.assertEqual([task["id"] for task in executed], ["a", "b"])
        self.assertFalse(pause.is_set())


if __name__ == "__main__":
    unittest.main()
