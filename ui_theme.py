# -*- coding: utf-8 -*-
"""界面主题：浅色（默认）、蓝色、绿色、紫色、深色、跟随系统。

每个主题同时提供 QPalette 与 QSS；浅色/彩色主题共用浅色版式，只替换颜色。
默认浅色，不跟随 Windows 深色，除非用户在「设置」里选择「跟随系统」。
"""
import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette

_IS_DARK = False
_DETECTED = False
_CURRENT_THEME = "light"
_BASE_STYLE = None

THEME_LABELS = {
    "light": "浅色（默认）",
    "blue": "蓝色",
    "green": "绿色",
    "purple": "紫色",
    "dark": "深色",
    "system": "跟随系统",
}
THEME_ORDER = ("light", "blue", "green", "purple", "dark", "system")

# 彩色主题以浅色 QSS 为底，只替换这些颜色
_COLOR_SCHEMES = {
    "blue": {
        "window": "#edf5ff", "text": "#1b2b45", "title": "#0f2a4a",
        "border": "#b8cfe8", "muted": "#7b93ad", "accent": "#1d6fd8",
        "hover": "#e3f0ff", "pressed": "#c7e2ff", "selected": "#d8e9ff",
        "status": "#e7f1fc", "soft": "#dcebfa", "secondary_bg": "#eaf3fd",
        "secondary_text": "#4a5f78", "button_text": "#1b2b45",
    },
    "green": {
        "window": "#eef8f1", "text": "#1d3527", "title": "#14532d",
        "border": "#b9d5c3", "muted": "#7d9b88", "accent": "#15803d",
        "hover": "#e0f5e6", "pressed": "#c6ebd2", "selected": "#d9f2e1",
        "status": "#e5f4ea", "soft": "#dcefe2", "secondary_bg": "#e7f5ec",
        "secondary_text": "#466b52", "button_text": "#1d3527",
    },
    "purple": {
        "window": "#f5f0fd", "text": "#2d2340", "title": "#4c1d95",
        "border": "#d3c2ec", "muted": "#9685ae", "accent": "#7c3aed",
        "hover": "#efe6ff", "pressed": "#e0d2ff", "selected": "#eadcff",
        "status": "#f0e9fb", "soft": "#e8ddf7", "secondary_bg": "#f2ebfc",
        "secondary_text": "#5f4b7a", "button_text": "#2d2340",
    },
}


def theme_choices():
    return [(name, THEME_LABELS[name]) for name in THEME_ORDER]


def current_theme():
    return _CURRENT_THEME


def resolve_theme(name=None):
    """把设置里的主题名解析成实际浅色/彩色/深色主题。"""
    name = str(name or "light").strip().lower()
    if name not in THEME_LABELS:
        name = "light"
    if name == "system":
        return "dark" if detect_windows_dark(_application()) else "light"
    return name


