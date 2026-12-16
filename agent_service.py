# -*- coding: utf-8 -*-
"""DSH-facing local service.

Runs on the Qt main thread.  The MCP transport is intentionally kept out of this
module so the same operations can be unit-tested without spawning DSH.
"""
import base64
import copy
import hashlib
import json
import os
import threading
import time
import uuid
from pathlib import Path

import cv2
import numpy as np
import pyautogui
import pygetwindow as gw
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

import config
import main as main_module
import paths
import step_types
from agent_blueprint import (
    auto_layout,
    apply_connections,
    connections_from_tasks,
    normalize_layout,
    validate_blueprint,
)
from core.screen import capture_screen
from tasks import TASKS, save_blueprint_graphs, save_blueprint_layouts
from recorder import Recorder, VK_F9

AGENT_VERSION = "1.0"


class _RecorderSignals(QObject):
    event = Signal(object)
    stopped = Signal(str)
    warning = Signal(str)


class AgentService:
    """Whitelisted application operations used by the VisionFlow MCP adapter."""

    def __init__(self, window):
        self.window = window
        self.sessions = {}
        self.current_recording = None
        self.drafts = {}
        self.requests = {}
        self.blueprint_drafts = {}
        self.blueprint_requests = {}
        self.templates = {}
        self._recorder = None
        self._recorder_signals = None
        self._recording_ui_state = None
        self._last_stopped_error = ""
        self._synthetic = []
        self._hints = []
        self._action_cache = {}
        self._last_run_target = None
        self.last_repair_context = None

    # ------------------------------------------------------------------
    # Basics
    # ------------------------------------------------------------------
    def dispatch(self, method, params=None):
        """Whitelisted MCP method dispatch (called on the Qt main thread)."""
        params = params or {}
        table = {
            "vf_ping": ("ping", lambda p: self.ping()),
            "vf_project_state": ("project_state", lambda p: self.project_state(
                offset=p.get("offset", 0), limit=p.get("limit", 50))),
            "vf_list_windows": ("list_windows", lambda p: self.list_windows()),
            "vf_start_recording": ("start_recording", lambda p: self.start_recording(
                p.get("window_id"), p.get("pre_click_seconds", 1.0),
                p.get("capture_printable_keys", False), p.get("hide_window", True))),
            "vf_stop_recording": ("stop_recording", lambda p: self.stop_recording(p.get("session_id"))),
            "vf_get_recording": ("get_recording", lambda p: self.get_recording(
                p.get("session_id"), p.get("offset", 0), p.get("limit", 50))),
            "vf_action_image": ("action_image", lambda p: self.action_image(
                p.get("action_id"), p.get("which", "before"), p.get("session_id"))),
            "vf_extract_template": ("extract_template", lambda p: self.extract_template(
                p.get("action_id"), p.get("rect"), p.get("which", "before"), p.get("session_id"))),
            "vf_test_recognition": ("test_recognition", lambda p: self.test_recognition(
                p.get("template_id"), p.get("action_id"), p.get("which", "before"),
                p.get("session_id"), p.get("threshold"))),
            "vf_preview_steps": ("preview_steps", lambda p: self.preview_steps(
                p.get("session_id"), p.get("target_preset"), p.get("actions"),
                p.get("insert_mode", "append"), p.get("anchor_step_id"))),
            "vf_commit_steps": ("commit_steps", lambda p: self.commit_steps(
                p.get("draft_id"), p.get("expected_revision"), p.get("request_id"))),
            "vf_run_script": ("run_script", lambda p: self.run_script(
                p.get("preset"), p.get("window_id"), bool(p.get("loop", False)),
                p.get("breakpoint_step_ids"))),
            "vf_status": ("status", lambda p: self.status(p.get("run_id"))),
            "vf_stop_script": ("stop_script", lambda p: self.stop_script(p.get("run_id"))),
            "vf_prepare_action": ("prepare_action", lambda p: self.prepare_action(
                p.get("session_id"), p.get("kind"), p.get("x", 0), p.get("y", 0),
                p.get("x2"), p.get("y2"), p.get("key", ""), p.get("intent", ""))),
            "vf_finish_action": ("finish_action", lambda p: self.finish_action(
                p.get("action_id"), p.get("x"), p.get("y"), p.get("x2"), p.get("y2"),
                p.get("key", ""), p.get("result", ""))),
            "vf_get_blueprint": ("get_blueprint", lambda p: self.get_blueprint(
                p.get("preset"))),
            "vf_preview_blueprint": ("preview_blueprint", lambda p: self.preview_blueprint(
                p.get("preset"), p.get("tasks"), p.get("connections"),
                bool(p.get("create_new", False)), p.get("layout"),
                p.get("group_metadata"))),
            "vf_commit_blueprint": ("commit_blueprint", lambda p: self.commit_blueprint(
                p.get("draft_id"), p.get("expected_revision"), p.get("request_id"))),
            "vf_pause_script": ("pause_script", lambda p: self.pause_script()),
            "vf_resume_script": ("resume_script", lambda p: self.resume_script()),
            "vf_get_scene": ("get_scene", lambda p: self.get_scene(p.get("window_id"))),
            "vf_select_preset": ("select_preset", lambda p: self.select_preset(
                p.get("name"))),
            "vf_create_preset": ("create_preset", lambda p: self.create_preset(
                p.get("name"), p.get("tasks"))),
            "vf_rename_preset": ("rename_preset", lambda p: self.rename_preset(
                p.get("old_name"), p.get("new_name"))),
            "vf_duplicate_preset": ("duplicate_preset", lambda p: self.duplicate_preset(
                p.get("source_name"), p.get("target_name"))),
            "vf_delete_preset": ("delete_preset", lambda p: self.delete_preset(
                p.get("name"))),
            "vf_list_templates": ("list_templates", lambda p: self.list_templates()),
            "vf_click": ("click", lambda p: self.click(
                p.get("window_id"), p.get("x"), p.get("y"), p.get("button", "left"),
                p.get("intent", ""))),
            "vf_drag": ("drag", lambda p: self.drag(
                p.get("window_id"), p.get("start_x"), p.get("start_y"),
                p.get("end_x"), p.get("end_y"), p.get("duration", 0.3),
                p.get("button", "left"), p.get("intent", ""))),
            "vf_key": ("key", lambda p: self.key(
                p.get("window_id"), p.get("key"), p.get("intent", ""))),
            "vf_move_mouse": ("move_mouse", lambda p: self.move_mouse(
                p.get("window_id"), p.get("x"), p.get("y"), p.get("duration", 0.15))),
            "vf_repair_context": ("get_repair_context", lambda p: self.get_repair_context(
                p.get("preset"))),
            "vf_wait_run": ("wait_run", lambda p: self.wait_run(
                p.get("timeout_ms", 30000))),
        }
        if method not in table:
            return {"ok": False, "error": f"未开放的工具：{method}"}
        try:
            return table[method][1](params)
        except Exception as exc:
            return {"ok": False, "error": f"{method} 执行失败：{exc}"}

    def ping(self):
        return {
            "ok": True,
            "app": "VisionFlow Automator",
            "version": config.APP_VERSION,
            "agent_version": AGENT_VERSION,
            "capabilities": [
                "project_state", "windows", "recording", "action_image",
                "template", "recognition_test", "preview_commit",
                "run_status_stop", "action_fallback", "blueprint_branches",
                "pause_resume", "breakpoints", "scene_capture",
                "preset_management",
                "scoped_game_input", "repair_context",
                "wait_run", "automatic_failure_context",
            ],
            "recording": self.current_recording,
        }

    def _preset_names(self):
        names = ["custom"]
        names += sorted(name for name in self.window.mode_tasks if name != "custom")
        return names

    def _current_preset(self):
        return self.window.mode_combo.currentText() or "custom"

    def _tasks_for_preset(self, name):
        if name == self._current_preset():
            return TASKS
        if name == "custom":
            return self.window.mode_tasks.get("custom", [])
        return self.window.mode_tasks.get(name, [])

    def _revision(self):
        """Content fingerprint used to reject stale previews/commits."""
        payload = {
            "current": self._current_preset(),
            "custom": TASKS,
            "presets": {name: value for name, value in self.window.mode_tasks.items()
                        if name != "custom"},
        }
        try:
            raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        except Exception:
            raw = repr(payload)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _enabled_steps(tasks):
        return [task for task in tasks if task.get("enabled", True)]

    def project_state(self, offset=0, limit=50):
        offset = max(0, int(offset or 0))
        limit = max(1, min(int(limit or 50), 200))
        preset = self._current_preset()
        tasks = list(TASKS)
        metadata = getattr(self.window, "mode_group_metadata", {}).get(preset, {})
        group_names = metadata.get("names", {}) if isinstance(metadata, dict) else {}
        steps = []
        for index in range(offset, min(len(tasks), offset + limit)):
            task = tasks[index]
            task_copy = copy.deepcopy(task)
            steps.append({
                "index": index,
                "index1": index + 1,
                "step_id": str(task.get("id") or ""),
                "type": task.get("type", "normal"),
                "type_label": step_types.type_label(task.get("type", "normal")),
                "description": task.get("description", ""),
                "enabled": bool(task.get("enabled", True)),
                "group_id": task.get("group_id"),
                "group_name": group_names.get(str(task.get("group_id") or ""), task.get("group_name")),
                "task": task_copy,
            })
        return {
            "ok": True,
            "version": config.APP_VERSION,
            "revision": self._revision(),
            "selected_preset": preset,
            "presets": [{"name": name, "step_count": len(self._tasks_for_preset(name))}
                        for name in self._preset_names()],
            "running": self._is_running(),
            "recording": self._recording_summary() if self.current_recording else None,
            "offset": offset,
            "limit": limit,
            "total": len(tasks),
            "next_offset": offset + limit if offset + limit < len(tasks) else None,
            "steps": steps,
        }

    def list_windows(self):
        windows = []
        seen = set()
        for window in gw.getAllWindows():
            title = str(getattr(window, "title", "") or "").strip()
            if not title:
                continue
            hwnd = getattr(window, "_hWnd", None)
            if hwnd is None:
                continue
            hwnd = int(hwnd)
            if hwnd in seen:
                continue
            seen.add(hwnd)
            try:
                visible = bool(getattr(window, "visible", True))
                minimized = bool(getattr(window, "isMinimized", False))
            except Exception:
                visible, minimized = True, False
            if not visible or minimized:
                continue
            windows.append({
                "window_id": str(hwnd),
                "title": title,
                "rect": {
                    "left": int(window.left),
                    "top": int(window.top),
                    "width": max(0, int(window.width)),
                    "height": max(0, int(window.height)),
                },
            })
        windows.sort(key=lambda item: (item["title"].casefold(), item["window_id"]))
        return {"ok": True, "windows": windows}

    def _find_window(self, window_id):
        for window in gw.getAllWindows():
            if str(getattr(window, "_hWnd", "")) == str(window_id):
                if str(getattr(window, "title", "") or "").strip():
                    return window
        return None

    # ------------------------------------------------------------------
    # Recording
    # ------------------------------------------------------------------
    def _is_running(self):
        thread = getattr(self.window, "worker_thread", None)
        try:
            return bool(thread is not None and thread.isRunning())
        except Exception:
            return False

    def _recording_summary(self, session=None):
        session = session or self.sessions.get(self.current_recording)
        if not session:
            return None
        recorder = session["recorder"]
        events = list(getattr(recorder.session, "events", []) if recorder else [])
        return {
            "session_id": session["session_id"],
            "target": {
                "window_id": session["window_id"],
                "title": session["title"],
                "rect": session["rect"],
            },
            "coordinate_system": "window-local pixels (origin = target window top-left)",
            "running": bool(recorder and recorder.running),
            "stopped": bool(session.get("stopped")),
            "stop_error": session.get("stop_error") or "",
            "warnings": list(getattr(recorder.session, "warnings", []) if recorder else []),
            "event_count": len(events) + len(session.get("synthetic", [])),
            "stop_key": "F9",
        }

    def _foreground_matches(self, session):
        try:
            import ctypes
            user32 = ctypes.windll.user32
            hwnd = int(user32.GetForegroundWindow())
            if str(hwnd) == str(session["window_hwnd"]):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            title = str(session.get("title") or "").casefold()
            return bool(title and title in buffer.value.casefold())
        except Exception:
            return False

    def start_recording(self, window_id, pre_click_seconds=1.0,
                        capture_printable_keys=False, hide_window=True):
        if self.current_recording:
            current = self.sessions.get(self.current_recording)
            if current and current["recorder"].running:
                return {"ok": False, "error": "已有录制会话正在进行，请先停止。",
                        "session_id": self.current_recording}
        window = self._find_window(window_id)
        if window is None:
            return {"ok": False, "error": "目标窗口不存在或已关闭，请重新选择 window_id。",
                    "recoverable": True}
        title = str(window.title or "").strip()
        if not title:
            return {"ok": False, "error": "目标窗口没有可识别标题。"}
        try:
            pre_click_seconds = max(0.0, min(float(pre_click_seconds), 5.0))
        except Exception:
            pre_click_seconds = 1.0
        rect = {
            "left": int(window.left), "top": int(window.top),
            "width": max(1, int(window.width)), "height": max(1, int(window.height)),
        }
        if rect["width"] < 100 or rect["height"] < 100:
            return {"ok": False, "error": "目标窗口尺寸异常，无法安全录制。"}

        session_id = uuid.uuid4().hex
        signals = _RecorderSignals(self.window)
        signals.event.connect(lambda event, sid=session_id: self._on_event(sid, event))
        signals.stopped.connect(lambda error, sid=session_id: self._on_stopped(sid, error))
        signals.warning.connect(lambda text, sid=session_id: self._on_warning(sid, text))
        recorder = Recorder(signals.event, signals.stopped, signals.warning)
        recorder.target_title = title
        recorder.pre_click_seconds = pre_click_seconds
        recorder.capture_printable_keys = bool(capture_printable_keys)
        recorder.stop_vk = VK_F9

        session = {
            "session_id": session_id,
            "window_id": str(window_id),
            "window_hwnd": getattr(window, "_hWnd", None),
            "title": title,
            "rect": rect,
            "recorder": recorder,
            "signals": signals,
            "started_at": time.monotonic(),
            "stopped": False,
            "stop_error": "",
            "synthetic": [],
            "hints": [],
            "target_rect": (rect["left"], rect["top"], rect["width"], rect["height"]),
        }
        recorder.scope_checker = lambda s=session: self._foreground_matches(s)
        self._recording_ui_state = {
            "was_visible": bool(self.window.isVisible()),
            "config": (getattr(config, "TARGET_WINDOW_TITLE", None),
                       bool(getattr(config, "USE_WINDOW_MODE", False))),
            "hidden": False,
        }
        try:
            config.TARGET_WINDOW_TITLE = None
            config.USE_WINDOW_MODE = False
            if hide_window and self.window.isVisible():
                self.window.hide()
                self._recording_ui_state["hidden"] = True
            self.sessions[session_id] = session
            self.current_recording = session_id
            recorder.start()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not recorder.active:
                time.sleep(0.02)
            if not recorder.active:
                raise RuntimeError("录制器启动失败。")
        except Exception as exc:
            self.sessions.pop(session_id, None)
            self.current_recording = None
            self._restore_recording_ui()
            return {"ok": False, "error": f"启动录制失败：{exc}", "recoverable": True}
        return {
            "ok": True,
            "session_id": session_id,
            "target": {"window_id": str(window_id), "title": title, "rect": rect},
            "coordinate_system": "window-local pixels",
            "stop_key": "F9",
            "pre_click_seconds": pre_click_seconds,
            "note": "录制中请勿在密码框输入；可随时调用 vf_stop_recording，或按 F9 停止。",
        }

    def _on_event(self, session_id, _event):
        # The Recorder itself stores the event; reading is done in get_recording.
        # Keep this slot so Qt queued signal delivery never depends on a callback.
        return

    def _on_warning(self, session_id, text):
        session = self.sessions.get(session_id)
        if session:
            session["recorder"].session.warnings.append(str(text))

    def _on_stopped(self, session_id, error):
        session = self.sessions.get(session_id)
        if not session:
            return
        session["stopped"] = True
        session["stop_error"] = str(error or "")
        if session_id == self.current_recording:
            self._restore_recording_ui()

    def _restore_recording_ui(self):
        state = self._recording_ui_state
        if not state:
            return
        try:
            title, use_window = state["config"]
            config.TARGET_WINDOW_TITLE = title
            config.USE_WINDOW_MODE = use_window
            if state.get("hidden"):
                self.window.show()
                self.window.raise_()
                self.window.activateWindow()
        except Exception:
            pass

    def stop_recording(self, session_id=None):
        session_id = session_id or self.current_recording
        session = self.sessions.get(session_id)
        if not session:
            return {"ok": False, "error": "录制会话不存在或已清理。"}
        recorder = session["recorder"]
        if recorder.running:
            recorder.stop()
        deadline = time.monotonic() + 5.0
        while recorder.running and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(0.02)
        if recorder.running:
            return {"ok": False, "error": "录制器未能及时停止，请重试。",
                    "session_id": session_id}
        session["stopped"] = True
        self._restore_recording_ui()
        self.current_recording = None
        return {"ok": True, "session_id": session_id,
                "recording": self._recording_summary(session)}

    def _target_crop(self, image, session):
        if image is None:
            return None
        left, top, width, height = session["target_rect"]
        if image.ndim == 2:
            image = image
        h, w = image.shape[:2]
        l, t = max(0, left), max(0, top)
        r, b = min(w, left + width), min(h, top + height)
        if r <= l or b <= t:
            return None
        return image[t:b, l:r].copy()

    def _capture_target(self, session):
        try:
            frame = capture_screen()
        except Exception:
            return None
        return self._target_crop(frame, session)

    def _event_to_local(self, event, session):
        left, top, _width, _height = session["target_rect"]
        x = int(getattr(event, "x", 0)) - left
        y = int(getattr(event, "y", 0)) - top
        x2 = int(getattr(event, "x2", 0)) - left
        y2 = int(getattr(event, "y2", 0)) - top
        return x, y, x2, y2

    def _action_id_for_event(self, session, event, index):
        action_id = getattr(event, "_vf_action_id", None)
        if not action_id:
            action_id = f"{session['session_id']}:r{index}"
            try:
                setattr(event, "_vf_action_id", action_id)
            except Exception:
                pass
        return action_id

    def _recorded_actions(self, session):
        actions = []
        events = list(getattr(session["recorder"].session, "events", []))
        for index, event in enumerate(events):
            action_id = self._action_id_for_event(session, event, index)
            x, y, x2, y2 = self._event_to_local(event, session)
            item = {
                "action_id": action_id,
                "time": round(max(0.0, event.timestamp - session["recorder"].session.start), 3),
                "kind": event.kind,
                "x": x, "y": y, "x2": x2, "y2": y2,
                "button": event.button,
                "key": event.key,
                "duration": round(float(event.duration or 0.0), 3),
                "before": event.before is not None,
                "after": event.after is not None,
                "source": "recorder",
                "intent": getattr(event, "_vf_intent", ""),
                "result": getattr(event, "_vf_result", ""),
                "in_window": (0 <= x < session["rect"]["width"] and
                              0 <= y < session["rect"]["height"]),
            }
            actions.append(item)
        for item in session.get("synthetic", []):
            actions.append({key: value for key, value in item.items()
                            if key not in ("before_image", "after_image")} |
                           {"before": item.get("before_image") is not None,
                            "after": item.get("after_image") is not None})
        actions.sort(key=lambda item: (item.get("time", 0.0), item.get("action_id", "")))
        return actions

    def get_recording(self, session_id=None, offset=0, limit=50):
        session_id = session_id or self.current_recording
        session = self.sessions.get(session_id)
        if not session:
            return {"ok": False, "error": "录制会话不存在。"}
        all_actions = self._recorded_actions(session)
        offset = max(0, int(offset or 0))
        limit = max(1, min(int(limit or 50), 100))
        return {
            "ok": True,
            "session_id": session_id,
            "running": bool(session["recorder"].running),
            "stopped": bool(session.get("stopped")),
            "stop_error": session.get("stop_error") or "",
            "target": {
                "window_id": session["window_id"], "title": session["title"],
                "rect": session["rect"],
            },
            "coordinate_system": "window-local pixels",
            "warnings": list(session["recorder"].session.warnings),
            "offset": offset,
            "limit": limit,
            "total": len(all_actions),
            "next_offset": offset + limit if offset + limit < len(all_actions) else None,
            "actions": all_actions[offset:offset + limit],
        }

    def _find_action(self, action_id, session_id=None):
        sessions = [self.sessions.get(session_id)] if session_id else list(self.sessions.values())
        for session in sessions:
            if not session:
                continue
            for item in self._recorded_actions(session):
                if item["action_id"] == action_id:
                    return session, item
        return None, None

    def action_image(self, action_id, which="before", session_id=None):
        session, item = self._find_action(action_id, session_id)
        if not session:
            return {"ok": False, "error": "找不到动作或录制会话。"}
        if which not in ("before", "after"):
            return {"ok": False, "error": "which 只能是 before 或 after。"}
        # Synthetic actions store target-cropped images.
        if item["source"] == "hint":
            for synthetic in session.get("synthetic", []):
                if synthetic["action_id"] == action_id:
                    image = synthetic.get(which + "_image")
                    break
            else:
                image = None
        else:
            events = session["recorder"].session.events
            image = None
            for event in events:
                if getattr(event, "_vf_action_id", None) == action_id or \
                        self._action_id_for_event(session, event, events.index(event)) == action_id:
                    image = getattr(event, which, None)
                    break
            image = self._target_crop(image, session)
        if image is None:
            return {"ok": False, "error": f"该动作没有 {which} 画面。"}
        ok, encoded = cv2.imencode(".png", image)
        if not ok:
            return {"ok": False, "error": "图片编码失败。"}
        return {
            "ok": True,
            "action_id": action_id,
            "which": which,
            "width": int(image.shape[1]),
            "height": int(image.shape[0]),
            "mime": "image/png",
            "data_base64": base64.b64encode(encoded.tobytes()).decode("ascii"),
            "target": {"title": session["title"], "rect": session["rect"]},
        }

    # ------------------------------------------------------------------
    # Templates / recognition
    # ------------------------------------------------------------------
    def extract_template(self, action_id, rect, which="before", session_id=None):
        session, item = self._find_action(action_id, session_id)
        if not session:
            return {"ok": False, "error": "找不到动作或录制会话。"}
        image = self.action_image(action_id, which, session_id=session_id)
        if not image.get("ok"):
            return image
        try:
            raw = base64.b64decode(image["data_base64"])
            frame = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
        except Exception as exc:
            return {"ok": False, "error": f"动作画面解码失败：{exc}"}
        if not isinstance(rect, (list, tuple)) or len(rect) != 4:
            return {"ok": False, "error": "rect 必须是 [x,y,width,height]。"}
        try:
            x, y, width, height = [int(value) for value in rect]
        except Exception:
            return {"ok": False, "error": "rect 必须是整数像素。"}
        if width < 3 or height < 3 or x < 0 or y < 0 or \
                x + width > frame.shape[1] or y + height > frame.shape[0]:
            return {"ok": False, "error": "裁剪矩形超出目标窗口原图或过小。"}
        template_image = frame[y:y + height, x:x + width].copy()
        if template_image.size == 0:
            return {"ok": False, "error": "裁剪结果为空。"}
        template_id = "tpl_" + uuid.uuid4().hex[:12]
        click = (int(item.get("x", 0)), int(item.get("y", 0)))
        offset = [int(click[0] - x - width / 2), int(click[1] - y - height / 2)]
        self.templates[template_id] = {
            "template_id": template_id, "image": template_image,
            "action_id": action_id, "which": which, "rect": [x, y, width, height],
            "click_offset": offset, "session_id": session["session_id"],
        }
        return {
            "ok": True,
            "template_id": template_id,
            "width": width, "height": height,
            "click_offset": offset,
            "source": {"action_id": action_id, "which": which, "rect": [x, y, width, height]},
        }

    def test_recognition(self, template_id, action_id, which="before", session_id=None,
                         threshold=None):
        template = self.templates.get(template_id)
        if not template:
            return {"ok": False, "error": "模板不存在。"}
        frame_result = self.action_image(action_id, which, session_id=session_id)
        if not frame_result.get("ok"):
            return frame_result
        raw = base64.b64decode(frame_result["data_base64"])
        frame = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
        template_image = template["image"]
        if frame is None or template_image is None or template_image.size == 0:
            return {"ok": False, "error": "模板或画面为空。"}
        if template_image.shape[0] > frame.shape[0] or template_image.shape[1] > frame.shape[1]:
            return {"ok": False, "error": "模板比画面大。"}
        try:
            result = cv2.matchTemplate(frame, template_image, cv2.TM_CCOEFF_NORMED)
            _, score, _, location = cv2.minMaxLoc(result)
        except cv2.error as exc:
            return {"ok": False, "error": f"离线匹配失败：{exc}"}
        score = 0.0 if not np.isfinite(score) else float(score)
        try:
            limit = float(threshold) if threshold is not None else float(config.THRESHOLD)
        except Exception:
            limit = float(config.THRESHOLD)
        center = [int(location[0] + template_image.shape[1] / 2),
                  int(location[1] + template_image.shape[0] / 2)]
        return {
            "ok": True, "template_id": template_id, "action_id": action_id,
            "which": which, "score": round(score, 4), "threshold": limit,
            "hit": bool(score >= limit), "center": center,
        }

    # ------------------------------------------------------------------
    # Preview / commit
    # ------------------------------------------------------------------
    def _next_template_names(self, count):
        icon_dir = Path(paths.ICON_DIR)
        used = {path.stem for path in icon_dir.glob("*.png")}
        next_number = 1
        names = []
        while len(names) < count:
            while str(next_number) in used:
                next_number += 1
            names.append(str(next_number))
            used.add(str(next_number))
            next_number += 1
        return names

    def preview_steps(self, session_id, target_preset, actions, insert_mode="append",
                      anchor_step_id=None):
        session = self.sessions.get(session_id)
        if not session:
            return {"ok": False, "error": "录制会话不存在。"}
        target_preset = str(target_preset or "").strip()
        if not target_preset:
            return {"ok": False, "error": "target_preset 不能为空。"}
        if target_preset == "custom":
            mode = "existing"
        else:
            mode = "new" if insert_mode == "new" else "existing"
        preset_exists = target_preset == "custom" or target_preset in self.window.mode_tasks
        if insert_mode == "new" and target_preset == "custom":
            return {"ok": False, "error": "custom 已是内置预设，不能按“新建”创建。"}
        if insert_mode == "new" and preset_exists:
            return {"ok": False, "error": f"预设“{target_preset}”已存在；不能新建同名预设。"}
        if insert_mode != "new" and not preset_exists:
            return {"ok": False, "error": f"预设“{target_preset}”不存在；请使用 insert_mode=new 创建。"}
        if insert_mode not in ("new", "append", "after", "before"):
            return {"ok": False, "error": "insert_mode 必须是 new/append/after/before。"}
        base_tasks = [] if insert_mode == "new" else copy.deepcopy(self._tasks_for_preset(target_preset))
        if insert_mode in ("after", "before"):
            if not anchor_step_id:
                return {"ok": False, "error": "after/before 必须提供 anchor_step_id。"}
            anchor_index = next((i for i, task in enumerate(base_tasks)
                                 if str(task.get("id")) == str(anchor_step_id)), None)
            if anchor_index is None:
                return {"ok": False, "error": "anchor_step_id 不在目标预设中。"}
        else:
            anchor_index = None
        if not isinstance(actions, list) or not actions:
            return {"ok": False, "error": "actions 必须是非空数组。"}

        action_map = {item["action_id"]: item for item in self._recorded_actions(session)}
        steps = []
        pending = []
        risks = []
        referenced_templates = []
        used_names = self._next_template_names(200)  # reserve on preview; commit rechecks
        # Map template id -> proposed name deterministically for this draft.
        name_by_template = {}
        name_iter = iter(used_names)
        target_mode = target_preset
        for order, spec in enumerate(actions):
            if isinstance(spec, str):
                spec = {"action_id": spec}
            if not isinstance(spec, dict):
                pending.append({"order": order + 1, "reason": "动作参数不是对象"})
                continue
            action_id = str(spec.get("action_id") or "")
            item = action_map.get(action_id)
            if not item:
                pending.append({"order": order + 1, "action_id": action_id,
                                "reason": "找不到动作；不能用猜测坐标补动作"})
                continue
            step_mode = str(spec.get("mode") or "").strip().lower()
            if step_mode == "ignore":
                continue
            if not step_mode:
                step_mode = "recognition" if item["kind"] == "click" else item["kind"]
            kind = item["kind"]
            description = str(spec.get("description") or "").strip()
            after_wait = spec.get("after_wait", 0.25)
            try:
                after_wait = max(0.0, min(float(after_wait), 300.0))
            except Exception:
                after_wait = 0.25
            template_id = spec.get("template_id")
            if step_mode in ("recognition", "click_until_gone"):
                if not template_id or template_id not in self.templates:
                    pending.append({"order": order + 1, "action_id": action_id,
                                    "reason": "识别点击需要先对动作执行 vf_extract_template 并用 template_id 引用"})
                    continue
                if template_id not in name_by_template:
                    name_by_template[template_id] = next(name_iter)
                    referenced_templates.append({
                        "template_id": template_id,
                        "proposed_name": name_by_template[template_id],
                        "size": [int(self.templates[template_id]["image"].shape[1]),
                                 int(self.templates[template_id]["image"].shape[0])],
                    })
                template_name = name_by_template[template_id]
                if not description:
                    description = f"识别点击 {template_name}"
                step_type = spec.get("step_type") or ("click_until_gone" if step_mode == "click_until_gone" else "normal")
                if step_type not in ("normal", "click_until_gone"):
                    pending.append({"order": order + 1, "action_id": action_id,
                                    "reason": "识别动作只能生成 normal 或 click_until_gone。"})
                    continue
                timeout = spec.get("timeout", 5 if step_type == "normal" else 30)
                offset = self.templates[template_id]["click_offset"]
                task = {
                    "id": uuid.uuid4().hex, "type": step_type, "mode": target_mode,
                    "enabled": True, "description": description,
                    "template": template_name,
                    "templates": [template_name],
                    "click": True, "required": True,
                    "click_requires_match": True,
                    "timeout": max(0.0, float(timeout)),
                    "retry_count": 0,
                    "retry_interval": float(getattr(config, "DEFAULT_RETRY_INTERVAL", 0.25)),
                    "wait_for": "time", "after_wait": after_wait,
                    "threshold": float(spec.get("threshold", config.THRESHOLD)),
                    "click_requires_match": True,
                    "recorded_window_title": session["title"],
                    "recorded_window_coordinates": False,
                    "offset": tuple(offset),
                    "recorded_mouse_button": item.get("button") or "left",
                }
                if step_type == "click_until_gone":
                    task.update({
                        "click_x": item["x"], "click_y": item["y"],
                        "click_interval": float(spec.get("click_interval", 0.5)),
                        "stop_delay": float(spec.get("stop_delay", 0.0)),
                        "stop_on_change": bool(spec.get("stop_on_change", False)),
                        "timeout": max(0.0, float(timeout)),
                        "recorded_window_coordinates": True,
                    })
                left, top, right, bottom = (0, 0, session["rect"]["width"], session["rect"]["height"])
                task["search_rect"] = (
                    max(0, item["x"] - 250), max(0, item["y"] - 250),
                    min(right - left, item["x"] + 250), min(bottom - top, item["y"] + 250),
                )
                steps.append(task)
                continue

            if step_mode == "coordinate":
                if kind != "click":
                    pending.append({"order": order + 1, "action_id": action_id,
                                    "reason": "只有点击动作可以作为固定坐标点击。"})
                    continue
                if not description:
                    description = f"录制坐标点击 {item['x']},{item['y']}"
                steps.append({
                    "id": uuid.uuid4().hex, "type": "mouse_click", "mode": target_mode,
                    "enabled": True, "description": description,
                    "click_x": item["x"], "click_y": item["y"],
                    "button": item.get("button") or "left",
                    "recorded_window_title": session["title"],
                    "recorded_window_coordinates": True,
                    "after_wait": after_wait,
                })
                risks.append({"order": order + 1, "risk": "固定坐标点击依赖录制时的窗口位置/布局"})
                continue

            if step_mode == "drag" or kind == "drag":
                if kind != "drag":
                    pending.append({"order": order + 1, "action_id": action_id,
                                    "reason": "只有拖动动作可以生成 drag 步骤。"})
                    continue
                if not description:
                    description = "录制拖动"
                steps.append({
                    "id": uuid.uuid4().hex, "type": "drag", "mode": target_mode,
                    "enabled": True, "description": description,
                    "start_x": item["x"], "start_y": item["y"],
                    "end_x": item.get("x2", item["x"]), "end_y": item.get("y2", item["y"]),
                    "duration": max(0.05, float(item.get("duration") or 0.25)),
                    "recorded_window_title": session["title"],
                    "recorded_window_coordinates": True,
                    "after_wait": after_wait,
                })
                continue

            if step_mode in ("key", "key_press") or kind == "key_down":
                key = str(spec.get("key") or item.get("key") or "").strip().lower()
                if not key or key == "<key>" or "+" in key:
                    pending.append({"order": order + 1, "action_id": action_id,
                                    "reason": "按键不可识别或包含组合键，不能猜测；请单独指定 key。"})
                    continue
                if not description:
                    description = f"录制按键 {key}"
                steps.append({
                    "id": uuid.uuid4().hex, "type": "key_press", "mode": target_mode,
                    "enabled": True, "description": description,
                    "key": key, "template": key,
                    "press_count": 1, "hold_time": 0.1,
                    "press_interval": 0.0, "delay_before": 0.0,
                    "after_wait": after_wait, "click": False,
                })
                continue

            pending.append({"order": order + 1, "action_id": action_id,
                            "reason": f"不支持的动作/步骤模式：{step_mode}"})

        if not steps:
            return {"ok": False, "error": "没有可提交的有效动作。", "pending": pending}

        if insert_mode == "after":
            insert_at = anchor_index + 1
        elif insert_mode == "before":
            insert_at = anchor_index
        else:
            insert_at = len(base_tasks)
        base_tasks[insert_at:insert_at] = steps
        draft = {
            "draft_id": "draft_" + uuid.uuid4().hex,
            "created_at": time.time(),
            "session_id": session_id,
            "target_preset": target_preset,
            "insert_mode": insert_mode,
            "anchor_step_id": anchor_step_id,
            "base_revision": self._revision(),
            "project_revision": self._revision(),
            "revision": "rev_" + uuid.uuid4().hex[:16],
            "steps": steps,
            "all_steps": base_tasks,
            "template_plan": [{"template_id": tid, "name": name}
                              for tid, name in name_by_template.items()],
            "template_changes": referenced_templates,
            "pending": pending,
            "risks": risks,
            "target_exists": preset_exists,
        }
        self.drafts[draft["draft_id"]] = draft
        return {
            "ok": True, "draft_id": draft["draft_id"], "revision": draft["revision"],
            "project_revision": draft["project_revision"],
            "target_preset": target_preset, "insert_mode": insert_mode,
            "anchor_step_id": anchor_step_id,
            "steps": [self._public_step(step, index) for index, step in enumerate(steps)],
            "template_changes": referenced_templates,
            "pending": pending, "risks": risks,
            "committable": not pending,
        }

    @staticmethod
    def _public_step(step, index):
        return {
            "index": index, "index1": index + 1,
            "step_id": str(step.get("id") or ""),
            "type": step.get("type", "normal"),
            "type_label": step_types.type_label(step.get("type", "normal")),
            "description": step.get("description", ""),
            "task": copy.deepcopy(step),
        }

    def commit_steps(self, draft_id, expected_revision, request_id):
        request_id = str(request_id or "").strip()
        if not request_id:
            return {"ok": False, "error": "request_id 不能为空。"}
        if request_id in self.requests:
            return copy.deepcopy(self.requests[request_id])
        if self._is_running():
            return {"ok": False, "error": "正在运行脚本，不能提交步骤。请先停止运行。"}
        if getattr(self.window, "_editor_dirty", False):
            return {"ok": False, "error": "主界面存在未应用的编辑，请先应用或放弃后重试。"}
        draft = self.drafts.get(draft_id)
        if not draft:
            return {"ok": False, "error": "草稿不存在或已过期。"}
        if str(expected_revision) != draft["revision"]:
            return {"ok": False, "error": "草稿 revision 已过期，请重新预览。",
                    "current_revision": draft["revision"]}
        if draft.get("pending"):
            return {"ok": False, "error": "草稿仍有待审项，不能提交。",
                    "pending": draft["pending"]}
        if self._revision() != draft["project_revision"]:
            return {"ok": False, "error": "工程在预览后已变化，请重新预览。"}

        # Copy all data before doing any filesystem or UI mutation.
        old_mode = self._current_preset()
        snapshot = {
            "tasks": copy.deepcopy(TASKS),
            "mode_tasks": copy.deepcopy(self.window.mode_tasks),
            "mode": old_mode,
            "group_metadata": copy.deepcopy(getattr(self.window, "mode_group_metadata", {})),
            "current_index": getattr(self.window, "current_task_index", -1),
            "history_len": len(getattr(self.window, "history", [])),
        }
        written = []
        try:
            icon_dir = Path(paths.ICON_DIR)
            icon_dir.mkdir(parents=True, exist_ok=True)
            template_by_id = {item["template_id"]: item for item in draft["template_plan"]}
            existing = {path.stem for path in icon_dir.glob("*.png")}
            for change in draft["template_changes"]:
                plan = template_by_id.get(change["template_id"])
                if not plan:
                    raise RuntimeError("草稿缺少模板计划。")
                name = str(plan["name"])
                if name in existing:
                    raise RuntimeError(f"模板名冲突：{name}")
                image = self.templates.get(change["template_id"], {}).get("image")
                if image is None:
                    raise RuntimeError("草稿引用的临时模板已丢失。")
                target = icon_dir / f"{name}.png"
                if not cv2.imwrite(str(target), image):
                    raise RuntimeError(f"模板写入失败：{target}")
                written.append(target)
                existing.add(name)

            target_preset = draft["target_preset"]
            if target_preset != old_mode:
                try:
                    self.window.save_current_tasks()
                except Exception:
                    pass
            if target_preset not in self.window.mode_tasks:
                self.window.mode_tasks[target_preset] = []
                self.window.deleted_preset_names.discard(target_preset)
            if target_preset != "custom":
                # A preview may target a preset that exists in memory but is not
                # yet in the combo (for example after an import/test setup).
                self.window._refresh_mode_combo(target_preset)
            if target_preset != old_mode:
                self.window.mode_combo.blockSignals(True)
                self.window.mode_combo.setCurrentText(target_preset)
                self.window.mode_combo.blockSignals(False)
                self.window.on_mode_selected(target_preset)
            self.window._push_history()
            # Work on the active task list. For custom, this is the canonical list.
            TASKS[:] = copy.deepcopy(draft["all_steps"])
            for task in TASKS:
                if task.get("id") in {step["id"] for step in draft["steps"]}:
                    task["mode"] = target_preset
            self.window.current_task_index = max(0, len(TASKS) - 1)
            self.window.save_current_tasks()
            if target_preset != "custom":
                self.window._save_presets()
            try:
                main_module.reload_templates()
            except Exception:
                pass
            self.window.refresh_task_list()
            if self.window.current_task_index >= 0:
                try:
                    self.window.select_task_index(self.window.current_task_index)
                except Exception:
                    pass
            result = {
                "ok": True,
                "preset": target_preset,
                "steps": [{"step_id": str(step.get("id")),
                           "description": step.get("description", ""),
                           "type": step.get("type", "normal")}
                          for step in draft["steps"]],
                "template_changes": copy.deepcopy(draft["template_changes"]),
                "revision": self._revision(),
                "request_id": request_id,
            }
            self.requests[request_id] = copy.deepcopy(result)
            self.drafts.pop(draft_id, None)
            return result
        except Exception as exc:
            # Restore in-memory project and remove only templates written now.
            try:
                self.window.mode_tasks.clear()
                self.window.mode_tasks.update(copy.deepcopy(snapshot["mode_tasks"]))
                TASKS[:] = copy.deepcopy(snapshot["tasks"])
                self.window.mode_combo.blockSignals(True)
                self.window._refresh_mode_combo(snapshot["mode"])
                self.window.mode_combo.setCurrentText(snapshot["mode"])
                self.window.mode_combo.blockSignals(False)
                self.window.current_task_index = snapshot["current_index"]
                try:
                    self.window.refresh_task_list()
                except Exception:
                    pass
            except Exception:
                pass
            for path in written:
                try:
                    path.unlink()
                except OSError:
                    pass
            return {"ok": False, "error": f"提交失败，已回滚：{exc}", "recoverable": True}

    # ------------------------------------------------------------------
    # Fallback action hints
    # ------------------------------------------------------------------
    def prepare_action(self, session_id, kind, x, y, x2=None, y2=None, key="", intent=""):
        session = self.sessions.get(session_id)
        if not session:
            return {"ok": False, "error": "录制会话不存在。"}
        before = self._capture_target(session)
        if before is None:
            return {"ok": False, "error": "无法截取目标窗口画面。"}
        action_id = "hint_" + uuid.uuid4().hex[:12]
        hint = {
            "action_id": action_id, "session_id": session_id, "kind": str(kind),
            "x": int(x), "y": int(y), "x2": int(x2 if x2 is not None else x),
            "y2": int(y2 if y2 is not None else y), "key": str(key),
            "intent": str(intent), "before": before, "prepared_at": time.monotonic(),
            "before_monotonic": time.monotonic(),
        }
        session["hints"].append(hint)
        self._hints.append(hint)
        return {"ok": True, "action_id": action_id, "session_id": session_id,
                "note": "已保存动作前画面；执行原生动作后调用 vf_finish_action。"}

    def finish_action(self, action_id, x=None, y=None, x2=None, y2=None, key="", result=""):
        hint = next((item for item in self._hints if item["action_id"] == action_id), None)
        if not hint:
            return {"ok": False, "error": "找不到 prepare_action 创建的 action_id。"}
        session = self.sessions.get(hint["session_id"])
        if not session:
            return {"ok": False, "error": "录制会话不存在。"}
        # Give the low-level recorder one brief chance to deliver its event.
        deadline = time.monotonic() + 0.25
        while time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(0.01)
        after = self._capture_target(session)
        local_x = hint["x"] if x is None else int(x)
        local_y = hint["y"] if y is None else int(y)
        kind = hint["kind"]
        matched = None
        for event in list(session["recorder"].session.events):
            if getattr(event, "_vf_hint_consumed", False):
                continue
            if event.kind != {"click": "click", "drag": "drag", "key": "key_down"}.get(kind, kind):
                continue
            if kind == "key":
                if (str(event.key) == str(hint.get("key") or "").strip().lower() and
                        abs(event.timestamp - hint["prepared_at"]) <= 5.0):
                    matched = event
                    break
                continue
            ex, ey, _, _ = self._event_to_local(event, session)
            if abs(ex - local_x) <= 30 and abs(ey - local_y) <= 30 and \
                    abs(event.timestamp - hint["prepared_at"]) <= 5.0:
                matched = event
                break
        if matched is not None:
            matched._vf_hint_consumed = True
            matched._vf_action_id = action_id
            matched._vf_intent = hint["intent"]
            matched._vf_result = str(result)
            self._hints.remove(hint)
            return {"ok": True, "action_id": action_id, "matched": "recorder", "result": str(result)}
        synthetic = {
            "action_id": action_id, "time": round(time.monotonic() - session["started_at"], 3),
            "kind": kind, "x": local_x, "y": local_y,
            "x2": int(x2 if x2 is not None else local_x),
            "y2": int(y2 if y2 is not None else local_y),
            "button": "left", "key": str(key or hint["key"]),
            "duration": 0.0, "source": "hint", "intent": hint["intent"],
            "result": str(result), "before_image": hint["before"], "after_image": after,
            "in_window": True,
        }
        session["synthetic"].append(synthetic)
        self._hints.remove(hint)
        return {"ok": True, "action_id": action_id, "matched": "hint", "result": str(result)}

    # ------------------------------------------------------------------
    # Run / status / stop
    # ------------------------------------------------------------------
    def _current_run_id(self):
        return getattr(self.window, "_vf_run_id", None)

    def run_script(self, preset=None, window_id=None, loop=False, breakpoints=None):
        if self._is_running():
            return {"ok": False, "error": "脚本已经在运行。", "run_id": self._current_run_id()}
        if getattr(self.window, "_editor_dirty", False):
            return {"ok": False, "error": "有未应用编辑，请先处理编辑器。"}
        target_preset = str(preset or self._current_preset())
        if target_preset != "custom" and target_preset not in self.window.mode_tasks:
            return {"ok": False, "error": f"预设不存在：{target_preset}"}
        window_title = ""
        if window_id is not None:
            target = self._find_window(window_id)
            if target is None:
                return {"ok": False, "error": "目标窗口不存在。"}
            window_title = str(target.title or "").strip()
        if target_preset != self._current_preset():
            if target_preset != "custom":
                self.window._refresh_mode_combo(target_preset)
            self.window.mode_combo.setCurrentText(target_preset)
            QApplication.processEvents()
        if window_title:
            self.window.window_combo.setCurrentText(window_title)
        if bool(self.window.loop_checkbox.isChecked()) != bool(loop):
            self.window.loop_checkbox.setChecked(bool(loop))
        run_id = "run_" + uuid.uuid4().hex[:12]
        self.window._vf_run_id = run_id
        self.window._vf_suppress_completion_dialog = True
        self.window._vf_breakpoint_ids = {str(item) for item in (breakpoints or []) if item}
        target_title = window_title or str(self.window.window_combo.currentText() or "").strip()
        self._last_run_target = (
            {"window_id": window_id, "title": target_title} if target_title else None)
        try:
            self.window.start_script()
            QApplication.processEvents()
        except Exception as exc:
            return {"ok": False, "error": f"启动脚本失败：{exc}"}
        if not self._is_running():
            self.window._vf_suppress_completion_dialog = False
            return {"ok": False, "error": "脚本未启动（可能被预检阻止，请查看主界面日志）。"}
        return {"ok": True, "run_id": run_id, "preset": target_preset,
                "window_id": window_id, "window_title": window_title,
                "breakpoints": sorted(self.window._vf_breakpoint_ids)}

    def status(self, run_id=None):
        worker_thread = getattr(self.window, "worker_thread", None)
        running = self._is_running()
        current_index = getattr(self.window, "current_task_index", -1)
        tasks = TASKS
        state = getattr(self.window, "execution_states", {})
        stop_event = getattr(self.window, "stop_event", None)
        pause_event = getattr(self.window, "pause_event", None)
        stop_requested = bool(stop_event is not None and stop_event.is_set())
        paused = bool(running and pause_event is not None and pause_event.is_set())
        failed_steps = []
        for task_id, task_state in state.items():
            if str(task_state) in ("failed", "error", "timeout"):
                task = next((item for item in tasks if str(item.get("id")) == str(task_id)), None)
                failed_steps.append({
                    "step_id": str(task_id),
                    "description": (task or {}).get("description", ""),
                    "state": str(task_state),
                })
        if running:
            ended_reason = ""
        elif failed_steps:
            ended_reason = "failed"
        elif stop_requested:
            ended_reason = "stopped"
        else:
            ended_reason = "completed"
        return {
            "ok": True,
            "run_id": run_id or self._current_run_id(),
            "running": running,
            "paused": paused,
            "ended_reason": ended_reason,
            "stop_requested": stop_requested,
            "breakpoints": sorted(getattr(self.window, "_vf_breakpoint_ids", set()) or []),
            "preset": self._current_preset(),
            "current_step_index": current_index,
            "current_step_index1": current_index + 1 if current_index >= 0 else None,
            "current_step": (tasks[current_index].get("description", "")
                             if 0 <= current_index < len(tasks) else ""),
            "execution_states": copy.deepcopy(state),
            "failed_steps": failed_steps,
            "needs_repair": bool(failed_steps and not running),
            "recording": self._recording_summary() if self.current_recording else None,
        }

    def stop_script(self, run_id=None):
        if not self._is_running():
            return {"ok": True, "stopped": False, "message": "当前没有运行中的脚本。"}
        try:
            self.window.stop_script()
        except Exception as exc:
            return {"ok": False, "error": f"停止失败：{exc}"}
        return {"ok": True, "stopped": True, "run_id": run_id or self._current_run_id()}

    def pause_script(self):
        if not self._is_running():
            return {"ok": False, "error": "当前没有运行中的脚本。"}
        pause_event = getattr(self.window, "pause_event", None)
        if pause_event is None:
            return {"ok": False, "error": "当前 VisionFlow 实例不支持暂停。"}
        pause_event.set()
        try:
            if hasattr(self.window, "pause_button"):
                self.window.pause_button.setText("继续")
            if hasattr(self.window, "_set_status"):
                self.window._set_status("paused")
        except Exception:
            pass
        return {"ok": True, "paused": True, "run_id": self._current_run_id()}

    def resume_script(self):
        if not self._is_running():
            return {"ok": False, "error": "当前没有运行中的脚本。"}
        pause_event = getattr(self.window, "pause_event", None)
        if pause_event is None:
            return {"ok": False, "error": "当前 VisionFlow 实例不支持继续。"}
        pause_event.clear()
        try:
            if hasattr(self.window, "pause_button"):
                self.window.pause_button.setText("暂停")
            if hasattr(self.window, "_set_status"):
                self.window._set_status("running")
        except Exception:
            pass
        return {"ok": True, "paused": False, "run_id": self._current_run_id()}

    def _scene_target_window(self, window_id=None):
        if window_id is not None:
            window = self._find_window(window_id)
            if window is not None:
                return window
        target = self._last_run_target or {}
        title = str(target.get("title") or self.window.window_combo.currentText() or "").strip()
        if target.get("window_id"):
            window = self._find_window(target.get("window_id"))
            if window is not None:
                return window
        if title:
            matches = [w for w in gw.getAllWindows()
                       if str(getattr(w, "title", "") or "").strip() == title]
            if matches:
                return matches[0]
        return None

    def get_scene(self, window_id=None):
        worker_thread = getattr(self.window, "worker_thread", None)
        running = self._is_running()
        pause_event = getattr(self.window, "pause_event", None)
        paused = bool(running and pause_event is not None and pause_event.is_set())
        states = copy.deepcopy(getattr(self.window, "execution_states", {}))
        failed = []
        for task_id, state in states.items():
            if str(state) in ("failed", "error", "timeout"):
                task = next((item for item in TASKS if str(item.get("id")) == str(task_id)), None)
                failed.append({
                    "step_id": str(task_id),
                    "description": (task or {}).get("description", ""),
                    "state": str(state),
                })
        failure_link = getattr(self.window, "failure_link", None)
        failure_text = ""
        try:
            if failure_link is not None:
                failure_text = failure_link.text()
        except Exception:
            pass
        log_box = getattr(self.window, "log_box", None)
        log_lines = []
        try:
            if log_box is not None:
                log_lines = log_box.toPlainText().splitlines()[-80:]
        except Exception:
            pass
        result = {
            "ok": True,
            "run_id": self._current_run_id(),
            "preset": self._current_preset(),
            "running": running,
            "paused": paused,
            "current_step_index": getattr(self.window, "current_task_index", -1),
            "current_step": (TASKS[self.window.current_task_index].get("description", "")
                             if 0 <= getattr(self.window, "current_task_index", -1) < len(TASKS) else ""),
            "execution_states": states,
            "failed_steps": failed,
            "failure_link": failure_text,
            "log_tail": "\n".join(log_lines),
            "recording": self._recording_summary() if self.current_recording else None,
        }
        target = self._scene_target_window(window_id)
        if target is None:
            result["screenshot_error"] = "没有明确的目标窗口；请先指定窗口并运行或选择目标。"
            return result
        try:
            rect = {
                "left": int(target.left), "top": int(target.top),
                "width": max(1, int(target.width)), "height": max(1, int(target.height)),
            }
            frame = capture_screen(rect)
            if frame is None or frame.size == 0:
                raise RuntimeError("空画面")
            ok, encoded = cv2.imencode(".png", frame)
            if not ok:
                raise RuntimeError("图片编码失败")
            result.update({
                "target": {"window_id": str(getattr(target, "_hWnd", "")),
                           "title": str(getattr(target, "title", "") or ""), "rect": rect},
                "width": int(frame.shape[1]), "height": int(frame.shape[0]),
                "mime": "image/png",
                "data_base64": base64.b64encode(encoded.tobytes()).decode("ascii"),
            })
        except Exception as exc:
            result["screenshot_error"] = f"目标窗口截图失败：{exc}"
        return result

    # ------------------------------------------------------------------
    # Blueprint (conditions, loops, exception branches)
    # ------------------------------------------------------------------
    def _blueprint_digest(self, preset):
        payload = {
            "layout": self.window.blueprint_layouts.get(preset, {}),
            "graph": self.window.blueprint_graphs.get(preset, {}),
            "groups": self.window.mode_group_metadata.get(preset, {}),
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def get_blueprint(self, preset=None):
        preset = str(preset or self._current_preset())
        if preset != "custom" and preset not in self.window.mode_tasks:
            return {"ok": False, "error": f"预设不存在：{preset}"}
        tasks = copy.deepcopy(self._tasks_for_preset(preset))
        existing_layout = self.window.blueprint_layouts.get(preset, {})
        layout = normalize_layout(None, tasks, existing_layout)
        return {
            "ok": True,
            "preset": preset,
            "revision": self._revision(),
            "blueprint_revision": self._blueprint_digest(preset),
            "tasks": tasks,
            "connections": connections_from_tasks(tasks),
            "layout": layout,
            "group_metadata": copy.deepcopy(self.window.mode_group_metadata.get(preset, {})),
            "node_count": len(tasks),
        }

    def preview_blueprint(self, preset, tasks, connections=None, create_new=False,
                          layout=None, group_metadata=None):
        preset = str(preset or "").strip()
        if not preset:
            return {"ok": False, "error": "preset 不能为空。"}
        exists = preset == "custom" or preset in self.window.mode_tasks
        if create_new and preset == "custom":
            return {"ok": False, "error": "custom 是内置预设，不能按 create_new 新建。"}
        if create_new and exists:
            return {"ok": False, "error": f"预设“{preset}”已存在；不能重复创建。"}
        if not create_new and not exists:
            return {"ok": False, "error": f"预设“{preset}”不存在；请先创建或使用 create_new。"}
        if not isinstance(tasks, list) or not tasks:
            return {"ok": False, "error": "tasks 必须是完整的非空节点数组。"}

        try:
            raw_tasks = copy.deepcopy(tasks)
            if connections is None:
                effective_connections = connections_from_tasks(raw_tasks)
            elif isinstance(connections, list):
                effective_connections = copy.deepcopy(connections)
            else:
                return {"ok": False, "error": "connections 必须是数组。"}
            final_tasks, connection_errors = apply_connections(raw_tasks, effective_connections)
            final_connections = connections_from_tasks(final_tasks)
            errors, warnings, risks = validate_blueprint(final_tasks, final_connections)
            errors = list(dict.fromkeys(list(connection_errors) + list(errors)))
        except Exception as exc:
            return {"ok": False, "error": f"蓝图分析失败：{exc}"}

        existing_layout = self.window.blueprint_layouts.get(preset, {}) if exists else {}
        if isinstance(layout, dict):
            final_layout = normalize_layout(layout, final_tasks, existing_layout)
        elif exists and len((existing_layout or {}).get("positions", {})) == len(final_tasks):
            final_layout = normalize_layout(None, final_tasks, existing_layout)
        else:
            final_layout = auto_layout(final_tasks)
        if group_metadata is None:
            final_groups = copy.deepcopy(self.window.mode_group_metadata.get(preset, {})) if exists else {}
        elif isinstance(group_metadata, dict):
            final_groups = copy.deepcopy(group_metadata)
        else:
            return {"ok": False, "error": "group_metadata 必须是对象。"}

        draft = {
            "draft_id": "bdraft_" + uuid.uuid4().hex,
            "target_preset": preset,
            "create_new": bool(create_new),
            "tasks": final_tasks,
            "connections": final_connections,
            "layout": final_layout,
            "group_metadata": final_groups,
            "errors": errors,
            "warnings": warnings,
            "risks": risks,
            "base_revision": self._revision(),
            "base_blueprint_revision": self._blueprint_digest(preset) if exists else None,
            "revision": "brev_" + uuid.uuid4().hex[:16],
        }
        self.blueprint_drafts[draft["draft_id"]] = draft
        target_by_source = {}
        for connection in final_connections:
            target_by_source.setdefault(connection["source"], []).append(connection)
        nodes = []
        for task in final_tasks:
            node_id = str(task.get("id"))
            nodes.append({
                "id": node_id,
                "type": task.get("type", "normal"),
                "type_label": step_types.type_label(task.get("type", "normal")),
                "description": task.get("description", ""),
                "enabled": bool(task.get("enabled", True)),
                "outputs": target_by_source.get(node_id, []),
            })
        return {
            "ok": True,
            "draft_id": draft["draft_id"],
            "revision": draft["revision"],
            "project_revision": draft["base_revision"],
            "blueprint_revision": draft["base_blueprint_revision"],
            "target_preset": preset,
            "create_new": bool(create_new),
            "nodes": nodes,
            "connections": final_connections,
            "layout": final_layout,
            "errors": errors,
            "warnings": warnings,
            "risks": risks,
            "pending": [],
            "committable": not errors,
        }

    def commit_blueprint(self, draft_id, expected_revision, request_id):
        request_id = str(request_id or "").strip()
        if not request_id:
            return {"ok": False, "error": "request_id 不能为空。"}
        if request_id in self.blueprint_requests:
            return copy.deepcopy(self.blueprint_requests[request_id])
        if self._is_running():
            return {"ok": False, "error": "正在运行脚本，不能修改蓝图。"}
        if getattr(self.window, "_editor_dirty", False):
            return {"ok": False, "error": "编辑器有未应用修改，请先应用或放弃。"}
        blueprint_window = getattr(self.window, "blueprint_window", None)
        try:
            if blueprint_window is not None and blueprint_window.isVisible():
                return {"ok": False, "error": "蓝图窗口正在打开，请先关闭蓝图窗口再提交。"}
        except Exception:
            pass
        draft = self.blueprint_drafts.get(draft_id)
        if not draft:
            return {"ok": False, "error": "蓝图草稿不存在或已过期。"}
        if str(expected_revision) != draft["revision"]:
            return {"ok": False, "error": "蓝图草稿 revision 已过期，请重新预览。",
                    "current_revision": draft["revision"]}
        if draft.get("errors"):
            return {"ok": False, "error": "蓝图存在错误，不能提交。", "errors": draft["errors"]}
        target_preset = draft["target_preset"]
        exists = target_preset == "custom" or target_preset in self.window.mode_tasks
        if draft["create_new"] and exists:
            return {"ok": False, "error": f"预设“{target_preset}”已存在，蓝图草稿已失效。"}
        if not draft["create_new"] and not exists:
            return {"ok": False, "error": f"预设“{target_preset}”已不存在。"}
        if self._revision() != draft["base_revision"]:
            return {"ok": False, "error": "工程在蓝图预览后已变化，请重新读取并预览。"}
        if (self._blueprint_digest(target_preset) if exists else None) != \
                draft["base_blueprint_revision"]:
            return {"ok": False, "error": "蓝图或布局在预览后已变化，请重新读取并预览。"}

        old_mode = self._current_preset()
        snapshot = {
            "tasks": copy.deepcopy(TASKS),
            "mode_tasks": copy.deepcopy(self.window.mode_tasks),
            "blueprint_layouts": copy.deepcopy(self.window.blueprint_layouts),
            "blueprint_graphs": copy.deepcopy(self.window.blueprint_graphs),
            "group_metadata": copy.deepcopy(self.window.mode_group_metadata),
            "mode": old_mode,
            "current_index": getattr(self.window, "current_task_index", -1),
        }
        try:
            if target_preset != old_mode:
                try:
                    self.window.save_current_tasks()
                except Exception:
                    pass
            if draft["create_new"]:
                self.window.mode_tasks[target_preset] = []
                self.window.deleted_preset_names.discard(target_preset)
            if target_preset != "custom":
                self.window._refresh_mode_combo(target_preset)
            if target_preset != old_mode:
                self.window.mode_combo.blockSignals(True)
                self.window.mode_combo.setCurrentText(target_preset)
                self.window.mode_combo.blockSignals(False)
                self.window.on_mode_selected(target_preset)
            self.window.save_blueprint_state(
                target_preset, copy.deepcopy(draft["tasks"]),
                copy.deepcopy(draft["layout"]), copy.deepcopy(draft["group_metadata"]))
            self.window.current_task_index = 0 if draft["tasks"] else -1
            if self.window.current_task_index >= 0:
                try:
                    self.window.select_task_index(0)
                except Exception:
                    pass
            result = {
                "ok": True,
                "preset": target_preset,
                "node_count": len(draft["tasks"]),
                "connection_count": len(draft["connections"]),
                "warnings": copy.deepcopy(draft["warnings"]),
                "risks": copy.deepcopy(draft["risks"]),
                "revision": self._revision(),
                "blueprint_revision": self._blueprint_digest(target_preset),
                "request_id": request_id,
            }
            self.blueprint_requests[request_id] = copy.deepcopy(result)
            self.blueprint_drafts.pop(draft_id, None)
            return result
        except Exception as exc:
            try:
                self.window.mode_tasks.clear()
                self.window.mode_tasks.update(copy.deepcopy(snapshot["mode_tasks"]))
                self.window.blueprint_layouts.clear()
                self.window.blueprint_layouts.update(copy.deepcopy(snapshot["blueprint_layouts"]))
                self.window.blueprint_graphs.clear()
                self.window.blueprint_graphs.update(copy.deepcopy(snapshot["blueprint_graphs"]))
                self.window.mode_group_metadata.clear()
                self.window.mode_group_metadata.update(copy.deepcopy(snapshot["group_metadata"]))
                TASKS[:] = copy.deepcopy(snapshot["tasks"])
                self.window.mode_combo.blockSignals(True)
                self.window.mode_combo.clear()
                self.window.mode_combo.addItems(["custom"] + sorted(
                    name for name in self.window.mode_tasks if name != "custom"))
                self.window.mode_combo.setCurrentText(snapshot["mode"])
                self.window.mode_combo.blockSignals(False)
                self.window.current_task_index = snapshot["current_index"]
                try:
                    self.window.refresh_task_list()
                except Exception:
                    pass
            except Exception:
                pass
            return {"ok": False, "error": f"蓝图提交失败，已回滚内存状态：{exc}",
                    "recoverable": True}

    # ------------------------------------------------------------------
    # Preset lifecycle helpers
    # ------------------------------------------------------------------
    def _valid_preset_name(self, name, allow_custom=False):
        name = str(name or "").strip()
        if not name:
            return None, "预设名不能为空。"
        if name.startswith("__"):
            return None, "预设名不能以双下划线开头。"
        if name == "custom" and not allow_custom:
            return None, "custom 是内置预设，不能作为新名称。"
        return name, None

    def _persist_blueprint_files(self):
        try:
            save_blueprint_layouts(self.window.blueprint_layouts)
            save_blueprint_graphs(self.window.blueprint_graphs)
        except Exception:
            pass

    def select_preset(self, name):
        name = str(name or "").strip()
        if name != "custom" and name not in self.window.mode_tasks:
            return {"ok": False, "error": f"预设不存在：{name}"}
        if self._is_running():
            return {"ok": False, "error": "正在运行脚本，不能切换预设。"}
        if name == self._current_preset():
            return {"ok": True, "selected_preset": name, "revision": self._revision()}
        try:
            self.window.save_current_tasks()
            self.window._refresh_mode_combo(name)
            self.window.mode_combo.blockSignals(True)
            self.window.mode_combo.setCurrentText(name)
            self.window.mode_combo.blockSignals(False)
            self.window.on_mode_selected(name)
            return {"ok": True, "selected_preset": self._current_preset(),
                    "revision": self._revision()}
        except Exception as exc:
            return {"ok": False, "error": f"切换预设失败：{exc}"}

    def list_templates(self):
        try:
            names = sorted(path.stem for path in Path(paths.ICON_DIR).glob("*.png"))
        except Exception as exc:
            return {"ok": False, "error": f"读取模板目录失败：{exc}"}
        return {"ok": True, "templates": names, "count": len(names)}

    def create_preset(self, name, tasks=None):
        if self._is_running():
            return {"ok": False, "error": "正在运行脚本，不能创建预设。"}
        name, error = self._valid_preset_name(name)
        if error:
            return {"ok": False, "error": error}
        if name in self.window.mode_tasks:
            return {"ok": False, "error": f"预设已存在：{name}"}
        if tasks is not None and not isinstance(tasks, list):
            return {"ok": False, "error": "tasks 必须是数组或省略。"}
        try:
            self.window.save_current_tasks()
            self.window.mode_tasks[name] = copy.deepcopy(tasks or [])
            self.window.deleted_preset_names.discard(name)
            self.window.blueprint_layouts.pop(name, None)
            self.window.blueprint_graphs.pop(name, None)
            self.window._refresh_mode_combo(name)
            self.window.mode_combo.blockSignals(True)
            self.window.mode_combo.setCurrentText(name)
            self.window.mode_combo.blockSignals(False)
            self.window.on_mode_selected(name)
            self.window._save_presets()
            return {"ok": True, "preset": name, "selected_preset": self._current_preset(),
                    "step_count": len(self.window.mode_tasks[name])}
        except Exception as exc:
            return {"ok": False, "error": f"创建预设失败：{exc}"}

    def rename_preset(self, old_name, new_name):
        if self._is_running():
            return {"ok": False, "error": "正在运行脚本，不能重命名预设。"}
        old_name = str(old_name or "").strip()
        new_name, error = self._valid_preset_name(new_name)
        if error:
            return {"ok": False, "error": error}
        if old_name == "custom":
            return {"ok": False, "error": "custom 不能重命名。"}
        if old_name not in self.window.mode_tasks:
            return {"ok": False, "error": f"预设不存在：{old_name}"}
        if new_name in self.window.mode_tasks:
            return {"ok": False, "error": f"新名称已存在：{new_name}"}
        try:
            current = self._current_preset()
            self.window.save_current_tasks()
            self.window.mode_tasks[new_name] = self.window.mode_tasks.pop(old_name)
            self.window.mode_group_metadata[new_name] = self.window.mode_group_metadata.pop(old_name, {})
            self.window.mode_fallback_steps[new_name] = self.window.mode_fallback_steps.pop(old_name, [])
            if old_name in self.window.blueprint_layouts:
                self.window.blueprint_layouts[new_name] = self.window.blueprint_layouts.pop(old_name)
            if old_name in self.window.blueprint_graphs:
                self.window.blueprint_graphs[new_name] = self.window.blueprint_graphs.pop(old_name)
            self.window.deleted_preset_names.discard(new_name)
            self.window.deleted_preset_names.add(old_name)
            if current == old_name:
                self.window._refresh_mode_combo(new_name)
                self.window.mode_combo.blockSignals(True)
                self.window.mode_combo.setCurrentText(new_name)
                self.window.mode_combo.blockSignals(False)
                self.window.on_mode_selected(new_name)
            else:
                self.window._refresh_mode_combo(current)
            self.window._save_presets()
            self._persist_blueprint_files()
            return {"ok": True, "old_name": old_name, "new_name": new_name,
                    "selected_preset": self._current_preset()}
        except Exception as exc:
            return {"ok": False, "error": f"重命名预设失败：{exc}"}

    def duplicate_preset(self, source_name, target_name):
        if self._is_running():
            return {"ok": False, "error": "正在运行脚本，不能复制预设。"}
        source_name = str(source_name or "").strip()
        target_name, error = self._valid_preset_name(target_name)
        if error:
            return {"ok": False, "error": error}
        if source_name != "custom" and source_name not in self.window.mode_tasks:
            return {"ok": False, "error": f"源预设不存在：{source_name}"}
        if target_name in self.window.mode_tasks:
            return {"ok": False, "error": f"目标预设已存在：{target_name}"}
        try:
            self.window.mode_tasks[target_name] = copy.deepcopy(
                self._tasks_for_preset(source_name))
            self.window.mode_group_metadata[target_name] = copy.deepcopy(
                self.window.mode_group_metadata.get(source_name, {}))
            self.window.mode_fallback_steps[target_name] = copy.deepcopy(
                self.window.mode_fallback_steps.get(source_name, []))
            if source_name in self.window.blueprint_layouts:
                self.window.blueprint_layouts[target_name] = copy.deepcopy(
                    self.window.blueprint_layouts[source_name])
            if source_name in self.window.blueprint_graphs:
                self.window.blueprint_graphs[target_name] = copy.deepcopy(
                    self.window.blueprint_graphs[source_name])
            self.window.deleted_preset_names.discard(target_name)
            self.window._refresh_mode_combo(self._current_preset())
            self.window._save_presets()
            self._persist_blueprint_files()
            return {"ok": True, "source_name": source_name, "target_name": target_name,
                    "step_count": len(self.window.mode_tasks[target_name])}
        except Exception as exc:
            return {"ok": False, "error": f"复制预设失败：{exc}"}

    def delete_preset(self, name):
        if self._is_running():
            return {"ok": False, "error": "正在运行脚本，不能删除预设。"}
        name = str(name or "").strip()
        if name == "custom":
            return {"ok": False, "error": "custom 是内置预设，不能删除。"}
        if name not in self.window.mode_tasks:
            return {"ok": False, "error": f"预设不存在：{name}"}
        try:
            current = self._current_preset()
            if current == name:
                self.window._refresh_mode_combo("custom")
                self.window.mode_combo.blockSignals(True)
                self.window.mode_combo.setCurrentText("custom")
                self.window.mode_combo.blockSignals(False)
                self.window.on_mode_selected("custom")
            else:
                self.window.save_current_tasks()
            self.window.mode_tasks.pop(name, None)
            self.window.mode_group_metadata.pop(name, None)
            self.window.mode_fallback_steps.pop(name, None)
            self.window.blueprint_layouts.pop(name, None)
            self.window.blueprint_graphs.pop(name, None)
            self.window.deleted_preset_names.add(name)
            self.window._refresh_mode_combo(self._current_preset())
            self.window._save_presets()
            self._persist_blueprint_files()
            return {"ok": True, "deleted": name, "selected_preset": self._current_preset()}
        except Exception as exc:
            return {"ok": False, "error": f"删除预设失败：{exc}"}

    # ------------------------------------------------------------------
    # Scoped game input tools (explicit target window only)
    # ------------------------------------------------------------------
    def _input_target(self, window_id):
        window = self._find_window(window_id)
        if window is None:
            return None, None, "目标窗口不存在或已关闭。"
        title = str(getattr(window, "title", "") or "").strip()
        hwnd = getattr(window, "_hWnd", None)
        if not title or hwnd is None:
            return None, None, "目标窗口没有可用句柄或标题。"
        if not bool(getattr(window, "visible", True)):
            return None, None, "目标窗口不可见。"
        try:
            import ctypes
            user32 = ctypes.windll.user32
            user32.ShowWindow(int(hwnd), 5)
            user32.SetForegroundWindow(int(hwnd))
            time.sleep(0.15)
            foreground = int(user32.GetForegroundWindow())
            if foreground != int(hwnd):
                length = user32.GetWindowTextLengthW(foreground)
                buffer = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(foreground, buffer, length + 1)
                if title.casefold() not in buffer.value.casefold():
                    return None, None, "目标窗口未能成为前台窗口，已取消输入。"
        except Exception:
            pass
        rect = {
            "left": int(window.left), "top": int(window.top),
            "width": max(1, int(window.width)), "height": max(1, int(window.height)),
        }
        return window, rect, None

    @staticmethod
    def _input_xy(rect, x, y):
        try:
            x, y = int(x), int(y)
        except (TypeError, ValueError):
            return None
        if not (0 <= x < rect["width"] and 0 <= y < rect["height"]):
            return None
        return rect["left"] + x, rect["top"] + y

    def _input_recording_hint(self, window_id, kind, x, y, x2=None, y2=None,
                              key="", intent=""):
        sid = self.current_recording
        session = self.sessions.get(sid) if sid else None
        if not session or not session["recorder"].running or \
                str(session.get("window_id")) != str(window_id):
            return None, None
        prepared = self.prepare_action(sid, kind, x, y, x2, y2, key, intent)
        if prepared.get("ok"):
            return sid, prepared.get("action_id")
        return sid, None

    def _input_recording_finish(self, sid, action_id, x=None, y=None, x2=None, y2=None,
                                key="", result=""):
        if sid and action_id:
            return self.finish_action(action_id, x, y, x2, y2, key, result)
        return None

    def click(self, window_id, x, y, button="left", intent=""):
        window, rect, error = self._input_target(window_id)
        if error:
            return {"ok": False, "error": error}
        screen = self._input_xy(rect, x, y)
        if screen is None:
            return {"ok": False, "error": "点击坐标不在目标窗口范围内。"}
        if button not in ("left", "right", "middle"):
            return {"ok": False, "error": "button 只能是 left/right/middle。"}
        sid, action_id = self._input_recording_hint(
            window_id, "click", int(x), int(y), intent=intent)
        try:
            pyautogui.click(screen[0], screen[1], button=button)
            finish = self._input_recording_finish(
                sid, action_id, x=int(x), y=int(y), result="vf_click 执行")
            return {"ok": True, "window_id": str(window_id), "x": int(x), "y": int(y),
                    "button": button, "screen_position": list(screen),
                    "recording_session": sid, "recorded_action_id": action_id,
                    "record_result": finish}
        except Exception as exc:
            return {"ok": False, "error": f"点击失败：{exc}"}

    def drag(self, window_id, start_x, start_y, end_x, end_y, duration=0.3,
             button="left", intent=""):
        window, rect, error = self._input_target(window_id)
        if error:
            return {"ok": False, "error": error}
        start = self._input_xy(rect, start_x, start_y)
        end = self._input_xy(rect, end_x, end_y)
        if start is None or end is None:
            return {"ok": False, "error": "拖动坐标不在目标窗口范围内。"}
        if button not in ("left", "right", "middle"):
            return {"ok": False, "error": "button 只能是 left/right/middle。"}
        try:
            duration = max(0.0, min(float(duration), 10.0))
        except (TypeError, ValueError):
            duration = 0.3
        sid, action_id = self._input_recording_hint(
            window_id, "drag", int(start_x), int(start_y), int(end_x), int(end_y),
            intent=intent)
        try:
            pyautogui.moveTo(start[0], start[1], duration=0.1)
            pyautogui.mouseDown(button=button)
            pyautogui.moveTo(end[0], end[1], duration=duration)
            pyautogui.mouseUp(button=button)
            finish = self._input_recording_finish(
                sid, action_id, x=int(start_x), y=int(start_y),
                x2=int(end_x), y2=int(end_y), result="vf_drag 执行")
            return {"ok": True, "window_id": str(window_id),
                    "start": [int(start_x), int(start_y)],
                    "end": [int(end_x), int(end_y)], "button": button,
                    "recording_session": sid, "recorded_action_id": action_id,
                    "record_result": finish}
        except Exception as exc:
            return {"ok": False, "error": f"拖动失败：{exc}"}

    def key(self, window_id, key, intent=""):
        window, rect, error = self._input_target(window_id)
        if error:
            return {"ok": False, "error": error}
        key = str(key or "").strip().lower()
        if not key or len(key) > 32 or any(ch not in "abcdefghijklmnopqrstuvwxyz0123456789_+"
                                           for ch in key):
            return {"ok": False, "error": "key 只接受 pyautogui 按键名，例如 enter、esc、a 或 ctrl+c。"}
        sid, action_id = self._input_recording_hint(
            window_id, "key", 0, 0, key=key, intent=intent)
        try:
            parts = [part for part in key.split("+") if part]
            if len(parts) > 1:
                pyautogui.hotkey(*parts)
            else:
                pyautogui.press(parts[0] if parts else key)
            finish = self._input_recording_finish(
                sid, action_id, key=key, x=0, y=0, result="vf_key 执行")
            return {"ok": True, "window_id": str(window_id), "key": key,
                    "recording_session": sid, "recorded_action_id": action_id,
                    "record_result": finish}
        except Exception as exc:
            return {"ok": False, "error": f"按键失败：{exc}"}

    def move_mouse(self, window_id, x, y, duration=0.15):
        window, rect, error = self._input_target(window_id)
        if error:
            return {"ok": False, "error": error}
        screen = self._input_xy(rect, x, y)
        if screen is None:
            return {"ok": False, "error": "鼠标坐标不在目标窗口范围内。"}
        try:
            duration = max(0.0, min(float(duration), 10.0))
            pyautogui.moveTo(screen[0], screen[1], duration=duration)
            return {"ok": True, "window_id": str(window_id), "x": int(x), "y": int(y)}
        except Exception as exc:
            return {"ok": False, "error": f"鼠标移动失败：{exc}"}

    def get_repair_context(self, preset=None):
        if (self.last_repair_context and
                self.last_repair_context.get("run_id") == self._current_run_id() and
                (preset is None or self.last_repair_context.get("preset") == str(preset))):
            return copy.deepcopy(self.last_repair_context)
        scene = self.get_scene()
        blueprint = self.get_blueprint(preset or scene.get("preset"))
        if not blueprint.get("ok"):
            return blueprint
        result = {
            "ok": True,
            "preset": blueprint["preset"],
            "run_id": scene.get("run_id"),
            "running": scene.get("running"),
            "paused": scene.get("paused"),
            "current_step": scene.get("current_step"),
            "execution_states": scene.get("execution_states", {}),
            "failed_steps": scene.get("failed_steps", []),
            "failure_link": scene.get("failure_link", ""),
            "log_tail": scene.get("log_tail", ""),
            "tasks": blueprint["tasks"],
            "connections": blueprint["connections"],
            "layout": blueprint["layout"],
            "group_metadata": blueprint["group_metadata"],
            "revision": blueprint["revision"],
            "blueprint_revision": blueprint["blueprint_revision"],
            "repair_hint": "先分析 failed_steps 和场景截图；修改 tasks/connections 后调用 "
                           "vf_preview_blueprint 重新预览，用户确认后再提交；不要自动重试消耗。",
        }
        if scene.get("data_base64"):
            result["data_base64"] = scene["data_base64"]
            result["mime"] = scene.get("mime", "image/png")
            result["target"] = scene.get("target")
            result["width"] = scene.get("width")
            result["height"] = scene.get("height")
        if scene.get("screenshot_error"):
            result["screenshot_error"] = scene["screenshot_error"]
        return result

    def wait_run(self, timeout_ms=30000):
        try:
            timeout_ms = max(0, min(int(timeout_ms), 115000))
        except (TypeError, ValueError):
            timeout_ms = 30000
        deadline = time.monotonic() + timeout_ms / 1000.0
        while self._is_running() and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(0.05)
        result = self.status()
        result["timed_out"] = bool(self._is_running())
        if not result["running"] and result.get("needs_repair"):
            # Capture immediately, before the user/AI can change the game scene.
            context = self.get_repair_context()
            self.last_repair_context = copy.deepcopy(context)
            result["repair_context_ready"] = True
            result["repair_hint"] = context.get("repair_hint", "")
        return result
