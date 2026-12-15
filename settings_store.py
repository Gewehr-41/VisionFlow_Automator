# -*- coding: utf-8 -*-
"""用户级设置（持久化在数据目录 saved_settings.json）。

保存「检查更新的代理地址」和「界面风格」（主题默认浅色）。
写入沿用与 saved_presets.json 相同的"同目录临时文件 + os.replace"原子写法。
"""
import json
import os
import tempfile

import paths

SETTINGS_FILE = os.path.join(paths.data_dir(), "saved_settings.json")

DEFAULT_THEME = "light"
THEME_NAMES = ("light", "blue", "green", "purple", "dark", "system")
DEFAULT_STOP_HOTKEY = "ctrl+c"


def load_settings():
    """读取设置；文件不存在/损坏时返回空 dict（不影响启动）。"""
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_settings(data):
    """原子写入设置文件。"""
    directory = os.path.dirname(SETTINGS_FILE) or "."
    os.makedirs(directory, exist_ok=True)
    file_descriptor, temp_path = tempfile.mkstemp(dir=directory, prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(file_descriptor, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(temp_path, SETTINGS_FILE)
    except Exception:
        try:
            if os.path.exists(temp_path):
                os.unlink(temp_path)
        finally:
            raise


def get_update_proxy():
    """返回用户设置的更新代理（已 strip；空串表示自动探测）。"""
    return str(load_settings().get("update_proxy") or "").strip()


def set_update_proxy(value):
    """保存更新代理；空串表示恢复自动探测。"""
    data = load_settings()
    data["update_proxy"] = str(value or "").strip()
    save_settings(data)


def get_theme():
    """界面风格；未设置/损坏时默认浅色。"""
    value = str(load_settings().get("theme") or "").strip().lower()
    return value if value in THEME_NAMES else DEFAULT_THEME


def set_theme(value):
    """保存界面风格（未知值回退浅色）。"""
    name = str(value or "").strip().lower()
    if name not in THEME_NAMES:
        name = DEFAULT_THEME
    data = load_settings()
    data["theme"] = name
    save_settings(data)
    return name


def get_stop_hotkey():
    """脚本运行期间的全局停止热键；默认 Ctrl+C。"""
    value = str(load_settings().get("stop_hotkey") or "").strip().lower()
    return value or DEFAULT_STOP_HOTKEY


def set_stop_hotkey(value):
    """保存停止热键（合法性由设置界面调用 parse_hotkey 校验）。"""
    data = load_settings()
    data["stop_hotkey"] = str(value or "").strip().lower() or DEFAULT_STOP_HOTKEY
    save_settings(data)
    return data["stop_hotkey"]


def get_run_as_admin():
    return load_settings().get("run_as_admin", True) is True


def set_run_as_admin(value):
    data = load_settings()
    data["run_as_admin"] = bool(value)
    save_settings(data)


def get_auto_minimize():
    """执行时是否自动最小化主窗口；默认开。"""
    value = load_settings().get("auto_minimize", True)
    return value if isinstance(value, bool) else True


def set_auto_minimize(value):
    data = load_settings()
    data["auto_minimize"] = bool(value)
    save_settings(data)


def get_check_update_on_start():
    """启动后是否自动检查更新；默认开。"""
    value = load_settings().get("check_update_on_start", True)
    return value if isinstance(value, bool) else True


def set_check_update_on_start(value):
    data = load_settings()
    data["check_update_on_start"] = bool(value)
    save_settings(data)
