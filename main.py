# 自动化执行引擎：负责模板识别后的步骤执行、等待、跳转和运行控制。
# 注意：本模块是 GUI 无关的执行引擎，不在导入期依赖任何 GUI 工具包。
#       tkinter 只在 show_complete_message() 内部按需延迟导入，用于无 GUI 调用方的兜底提示。
import time
import uuid

import numpy as np

import difflib
import re

import config
import ocr
import recognition_debug
from config import ICON_DIR, THRESHOLD, DEFAULT_TIMEOUT, DEFAULT_POLL_INTERVAL, DEFAULT_RETRY_INTERVAL, USE_MULTI_SCALE, SCALE_RANGE, SCALE_STEP
from core.screen import capture_screen, to_global_position, get_window_rect
from core.template_match import (StopExecution, load_templates, match_all_templates,
                                prune_invalid_last_hits)
from core.input import click_position, click_global_position, click_button_position, drag_position, key_down, key_up
from tasks import TASKS
from nodes import NodeGraph, TaskNode, detour_active


templates = load_templates(ICON_DIR)
_active_pause_flag = None
_single_step_active = False


def _safe_float(value, fallback):
    """把任务里的数值字段安全转成 float；None/空串/坏值走默认值。"""
    if value is None or value == "":
        value = fallback
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(fallback)


def _safe_int(value, fallback):
    if value is None or value == "":
        value = fallback
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return int(fallback)


def _task_float(task, key, fallback):
    return _safe_float(task.get(key) if isinstance(task, dict) else None, fallback)


def _task_int(task, key, fallback):
    return _safe_int(task.get(key) if isinstance(task, dict) else None, fallback)


def _step_float(step, key, fallback):
    return _safe_float(step.get(key) if isinstance(step, dict) else None, fallback)


def get_task_threshold(task=None):
    """读取步骤匹配阈值；未设置时使用 config.py 中的全局默认值。"""
    value = task.get("threshold") if isinstance(task, dict) else None
    try:
        return float(config.THRESHOLD if value in (None, "") else value)
    except (TypeError, ValueError):
        return float(config.THRESHOLD)


def interruptible_sleep(duration, stop_flag=None):
    """等待指定时长，并在收到停止信号时立即返回是否已停止。"""
    duration = max(0.0, _safe_float(duration, 0.0))
    if stop_flag is None:
        time.sleep(duration)
        return False
    deadline = time.monotonic() + duration
    while True:
        if stop_flag.is_set():
            return True
        pause_flag = _active_pause_flag
        if pause_flag is not None and pause_flag.is_set() and not _single_step_active:
            stop_flag.wait(0.1)
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        if stop_flag.wait(min(remaining, 0.1)):
            return True


def reload_templates():
    """重新加载图标目录中的模板，使新绑定的截图立即可用于识别。

    图片内容变了（签名不同）或模板被删除时，清掉对应的「上次命中点」，
    避免用旧图片的位置去优先搜索。
    """
    global templates
    templates = load_templates(ICON_DIR)
    try:
        prune_invalid_last_hits(templates)
    except Exception:
        pass
    return templates


def normalize_template_names(value):
    """把单个模板或逗号分隔的模板列表统一转换为列表。"""
    if value is None:
        return []
    if isinstance(value, str):
        return [item.strip() for item in value.replace("，", ",").split(",") if item.strip()]
    if isinstance(value, (list, tuple, set)):
        out = []
        for item in value:
            out.extend(normalize_template_names(item))
        return out
    return [str(value).strip()]


def get_task_timeout(task, fallback=DEFAULT_TIMEOUT):
    """读取步骤超时，兼容旧配置中的 wait_timeout。"""
    value = task.get("timeout") if isinstance(task, dict) else None
    if value in (None, ""):
        value = task.get("wait_timeout", fallback) if isinstance(task, dict) else fallback
    return _safe_float(value, fallback)


def find_first_match(results, template_names):
    """在多个候选模板中，返回置信度最高的命中。"""
    best_name = None
    best_center = None
    best_conf = -1.0
    for template_name in template_names:
        center, conf = results.get(template_name, (None, -1.0))
        if center is not None and conf > best_conf:
            best_name = template_name
            best_center = center
            best_conf = conf
    return best_name, best_center, best_conf


def find_leftmost_match(results, template_names):
    """在多个候选模板中，返回最左侧的命中；同一横坐标优先置信度高者。

    （保留此函数以兼容既有调用点与测试，语义等于 `match_strategy="leftmost"`。）
    """
    return find_match_by_strategy(results, template_names, "leftmost")


# ---- 多模板候选时的选择策略 ----
#
# 步骤字段 `match_strategy`，取值见下表；**未设置时默认"置信度最高"**。
# 兼容：旧的 `advanced` 步骤没有这个字段，其历史语义正是"选屏幕最左的那张"，
# 因此在迁移数据之前，未带字段的 advanced 仍按最左处理。
INSTANCE_STRATEGIES = {"instance_left": "leftmost", "instance_right": "rightmost",
                       "instance_top": "topmost", "instance_bottom": "bottommost"}
MATCH_STRATEGIES = (
    ("confidence", "选置信度最高的那张"),
    ("leftmost", "选屏幕最左的那张"),
    ("rightmost", "选屏幕最右的那张"),
    ("topmost", "选屏幕最上的那张"),
    ("bottommost", "选屏幕最下的那张"),
    ("instance_left", "含同图多目标 · 最左"),
    ("instance_right", "含同图多目标 · 最右"),
    ("instance_top", "含同图多目标 · 最上"),
    ("instance_bottom", "含同图多目标 · 最下"),
)
DEFAULT_MATCH_STRATEGY = "confidence"
_MATCH_STRATEGY_KEYS = {key for key, _label in MATCH_STRATEGIES}


def get_task_match_strategy(task=None):
    """读取步骤的多模板选择策略；未设置或取值非法时回退到默认值。"""
    value = task.get("match_strategy") if isinstance(task, dict) else None
    if value in _MATCH_STRATEGY_KEYS:
        return value
    if isinstance(task, dict) and task.get("type") == "advanced":
        return "leftmost"
    return DEFAULT_MATCH_STRATEGY


def find_match_by_strategy(results, template_names, strategy=DEFAULT_MATCH_STRATEGY):
    """按策略在多个候选模板里挑一个命中。

    位置类策略（最左/最右/最上/最下）在**同一条轴上并列**时优先置信度更高者，
    与旧 `find_leftmost_match` 的语义一致；置信度策略并列时取更靠左者以保证确定性。
    """
    hits = []
    for template_name in template_names:
        center, conf = results.get(template_name, (None, -1.0))
        if center is not None:
            hits.append((center, conf, template_name))
    if not hits:
        return None, None, -1.0

    strategy = INSTANCE_STRATEGIES.get(strategy, strategy)
    if strategy == "leftmost":
        key = lambda item: (item[0][0], -item[1])
    elif strategy == "rightmost":
        key = lambda item: (-item[0][0], -item[1])
    elif strategy == "topmost":
        key = lambda item: (item[0][1], -item[1])
    elif strategy == "bottommost":
        key = lambda item: (-item[0][1], -item[1])
    else:
        key = lambda item: (-item[1], item[0][0])

    center, conf, best_name = min(hits, key=key)
    return best_name, center, conf


def templates_for_names(template_names):
    """只取出真正需要匹配的模板，避免每轮扫描整个模板库。

    templates 是全局的 {模板名: 图像} 字典。wait_until_* / click_template_name
    这类轮询只需 1 个或几个模板，却曾把整个字典传进 match_all_templates，
    在多尺度下每轮会做「模板总数 × 尺度数」次 matchTemplate。
    不存在的模板名会被忽略（与逐名查找失败的语义一致）。
    """
    names = normalize_template_names(template_names)
    if not names:
        return {}
    return {name: templates[name] for name in names if name in templates}


def wait_until_template_disappears(template_name, timeout=DEFAULT_TIMEOUT, poll_interval=DEFAULT_POLL_INTERVAL, stop_flag=None, threshold=THRESHOLD):
    """等待模板消失。"""
    match_templates = templates_for_names(template_name)
    if not match_templates:
        return True
    start = time.time()
    while True:
        screen_img = capture_screen()
        results = match_all_templates(screen_img, match_templates, threshold, USE_MULTI_SCALE, SCALE_RANGE, SCALE_STEP, stop_flag=stop_flag)
        center, _ = results.get(template_name, (None, -1.0))
        if center is None:
            return True
        if timeout > 0 and (time.time() - start) > timeout:
            return False
        if interruptible_sleep(poll_interval, stop_flag):
            return False


