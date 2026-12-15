# -*- coding: utf-8 -*-
"""模板匹配工具：读取 PNG 模板并在画面中查找目标。

识别增强（2026-10-28）：
1. 多尺度模板缓存：同一模板的灰度和各缩放版本只计算一次；
2. 上次命中位置优先：先在上次位置附近找，未命中再退回全屏；
3. 透明模板 alpha 掩膜 + 命中后颜色二次校验，减少误匹配；
4. 候选去重 + 确定性选择（不再同分随机），配合执行层的多帧确认；
5. 模板匹配失败时可用 ORB 特征匹配兜底（缩放/分辨率变化）。
"""
from contextlib import contextmanager
import hashlib
import json
import math
import random
from collections import OrderedDict
import threading
import time
from pathlib import Path

import cv2
import numpy as np

import recognition_debug
import config
from config import THRESHOLD, USE_MULTI_SCALE, SCALE_RANGE, SCALE_STEP
from diagnostics import warn


class StopExecution(Exception):
    """模板匹配期间收到停止信号时抛出，用于中止识别/匹配循环。"""


# 缓存：id(模板数组) -> 灰度图 / 缩放版本 / ORB 特征
_miss = threading.local()
_GRAY_CACHE = {}
_SCALED_CACHE = OrderedDict()
_SCALE_LOCK = threading.Lock()
_SCALE_LIMIT = 64 * 1024 * 1024
_scale_bytes = 0


def _scale_size(pair):
    return sum(a.nbytes for a in pair if a is not None)


def _cache_scale(key, pair):
    global _scale_bytes
    size = _scale_size(pair)
    if size > _SCALE_LIMIT:
        return
    with _SCALE_LOCK:
        if key in _SCALED_CACHE:
            return
        while _SCALED_CACHE and _scale_bytes + size > _SCALE_LIMIT:
            _scale_bytes -= _scale_size(_SCALED_CACHE.popitem(last=False)[1])
        _SCALED_CACHE[key] = pair
        _scale_bytes += size


_ORB_CACHE = {}
# 最近一次命中位置：模板名 -> (x, y)。用于「上次位置优先搜索」。
_LAST_HITS = {}
_SEARCH_HINTS = {}  # name -> (signature, height, stable hits, relative scale)
# 每个模板上次命中时对应的图片内容签名；图片换了 -> 签名不同 -> 命中点失效
_LAST_HIT_SIGNATURES = {}
# 模板首次命中时的屏幕高度：用于分辨率归一化（换分辨率时自动缩放）
_LAST_HIT_SCREEN_HEIGHTS = {}
_SIGNATURE_CACHE = {}
# 持久化文件路径（None = 只在内存里，不写盘；GUI/主程序启动时会设置）
_LAST_HITS_PATH = None
_MASK_ALPHA_THRESHOLD = 8


def clear_template_cache():
    """模板重新加载/绑定后清空图像缓存（命中点保留，靠内容签名判断是否失效）。"""
    _miss.entry = None
    _GRAY_CACHE.clear()
    _SEARCH_HINTS.clear()
    global _scale_bytes
    with _SCALE_LOCK:
        _SCALED_CACHE.clear()
        _scale_bytes = 0
    _ORB_CACHE.clear()
    _SIGNATURE_CACHE.clear()


def _template_signature(tpl):
    """模板图片的内容签名（形状 + 像素），用于判断图片是否被换过。"""
    key = (id(tpl), tpl.shape)
    cached = _SIGNATURE_CACHE.get(key)
    if cached is not None:
        return cached
    digest = hashlib.blake2b(digest_size=16)
    digest.update(str(tpl.shape).encode("ascii"))
    digest.update(np.ascontiguousarray(tpl).tobytes())
    value = digest.hexdigest()
    _SIGNATURE_CACHE[key] = value
    return value


def set_last_hits_path(path):
    """设置上次命中点的持久化文件路径；传 None 关闭写盘。"""
    global _LAST_HITS_PATH
    _LAST_HITS_PATH = str(path) if path else None
    return _LAST_HITS_PATH


def clear_last_hits():
    """清空内存中的命中点（不删除文件）。"""
    _miss.entry = None
    _LAST_HITS.clear()
    _SEARCH_HINTS.clear()
    _LAST_HIT_SIGNATURES.clear()
    _LAST_HIT_SCREEN_HEIGHTS.clear()


def save_last_hits():
    """把命中点原子写入 JSON；未配置路径时不做任何事。"""
    if not _LAST_HITS_PATH:
        return False
    payload = {
        "version": 1,
        "hits": {
            name: {"center": [int(center[0]), int(center[1])],
                   "signature": _LAST_HIT_SIGNATURES.get(name, ""),
                   "screen_height": int(_LAST_HIT_SCREEN_HEIGHTS.get(name) or 0)}
            for name, center in _LAST_HITS.items()
            if _LAST_HIT_SIGNATURES.get(name)
        },
    }
    try:
        from tasks import dump_json_atomic
        directory = Path(_LAST_HITS_PATH).parent
        directory.mkdir(parents=True, exist_ok=True)
        dump_json_atomic(str(_LAST_HITS_PATH), payload)
        return True
    except (OSError, ValueError):
        return False


