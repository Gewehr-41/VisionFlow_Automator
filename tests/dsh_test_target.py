# -*- coding: utf-8 -*-
"""Deterministic local window used for the DSH/VisionFlow recording acceptance test."""
import json
import os
import tempfile
import time
import tkinter as tk

TITLE = "VisionFlow DSH Test Window"
STATE = os.environ.get("VF_TEST_STATE") or os.path.join(
    tempfile.gettempdir(), "vf_dsh_test_state.json")


class TestWindow:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title(TITLE)
        self.root.geometry("620x420+140+160")
        self.root.attributes("-topmost", True)
        self.root.resizable(False, False)
        self.panel = False
        self.count = 0
        self.canvas = tk.Canvas(self.root, width=620, height=420, bg="#f7f7f7",
                                highlightthickness=0, borderwidth=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Button-1>", self.on_click)
        self.canvas.create_text(30, 20, anchor="w", text="VisionFlow DSH test target",
                                font=("Segoe UI", 14, "bold"), fill="#202020")
        self.canvas.create_text(30, 50, anchor="w",
                                text="Green=open panel  Blue=count +1  Red=close",
                                font=("Segoe UI", 10), fill="#444444")
        self.draw()
        self.write_state()
        self.root.after(100, self.keep_foreground)

    def write_state(self):
        try:
            with open(STATE, "w", encoding="utf-8") as handle:
                json.dump({"panel": self.panel, "count": self.count,
                           "title": TITLE, "time": time.time()}, handle,
                          ensure_ascii=False, indent=2)
        except OSError:
            pass

    def keep_foreground(self):
        try:
            if not self.root.focus_displayof() and not self.root.winfo_viewable():
                pass
            self.root.lift()
            self.root.attributes("-topmost", True)
        except tk.TclError:
            return
        self.root.after(1000, self.keep_foreground)

    def draw(self):
        self.canvas.delete("all")
        self.canvas.create_text(30, 20, anchor="w", text="VisionFlow DSH test target",
                                font=("Segoe UI", 14, "bold"), fill="#202020")
        self.canvas.create_text(30, 50, anchor="w",
                                text="Green=open panel  Blue=count +1  Red=close",
                                font=("Segoe UI", 10), fill="#444444")
        # Stable clickable shapes.  Their colors and bounding boxes are
        # deliberately independent of hover and of the changing counter.
        self.canvas.create_rectangle(60, 100, 180, 150, fill="#2e9d5b", outline="#1d6b3d",
                                     width=2, tags=("open",))
        self.canvas.create_text(120, 125, text="OPEN", font=("Segoe UI", 12, "bold"),
                                fill="white", tags=("open",))
        self.canvas.create_text(60, 170, anchor="w", text="Open panel",
                                font=("Segoe UI", 10), fill="#333333")
        if self.panel:
            self.canvas.create_rectangle(60, 230, 160, 280, fill="#3287d6", outline="#1d5e9b",
                                         width=2, tags=("count",))
            self.canvas.create_text(110, 255, text="+1", font=("Segoe UI", 12, "bold"),
                                    fill="white", tags=("count",))
            self.canvas.create_text(60, 300, anchor="w", text="Count",
                                    font=("Segoe UI", 10), fill="#333333")
            self.canvas.create_text(120, 300, anchor="w", text=str(self.count),
                                    font=("Segoe UI", 10, "bold"), fill="#333333")
            self.canvas.create_rectangle(300, 230, 400, 280, fill="#d9534f", outline="#9e322e",
                                         width=2, tags=("close",))
            self.canvas.create_text(350, 255, text="CLOSE", font=("Segoe UI", 12, "bold"),
                                    fill="white", tags=("close",))
            self.canvas.create_text(300, 300, anchor="w", text="Close panel",
                                    font=("Segoe UI", 10), fill="#333333")
        else:
            self.canvas.create_text(60, 260, anchor="w", text="Panel closed",
                                    font=("Segoe UI", 10), fill="#777777")
        # A blank region that records as a click but changes nothing.
        self.canvas.create_text(60, 370, anchor="w", text="Blank area (no effect)",
                                font=("Segoe UI", 9), fill="#999999")
        self.canvas.tag_bind("open", "<Button-1>", lambda _e: self.open_panel())
        self.canvas.tag_bind("count", "<Button-1>", lambda _e: self.increment())
        self.canvas.tag_bind("close", "<Button-1>", lambda _e: self.close_panel())

    def open_panel(self):
        if not self.panel:
            self.panel = True
            self.draw()
            self.write_state()

    def close_panel(self):
        if self.panel:
            self.panel = False
            self.draw()
            self.write_state()

    def increment(self):
        if self.panel:
            self.count += 1
            self.draw()
            self.write_state()

    def on_click(self, event):
        # Explicit blank click only when no shape tag handled it.
        if not self.canvas.find_withtag("current"):
            return
        current = self.canvas.find_withtag("current")
        tags = self.canvas.gettags(current[0]) if current else ()
        if not any(tag in ("open", "count", "close") for tag in tags):
            self.write_state()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    TestWindow().run()