def wait_until_template_appears(template_name, timeout=DEFAULT_TIMEOUT, poll_interval=DEFAULT_POLL_INTERVAL, search_rect=None, stop_flag=None, threshold=THRESHOLD):
    """等待模板出现。"""
    match_templates = templates_for_names(template_name)
    if not match_templates:
        return None, None
    start = time.time()
    while True:
        screen_img = capture_screen()
        results = match_all_templates(screen_img, match_templates, threshold, USE_MULTI_SCALE, SCALE_RANGE, SCALE_STEP, search_rect=search_rect, stop_flag=stop_flag)
        center, conf = results.get(template_name, (None, -1.0))
        if center is not None:
            return center, conf
        if timeout > 0 and (time.time() - start) > timeout:
            return None, None
        if interruptible_sleep(poll_interval, stop_flag):
            return None, None


def wait_until_any_template_appears(template_names, timeout=DEFAULT_TIMEOUT, poll_interval=DEFAULT_POLL_INTERVAL, search_rect=None, stop_flag=None, threshold=THRESHOLD):
    """等待任一模板出现，并返回匹配到的模板名。"""
    template_names = normalize_template_names(template_names)
    if not template_names:
        return None, None, -1.0
    match_templates = templates_for_names(template_names)
    if not match_templates:
        return None, None, -1.0

    start = time.time()
    while True:
        screen_img = capture_screen()
        results = match_all_templates(screen_img, match_templates, threshold, USE_MULTI_SCALE, SCALE_RANGE, SCALE_STEP, search_rect=search_rect, stop_flag=stop_flag)
        name, center, conf = find_first_match(results, template_names)
        if center is not None:
            return name, center, conf
        if timeout > 0 and (time.time() - start) > timeout:
            return None, None, -1.0
        if interruptible_sleep(poll_interval, stop_flag):
            return None, None, -1.0


def wait_for_step_result(task, template_name=None, next_template_names=None, timeout=None, poll_interval=DEFAULT_POLL_INTERVAL, log_callback=None, stop_flag=None):
    """等待点击后的结果：只有在用户配置的 wait_for 条件达成后才继续下一步。固定时间不再作为继续条件。"""
    wait_mode = task.get("wait_for", "time")
    if wait_mode in (None, "", "time"):
        return True

    effective_timeout = get_task_timeout(task) if timeout is None else float(timeout)
    start_time = time.time()
    next_names = normalize_template_names(next_template_names or task.get("next_template") or task.get("next_templates"))
    # 本函数只关心「当前模板是否消失」和「下一模板是否出现」，
    # 因此只匹配这两个集合，而不是整个模板库。
    needed_names = list(next_names)
    if template_name and template_name not in needed_names:
        needed_names.append(template_name)
    match_templates = templates_for_names(needed_names)
    if not match_templates:
        return True
    baseline = capture_screen()
    screen_changed = False

    while True:
        current = capture_screen()
        results = match_all_templates(current, match_templates, get_task_threshold(task), USE_MULTI_SCALE, SCALE_RANGE, SCALE_STEP, search_rect=task.get("next_match_rect") or task.get("next_search_rect"), stop_flag=stop_flag)
        diff = float(np.mean(np.abs(current.astype(np.int16) - baseline.astype(np.int16))))
        if diff > 2.0:
            screen_changed = True

        if wait_mode == "disappear" and template_name:
            center, _ = results.get(template_name, (None, -1.0))
            if center is None:
                return True
        elif wait_mode == "next_appear" and next_names:
            _, next_center, _ = find_first_match(results, next_names)
            if next_center is not None:
                return True
        elif wait_mode == "change_then_appear":
            if screen_changed and next_names:
                _, next_center, _ = find_first_match(results, next_names)
                if next_center is not None:
                    return True
        else:
            if template_name:
                center, _ = results.get(template_name, (None, -1.0))
                if center is None:
                    return True
            if next_names:
                _, next_center, _ = find_first_match(results, next_names)
                if next_center is not None:
                    return True
            if diff > 2.0:
                return True

        if effective_timeout > 0 and time.time() - start_time > effective_timeout:
            log(f"  步骤结果等待超过 {effective_timeout:g} 秒，继续下一步。", log_callback)
            return False

        if interruptible_sleep(poll_interval, stop_flag):
            return False


def show_complete_message():
    """兜底结束提示（仅在调用方未提供 completion_callback / message_callback 时使用）。

    tkinter 在这里延迟导入，使 main.py 在导入期不依赖任何 GUI 工具包。
    推荐 GUI 调用方显式传入回调，自行决定提示方式。
    """
    import tkinter as tk
    from tkinter import messagebox

    root = tk.Tk()
    root.withdraw()
    messagebox.showinfo("脚本执行完成", "所有步骤已完成，脚本已停止运行。")
    root.destroy()


def log(msg, log_callback=None):
    """统一日志输出，支持 GUI 回调。"""
    print(msg)
    if log_callback:
        log_callback(msg)


def execute_stage_farm_task(task, stop_flag=None, log_callback=None):
    """刷活动/主线：识别未完成关卡 -> 点击 -> 退出关卡 -> 继续扫描 -> 若页面全完成则拖动列表继续查找。支持多个候选关卡样式和多个二级界面。"""
    stage_templates = normalize_template_names(task.get("stage_templates") or task.get("template"))
    if not stage_templates:
        raise ValueError("stage_farm 任务必须至少配置一个未完成关卡模板。")
    next_templates = normalize_template_names(task.get("next_templates") or task.get("next_template"))
    direction = _task_int(task, "direction", 1) or 1
    drag_distance = _task_float(task, "drag_distance", 220)
    drag_wait = max(0.0, _task_float(task, "drag_wait", 0.8))
    max_rounds = max(0, _task_int(task, "max_rounds", 12))
    round_count = 0
    current_window = get_window_rect() or {"left": 0, "top": 0, "width": 1920, "height": 1080}
    template_label = ", ".join(stage_templates)

    log(f"\n>>> 高级任务: {task.get('description', template_label)}", log_callback)

    while True:
        if stop_flag is not None and stop_flag.is_set():
            log("用户中止脚本执行。", log_callback)
            return False

        screen_img = capture_screen()
        results = match_task_templates(task, screen_img, stage_templates, stop_flag=stop_flag)
        match_name, center, conf = find_first_match(results, stage_templates)

        if center is not None:
            log(f"  识别到未完成关卡 '{match_name}'，置信度: {conf:.2f}，坐标: {center}", log_callback)
            if task.get("click", True):
                offset = task.get("offset", (0, 0))
                recorded_click = resolve_click_position(task)
                if recorded_click is not None:
                    screen_x, screen_y = recorded_click
                else:
                    screen_x, screen_y = to_global_position(center[0], center[1])
                click_global_position(screen_x, screen_y, offset)
                click_source = "记录点击点" if recorded_click is not None else "识别中心"
                log(f"  已点击{click_source}: ({screen_x + offset[0]}, {screen_y + offset[1]})", log_callback)
            wait_for_step_result(task, template_name=match_name, next_template_names=next_templates, log_callback=log_callback, stop_flag=stop_flag)
            if task.get("wait_for") == "next_appear" and next_templates:
                next_name, next_center, next_conf = wait_until_any_template_appears(
                    next_templates,
                    timeout=get_task_timeout(task, 12),
                    search_rect=task.get("next_match_rect") or task.get("next_search_rect"),
                    stop_flag=stop_flag,
                    threshold=get_task_threshold(task),
                )
                if next_center is not None:
                    log(f"  检测到下一步 UI '{next_name}'，置信度 {next_conf:.2f}，坐标 {next_center}", log_callback)
                    if task.get("next_click", True):
                        next_screen_x, next_screen_y = to_global_position(next_center[0], next_center[1])
                        click_global_position(next_screen_x, next_screen_y, task.get("next_offset", (0, 0)))
                        log(f"  已点击下一步 UI 坐标: ({next_screen_x + task.get('next_offset', (0, 0))[0]}, {next_screen_y + task.get('next_offset', (0, 0))[1]})", log_callback)
            return True

        if round_count >= max_rounds:
            log(f"  已在 {max_rounds} 次拖动后仍未找到任一候选关卡模板 ({template_label})，认为当前列表已扫描完毕。", log_callback)
            return True

        start_x = current_window["left"] + current_window["width"] * 0.5
        start_y = current_window["top"] + current_window["height"] * 0.75
        end_x = start_x + drag_distance * direction
        end_y = start_y
        log(f"  未发现未完成关卡，开始拖动列表方向={direction}，距={drag_distance}，轮次 {round_count + 1}/{max_rounds}", log_callback)
        if not drag_position(start_x, start_y, end_x, end_y, duration=0.25, stop_flag=stop_flag):
            return False
        if interruptible_sleep(drag_wait, stop_flag):
            return False
        round_count += 1
        direction *= -1
        if interruptible_sleep(0.1, stop_flag):
            return False