def load_last_hits(path=None):
    """从 JSON 读取命中点；没有签名/格式不对的条目直接丢弃。"""
    if path is not None:
        set_last_hits_path(path)
    clear_last_hits()
    if not _LAST_HITS_PATH:
        return 0
    try:
        data = json.loads(Path(_LAST_HITS_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    if not isinstance(data, dict):
        return 0
    hits = data.get("hits", data)
    if not isinstance(hits, dict):
        return 0
    for name, item in hits.items():
        if not isinstance(item, dict):
            continue
        try:
            center = (int(item["center"][0]), int(item["center"][1]))
        except (KeyError, TypeError, ValueError, IndexError):
            continue
        signature = item.get("signature")
        if not isinstance(signature, str) or not signature:
            continue
        _LAST_HITS[str(name)] = center
        _LAST_HIT_SIGNATURES[str(name)] = signature
        try:
            height = int(item.get("screen_height") or 0)
        except (TypeError, ValueError):
            height = 0
        if height > 0:
            _LAST_HIT_SCREEN_HEIGHTS[str(name)] = height
    return len(_LAST_HITS)


def prune_invalid_last_hits(templates):
    """模板重新加载后调用：模板被删除或图片内容变了 -> 清掉对应命中点。"""
    removed = 0
    for name in list(_LAST_HITS.keys()):
        tpl = templates.get(name)
        if tpl is None or _LAST_HIT_SIGNATURES.get(name) != _template_signature(tpl):
            _LAST_HITS.pop(name, None)
            _LAST_HIT_SIGNATURES.pop(name, None)
            _LAST_HIT_SCREEN_HEIGHTS.pop(name, None)
            removed += 1
    if removed:
        save_last_hits()
    return removed


@contextmanager
def preview_only():
    previous = getattr(_miss, "preview", False)
    _miss.preview = True
    try:
        yield
    finally:
        _miss.preview = previous


def _get_last_hit(name, tpl):
    """取模板的上次命中点；图片内容已变化时立即失效并返回 None。"""
    if getattr(_miss, "preview", False):
        return None
    center = _LAST_HITS.get(name)
    if center is None:
        return None
    if _LAST_HIT_SIGNATURES.get(name) != _template_signature(tpl):
        _LAST_HITS.pop(name, None)
        _LAST_HIT_SIGNATURES.pop(name, None)
        _LAST_HIT_SCREEN_HEIGHTS.pop(name, None)
        save_last_hits()
        return None
    return center


def _record_last_hit(name, tpl, center, screen_height=None):
    """记录命中点与首次命中时的屏幕高度（同位置不重复写盘）。"""
    signature = _template_signature(tpl)
    center = (int(center[0]), int(center[1]))
    height = int(screen_height or 0)
    height_changed = height > 0 and name not in _LAST_HIT_SCREEN_HEIGHTS
    if (_LAST_HITS.get(name) == center and _LAST_HIT_SIGNATURES.get(name) == signature
            and not height_changed):
        return
    _LAST_HITS[name] = center
    _LAST_HIT_SIGNATURES[name] = signature
    if height > 0 and name not in _LAST_HIT_SCREEN_HEIGHTS:
        # 只记录首次命中时的高度，作为模板的“原始分辨率”基准；后续不覆盖
        _LAST_HIT_SCREEN_HEIGHTS[name] = height
    save_last_hits()


def load_templates(icon_dir):
    """读取模板图，返回 {模板名: 图像数组}。

    使用 IMREAD_UNCHANGED 以便保留透明 PNG 的 alpha 通道（用于掩膜匹配）；
    普通截图仍是 3 通道，行为不变。
    """
    templates = {}
    icon_path = Path(icon_dir)
    if not icon_path.exists():
        warn(f"警告: 图标目录不存在: {icon_dir}"
             "（识别功能暂时不可用，界面仍可正常打开）")
        return templates

    for file in sorted(icon_path.glob("*.png")):
        name = file.stem
        # cv2.imread 在 Windows 中文路径下可能无法读取文件
        file_data = np.fromfile(str(file), dtype=np.uint8)
        img = cv2.imdecode(file_data, cv2.IMREAD_UNCHANGED)
        if img is None:
            warn(f"警告: 无法读取模板文件 {file.name}（该模板本次不可用）")
            continue
        if img.ndim == 3 and img.shape[2] == 4:
            templates[name] = img                    # BGRA
        elif img.ndim == 3 and img.shape[2] == 3:
            templates[name] = img
        elif img.ndim == 2:
            templates[name] = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        else:
            warn(f"警告: 无法读取模板文件 {file.name}（不支持的通道数）")

    clear_template_cache()
    if not templates:
        warn(f"警告: {icon_dir} 里没有可用的模板图片（PNG）。"
             "（识别功能暂时不可用，界面仍可正常打开）")
    return templates


def _split_template(tpl):
    """模板 → (BGR, 灰度, alpha 掩膜或 None)。"""
    cache_key = (id(tpl), tpl.shape)
    cached = _GRAY_CACHE.get(cache_key)
    if cached is not None:
        return cached
    if tpl.ndim == 2:
        bgr = cv2.cvtColor(tpl, cv2.COLOR_GRAY2BGR)
        gray = tpl
        mask = None
    elif tpl.shape[2] == 4:
        bgr = tpl[:, :, :3]
        alpha = tpl[:, :, 3]
        mask = np.where(alpha > _MASK_ALPHA_THRESHOLD, 255, 0).astype(np.uint8)
        if int(mask.min()) == 255:
            mask = None
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    else:
        bgr = tpl
        gray = cv2.cvtColor(tpl, cv2.COLOR_BGR2GRAY)
        mask = None
    result = (bgr, gray, mask)
    _GRAY_CACHE[cache_key] = result
    return result


def _template_mask(tpl):
    """模板掩膜：透明 PNG 的 alpha 区域。"""
    _bgr, _gray, alpha_mask = _split_template(tpl)
    return alpha_mask


def _scaled_template(tpl, scale):
    """按比例缩放模板（灰/掩膜），带缓存。"""
    cache_key = (id(tpl), tpl.shape, round(float(scale), 4))
    with _SCALE_LOCK:
        cached = _SCALED_CACHE.get(cache_key)
        if cached is not None:
            _SCALED_CACHE.move_to_end(cache_key)
            return cached
    _bgr, gray, _alpha = _split_template(tpl)
    mask = _template_mask(tpl)
    if abs(scale - 1.0) < 1e-6:
        result = (gray, mask)
    else:
        interpolation = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
        scaled_gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=interpolation)
        scaled_mask = None
        if mask is not None:
            scaled_mask = cv2.resize(mask, (scaled_gray.shape[1], scaled_gray.shape[0]),
                                     interpolation=cv2.INTER_NEAREST)
        result = (scaled_gray, scaled_mask)
    _cache_scale(cache_key, result)
    return result


def _color_distance(tpl_bgr, tpl_mask, patch_bgr, patch_mask=None):
    """模板与命中区域的平均颜色差（0~255，越小越像）。"""
    if patch_bgr is None or patch_bgr.size == 0:
        return 255.0
    try:
        tpl_mean = cv2.mean(tpl_bgr, mask=tpl_mask)[:3]
        patch_mean = cv2.mean(patch_bgr, mask=patch_mask)[:3]
    except cv2.error:
        return 0.0
    diff = np.sqrt(np.mean((np.array(tpl_mean) - np.array(patch_mean)) ** 2))
    return float(diff)


def template_warnings(rgba):
    """Quality hints for the original RGBA preview, independent of matching."""
    visible = rgba[:, :, 3] > _MASK_ALPHA_THRESHOLD
    if not visible.any():
        return ["模板完全透明，请重新截图"]
    hints = []
    if min(visible.shape) < 16:
        hints.append("短边不足 16 像素，建议包含更多轮廓")
    if visible.mean() < 0.25:
        hints.append("透明区域过多，建议裁剪边缘")
    gray = cv2.cvtColor(rgba, cv2.COLOR_RGBA2GRAY)
    if gray[visible].std() < 8:
        hints.append("灰度对比度低，建议包含文字或图标边缘")
    return hints


def _color_check(tpl_bgr, tpl_mask, screen_bgr, left, top, width, height, patch_mask=None):
    tolerance = float(getattr(config, "COLOR_CHECK_TOLERANCE", 48.0))
    if tolerance <= 0:
        return True
    patch = screen_bgr[top:top + height, left:left + width]
    if patch_mask is not None and patch_mask.shape[:2] != patch.shape[:2]:
        patch_mask = None
    if _color_distance(tpl_bgr, tpl_mask, patch, patch_mask) > tolerance:
        return False
    if (tpl_mask is not None or min(width, height) < 9
            or not config.COLOR_GRID_ENABLED):
        return True
    # Compare spatial color distribution only after the inexpensive mean check.
    grid = cv2.resize(tpl_bgr, (3, 3), interpolation=cv2.INTER_AREA)
    other = cv2.resize(patch, (3, 3), interpolation=cv2.INTER_AREA)
    if cv2.norm(grid, other, cv2.NORM_L2) > tolerance * 1.5 * math.sqrt(grid.size):
        return False
    # A small contrasting detail can disappear in a 3x3 average.
    if min(width, height) >= 16:
        detail = cv2.resize(tpl_bgr, (8, 8), interpolation=cv2.INTER_AREA)
        candidate = cv2.resize(patch, (8, 8), interpolation=cv2.INTER_AREA)
        errors = cv2.absdiff(detail, candidate).mean(axis=2)
        if np.count_nonzero(errors > tolerance * 2.5) >= 2:
            return False
    return True


def _crop_screen(screen_bgr, rect):
    """按 (left, top, right, bottom) 裁剪；返回 (裁剪, 偏移, 有效)。"""
    height, width = screen_bgr.shape[:2]
    left, top, right, bottom = (int(v) for v in rect)
    left, right = max(0, min(left, right)), min(width, max(left, right))
    top, bottom = max(0, min(top, bottom)), min(height, max(top, bottom))
    if right - left < 2 or bottom - top < 2:
        return None, (0, 0)
    return screen_bgr[top:bottom, left:right], (left, top)


def edge_score(a, b):
    """Cosine similarity of Sobel gradient magnitudes (polarity independent)."""
    def edges(img):
        return cv2.magnitude(cv2.Sobel(img, cv2.CV_32F, 1, 0),
                             cv2.Sobel(img, cv2.CV_32F, 0, 1))
    x, y = edges(a), edges(b)
    denom = cv2.norm(x) * cv2.norm(y)
    return float(np.clip(np.sum(x*y) / denom, 0, 1)) if denom else 0.0


def pyramid_factor(short_side, configured):
    if config.ADAPTIVE_PYRAMID and configured == .5:
        if short_side >= 128:
            return .25
        if short_side < 40:
            return .75
    return configured


def structure_score(a, b):
    """Mean local SSIM on aligned grayscale patches."""
    x, y = a.astype(np.float32), b.astype(np.float32)
    def blur(z):
        return cv2.GaussianBlur(z, (11, 11), 1.5)
    u, v = blur(x), blur(y)
    variance = blur(x*x + y*y) - u*u - v*v
    covariance = blur(x*y) - u*v
    luminance = (2*u*v + 6.5025) / (u*u + v*v + 6.5025)
    contrast = (2*covariance + 58.5225) / (variance + 58.5225)
    return float(np.clip(np.mean(luminance * contrast), -1, 1))


def distinct_peaks(scores, floor, width, height, limit=32, spatial=None):
    """Local maxima followed by center-distance suppression for equal boxes."""
    valid = (scores >= floor) & np.isfinite(scores)
    maxima = valid & (scores == cv2.dilate(scores, np.ones((3, 3), np.uint8)))
    indices = np.flatnonzero(maxima)
    if spatial is not None:
        axis, direction = spatial
        coord = indices % scores.shape[1] if axis == 0 else indices // scores.shape[1]
        order = np.lexsort((-scores.flat[indices], direction * coord))
        return [(int(i % scores.shape[1]), int(i // scores.shape[1])) for i in indices[order[:limit]]]
    if len(indices) > 4096:
        # Bound work on flat score plateaus without losing the strongest peak.
        values = scores.flat[indices]
        indices = indices[np.argpartition(-values, 4095)[:4096]]
        indices.sort()
    kept = []
    for i in indices[np.argsort(-scores.flat[indices], kind="stable")]:
        y, x = divmod(int(i), scores.shape[1])
        if any(abs(x-a) < width*.5 and abs(y-b) < height*.5 for a, b in kept):
            continue
        kept.append((x, y))
        if len(kept) >= limit:
            break
    return kept


def _match_one_region(screen_bgr, screen_gray, tpl, name, scales, threshold,
                      offset_x, offset_y, area_filter=None, allow_mask=True,
                      coord_scale=1.0, primary_scale=1.0, winning_scale=None):
    """在给定区域里匹配单个模板；返回 (native candidates, best_score)。

    速度优化：
    - 按「期望尺度」由近到远搜索（同分辨率截图先命中 1.0，不必把 9 个尺度全跑完）；
    - 分数足够高时提前结束（目标已经很确定），避免为了微小分差继续扫剩余尺度。
    """
    bgr, _gray, mask = _split_template(tpl)
    use_mask = bool(mask is not None and allow_mask and getattr(config, "USE_TEMPLATE_MASK", True))
    strict_mask = mask is not None and name.startswith("masked_")
    passes = [True] if strict_mask else ([True, False] if use_mask else [False])
    candidates = []
    best_val = -1.0
    primary = max(1e-6, float(primary_scale or 1.0))
    ordered_scales = sorted(scales, key=lambda value: abs(math.log(max(1e-6, value) / primary)))
    early_exit_conf = min(0.99, max(0.93, float(threshold) + 0.12))

    for masked in passes:
        near = None
        for scale in ordered_scales:
            scaled_gray, scaled_mask = _scaled_template(tpl, scale)
            height, width = scaled_gray.shape[:2]
            if height > screen_gray.shape[0] or width > screen_gray.shape[1]:
                continue
            if masked and scaled_mask is not None:
                result = cv2.matchTemplate(screen_gray, scaled_gray, cv2.TM_SQDIFF_NORMED,
                                           mask=scaled_mask)
                scores = 1.0 - result
            else:
                result = cv2.matchTemplate(screen_gray, scaled_gray, cv2.TM_CCOEFF_NORMED)
                scores = result
            _, peak, _, location = cv2.minMaxLoc(scores)
            if not candidates:
                best_val = max(best_val, peak)
            if (config.FINE_SCALE_SEARCH and len(scales) > 1 and not masked
                    and mask is None and winning_scale is not None
                    and max(.45, threshold - .48) <= peak < threshold
                    and (near is None or peak > near[0])):
                near = (peak, location, scale, width, height)
            if peak < threshold or not math.isfinite(peak):
                continue
            # Fast path for the usual single winner. If rejected, keep every
            # alternative in descending score order, breaking ties by row.
            def ranked_locations():
                yield location
                indices = np.flatnonzero(scores >= threshold)
                for i in indices[np.argsort(-scores.flat[indices], kind="stable")]:
                    y, x = divmod(int(i), scores.shape[1])
                    if (x, y) != location:
                        yield x, y

            review = (mask is None and winning_scale is not None
                      and (config.STRUCTURE_RERANK or config.EDGE_RERANK or getattr(_miss, "preview", False)))
            alternatives = []
            if review and float(scaled_gray.std()) > 0:
                for px, py in distinct_peaks(scores, threshold, width, height):
                    cx = int(round((px + offset_x + width / 2) / coord_scale))
                    cy = int(round((py + offset_y + height / 2) / coord_scale))
                    if area_filter and not area_filter(cx, cy):
                        continue
                    if config.COLOR_CHECK_ENABLED and not _color_check(
                            bgr, mask, screen_bgr, px, py, width, height):
                        continue
                    similarity = structure_score(scaled_gray, screen_gray[py:py+height, px:px+width])
                    alternatives.append((px, py, cx, cy, float(scores[py, px]), similarity))
                if alternatives:
                    recognition_debug.candidates(name, scale, alternatives)
            if (config.STRUCTURE_RERANK or config.EDGE_RERANK) and len(alternatives) > 1:
                tied = [p for p in alternatives if p[4] >= alternatives[0][4] - .02]
                def rank(p):
                    x, y = p[:2]
                    score = p[4] + (p[5] if config.STRUCTURE_RERANK else 0)
                    if config.EDGE_RERANK:
                        score += edge_score(scaled_gray, screen_gray[y:y+height, x:x+width])
                    return score
                location = max(tied, key=rank)[:2]

            for x, y in ranked_locations():
                conf = float(scores[y, x])
                center_x = int(round((x + offset_x + width / 2.0) / coord_scale))
                center_y = int(round((y + offset_y + height / 2.0) / coord_scale))
                if area_filter is not None and not area_filter(center_x, center_y):
                    continue
                if getattr(config, "COLOR_CHECK_ENABLED", True):
                    if not _color_check(bgr, mask, screen_bgr, x, y, width, height,
                                        patch_mask=scaled_mask):
                        continue
                if winning_scale is not None and (not candidates or conf > max(c[1] for c in candidates)):
                    winning_scale[:] = [scale]
                candidates.append(((center_x, center_y), conf))
                best_val = max(best_val, conf)
                break
            if candidates and max(conf for _, conf in candidates) >= early_exit_conf:
                # 已命中且足够确信：跳过剩余尺度/第二轮掩膜，直接返回
                return candidates, best_val
        if not candidates and near and len(set(scales)) > 1:
            _, (x, y), scale, w, h = near
            step = min(abs(v - scale) for v in scales if v != scale)
            left, top = max(0, x-12), max(0, y-12)
            box = np.s_[top:y+h+12, left:x+w+12]
            for delta in (-.2, .2, -.4, .4, -.6, .6, -.8, .8):
                fine = round(scale + delta * step, 8)
                if min(scales) <= fine <= max(scales):
                    found, score = _match_one_region(
                        screen_bgr[box], screen_gray[box], tpl, name, [fine], threshold,
                        offset_x+left, offset_y+top, area_filter, coord_scale=coord_scale,
                        primary_scale=fine, winning_scale=winning_scale)
                    best_val = max(best_val, score)
                    if found:
                        return found, best_val
        if candidates:
            break
    return candidates, best_val


def _dedupe_candidates(candidates):
    """去重：同分/相邻结果只保留最好的一个（确定性选择，不再随机）。"""
    ordered = sorted(candidates, key=lambda item: (-item[1], item[0][1], item[0][0]))
    kept = []
    for center, conf in ordered:
        if any(abs(center[0] - other[0]) <= 2 and abs(center[1] - other[1]) <= 2
               for other, _ in kept):
            continue
        kept.append((center, conf))
    return kept


def _orb_features(tpl_bgr, scale=1.0):
    cache_key = (id(tpl_bgr), tpl_bgr.shape, round(float(scale), 3))
    cached = _ORB_CACHE.get(cache_key)
    if cached is not None:
        return cached
    if abs(scale - 1.0) > 1e-6:
        tpl_bgr = cv2.resize(tpl_bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)
    gray = cv2.cvtColor(tpl_bgr, cv2.COLOR_BGR2GRAY) if tpl_bgr.ndim == 3 else tpl_bgr
    orb = cv2.ORB_create(nfeatures=700)
    keypoints, descriptors = orb.detectAndCompute(gray, None)
    if descriptors is None or len(keypoints) < 4:
        result = (None, None, None)
    else:
        result = (orb, keypoints, descriptors)
    _ORB_CACHE[cache_key] = result
    return result


def feature_match_templates(screen_img, templates, threshold=0.0, min_matches=None,
                            region=None, stop_flag=None):
    """ORB 特征匹配兜底：返回 {模板名: ((x,y), 置信度)}。

    模板会尝试多个缩放版本（分辨率/DPI 变化时更稳），要求足够内点，避免误匹配。
    """
    if min_matches is None:
        min_matches = int(getattr(config, "FEATURE_MIN_MATCHES", 10))
    if region is not None:
        screen, (off_x, off_y) = _crop_screen(screen_img, region)
        if screen is None:
            return {}
    else:
        screen, off_x, off_y = screen_img, 0, 0
    screen_gray = cv2.cvtColor(screen, cv2.COLOR_BGR2GRAY) if screen.ndim == 3 else screen
    orb = cv2.ORB_create(nfeatures=1500)
    screen_kp, screen_desc = orb.detectAndCompute(screen_gray, None)
    results = {}
    if screen_desc is None or len(screen_kp) < min_matches:
        return results
    matcher = cv2.BFMatcher(cv2.NORM_HAMMING)
    scales = (0.8, 0.9, 1.0, 1.1, 1.2, 1.3, 1.4)
    for name, tpl in templates.items():
        if stop_flag is not None and stop_flag.is_set():
            raise StopExecution()
        bgr, _gray, _mask = _split_template(tpl)
        best = None
        for scale in scales:
            _orb, tpl_kp, tpl_desc = _orb_features(bgr, scale)
            if tpl_desc is None:
                continue
            try:
                pairs = matcher.knnMatch(tpl_desc, screen_desc, k=2)
            except cv2.error:
                continue
            good = []
            for pair in pairs:
                if len(pair) < 2:
                    continue
                first, second = pair
                if first.distance < 0.75 * second.distance:
                    good.append(first)
            if len(good) < min_matches:
                continue
            src_pts = np.float32([tpl_kp[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
            dst_pts = np.float32([screen_kp[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
            homography, inlier_mask = cv2.findHomography(src_pts, dst_pts, cv2.RANSAC, 5.0)
            if homography is None or inlier_mask is None:
                continue
            inliers = int(inlier_mask.sum())
            if inliers < min_matches:
                continue
            height, width = bgr.shape[:2]
            center = np.float32([[[width / 2.0 * scale, height / 2.0 * scale]]])
            try:
                projected = cv2.perspectiveTransform(center, homography)[0][0]
            except cv2.error:
                continue
            confidence = min(1.0, inliers / max(20.0, min_matches * 2.0))
            if best is None or inliers > best[0]:
                best = (inliers, (int(projected[0] + off_x), int(projected[1] + off_y)), confidence)
        if best is not None:
            results[name] = (best[1], best[2])
    return results


def _scale_rect(rect, scale):
    left, top, right, bottom = rect
    return (int(round(left * scale)), int(round(top * scale)),
            int(round(right * scale)), int(round(bottom * scale)))


def _reference_height(templates, native_height):
    """参考高度：优先 config，其次模板首次命中时的高度（取众数），否则当前屏幕高。"""
    requested = int(getattr(config, "MATCH_REFERENCE_HEIGHT", 0) or 0)
    if requested > 0:
        return max(1, min(requested, native_height))
    heights = [_LAST_HIT_SCREEN_HEIGHTS.get(name) for name in templates]
    heights = [int(h) for h in heights if h]
    if not heights:
        return native_height
    return max(1, min(max(set(heights), key=heights.count), native_height))


def match_instances(frame, templates, rects, threshold, strategy, stop_flag=None):
    """Exhaust native screen regions for opt-in spatial selection. No hit history."""
    results = {}
    axis = 0 if strategy.endswith(("left", "right")) else 1
    direction = -1 if strategy.endswith(("right", "bottom")) else 1
    scales = np.arange(SCALE_RANGE[0], SCALE_RANGE[1]+SCALE_STEP/2, SCALE_STEP) if USE_MULTI_SCALE else [1.]
    for rect in rects or [(0, 0, frame.shape[1], frame.shape[0])]:
        crop, (ox, oy) = _crop_screen(frame, rect)
        if crop is None:
            continue
        recognition_debug.region(rect)
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        for name, tpl in templates.items():
            bgr, _, mask = _split_template(tpl)
            for scale in scales:
                if stop_flag is not None and stop_flag.is_set():
                    raise StopExecution()
                ref, alpha = _scaled_template(tpl, scale)
                h, w = ref.shape
                if h > gray.shape[0] or w > gray.shape[1]:
                    continue
                if alpha is not None:
                    scores = 1 - cv2.matchTemplate(gray, ref, cv2.TM_SQDIFF_NORMED, mask=alpha)
                elif ref.std() < 1e-6:
                    scores = 1 - cv2.matchTemplate(gray, ref, cv2.TM_SQDIFF_NORMED)
                else:
                    scores = cv2.matchTemplate(gray, ref, cv2.TM_CCOEFF_NORMED)
                peak = cv2.minMaxLoc(scores)[1]
                if peak < threshold:
                    continue
                peaks = []
                for x, y in distinct_peaks(scores, threshold, w, h, spatial=(axis, direction)):
                    if config.COLOR_CHECK_ENABLED and not _color_check(bgr, mask, crop, x, y, w, h, alpha):
                        continue
                    center = (round(ox+x+w/2), round(oy+y+h/2))
                    score = float(scores[y, x])
                    peaks.append((x, y, *center, score, structure_score(ref, gray[y:y+h, x:x+w])))
                    old = results.get(name)
                    if old is None or (direction*center[axis], -score) < (direction*old[0][axis], -old[1]):
                        results[name] = (center, score)
                if peaks:
                    recognition_debug.candidates(name, scale, sorted(peaks, key=lambda p: -p[4]))
    return {name: results.get(name, (None, -1.0)) for name in templates}


def match_all_templates(screen_img, templates, threshold=THRESHOLD,
                        use_multi_scale=USE_MULTI_SCALE,
                        scale_range=SCALE_RANGE,
                        scale_step=SCALE_STEP,
                        search_center=None,
                        search_radius=None,
                        search_rect=None,
                        stop_flag=None,
                        allow_feature_fallback=False):
    """在画面中匹配所有模板，返回 {模板名: ((x,y) 或 None, 最高分)}。

    保留 P0 中**自动**的两项能力（无新增步骤字段）：
    - 分辨率归一化：按模板首次命中时的屏幕高度自动缩放；
    - 粗到细：大区域半分辨率粗搜，再回原分辨率精修。
    其余行为与之前一致：上次命中点优先 -> 框选/全屏、多尺度缓存、alpha 掩膜、颜色校验、特征兜底。
    """
    if stop_flag is not None and stop_flag.is_set():
        raise StopExecution()
    native_height, native_width = screen_img.shape[:2]
    reference_height = _reference_height(templates, native_height)
    # Cache only complete misses. A partial rescan never extends the deadline.
    changed = None
    deadline = None
    bounds = tuple(map(int, search_rect)) if search_rect is not None else None
    sample = screen_img
    if bounds and len(bounds) == 4 and reference_height == native_height:
        sample, _ = _crop_screen(screen_img, bounds)
    preview = getattr(_miss, "preview", False)
    cacheable = (not preview and config.STATIC_MISS_CACHE and not allow_feature_fallback
                 and sample is not None and search_center is None and templates
                 and screen_img.nbytes <= 32 * 1024 * 1024)
    if cacheable:
        miss_key = (bounds, config.ADAPTIVE_PYRAMID, config.EDGE_RERANK, config.STRUCTURE_RERANK, config.FINE_SCALE_SEARCH, config.LOCAL_CHANGE_SEARCH, screen_img.shape, screen_img.dtype.str, reference_height,
               tuple((name, _template_signature(tpl), _LAST_HIT_SCREEN_HEIGHTS.get(name))
                     for name, tpl in templates.items()),
               threshold, use_multi_scale, tuple(scale_range) if use_multi_scale else (), scale_step,
               config.USE_TEMPLATE_MASK, config.COLOR_CHECK_ENABLED, config.COLOR_CHECK_TOLERANCE,
               config.COLOR_GRID_ENABLED, config.COARSE_TO_FINE, config.COARSE_FACTOR,
               config.COARSE_MIN_AREA, config.COARSE_MISS_MARGIN, config.PREFERRED_SEARCH_RADIUS)
        entry = getattr(_miss, "entry", None)
        if entry and entry[0] == miss_key and time.monotonic() < entry[1]:
            if np.array_equal(entry[2], sample):
                recognition_debug.region(bounds, cached=True)
                return entry[3].copy()
            if (config.LOCAL_CHANGE_SEARCH and not bounds and native_height == reference_height
                    and sample.ndim == 3 and sample.shape[2] == 3 and native_width * native_height >= 250000):
                diff = cv2.absdiff(sample, entry[2])
                x, y, w, h = cv2.boundingRect(diff.reshape(native_height, -1))
                left, right = x // 3, (x + w + 2) // 3
                if (right-left) * h < native_width * native_height * .25:
                    changed = (left, y, right, y+h)
                    deadline = entry[1]
    coord_scale = reference_height / float(native_height)
    if abs(coord_scale - 1.0) > 1e-3:
        work_screen = cv2.resize(
            screen_img,
            (max(1, int(round(native_width * coord_scale))), reference_height),
            interpolation=cv2.INTER_AREA,
        )
    else:
        work_screen = screen_img
    screen_bgr = work_screen
    # Reuse identical regions within this frame only, bounding memory to one
    # shared crop per resolution. Local windows usually differ by template.
    shared = {}

    base_scales = ([1.0] if not use_multi_scale else
                   list(np.arange(scale_range[0], scale_range[1] + scale_step / 2.0, scale_step)))
    results = {}

    rect_left = rect_top = rect_right = rect_bottom = None
    if search_rect is not None:
        values = tuple(map(int, search_rect))
        if len(values) >= 4:
            rect_left, rect_top, rect_right, rect_bottom = values[:4]
            if rect_right < rect_left:
                rect_left, rect_right = rect_right, rect_left
            if rect_bottom < rect_top:
                rect_top, rect_bottom = rect_bottom, rect_top

    center_x = center_y = None
    radius_sq = None
    if search_center is not None:
        center_x, center_y = map(int, search_center)
        radius = float(search_radius) if search_radius is not None else 0.0
        radius_sq = radius * radius

    def is_in_search_area(x, y):
        if rect_left is not None:
            return rect_left <= x <= rect_right and rect_top <= y <= rect_bottom
        if center_x is None or radius_sq is None:
            return True
        dx = x - center_x
        dy = y - center_y
        return (dx * dx + dy * dy) <= radius_sq

    explicit_region = (search_rect is not None) or (search_center is not None)
    norm_height, norm_width = work_screen.shape[:2]

    for name, tpl in templates.items():
        if stop_flag is not None and stop_flag.is_set():
            raise StopExecution()
        bgr, _gray, _mask = _split_template(tpl)

        template_height = _LAST_HIT_SCREEN_HEIGHTS.get(name)
        base_scale = (reference_height / template_height) if template_height else 1.0
        scales = [scale * base_scale for scale in base_scales]

        radius = int(getattr(config, "PREFERRED_SEARCH_RADIUS", 300))
        signature = _template_signature(tpl)
        hint = None if preview else _SEARCH_HINTS.get(name)
        stable, relative = hint[2:] if hint and hint[:2] == (signature, native_height) else (0, 1.0)
        primary = base_scale * relative
        winning = []
        regions = []
        if changed:
            # Any new match has at least one changed pixel inside its footprint.
            # Pad by a full maximum template, including scale refinement.
            pad = math.ceil(max(bgr.shape[:2]) * max(scales)) + 2
            l, t, r, b = changed
            regions.append(((l-pad, t-pad, r+pad, b+pad), None))
            recognition_debug.partial_search()
        elif explicit_region:
            # 手动框选是用户明确指定的小区域：**只搜它**。
            # 这里不再额外搜「上次命中点」窗口：框选命中时它纯属多余，框选未命中时
            # 每个轮询都会多花一次窗口匹配（实测每个 miss 多 0.2~0.3s，几十步就是数秒）；
            # 框外目标仍会由调用方的扩容兜底/全屏搜索找到。
            if search_rect is not None:
                regions.append((_scale_rect((rect_left, rect_top, rect_right, rect_bottom),
                                            coord_scale), is_in_search_area))
            else:
                search_radius_value = float(search_radius) if search_radius is not None else 0.0
                pad = int(max(search_radius_value, 1.0) + max(bgr.shape[:2]) / 2)
                regions.append((_scale_rect((center_x - pad, center_y - pad,
                                             center_x + pad, center_y + pad),
                                            coord_scale), is_in_search_area))
        else:
            preferred = _get_last_hit(name, tpl)
            if preferred is not None:
                if stable >= 2 and radius > 40:
                    small = 40 + math.ceil(max(bgr.shape[:2]) * max(scales) / (2 * coord_scale))
                    px, py = preferred
                    regions.append((_scale_rect((px-small, py-small, px+small, py+small),
                                                coord_scale), None))
                pad = int(max(radius, 1.0) + max(bgr.shape[:2]) / 2)
                regions.append((_scale_rect(
                    (preferred[0] - pad, preferred[1] - pad,
                     preferred[0] + pad, preferred[1] + pad), coord_scale), None))
            regions.append(((0, 0, norm_width, norm_height), None))

        candidates = []
        best_val = -1.0
        coarse_enabled = bool(getattr(config, "COARSE_TO_FINE", True))
        coarse_min_area = int(getattr(config, "COARSE_MIN_AREA", 900000))
        coarse_factor = float(getattr(config, "COARSE_FACTOR", 0.5) or 0.5)
        coarse_factor = pyramid_factor(min(bgr.shape[:2]) * base_scale, coarse_factor)
        for region, area_filter in regions:
            crop, (off_x, off_y) = _crop_screen(screen_bgr, region)
            if crop is None:
                continue
            recognition_debug.region(tuple(round(v / coord_scale) for v in (
                off_x, off_y, off_x + crop.shape[1], off_y + crop.shape[0])))
            key = (off_x, off_y, crop.shape, coarse_factor)

            if (not preview and not changed and coarse_enabled and min(bgr.shape[:2]) * base_scale >= 24 and 0.25 <= coarse_factor < 1.0
                    and crop.shape[0] * crop.shape[1] >= coarse_min_area):
                if shared.get("coarse_key") != key:
                    coarse_crop = cv2.resize(crop, None, fx=coarse_factor, fy=coarse_factor,
                                             interpolation=cv2.INTER_AREA)
                    coarse_gray = cv2.cvtColor(coarse_crop, cv2.COLOR_BGR2GRAY)
                    shared.update(coarse_key=key, coarse=(coarse_crop, coarse_gray))
                coarse_crop, coarse_gray = shared["coarse"]
                coarse_scales = [scale * coarse_factor for scale in scales]
                coarse_threshold = max(0.5, float(threshold) - 0.05)
                coarse_found, coarse_score = _match_one_region(
                    coarse_crop, coarse_gray, tpl, name, coarse_scales, coarse_threshold,
                    off_x * coarse_factor, off_y * coarse_factor, area_filter,
                    coord_scale=coord_scale * coarse_factor,
                    primary_scale=primary * coarse_factor,
                )
                best_val = max(best_val, coarse_score)
                miss_margin = float(getattr(config, "COARSE_MISS_MARGIN", 0.12))
                if (not coarse_found and coarse_score < float(threshold) - miss_margin
                        and not (config.FINE_SCALE_SEARCH and len(scales) > 1
                                 and coarse_score >= max(.45, threshold - .48))):
                    # 粗搜分数离阈值还很远：目标基本不在，跳过整幅全分辨率扫描
                    continue
                if coarse_found:
                    coarse_center = _dedupe_candidates(coarse_found)[0][0]
                    pad = int(max(24, max(bgr.shape[:2]) * max(1.0, base_scale) * 2.5))
                    refine_rect = (coarse_center[0] * coord_scale - pad,
                                   coarse_center[1] * coord_scale - pad,
                                   coarse_center[0] * coord_scale + pad,
                                   coarse_center[1] * coord_scale + pad)
                    refine_crop, (refine_x, refine_y) = _crop_screen(screen_bgr, refine_rect)
                    if refine_crop is not None:
                        refine_gray = cv2.cvtColor(refine_crop, cv2.COLOR_BGR2GRAY)
                        found, score = _match_one_region(
                            refine_crop, refine_gray, tpl, name, scales, threshold,
                            refine_x, refine_y, area_filter, coord_scale=coord_scale,
                            primary_scale=primary, winning_scale=winning,
                        )
                        best_val = max(best_val, score)
                        candidates.extend(found)
                        if candidates:
                            break

            if shared.get("gray_key") != key:
                shared.update(gray_key=key, gray=cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY))
            crop_gray = shared["gray"]
            found, score = _match_one_region(
                crop, crop_gray, tpl, name, scales, threshold,
                off_x, off_y, area_filter, coord_scale=coord_scale,
                primary_scale=primary, winning_scale=winning,
            )
            best_val = max(best_val, score)
            candidates.extend(found)
            if candidates:
                break

        if not candidates and not name.startswith("masked_") and allow_feature_fallback and getattr(config, "FEATURE_FALLBACK", False):
            region = None
            if search_rect is not None:
                region = (rect_left, rect_top, rect_right, rect_bottom)
            features = feature_match_templates(screen_img, {name: tpl}, region=region,
                                               stop_flag=stop_flag)
            feature_result = features.get(name)
            if feature_result is not None:
                feature_center, feature_conf = feature_result
                if is_in_search_area(feature_center[0], feature_center[1]):
                    candidates.append((feature_center, feature_conf))
                    best_val = max(best_val, feature_conf)

        if candidates:
            chosen = _dedupe_candidates(candidates)[0]
            results[name] = (chosen[0], float(chosen[1]))
            if preview:
                continue
            previous = _LAST_HITS.get(name)
            near = previous and math.dist(previous, chosen[0]) <= 12
            ratio = winning[0] / base_scale if winning else 1.0
            _SEARCH_HINTS[name] = (signature, native_height, stable + 1 if near else 1, ratio)
            _record_last_hit(name, tpl, chosen[0], native_height)
        else:
            if not preview:
                _SEARCH_HINTS.pop(name, None)
            results[name] = (None, float(best_val))

    if cacheable:
        if all(center is None for center, _ in results.values()):
            _miss.entry = (miss_key, deadline or time.monotonic() + 1.0, sample.copy(), results.copy())
        else:
            _miss.entry = None
    return results