def detect_windows_dark(app=None):
    """读取 Windows「应用模式」：AppsUseLightTheme=0 即深色。"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        return int(value) == 0
    except Exception:
        pass
    try:
        hints = (app or _application()).styleHints()
        return hints.colorScheme() == Qt.ColorScheme.Dark
    except Exception:
        return False


def _application():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance()


def is_dark():
    return bool(_IS_DARK)


def set_dark(value):
    global _IS_DARK, _DETECTED, _CURRENT_THEME
    _IS_DARK = bool(value)
    _DETECTED = True
    # 兼容旧测试/调用：只切换深浅时，当前主题也同步，避免 QSS 仍停在 dark
    _CURRENT_THEME = "dark" if _IS_DARK else "light"


def light_palette():
    """浅色模式使用与 QSS 一致的调色板，避免 Windows 主题给滚动区/面板染上黄灰色。"""
    palette = QPalette()
    colors = {
        QPalette.ColorRole.Window: "#f3f5f8",
        QPalette.ColorRole.WindowText: "#1f2937",
        QPalette.ColorRole.Base: "#ffffff",
        QPalette.ColorRole.AlternateBase: "#f8fafc",
        QPalette.ColorRole.ToolTipBase: "#ffffff",
        QPalette.ColorRole.ToolTipText: "#1f2937",
        QPalette.ColorRole.Text: "#1f2937",
        QPalette.ColorRole.Button: "#ffffff",
        QPalette.ColorRole.ButtonText: "#1e293b",
        QPalette.ColorRole.BrightText: "#dc2626",
        QPalette.ColorRole.Link: "#0284c7",
        QPalette.ColorRole.Highlight: "#0284c7",
        QPalette.ColorRole.HighlightedText: "#ffffff",
        QPalette.ColorRole.PlaceholderText: "#94a3b8",
        QPalette.ColorRole.Light: "#ffffff",
        QPalette.ColorRole.Midlight: "#e2e8f0",
        QPalette.ColorRole.Mid: "#cbd5e1",
        QPalette.ColorRole.Dark: "#94a3b8",
        QPalette.ColorRole.Shadow: "#64748b",
    }
    for role, value in colors.items():
        palette.setColor(role, QColor(value))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text,
                 QPalette.ColorRole.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor("#94a3b8"))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Base, QColor("#e2e8f0"))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Button, QColor("#e2e8f0"))
    return palette


def dark_palette():
    palette = QPalette()
    colors = {
        QPalette.ColorRole.Window: "#1b2028",
        QPalette.ColorRole.WindowText: "#e5e7eb",
        QPalette.ColorRole.Base: "#11151b",
        QPalette.ColorRole.AlternateBase: "#1f2630",
        QPalette.ColorRole.ToolTipBase: "#252b35",
        QPalette.ColorRole.ToolTipText: "#e5e7eb",
        QPalette.ColorRole.Text: "#e5e7eb",
        QPalette.ColorRole.Button: "#252b35",
        QPalette.ColorRole.ButtonText: "#e5e7eb",
        QPalette.ColorRole.BrightText: "#f87171",
        QPalette.ColorRole.Link: "#38bdf8",
        QPalette.ColorRole.Highlight: "#2563eb",
        QPalette.ColorRole.HighlightedText: "#ffffff",
        QPalette.ColorRole.PlaceholderText: "#64748b",
        QPalette.ColorRole.Light: "#4b5563",
        QPalette.ColorRole.Midlight: "#3f4a5a",
        QPalette.ColorRole.Mid: "#334155",
        QPalette.ColorRole.Dark: "#1f2937",
        QPalette.ColorRole.Shadow: "#0b1220",
    }
    for role, value in colors.items():
        palette.setColor(role, QColor(value))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text,
                 QPalette.ColorRole.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor("#64748b"))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Base, QColor("#1f2937"))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Button, QColor("#1f2937"))
    return palette


def scheme_palette(theme):
    """彩色主题的调色板：基于浅色调色板替换窗口/文字/强调色。"""
    palette = light_palette()
    scheme = _COLOR_SCHEMES.get(theme)
    if not scheme:
        return palette
    mapping = {
        QPalette.ColorRole.Window: scheme["window"],
        QPalette.ColorRole.WindowText: scheme["text"],
        QPalette.ColorRole.Base: "#ffffff",
        QPalette.ColorRole.AlternateBase: scheme["hover"],
        QPalette.ColorRole.ToolTipBase: "#ffffff",
        QPalette.ColorRole.ToolTipText: scheme["text"],
        QPalette.ColorRole.Text: scheme["text"],
        QPalette.ColorRole.Button: "#ffffff",
        QPalette.ColorRole.ButtonText: scheme["button_text"],
        QPalette.ColorRole.Link: scheme["accent"],
        QPalette.ColorRole.Highlight: scheme["accent"],
        QPalette.ColorRole.HighlightedText: "#ffffff",
        QPalette.ColorRole.PlaceholderText: scheme["muted"],
        QPalette.ColorRole.Light: "#ffffff",
        QPalette.ColorRole.Midlight: scheme["hover"],
        QPalette.ColorRole.Mid: scheme["border"],
        QPalette.ColorRole.Dark: scheme["muted"],
        QPalette.ColorRole.Shadow: scheme["secondary_text"],
    }
    for role, value in mapping.items():
        palette.setColor(role, QColor(value))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text,
                 QPalette.ColorRole.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(scheme["muted"]))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Base,
                     QColor(scheme["soft"]))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Button,
                     QColor(scheme["soft"]))
    return palette


def apply(app, theme=None):
    """应用主题（在创建窗口前调用）；theme 为空时读 saved_settings.json。"""
    global _BASE_STYLE
    if theme is None:
        try:
            import settings_store
            theme = settings_store.get_theme()
        except Exception:
            theme = "light"
    resolved = resolve_theme(theme)
    dark = resolved == "dark"
    set_dark(dark)
    globals()["_CURRENT_THEME"] = resolved
    if _BASE_STYLE is None:
        try:
            _BASE_STYLE = app.style().name()
        except Exception:
            _BASE_STYLE = None
    try:
        app.styleHints().setColorScheme(
            Qt.ColorScheme.Dark if dark else Qt.ColorScheme.Light)
    except Exception:
        pass
    if dark:
        # Fusion 在深色下比 Windows 原生样式更可控，也避免 QSS 未覆盖的控件发白
        try:
            app.setStyle("Fusion")
        except Exception:
            pass
        app.setPalette(dark_palette())
    else:
        try:
            if _BASE_STYLE:
                app.setStyle(_BASE_STYLE)
        except Exception:
            pass
        app.setPalette(scheme_palette(resolved) if resolved in _COLOR_SCHEMES else light_palette())
    return dark


def apply_title_bar(window):
    """让标题栏跟随当前主题（Windows 深色模式下不再出现深色标题栏配浅色内容）。"""
    try:
        import ctypes
        hwnd = int(window.winId())
        value = ctypes.c_int(1 if is_dark() else 0)
        for attribute in (20, 19):          # DWMWA_USE_IMMERSIVE_DARK_MODE
            result = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd), attribute, ctypes.byref(value), ctypes.sizeof(value))
            if result == 0:
                break
    except Exception:
        pass


LIGHT_STYLESHEET = (
    "QMainWindow { background: #f3f5f8; color: #1f2937; }"
    "QGroupBox { border: 1px solid #cbd5e1; border-radius: 6px; margin-top: 10px; padding: 10px; font-weight: bold; }"
    "QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #334155; }"
    "#titleLabel { color: #0f172a; font-size: 18px; font-weight: bold; }"
    "QPushButton { min-height: 26px; padding: 3px 10px; border: 1px solid #94a3b8; border-radius: 4px; background: #ffffff; color: #1e293b; }"
    "QPushButton:hover { background: #e0f2fe; border-color: #0284c7; }"
    "QPushButton:pressed { background: #bae6fd; }"
    "QPushButton:disabled { color: #94a3b8; background: #e2e8f0; }"
    "QToolButton { min-height: 26px; padding: 3px 10px; border: 1px solid #94a3b8; border-radius: 4px;"
    " background: #ffffff; color: #1e293b; }"
    "QToolButton:hover { background: #e0f2fe; border-color: #0284c7; }"
    "QToolButton:pressed { background: #bae6fd; }"
    "QToolButton:disabled { color: #94a3b8; background: #e2e8f0; }"
    "QToolButton::menu-indicator { width: 0px; }"
    "#secondaryButton { color: #475569; background: #f1f5f9; border-color: #cbd5e1; }"
    "#secondaryButton:hover { background: #e2e8f0; border-color: #94a3b8; }"
    "#statusBar { background: #eef2f7; border-top: 1px solid #cbd5e1; }"
    "#statusLabel { color: #475569; font-weight: bold; padding: 1px 8px; border-radius: 9px; background: #e2e8f0; }"
    "#statusLabel[statusKind=\"running\"] { color: #ffffff; background: #0284c7; }"
    "#statusLabel[statusKind=\"paused\"] { color: #92400e; background: #fef3c7; }"
    "#statusLabel[statusKind=\"error\"] { color: #ffffff; background: #dc2626; }"
    "#statusLabel[statusKind=\"done\"] { color: #ffffff; background: #16a34a; }"
    "#statusLabel[statusKind=\"stopped\"] { color: #475569; background: #e2e8f0; }"
    "#statusInfo { color: #64748b; }"
    "#editorState { color: #475569; font-weight: bold; padding: 1px 10px; border-radius: 9px;"
    " background: #e2e8f0; }"
    "#editorState[stateKind=\"dirty\"] { color: #92400e; background: #fef3c7; }"
    "#editorState[stateKind=\"saved\"] { color: #166534; background: #dcfce7; }"
    "#emptyState { color: #94a3b8; font-size: 13px; padding: 16px; }"
    "#runProgress { min-height: 18px; max-height: 20px; border: 1px solid #cbd5e1; border-radius: 5px;"
    " background: #ffffff; color: #334155; text-align: center; font-weight: bold; }"
    "#runProgress::chunk { background: #0284c7; border-radius: 4px; }"
    "QLineEdit, QPlainTextEdit, QComboBox, QTreeWidget { border: 1px solid #cbd5e1; border-radius: 4px; background: #ffffff; padding: 4px; }"
    "QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QTreeWidget:focus { border-color: #0284c7; }"
    "QTreeWidget { padding: 6px; }"
    "QTreeWidget::item { padding: 4px; }"
    "QTreeWidget::item:selected { background: #dbeafe; color: #0f172a; }"
    "QTreeWidget::indicator { width: 20px; height: 20px; background: transparent; border: none; image: none; }"
    "QSplitter::handle { background: #cbd5e1; }"
)

DARK_STYLESHEET = (
    "QMainWindow { background: #1b2028; color: #e5e7eb; }"
    "QGroupBox { border: 1px solid #3f4a5a; border-radius: 6px; margin-top: 10px; padding: 10px; font-weight: bold; color: #e5e7eb; }"
    "QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; color: #cbd5e1; }"
    "#titleLabel { color: #f8fafc; font-size: 18px; font-weight: bold; }"
    "QPushButton { min-height: 26px; padding: 3px 10px; border: 1px solid #4b5563; border-radius: 4px; background: #252b35; color: #e5e7eb; }"
    "QPushButton:hover { background: #1e3a5f; border-color: #38bdf8; }"
    "QPushButton:pressed { background: #0c4a6e; }"
    "QPushButton:disabled { color: #64748b; background: #1f2937; }"
    "QToolButton { min-height: 26px; padding: 3px 10px; border: 1px solid #4b5563; border-radius: 4px;"
    " background: #252b35; color: #e5e7eb; }"
    "QToolButton:hover { background: #1e3a5f; border-color: #38bdf8; }"
    "QToolButton:pressed { background: #0c4a6e; }"
    "QToolButton:disabled { color: #64748b; background: #1f2937; }"
    "QToolButton::menu-indicator { width: 0px; }"
    "#secondaryButton { color: #cbd5e1; background: #202631; border-color: #3f4a5a; }"
    "#secondaryButton:hover { background: #2b3542; border-color: #64748b; }"
    "#statusBar { background: #11151b; border-top: 1px solid #2b3340; }"
    "#statusLabel { color: #cbd5e1; font-weight: bold; padding: 1px 8px; border-radius: 9px; background: #2b3340; }"
    "#statusLabel[statusKind=\"running\"] { color: #e0f2fe; background: #0c4a6e; }"
    "#statusLabel[statusKind=\"paused\"] { color: #fde68a; background: #78350f; }"
    "#statusLabel[statusKind=\"error\"] { color: #fecaca; background: #7f1d1d; }"
    "#statusLabel[statusKind=\"done\"] { color: #bbf7d0; background: #14532d; }"
    "#statusLabel[statusKind=\"stopped\"] { color: #cbd5e1; background: #2b3340; }"
    "#statusInfo { color: #94a3b8; }"
    "#editorState { color: #cbd5e1; font-weight: bold; padding: 1px 10px; border-radius: 9px;"
    " background: #2b3340; }"
    "#editorState[stateKind=\"dirty\"] { color: #fde68a; background: #78350f; }"
    "#editorState[stateKind=\"saved\"] { color: #bbf7d0; background: #14532d; }"
    "#emptyState { color: #64748b; font-size: 13px; padding: 16px; }"
    "#runProgress { min-height: 18px; max-height: 20px; border: 1px solid #3f4a5a; border-radius: 5px;"
    " background: #111827; color: #e5e7eb; text-align: center; font-weight: bold; }"
    "#runProgress::chunk { background: #38bdf8; border-radius: 4px; }"
    "QLineEdit, QPlainTextEdit, QComboBox, QTreeWidget { border: 1px solid #3f4a5a; border-radius: 4px; background: #11151b; color: #e5e7eb; padding: 4px; }"
    "QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QTreeWidget:focus { border-color: #38bdf8; }"
    "QTreeWidget { padding: 6px; }"
    "QTreeWidget::item { padding: 4px; color: #e5e7eb; }"
    "QTreeWidget::item:selected { background: #1e3a5f; color: #f8fafc; }"
    "QTreeWidget::indicator { width: 20px; height: 20px; background: transparent; border: none; image: none; }"
    "QSplitter::handle { background: #3f4a5a; }"
    "QLabel { color: #e5e7eb; }"
    "QCheckBox { color: #e5e7eb; }"
    "QScrollArea { background: transparent; border: none; }"
)


_LIGHT_RECOLOR_KEYS = {
    "#f3f5f8": "window",
    "#1f2937": "text",
    "#0f172a": "title",
    "#334155": "title",
    "#94a3b8": "muted",
    "#64748b": "muted",
    "#1e293b": "button_text",
    "#0284c7": "accent",
    "#e0f2fe": "hover",
    "#bae6fd": "pressed",
    "#eef2f7": "status",
    "#cbd5e1": "border",
    "#dbeafe": "selected",
    "#e2e8f0": "soft",
    "#f1f5f9": "secondary_bg",
    "#475569": "secondary_text",
}


def colored_stylesheet(theme):
    scheme = _COLOR_SCHEMES.get(theme)
    if not scheme:
        return LIGHT_STYLESHEET
    text = LIGHT_STYLESHEET
    for old, key in _LIGHT_RECOLOR_KEYS.items():
        text = text.replace(old, scheme[key])
    return text


def stylesheet(dark=None, theme=None):
    """兼容旧调用 stylesheet(True/False)；也支持 stylesheet(theme="blue")。"""
    if isinstance(dark, str):
        theme, dark = dark, None
    if theme is None:
        if dark is not None:
            theme = "dark" if dark else "light"
        else:
            theme = _CURRENT_THEME
    theme = resolve_theme(theme)
    if theme == "dark":
        return DARK_STYLESHEET
    return colored_stylesheet(theme) if theme in _COLOR_SCHEMES else LIGHT_STYLESHEET


_EXEC_LIGHT = {
    "running": ("#dbeafe", "", True),
    "success": ("", "#15803d", False),
    "skipped": ("", "#15803d", False),
    "failed": ("#fee2e2", "#b91c1c", False),
    "timeout": ("#fee2e2", "#b91c1c", False),
    "error": ("#fee2e2", "#b91c1c", False),
}
_EXEC_DARK = {
    "running": ("#1e3a5f", "#e0f2fe", True),
    "success": ("", "#86efac", False),
    "skipped": ("", "#86efac", False),
    "failed": ("#7f1d1d", "#fecaca", False),
    "timeout": ("#7f1d1d", "#fecaca", False),
    "error": ("#7f1d1d", "#fecaca", False),
}


def execution_style(kind):
    table = _EXEC_DARK if is_dark() else _EXEC_LIGHT
    return table.get(kind)


def group_background(color_hex):
    """深色模式下把用户选的浅色分组色压暗，保证浅色文字可读。"""
    color = QColor(color_hex)
    if not is_dark() or not color.isValid():
        return color
    base = QColor("#1b2028")
    blend = 0.22
    return QColor(
        int(base.red() * (1 - blend) + color.red() * blend),
        int(base.green() * (1 - blend) + color.green() * blend),
        int(base.blue() * (1 - blend) + color.blue() * blend),
    )