def resolve_click_position(task, center=None):
    """优先使用识别到的匹配中心，否则回退到任务配置的固定点击坐标。"""
    if center is not None:
        return to_global_position(center[0], center[1])

    click_position = task.get("click_position") or task.get("fallback_position")
    if click_position is not None:
        if isinstance(click_position, dict):
            x = click_position.get("x")
            y = click_position.get("y")
            if x is not None and y is not None:
                return int(x), int(y)
        elif isinstance(click_position, (list, tuple)) and len(click_position) >= 2:
            return int(click_position[0]), int(click_position[1])

    click_x = task.get("click_x")
    click_y = task.get("click_y")
    if click_x is not None and click_y is not None:
        return int(click_x), int(click_y)

    return None


def recorded_to_global_position(task, position):
    """把录制坐标按录制时选中的窗口当前位置转换为屏幕坐标。"""
    x, y = position
    if not task.get("recorded_window_coordinates"):
        return int(x), int(y)
    title = str(task.get("recorded_window_title") or "")
    import pygetwindow as gw
    windows = gw.getWindowsWithTitle(title) if title else []
    if not windows:
        raise RuntimeError(f"录制目标窗口不存在：{title}")
    window = windows[0]
    return int(window.left + x), int(window.top + y)


def resolve_search_rect(task):
    """返回任务的匹配矩形区域（window-local 坐标），如果未配置则返回 None。"""
    rect = task.get("match_rect") or task.get("search_rect")
    if rect is not None:
        if isinstance(rect, dict):
            left = rect.get("left")
            top = rect.get("top")
            right = rect.get("right")
            bottom = rect.get("bottom")
            if all(value is not None for value in (left, top, right, bottom)):
                return (int(left), int(top), int(right), int(bottom))
        elif isinstance(rect, (list, tuple)) and len(rect) >= 4:
            return (int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]))
    return None


def resolve_search_rects(task):
    """返回任务配置的多个匹配矩形，并兼容旧的单矩形配置。"""
    rects = task.get("match_rects")
    if isinstance(rects, list):
        resolved = []
        for rect in rects:
            parsed = resolve_search_rect({"match_rect": rect})
            if parsed is not None:
                resolved.append(parsed)
        if resolved:
            return resolved
    rect = resolve_search_rect(task)
    return [rect] if rect is not None else []


def match_in_expanding_rect(screen_img, match_templates, search_rect, threshold=THRESHOLD, stop_flag=None):
    """先匹配框选区域，未命中时以中心为基准逐次扩大到整张截图。"""
    screen_height, screen_width = screen_img.shape[:2]
    left, top, right, bottom = map(int, search_rect)
    if right < left:
        left, right = right, left
    if bottom < top:
        top, bottom = bottom, top

    center_x = (left + right) / 2.0
    center_y = (top + bottom) / 2.0
    half_width = max(0.5, (right - left) / 2.0)
    half_height = max(0.5, (bottom - top) / 2.0)

    while True:
        if stop_flag is not None and stop_flag.is_set():
            raise StopExecution()
        current_rect = (
            max(0, int(center_x - half_width)),
            max(0, int(center_y - half_height)),
            min(screen_width, int(center_x + half_width)),
            min(screen_height, int(center_y + half_height)),
        )
        results = match_all_templates(
            screen_img,
            match_templates,
            threshold,
            USE_MULTI_SCALE,
            SCALE_RANGE,
            SCALE_STEP,
            search_rect=current_rect,
            stop_flag=stop_flag,
        )
        if any(center is not None for center, _ in results.values()):
            return results

        if current_rect == (0, 0, screen_width, screen_height):
            return results

        half_width = min(screen_width, half_width * 2.0)
        half_height = min(screen_height, half_height * 2.0)


def task_match_region(task):
    """仅当任务配置了识别区域时返回匹配范围。"""
    match_rect = resolve_search_rect(task)
    if match_rect is not None:
        left, top, right, bottom = match_rect
        center = ((left + right) / 2.0, (top + bottom) / 2.0)
        radius = max(1.0, float(max(right - left, bottom - top)) * 0.5)
        return (int(center[0]), int(center[1])), radius

    return None, None


def match_task_templates(task, screen_img, template_names=None, stop_flag=None):
    """仅在配置的识别区域内匹配，否则进行全屏匹配。"""
    names = normalize_template_names(template_names) if template_names is not None else None
    if names:
        match_templates = {name: templates[name] for name in names if name in templates}
    else:
        match_templates = templates

    if not match_templates:
        return {}

    search_rects = resolve_search_rects(task)
    strategy = get_task_match_strategy(task)
    if strategy in INSTANCE_STRATEGIES:
        from core.template_match import match_instances
        return match_instances(screen_img, match_templates, search_rects,
                               get_task_threshold(task), strategy, stop_flag)
    if search_rects:
        # 逐条尝试所有已配置的区域，取每张模板的最高分
        merged_results = {}
        for search_rect in search_rects:
            results = match_all_templates(
                screen_img,
                match_templates,
                get_task_threshold(task),
                USE_MULTI_SCALE,
                SCALE_RANGE,
                SCALE_STEP,
                search_rect=search_rect,
                stop_flag=stop_flag,
                allow_feature_fallback=bool(getattr(config, "FEATURE_FALLBACK", False)),
            )
            for name, result in results.items():
                current = merged_results.get(name)
                if current is None or (result[0] is not None, result[1]) > (
                        current[0] is not None, current[1]):
                    merged_results[name] = result
        # 命中判据必须是"真的有区域给出了位置"，**不能**写成 `if merged_results:`。
        # match_all_templates 对每张模板都会返回一条记录（未命中是 (None, 最高分)），
        # 所以 merged_results 永远非空 —— 用字典本身当判据会让下面的扩容兜底变成
        # 死代码：只要目标不在记录的区域里就永远识别不到。这是 2026-09-28 引入并
        # 修复的回归（见 §8.1 #68），测试之所以没抓到是因为替身未命中时返回 {}，
        # 而真实实现返回 {name: (None, 分数)}。
        if any(center is not None for center, _ in merged_results.values()):
            return merged_results
        # 所有区域都没命中 -> 统一退回"从第 1 个区域起逐次扩大到全屏"
        #
        # 此前只有"恰好 1 个区域"才走这条兜底，配了多个区域就不扩容 —— 于是给一个
        # 步骤多框一段区域，反而会让原本能靠扩容补救的第一步失效，语义前后不一致。
        # 现在两种情况共用同一条兜底：
        #   - 1 个区域时行为与旧版完全一致（match_in_expanding_rect 本身就是
        #     "先试该区域、未命中再以中心逐次扩大"），且命中时还少走一趟扩容循环；
        #   - N 个区域时先逐条尝试（多区域的优势），全都没命中才扩容，代价最多一次。
        return match_in_expanding_rect(screen_img, match_templates, search_rects[0], get_task_threshold(task), stop_flag=stop_flag)

    center, radius = task_match_region(task)
    return match_all_templates(
        screen_img,
        match_templates,
        get_task_threshold(task),
        USE_MULTI_SCALE,
        SCALE_RANGE,
        SCALE_STEP,
        search_center=center,
        search_radius=radius,
        stop_flag=stop_flag,
        allow_feature_fallback=bool(getattr(config, "FEATURE_FALLBACK", False)),
    )


def click_template_name(template_name, offset=(0, 0), timeout=DEFAULT_TIMEOUT, fallback_position=None, log_callback=None, poll_interval=DEFAULT_POLL_INTERVAL, stop_flag=None, threshold=THRESHOLD):
    """持续扫描目标模板；记录点击点只用于点击，四元组参数才用于限制识别区域。"""
    # 全程只关心这一个模板，按名取出即可，不必每轮扫描整个模板库。
    match_templates = templates_for_names([template_name])
    start_time = time.time()
    while True:
        if stop_flag is not None and stop_flag.is_set():
            return False
        if timeout > 0 and (time.time() - start_time) > timeout:
            break
        if not match_templates:
            break

        screen_img = capture_screen()
        if isinstance(fallback_position, (list, tuple)) and len(fallback_position) >= 4:
            results = match_in_expanding_rect(screen_img, match_templates, fallback_position, threshold, stop_flag=stop_flag)
        else:
            results = match_all_templates(screen_img, match_templates, threshold, USE_MULTI_SCALE, SCALE_RANGE, SCALE_STEP, stop_flag=stop_flag)
        center, conf = results.get(template_name, (None, -1.0))
        if center is not None:
            click_target = None
            if isinstance(fallback_position, (list, tuple)) and len(fallback_position) == 2:
                click_target = resolve_click_position({"click_position": fallback_position})
            if click_target is not None:
                screen_x, screen_y = click_target
            else:
                screen_x, screen_y = to_global_position(center[0], center[1])
            click_global_position(screen_x, screen_y, offset)
            click_source = "记录点击点" if click_target is not None else "识别中心"
            log(f"  已点击{click_source} '{template_name}'，置信度 {conf:.2f}，坐标: ({screen_x + offset[0]}, {screen_y + offset[1]})", log_callback)
            return True

        if interruptible_sleep(poll_interval, stop_flag):
            return False

    return False


