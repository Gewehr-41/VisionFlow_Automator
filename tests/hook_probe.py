# -*- coding: utf-8 -*-
"""Probe whether the low-level recorder receives injected input outside the DSH sandbox."""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from recorder import Recorder


class Sink:
    def emit(self, _value):
        pass


def main():
    log = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_suffix(".log")
    sink = Sink()
    recorder = Recorder(sink, sink, sink)
    recorder.scope_checker = lambda: True
    recorder.start()
    time.sleep(1.0)
    import pyautogui
    pyautogui.moveTo(700, 500)
    pyautogui.click()
    time.sleep(0.3)
    pyautogui.press("enter")
    time.sleep(0.5)
    recorder.stop()
    time.sleep(0.5)
    data = {
        "hooks": len(recorder._hooks),
        "error": recorder._error,
        "events": [{"kind": e.kind, "x": e.x, "y": e.y, "key": e.key}
                   for e in recorder.session.events],
    }
    log.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