def execute_keyboard_move_task(task, stop_flag=None, log_callback=None):
    """执行每日 3D 休息室的键盘移动步骤。"""
    move_steps = task.get("move_steps", [])
    delay_before = max(0.0, _task_float(task, "delay_before", 0.0))
    after_wait = max(0.0, _task_float(task, "after_wait", 0.0))
    log(f"\n>>> 3D移动任务: {task.get('description', '移动操作')}", log_callback)

    if not move_steps:
        log("  未配置移动步骤，跳过。", log_callback)
        return True

    if delay_before > 0:
        log(f"  执行前延时 {delay_before} 秒。", log_callback)
        if interruptible_sleep(delay_before, stop_flag):
            return False

    for step in move_steps:
        if stop_flag is not None and stop_flag.is_set():
            log("用户中止脚本执行。", log_callback)
            return False
        key = str(step.get("key", "W")).upper()
        duration = _step_float(step, "duration", 1.0)
        log(f"  按键: {key} 持续 {duration} 秒", log_callback)
        key_down(key)
        if interruptible_sleep(duration, stop_flag):
            key_up(key)
            return False
        key_up(key)

    wait_for_step_result(task, template_name=task.get("template"), next_template_names=task.get("next_template"), log_callback=log_callback, stop_flag=stop_flag)
    if after_wait > 0:
        log(f"  移动完成后等待 {after_wait} 秒。", log_callback)
        if interruptible_sleep(after_wait, stop_flag):
            return False
    return True


def execute_key_press_task(task, stop_flag=None, log_callback=None):
    """执行按键步骤：支持一次执行多次按下，并设置每次之间的间隔。"""
    key = str(task.get("key") or task.get("template") or "E").strip().lower()
    keys = [part.strip() for part in key.split("+") if part.strip()]
    if not keys:
        keys = ["e"]
    hold_time = _task_float(task, "hold_time", 0.1)
    delay_before = max(0.0, _task_float(task, "delay_before", 0.0))
    try:
        press_count = max(1, min(1000, _task_int(task, "press_count", 1)))
    except (TypeError, ValueError):
        press_count = 1
    try:
        press_interval = max(0.0, _task_float(task, "press_interval", 0.0))
    except (TypeError, ValueError):
        press_interval = 0.0
    log(f"\n>>> 按键任务: {task.get('description', f'按键 {key}')}"
        f"（{press_count} 次，间隔 {press_interval:g} 秒）", log_callback)

    if stop_flag is not None and stop_flag.is_set():
        log("用户中止脚本执行。", log_callback)
        return False

    if delay_before > 0:
        log(f"  延时 {delay_before} 秒后按键。", log_callback)
        if interruptible_sleep(delay_before, stop_flag):
            return False
        if stop_flag is not None and stop_flag.is_set():
            log("用户中止脚本执行。", log_callback)
            return False

    for index in range(press_count):
        if stop_flag is not None and stop_flag.is_set():
            log("用户中止脚本执行。", log_callback)
            return False
        pressed=[]
        try:
            for part in keys:
                key_down(part);pressed.append(part)
            if interruptible_sleep(max(0.05, hold_time), stop_flag):
                return False
        finally:
            for part in reversed(pressed):
                key_up(part)
        if index < press_count - 1 and press_interval > 0:
            if interruptible_sleep(press_interval, stop_flag):
                return False
    after_wait = max(0.0, _task_float(task, "after_wait", 0.2))
    if after_wait > 0:
        log(f"  按键完成后等待 {after_wait} 秒。", log_callback)
        if interruptible_sleep(after_wait, stop_flag):
            return False
    wait_for_step_result(task, template_name=task.get("template"), log_callback=log_callback, stop_flag=stop_flag)
    return True


def execute_drag_task(task, stop_flag=None, log_callback=None):
    """执行拖拽步骤：从起点拖到终点。"""
    start_x = _task_float(task, "start_x", 0)
    start_y = _task_float(task, "start_y", 0)
    end_x = _task_float(task, "end_x", 100)
    end_y = _task_float(task, "end_y", 100)
    duration = _task_float(task, "duration", 0.25)
    if task.get("recorded_window_coordinates"):
        title=str(task.get("recorded_window_title") or "")
        try:
            import pygetwindow as gw
            windows=gw.getWindowsWithTitle(title) if title else []
            if not windows:
                log(f"录制目标窗口不存在：{title}",log_callback)
                return False
            win=windows[0]
            start_x,start_y=start_x+win.left,start_y+win.top
            end_x,end_y=end_x+win.left,end_y+win.top
        except Exception as exc:
            log(f"获取录制目标窗口坐标失败：{exc}",log_callback)
            return False
    log(f"\n>>> 拖曳任务: {task.get('description', '拖拽操作')}", log_callback)

    if stop_flag is not None and stop_flag.is_set():
        log("用户中止脚本执行。", log_callback)
        return False

    if not drag_position(start_x, start_y, end_x, end_y, duration=duration, stop_flag=stop_flag):
        return False
    wait_for_step_result(task, template_name=task.get("template"), next_template_names=task.get("next_template"), log_callback=log_callback, stop_flag=stop_flag)
    after_wait = max(0.0, _task_float(task, "after_wait", 0.0))
    if after_wait > 0:
        log(f"  拖曳完成后等待 {after_wait} 秒。", log_callback)
        if interruptible_sleep(after_wait, stop_flag):
            return False
    return True


def execute_mouse_click_task(task, stop_flag=None, log_callback=None):
    """执行录制生成的坐标点击或仅激活窗口步骤。"""
    if stop_flag is not None and stop_flag.is_set():
        return False
    if task.get("focus_only"):
        title = task.get("recorded_window_title") or getattr(config, "TARGET_WINDOW_TITLE", None)
        if title:
            try:
                import pygetwindow as gw
                wins = gw.getWindowsWithTitle(title)
                if not wins:
                    log(f"目标窗口不存在，无法激活：{title}", log_callback)
                    return False
                win = wins[0]
                if win.isMinimized:
                    win.restore()
                win.activate()
            except Exception as exc:
                log(f"激活目标窗口失败：{exc}", log_callback)
                return False
    else:
        position = task.get("click_position") or task.get("fallback_position")
        if position is None and task.get("click_x") is not None and task.get("click_y") is not None:
            position = (task.get("click_x"), task.get("click_y"))
        if position is None:
            raise ValueError("坐标点击步骤缺少 click_x/click_y。")
        if isinstance(position, dict):
            position = (position.get("x"), position.get("y"))
        if position[0] is None or position[1] is None:
            raise ValueError("坐标点击步骤的坐标无效。")
        try:
            if "recorded_window_coordinates" in task:
                x, y = recorded_to_global_position(task, position)
            else:
                x, y = to_global_position(*position)
        except Exception as exc:
            log(str(exc), log_callback)
            return False
        click_button_position(x, y, task.get("button", "left"))
    after_wait = max(0.0, _task_float(task, "after_wait", 0.0))
    if after_wait and interruptible_sleep(after_wait, stop_flag):
        return False
    return True


def execute_reward_claim_task(task, stop_flag=None, log_callback=None):
    """执行奖励领取类任务：入口 -> 确认领取 -> 返回主菜单。"""
    log(f"\n>>> 奖励领取任务: {task.get('description', '领取奖励')}", log_callback)

    entry_template = task.get("template")
    confirm_template = task.get("reward_confirm_template")
    back_template = task.get("back_to_menu_template")
    fallback_position = resolve_search_rect(task) or resolve_click_position(task)

    if entry_template:
        if not click_template_name(entry_template, offset=task.get("offset", (0, 0)), timeout=get_task_timeout(task, 5), fallback_position=fallback_position, log_callback=log_callback, stop_flag=stop_flag, threshold=get_task_threshold(task)):
            if task.get("required", True):
                raise RuntimeError(f"奖励入口模板 '{entry_template}' 未出现，脚本停止。")
            return False
        wait_for_step_result(task, template_name=entry_template, log_callback=log_callback, stop_flag=stop_flag)

    if confirm_template:
        if not click_template_name(confirm_template, offset=(0, 0), timeout=get_task_timeout(task, 5), fallback_position=resolve_search_rect(task) or resolve_click_position({**task, "click_position": task.get("confirm_click_position") or task.get("click_position")}), log_callback=log_callback, stop_flag=stop_flag, threshold=get_task_threshold(task)):
            if task.get("required", True):
                raise RuntimeError(f"确认奖励模板 '{confirm_template}' 未出现，脚本停止。")
            return False
        wait_for_step_result(task, template_name=confirm_template, log_callback=log_callback, stop_flag=stop_flag)

    if back_template:
        if not click_template_name(back_template, offset=(0, 0), timeout=get_task_timeout(task, 5), fallback_position=resolve_search_rect(task) or resolve_click_position({**task, "click_position": task.get("back_click_position") or task.get("click_position")}), log_callback=log_callback, stop_flag=stop_flag, threshold=get_task_threshold(task)):
            if task.get("required", True):
                raise RuntimeError(f"返回主菜单模板 '{back_template}' 未出现，脚本停止。")
            return False
        wait_for_step_result(task, template_name=back_template, log_callback=log_callback, stop_flag=stop_flag)

    return True


def execute_event_entry_task(task, stop_flag=None, log_callback=None):
    """活动入口任务：识别并点击活动入口，并等待画面状态或新识别结果。"""
    tpl_name = task.get("template")
    if not tpl_name:
        return True
    clicked = click_template_name(tpl_name, offset=task.get("offset", (0, 0)), timeout=get_task_timeout(task, 8), fallback_position=resolve_search_rect(task) or resolve_click_position(task), log_callback=log_callback, stop_flag=stop_flag, threshold=get_task_threshold(task))
    if clicked:
        wait_for_step_result(task, template_name=tpl_name, next_template_names=task.get("next_template"), log_callback=log_callback, stop_flag=stop_flag)
    return clicked


def execute_click_until_gone_task(task, stop_flag=None, log_callback=None):
    """目标图片未出现时反复点击，识别到目标图片后停止。"""
    template_names = normalize_template_names(task.get("templates") or task.get("template"))
    stop_on_change = bool(task.get("stop_on_change", False))
    if not template_names and not stop_on_change:
        raise ValueError("持续点击步骤必须配置绑定图片。")

    click_interval = max(0.01, _task_float(task, "click_interval", 0.5))
    stop_delay = max(0.0, _task_float(task, "stop_delay", 0.0))
    timeout = get_task_timeout(task, DEFAULT_TIMEOUT)
    baseline_screen = capture_screen() if stop_on_change else None
    start_time = time.time()
    next_click_time = None
    template_label = ", ".join(template_names)
    log(f"\n>>> 持续点击任务: {task.get('description', template_label)}", log_callback)

    def continue_clicking_after_success():
        if stop_delay <= 0:
            return True
        click_position = resolve_click_position(task)
        if click_position is None:
            raise ValueError("持续点击步骤必须先记录点击点。")
        log(f"  已识别到目标，继续点击 {stop_delay} 秒后停止。", log_callback)
        stop_at = time.time() + stop_delay
        scheduled_click_time = time.time()
        while time.time() < stop_at:
            if stop_flag is not None and stop_flag.is_set():
                return False
            wait_time = scheduled_click_time - time.time()
            if wait_time > 0 and interruptible_sleep(wait_time, stop_flag):
                return False
            screen_x, screen_y = click_position
            click_global_position(screen_x, screen_y, task.get("offset", (0, 0)))
            log(f"  识别后继续点击记录位置: ({screen_x}, {screen_y})", log_callback)
            scheduled_click_time += click_interval
        return True

    while True:
        if stop_flag is not None and stop_flag.is_set():
            log("用户中止脚本执行。", log_callback)
            return False
        if timeout > 0 and time.time() - start_time > timeout:
            if task.get("continue_after_timeout", False):
                log(f"  持续点击图片 '{template_label}' 超时，按设置继续下一步骤。", log_callback)
                return {"execution_state": "timeout"}
            raise RuntimeError(f"持续点击直到识别图片 '{template_label}' 超时，脚本停止。")

        screen_img = capture_screen()
        if stop_on_change:
            difference = float(np.mean(np.abs(screen_img.astype(np.int16) - baseline_screen.astype(np.int16))))
            if difference > 2.0:
                log("  检测到画面变化，持续点击完成。", log_callback)
                return continue_clicking_after_success()
            center = None
        else:
            results = match_task_templates(task, screen_img, template_names, stop_flag=stop_flag)
            matched_name, center, confidence = find_first_match(results, template_names)
        if center is not None:
            if not continue_clicking_after_success():
                return False
            log(f"  已识别到 '{matched_name}'，持续点击完成。", log_callback)
            return True

        click_position = resolve_click_position(task)
        if click_position is None:
            raise ValueError("持续点击步骤必须先记录点击点。")
        wait_time = (next_click_time - time.time()) if next_click_time is not None else 0.0
        if wait_time > 0 and interruptible_sleep(wait_time, stop_flag):
            return False
        screen_x, screen_y = click_position
        click_started_at = time.time()
        click_global_position(screen_x, screen_y, task.get("offset", (0, 0)))
        next_click_time = click_started_at + click_interval
        log(f"  未识别到 '{template_label}'，点击记录位置: ({screen_x}, {screen_y})", log_callback)

        if stop_on_change:
            after_click_screen = capture_screen()
            difference = float(np.mean(np.abs(after_click_screen.astype(np.int16) - baseline_screen.astype(np.int16))))
            if difference > 2.0:
                log("  检测到点击后的画面变化，持续点击完成。", log_callback)
                return continue_clicking_after_success()

def execute_detour_task(task, stop_flag=None, log_callback=None):
    """执行当前外流程任务的迂回子流程，不允许子步骤再次进入迂回。"""
    detour_steps = task.get("detour_steps") or []
    if not detour_steps:
        return True

    log(f"\n>>> 迂回任务: {task.get('description', '迂回操作')}", log_callback)
    for detour in detour_steps:
        if stop_flag is not None and stop_flag.is_set():
            log("用户中止脚本执行。", log_callback)
            return False
        result = execute_task(detour, stop_flag=stop_flag, log_callback=log_callback, allow_detour=False)
        if result is False:
            return False
    return True


def execute_delay_task(task, stop_flag=None, log_callback=None):
    """执行蓝图中的独立延迟节点。"""
    duration = max(0.0, _task_float(task, "duration", _task_float(task, "after_wait", 1.0)))
    log(f"\n>>> 延迟节点: {duration:g} 秒", log_callback)
    return not interruptible_sleep(duration, stop_flag)


def execute_condition_task(task, stop_flag=None, log_callback=None):
    """执行条件节点：根据多个模板结果执行 AND、OR 或 NOT。"""
    template_names = normalize_template_names(task.get("condition_templates") or task.get("condition_template") or task.get("template"))
    if not template_names:
        raise ValueError("条件节点必须配置 condition_template。")
    screen_img = capture_screen()
    results = match_all_templates(screen_img, templates_for_names(template_names), get_task_threshold(task), USE_MULTI_SCALE, SCALE_RANGE, SCALE_STEP, search_rect=task.get("search_rect"), stop_flag=stop_flag)
    matches = [results.get(name, (None, -1.0))[0] is not None for name in template_names]
    operator = str(task.get("condition_operator", "any" if len(matches) > 1 else "all")).lower()
    if operator == "all":
        matched = all(matches)
    elif operator == "not":
        matched = not any(matches)
    else:
        matched = any(matches)
    if task.get("condition_invert") and operator != "not":
        matched = not matched
    _, _, confidence = find_first_match(results, template_names)
    result_label = "成立" if matched else "不成立"
    log(f"\n>>> 条件节点: {', '.join(template_names)} -> {result_label} (置信度 {confidence:.2f})", log_callback)
    target = task.get("condition_true_jump_to" if matched else "condition_false_jump_to")
    if target is None:
        return True
    return {"next_step": int(target)}


def execute_switch_task(task, stop_flag=None, log_callback=None):
    """执行静态值选择节点，返回匹配 case 或默认出口。"""
    value = str(task.get("switch_value", ""))
    cases = task.get("switch_cases") or {}
    target = cases.get(value, task.get("switch_default_jump_to"))
    log(f"\n>>> Switch 节点: 值={value!r}，出口={target or '默认顺序'}", log_callback)
    if target is None:
        return True
    return {"next_step": int(target)}


def execute_event_task(task, stop_flag=None, log_callback=None):
    """等待事件模板出现后继续蓝图流程。"""
    template_name = str(task.get("event_template") or task.get("template") or "").strip()
    if not template_name:
        raise ValueError("事件节点必须配置 event_template。")
    timeout = max(0.0, _task_float(task, "event_timeout", 30.0))
    log(f"\n>>> 事件节点: 等待 '{template_name}' 出现", log_callback)
    center, confidence = wait_until_template_appears(
        template_name,
        timeout=timeout,
        search_rect=task.get("search_rect"),
        stop_flag=stop_flag,
        threshold=get_task_threshold(task),
    )
    if center is not None:
        log(f"  事件已触发，置信度 {confidence:.2f}。", log_callback)
        return True
    log("  事件等待超时。", log_callback)
    failure_target = task.get("event_timeout_target")
    if failure_target is not None:
        return {"next_step": int(failure_target), "execution_state": "timeout"}
    return {"execution_state": "timeout"}


def _ocr_text_matches(text, pattern, mode="contains", case_sensitive=False):
    """判断一块 OCR 文字是否命中目标。

    支持三种匹配方式（`模式`字段 ocr_match）：
      - contains（默认）：包含即算命中；可用 `|` 分隔多个候选
      - exact：完全相等（忽略首尾空白）；同样支持多候选
      - regex：正则搜索（多候选请自己在正则里用 |）
    """
    text = str(text or "")
    pattern = str(pattern or "")
    if not text or not pattern:
        return False
    if mode == "number":
        return ocr.number_matches(text, pattern)
    haystack = text if case_sensitive else text.casefold()
    if mode == "regex":
        flags = 0 if case_sensitive else re.IGNORECASE
        try:
            return re.search(pattern, text, flags) is not None
        except re.error:
            return False
    candidates = [item.strip() for item in pattern.split("|") if item.strip()]
    if not candidates:
        return False
    if not case_sensitive:
        candidates = [item.casefold() for item in candidates]
    if mode == "exact":
        return haystack.strip() in candidates
    return any(candidate in haystack for candidate in candidates)


def _ocr_fuzzy_matches(text, pattern, mode="contains", case_sensitive=False, ratio=0.86):
    """编辑距离相似度兜底（仅 contains/exact；regex 不做模糊）。"""
    if mode == "regex":
        return False
    text = str(text or "")
    pattern = str(pattern or "")
    if not text or not pattern:
        return False
    haystack = text if case_sensitive else text.casefold()
    candidates = [item.strip() for item in pattern.split("|") if item.strip()]
    if not case_sensitive:
        candidates = [item.casefold() for item in candidates]
    return any(difflib.SequenceMatcher(None, haystack, candidate).ratio() >= ratio
               for candidate in candidates)


def _recognize_text_step(task, screen_img):
    """OCR 版"找目标"：返回 (命中的文字, 中心坐标, 置信度)，未命中返回 (None, None, 0.0)。

    - 有识别区域（match_rects）时只识别区域内部，命中就直接返回（区域越小越快：实测
      520×90 全图约 1.9s，200×60 裁剪约 1.2~1.8s）
    - 多个文字块都命中时取**置信度最高**的那块（与模板匹配的默认策略一致）
    """
    pattern = str(task.get("ocr_text") or "").strip()
    mode = str(task.get("ocr_match") or "contains")
    case_sensitive = bool(task.get("ocr_case_sensitive", False))
    min_confidence = max(0.0, _task_float(task, "ocr_min_confidence", 0.0))
    fuzzy = bool(task.get("ocr_fuzzy", getattr(config, "OCR_FUZZY", True)))
    fuzzy_ratio = float(getattr(config, "OCR_FUZZY_RATIO", 0.86))
    rects = resolve_search_rects(task) or [None]
    fuzzy_best = (None, None, 0.0)
    for rect in rects:
        blocks = (ocr.recognize_numbers(screen_img, rect) if mode == "number"
                  else ocr.recognize(screen_img, rect))
        best = (None, None, 0.0)
        for block in blocks:
            if block.score < min_confidence:
                continue
            if _ocr_text_matches(block.text, pattern, mode, case_sensitive):
                if best[1] is None or block.score > best[2]:
                    best = (block.text, block.center, block.score)
                continue
            if mode != "number" and fuzzy and _ocr_fuzzy_matches(block.text, pattern, mode, case_sensitive, fuzzy_ratio):
                if fuzzy_best[1] is None or block.score > fuzzy_best[2]:
                    fuzzy_best = (block.text, block.center, block.score)
        if best[1] is not None:
            return best
    if fuzzy_best[1] is not None:
        return fuzzy_best
    return (None, None, 0.0)


def execute_task(task, stop_flag=None, log_callback=None, allow_detour=True, fallback_steps=None):
    """执行一个任务：识别 -> 点击 -> 等待状态变化。"""
    task_type = task.get("type", "normal")
    if task_type == "condition":
        return execute_condition_task(task, stop_flag=stop_flag, log_callback=log_callback)
    if task_type == "switch":
        return execute_switch_task(task, stop_flag=stop_flag, log_callback=log_callback)
    if task_type == "event":
        return execute_event_task(task, stop_flag=stop_flag, log_callback=log_callback)
    if task_type == "delay":
        return execute_delay_task(task, stop_flag=stop_flag, log_callback=log_callback)
    if task_type == "keyboard_move":
        return execute_keyboard_move_task(task, stop_flag=stop_flag, log_callback=log_callback)
    if task_type == "key_press":
        return execute_key_press_task(task, stop_flag=stop_flag, log_callback=log_callback)
    if task_type == "drag":
        return execute_drag_task(task, stop_flag=stop_flag, log_callback=log_callback)
    if task_type == "mouse_click":
        return execute_mouse_click_task(task, stop_flag=stop_flag, log_callback=log_callback)
    if task_type == "click_until_gone":
        return execute_click_until_gone_task(task, stop_flag=stop_flag, log_callback=log_callback)

    # 识别方式：默认"模板匹配"；勾了 ocr_enabled 就改用 OCR 文字识别（F12）。
    # 两者共用后面同一套循环，因此重试 / 超时 / 跳转 / 迂回 / 兜底 / 调试面板全部照旧生效。
    use_ocr = bool(task.get("ocr_enabled", False))
    template_names = normalize_template_names(task.get("templates") or task.get("template"))
    if use_ocr:
        ocr_text = str(task.get("ocr_text") or "").strip()
        if not ocr_text:
            raise ValueError("该步骤勾选了「用文字识别」，但没有填写目标文字。")
        if not ocr.available():
            raise RuntimeError(ocr.install_hint())
        tpl_name = ocr_text
    else:
        if not template_names:
            raise ValueError("步骤至少需要配置一张绑定图片。")
        tpl_name = template_names[0]
    timeout = get_task_timeout(task)
    click_requires_match = bool(task.get("click_requires_match", True))
    optional = bool(task.get("optional", not bool(task.get("required", True))))
    description = task.get("description", tpl_name)
    poll_interval = max(0.0, _task_float(task, "poll_interval", DEFAULT_POLL_INTERVAL))
    # 步骤级重试：「连续未识别到」的次数用完后才判定失败（走迂回 / 超时 / 可选跳过）。
    # 默认 0 次 = 不启用，老数据完全走原逻辑；重试只插入等待与再抓一次，
    # **不重置 start_time**，所以总时长仍受 timeout 约束。
    retry_limit = max(0, _task_int(task, "retry_count", 0))
    retry_interval = max(0.0, _task_float(task, "retry_interval", DEFAULT_RETRY_INTERVAL))
    retries_used = 0
    # 全局兜底处理（F7）：识别失败时先尝试一组"通用恢复步骤"（关弹窗 / 点继续 …），
    # 每个步骤执行期间**最多触发一次**，避免"兜底成功→重新识别仍失败→再兜底"的死循环。
    fallbacks = [step for step in (fallback_steps or []) if isinstance(step, dict)]
    fallbacks_used = False

    log(f"\n>>> 任务: {description}", log_callback)
    start_time = time.time()

    fixed_click = resolve_click_position(task)
    if task.get("click", True) and not click_requires_match and fixed_click is not None:
        click_x, click_y = fixed_click
        offset = task.get("offset", (0, 0))
        if task.get("recorded_mouse_button"):
            click_x, click_y = recorded_to_global_position(task, (click_x, click_y))
            click_button_position(click_x + offset[0], click_y + offset[1],
                                  task["recorded_mouse_button"])
        else:
            click_global_position(click_x, click_y, offset)
        log(f"  直接点击记录坐标: ({click_x + offset[0]}, {click_y + offset[1]})", log_callback)
        wait_for_step_result(task, template_name=tpl_name, next_template_names=task.get("next_template"), log_callback=log_callback, stop_flag=stop_flag)
        after_wait = max(0.0, _task_float(task, "after_wait", 0.0))
        if after_wait > 0:
            if interruptible_sleep(after_wait, stop_flag):
                return False
        return True

    confirm_required = max(1, _task_int(
        task, "confirm_frames", getattr(config, "RECOGNITION_CONFIRM_FRAMES", 1)))
    confirm_streak = 0
    confirm_name = None
    confirm_center = None
    while True:
        if stop_flag is not None and stop_flag.is_set():
            log("用户中止脚本执行。", log_callback)
            return False

        screen_img = capture_screen()
        with recognition_debug.measure("OCR" if use_ocr else "模板") as details:
            if use_ocr:
                matched_name, center, conf = _recognize_text_step(task, screen_img)
            else:
                results = match_task_templates(task, screen_img, template_names, stop_flag=stop_flag)
                # 多张候选模板时按步骤自己的策略挑一张（默认"置信度最高"）
                matched_name, center, conf = find_match_by_strategy(
                    results, template_names, get_task_match_strategy(task)
                )
        threshold = (max(0.0, _task_float(task, "ocr_min_confidence", 0.0))
                     if use_ocr else get_task_threshold(task))
        display_name = matched_name or (task.get("ocr_text") if use_ocr else tpl_name)
        if center is not None:
            details["score"] = conf
        elif use_ocr:
            details["reason"] = "没有符合文字规则和置信度要求的文本"
        elif not results:
            details["reason"] = "没有可用模板，请检查绑定和图标文件"
        else:
            display_name, (_, peak) = max(results.items(), key=lambda item: item[1][1])
            if peak <= -1:
                details["reason"] = "无有效得分，请检查区域和模板尺寸"
            else:
                details["score"] = peak
                details["reason"] = ("候选分数低于阈值" if peak < threshold
                                     else "候选未通过最终校验，请检查颜色、位置和缩放")
        if center is None:
            confirm_streak = 0
            confirm_name = None
            confirm_center = None
        # 「识别调试」面板读的就是这里记下的快照（worker 线程写、GUI 线程读）
        recognition_debug.record(
            screen_img,
            template=display_name,
            center=center,
            confidence=conf,
            threshold=threshold,
            details=details,
            task=description,
            hit=center is not None,
            elapsed=time.time() - start_time,
            # 步骤号码（1-based，列表里的位置）；兜底/迂回等流程外步骤可能没有
            step_number=task.get("_outer_step_number"),
        )

        if center is not None:
            if confirm_required > 1:
                same_target = (confirm_name == matched_name and confirm_center is not None
                               and abs(center[0] - confirm_center[0]) <= 30
                               and abs(center[1] - confirm_center[1]) <= 30)
                confirm_streak = confirm_streak + 1 if same_target else 1
                confirm_name = matched_name
                confirm_center = center
                if confirm_streak < confirm_required:
                    log(f"  识别到 '{matched_name}'，等待多帧确认（{confirm_streak}/{confirm_required}）…",
                        log_callback)
                    if interruptible_sleep(0.08, stop_flag):
                        return False
                    continue
            confirm_streak = 0
            confirm_name = None
            confirm_center = None
            tpl_name = matched_name
            log(f"  识别到 '{tpl_name}'，置信度: {conf:.2f}，坐标: {center}", log_callback)
            if task.get("click", True):
                offset = task.get("offset", (0, 0))
                recorded_click = resolve_click_position(task)
                if recorded_click is not None:
                    screen_x, screen_y = recorded_click
                    click_source = "记录点击点"
                else:
                    screen_x, screen_y = to_global_position(center[0], center[1])
                    click_source = "识别中心"
                if task.get("recorded_mouse_button"):
                    click_button_position(screen_x + offset[0], screen_y + offset[1],
                                          task["recorded_mouse_button"])
                else:
                    click_global_position(screen_x, screen_y, offset)
                log(f"  已点击{click_source}: ({screen_x + offset[0]}, {screen_y + offset[1]})", log_callback)

            wait_mode = task.get("wait_for", "time")
            if use_ocr and wait_mode != "time":
                # OCR 步骤没有"等模板出现/消失"的语义：退化为固定等待（原配置保留在数据里，
                # 将来换回模板识别时仍然有效）
                log("  文字识别步骤按固定等待处理（忽略「等待方式」）。", log_callback)
                wait_mode = "time"
            wait_succeeded = True
            if wait_mode == "disappear":
                wait_result = wait_until_template_disappears(tpl_name, timeout=get_task_timeout(task, 12), stop_flag=stop_flag, threshold=get_task_threshold(task))
                wait_succeeded = bool(wait_result)
                if wait_result:
                    log(f"  '{tpl_name}' 已消失，继续下一步。", log_callback)
                else:
                    log(f"  等待 '{tpl_name}' 消失超时，继续下一步。", log_callback)
            elif wait_mode == "next_appear":
                next_tpl = task.get("next_template")
                if not next_tpl:
                    raise ValueError(f"任务 '{tpl_name}' 配置了 wait_for='next_appear'，但未提供 next_template。")
                next_center, next_conf = wait_until_template_appears(
                    next_tpl,
                    timeout=get_task_timeout(task, 12),
                    search_rect=task.get("next_match_rect") or task.get("next_search_rect"),
                    stop_flag=stop_flag,
                    threshold=get_task_threshold(task),
                )
                wait_succeeded = next_center is not None
                if next_center is None:
                    log(f"  等待 '{next_tpl}' 出现超时。", log_callback)
                else:
                    log(f"  检测到下一步 UI '{next_tpl}'，置信度 {next_conf:.2f}，坐标 {next_center}", log_callback)
            elif wait_mode == "change_then_appear":
                next_tpl = task.get("next_template")
                if not next_tpl:
                    raise ValueError(f"任务 '{tpl_name}' 配置了 wait_for='change_then_appear'，但未提供 next_template。")
                wait_succeeded = wait_for_step_result(task, template_name=tpl_name, next_template_names=next_tpl, log_callback=log_callback, stop_flag=stop_flag)
                log(f"  画面变化后检测到目标结果 '{next_tpl}'，继续下一步。", log_callback)
            else:
                wait_succeeded = wait_for_step_result(task, template_name=tpl_name, next_template_names=task.get("next_template"), log_callback=log_callback, stop_flag=stop_flag)

            if not wait_succeeded:
                timeout_target = task.get("wait_timeout_jump_to", task.get("timeout_jump_to"))
                if timeout_target is not None:
                    return {"next_step": int(timeout_target), "execution_state": "timeout"}
                result = {"execution_state": "timeout"}

            after_wait = max(0.0, _task_float(task, "after_wait", 0.0))
            if after_wait > 0:
                log(f"  步骤完成后等待 {after_wait} 秒。", log_callback)
                if interruptible_sleep(after_wait, stop_flag):
                    return False

            success_jump_to = task.get("detour_success_jump_to")
            if success_jump_to is not None:
                log(f"  识别成功，跳转到编号步骤 {int(success_jump_to)}。", log_callback)
                return {"outer_jump_to": int(success_jump_to)}

            return True

        fixed_click = resolve_click_position(task)
        if task.get("click", True) and not click_requires_match and fixed_click is not None:
            click_x, click_y = fixed_click
            offset = task.get("offset", (0, 0))
            click_global_position(click_x, click_y, offset)
            log(f"  未开启识别点击，直接点击记录坐标: ({click_x + offset[0]}, {click_y + offset[1]})", log_callback)
            wait_for_step_result(task, template_name=tpl_name, next_template_names=task.get("next_template"), log_callback=log_callback, stop_flag=stop_flag)
            after_wait = max(0.0, _task_float(task, "after_wait", 0.0))
            if after_wait > 0:
                if interruptible_sleep(after_wait, stop_flag):
                    return False
            return True

        # 重试用完之前不进失败分支：等一会儿再抓一次（日志里能看到第几次重试）。
        # 仍受 timeout 约束：重试只在本次尝试的时间预算内进行，不会让"步骤最多跑多久"
        # 失控（timeout<=0 表示不限制，此时按重试次数兜底）。
        elapsed = time.time() - start_time
        if retries_used < retry_limit and (timeout <= 0 or elapsed <= timeout):
            retries_used += 1
            log(f"  未识别到 '{tpl_name}'，第 {retries_used}/{retry_limit} 次重试"
                f"（{retry_interval:g} 秒后重试）", log_callback)
            if interruptible_sleep(retry_interval, stop_flag):
                return False
            continue

        # 全局兜底处理（F7）：先尝试通用恢复步骤，成功则重新识别本步骤（每个步骤只试一次）
        if fallbacks and not fallbacks_used:
            fallbacks_used = True
            log("  未识别到目标，尝试全局兜底处理……", log_callback)
            handled = False
            for fallback_index, fallback_step in enumerate(fallbacks, start=1):
                if stop_flag is not None and stop_flag.is_set():
                    return False
                fallback_label = (fallback_step.get("description")
                                  or fallback_step.get("template")
                                  or f"第 {fallback_index} 个兜底步骤")
                log(f"  兜底 {fallback_index}/{len(fallbacks)}：{fallback_label}", log_callback)
                try:
                    outcome = execute_task(dict(fallback_step), stop_flag=stop_flag,
                                           log_callback=log_callback, allow_detour=False)
                except Exception as exc:      # 兜底步骤本身出错不应中断主流程
                    log(f"  兜底步骤出错（已跳过）：{exc}", log_callback)
                    continue
                if outcome:
                    handled = True
                    log("  兜底步骤已处理，重新识别当前步骤。", log_callback)
                    break
            if handled:
                retries_used = 0
                start_time = time.time()
                continue

        if allow_detour and detour_active(task):
            log(f"  当前任务未识别到 '{tpl_name}'，执行迂回流程。", log_callback)
            if execute_detour_task(task, stop_flag=stop_flag, log_callback=log_callback):
                jump_target = task.get("detour_jump_to")
                if jump_target is not None:
                    jump_target = int(jump_target)
                    log(f"  迂回步骤已完成，返回外流程并跳转到编号步骤 {jump_target}。", log_callback)
                    return {"outer_jump_to": jump_target}
                return True
            return False

        if timeout > 0 and (time.time() - start_time) > timeout:
            log(f"  超时未检测到 '{tpl_name}'", log_callback)
            if task.get("timeout_jump_to") is not None:
                return {"next_step": int(task["timeout_jump_to"]), "execution_state": "timeout"}
            if optional:
                log(f"  该步骤为可选步骤，跳过。", log_callback)
                return {"execution_state": "timeout"}
            raise RuntimeError(f"必需步骤 '{tpl_name}' 未在超时时间内出现，脚本停止。")

        if interruptible_sleep(poll_interval, stop_flag):
            return False


def run_task_queue(tasks, loop=False, stop_flag=None, log_callback=None, execution_callback=None, execution_result_callback=None, pause_flag=None, single_step_flag=None, start_node_id=None, completion_callback=None, message_callback=None, fallback_steps=None, breakpoint_ids=None):
    """按顺序执行任务列表。

    message_callback: 可选的成功提示回调（无参数）。GUI 调用方应传入它，
                      以便用界面自己的弹窗替代 tkinter 兜底提示。
    """
    global _active_pause_flag, _single_step_active
    _active_pause_flag = pause_flag
    _single_step_active = False
    log("开始执行自动脚本，按 Ctrl+C 手动停止", log_callback)

    try:
        while True:
            if stop_flag is not None and stop_flag.is_set():
                log("脚本已被外部停止。", log_callback)
                return

            index = 0
            jump_chain = []
            flow_chain = []
            for task in tasks:
                task.setdefault("id", str(uuid.uuid4()))
            # 兜底步骤只在"本次运行"内生效；没有配置时保持原样（executor 就是 execute_task）
            if fallback_steps:
                def _executor_with_fallbacks(task, **context):
                    return execute_task(task, fallback_steps=fallback_steps, **context)

                executor = _executor_with_fallbacks
            else:
                executor = execute_task
            graph = NodeGraph(tasks, executor=executor)
            step_number_to_index = {
                _task_int(task, "_outer_step_number", task_index + 1): task_index
                for task_index, task in enumerate(tasks)
            }
            task_id_to_index = graph.id_to_index
            loop_counts = {}
            graph_mode = any(
                task.get("flow_next") is not None or task.get("flow_next_disabled")
                for task in tasks
            )
            if graph_mode:
                entry_index = graph.entry_index()
                if start_node_id is not None:
                    entry_index = graph.resolve_id(start_node_id) if graph.resolve_id(start_node_id) is not None else entry_index
                index = entry_index
                log(f"蓝图执行入口：步骤 {entry_index + 1}", log_callback)
            elif start_node_id is not None:
                index = task_id_to_index.get(str(start_node_id), 0)
                log(f"执行入口：步骤 {index + 1}", log_callback)
            while index < len(tasks):
                if stop_flag is not None and stop_flag.is_set():
                    log("脚本已被外部停止。", log_callback)
                    return
                if pause_flag is not None:
                    while pause_flag.is_set() and not (stop_flag is not None and stop_flag.is_set()):
                        if single_step_flag is not None and single_step_flag.wait(0.1):
                            single_step_flag.clear()
                            _single_step_active = True
                            break
                    if stop_flag is not None and stop_flag.is_set():
                        return

                task = tasks[index]
                task.setdefault("id", str(uuid.uuid4()))
                if breakpoint_ids is not None and str(task.get("id")) in breakpoint_ids:
                    breakpoint_ids.discard(str(task.get("id")))
                    if pause_flag is not None:
                        pause_flag.set()
                        log(f"命中断点：步骤 {index + 1} · "
                            f"{task.get('description', task.get('template', '未命名步骤'))}，已暂停。",
                            log_callback)
                        continue
                if graph_mode:
                    log(f"蓝图节点：步骤 {index + 1} · {task.get('description', task.get('template', '未命名步骤'))}", log_callback)
                if execution_callback:
                    execution_callback(task)
                try:
                    node = TaskNode(task, executor=executor)
                    node_errors = node.validate()
                    if node_errors:
                        raise RuntimeError("；".join(node_errors))
                    if task.get("type") == "loop":
                        loop_key = str(task.get("id", index))
                        current_count = loop_counts.get(loop_key, 0)
                        max_count = max(0, _task_int(task, "loop_count", 1))
                        if current_count < max_count:
                            loop_counts[loop_key] = current_count + 1
                            loop_target = task.get("loop_target")
                            result = {"next_step": int(loop_target)} if loop_target is not None else True
                            log(f"  循环第 {current_count + 1}/{max_count} 次。", log_callback)
                        else:
                            loop_counts[loop_key] = 0
                            exit_target = task.get("loop_exit_target")
                            result = {"next_step": int(exit_target)} if exit_target is not None else True
                            log("  循环次数已完成，离开循环。", log_callback)
                    else:
                        result = node.execute({"stop_flag": stop_flag, "log_callback": log_callback})
                    if _single_step_active:
                        _single_step_active = False
                    execution_state = result.get("execution_state") if isinstance(result, dict) else None
                    if execution_result_callback:
                        execution_result_callback(task, execution_state or "success")
                    if isinstance(result, dict) and ("outer_jump_to" in result or "next_step" in result or "next_node_id" in result):
                        if "next_node_id" in result:
                            target_index = task_id_to_index.get(str(result["next_node_id"]))
                            jump_target = _task_int(tasks[target_index], "_outer_step_number", target_index + 1) if target_index is not None else None
                        else:
                            jump_target = int(result.get("outer_jump_to", result.get("next_step")))
                        current_step_no = _task_int(task, "_outer_step_number", index + 1)
                        target_index = step_number_to_index.get(jump_target)

                        if jump_target == current_step_no:
                            log(f"  跳转目标编号 {jump_target} 与当前步骤相同，忽略，避免无限循环。", log_callback)
                        elif target_index is not None and target_index in jump_chain:
                            log(f"  跳转目标编号 {jump_target} 会形成循环，忽略。", log_callback)
                        elif target_index is not None:
                            jump_chain.append(index)
                            index = target_index
                            flow_chain = []
                            log(f"  跳转到编号步骤 {jump_target}。", log_callback)
                            continue
                        else:
                            log(f"  主流程编号 {jump_target} 不在当前已启用任务中，跳转忽略。", log_callback)
                except StopExecution:
                    log("用户中止脚本执行。", log_callback)
                    return
                except RuntimeError as e:
                    result_state = "timeout" if "超时" in str(e) or "timeout" in str(e).lower() else "failed"
                    if execution_result_callback:
                        execution_result_callback(task, result_state)
                    log(f"错误: {e}", log_callback)
                    if completion_callback:
                        completion_callback("failed")
                    elif message_callback:
                        message_callback()
                    else:
                        show_complete_message()
                    return
                if pause_flag is not None and single_step_flag is not None and pause_flag.is_set():
                    pause_flag.set()
                if task.get("flow_next") is not None or task.get("flow_next_disabled"):
                    flow_target = task.get("flow_next")
                    if flow_target is None and not task.get("flow_next_disabled"):
                        flow_chain = []
                        index += 1
                        continue
                    if flow_target is None:
                        log("  当前步骤未连接下一节点，流程结束。", log_callback)
                        break
                    flow_target_index = task_id_to_index.get(str(flow_target))
                    if flow_target_index is None:
                        log("  蓝图连接目标不存在，流程结束。", log_callback)
                        break
                    if flow_target_index == index or flow_target_index in flow_chain:
                        log("  蓝图连接形成循环，流程结束。", log_callback)
                        break
                    flow_chain.append(index)
                    index = flow_target_index
                    continue
                if graph_mode:
                    flow_chain = []
                    index += 1
                    continue
                flow_chain = []
                jump_chain = []
                index += 1

            log("\n任务队列执行完毕。", log_callback)
            if not loop:
                if completion_callback:
                    completion_callback("completed")
                elif message_callback:
                    message_callback()
                else:
                    show_complete_message()
                return
            log("任务队列将重新开始循环...", log_callback)
            if interruptible_sleep(1, stop_flag):
                return

    except KeyboardInterrupt:
        log("\n用户手动停止脚本。", log_callback)
    finally:
        if _active_pause_flag is pause_flag:
            _active_pause_flag = None
        _single_step_active = False


if __name__ == "__main__":
    from startup_permissions import relaunch_if_needed
    if relaunch_if_needed():
        raise SystemExit(0)
    # 源码直接运行 main.py 时也启用「上次命中点」持久化
    try:
        import paths
        from core.template_match import load_last_hits, prune_invalid_last_hits, set_last_hits_path
        set_last_hits_path(paths.LAST_HITS_FILE)
        load_last_hits()
        prune_invalid_last_hits(templates)
    except Exception:
        pass
    run_task_queue(TASKS, loop=False)
